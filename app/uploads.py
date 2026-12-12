"""Upload storage: atomic claim, SHA-256 dedup, chunked assembly.

Simple form uploads and chunked uploads converge on
``finalize_temp_file`` so both get identical semantics: content is
hashed, identical content already in the store is reported as
"already backed up" instead of stored twice, name collisions keep
both copies with _1/_2 suffixes, and nothing is ever overwritten.
"""
import hashlib
import os
import secrets
import shutil
import sqlite3
import tempfile
import time
from dataclasses import dataclass

import files as files_module
import utils
from state import ChunkRecord


class QuotaExceeded(Exception):
    """The indexed backup total would exceed the configured quota."""


class ChunkError(Exception):
    """Invalid chunked-upload request; str() is safe to show the user."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@dataclass
class FinalizeResult:
    status: str            # "stored" or "duplicate"
    filename: str          # name the user uploaded
    rel_path: str          # where the content lives in the tree
    size: int
    hash: str


def _fsync_dir(folder):
    dir_fd = os.open(folder, os.O_DIRECTORY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def claim_temp_file(tmp_path, folder, filename):
    """Atomically claim a free name for tmp_path inside folder.

    os.link fails if the destination exists, so concurrent uploads
    cannot interleave or overwrite; collisions get _1, _2, ...
    Returns the destination path.  The temp file is left for the
    caller to unlink.
    """
    os.makedirs(folder, exist_ok=True)
    stem, ext = os.path.splitext(filename)
    candidate = filename
    counter = 0
    while True:
        dest = os.path.join(folder, candidate)
        try:
            os.link(tmp_path, dest)
            break
        except FileExistsError:
            counter += 1
            candidate = f"{stem}_{counter}{ext}"
    _fsync_dir(folder)
    return dest


def write_stream_to_temp(stream, folder):
    """Stream an upload to a temp file in folder, hashing as we go.

    Returns (tmp_path, size, sha256).  On any failure the temp file
    is removed and the exception propagates.
    """
    os.makedirs(folder, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=folder, prefix=".upload-")
    digest = hashlib.sha256()
    size = 0
    try:
        try:
            stream.seek(0)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "wb") as out:
            while chunk := stream.read(64 * 1024):
                out.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise
    return tmp_path, size, digest.hexdigest()


def save_without_overwrite(file, folder, filename):
    """Compatibility helper: save an uploaded file, never overwriting."""
    tmp_path, _size, _digest = write_stream_to_temp(file.stream, folder)
    try:
        return claim_temp_file(tmp_path, folder, filename)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def finalize_temp_file(tmp_path, filename, *, upload_root, folders,
                       store, log_path, quota_bytes=0, size=None,
                       digest=None, log_max_bytes=None, log_backups=None,
                       now=None):
    """Store a prepared temp file with dedup/quota/index/log.

    The temp file is consumed either way (stored, duplicate, or
    rejected).  Raises QuotaExceeded or OSError on failure, leaving
    no partial result behind.
    """
    category = utils.folder_name_for(filename, folders)
    folder = os.path.join(upload_root, category)
    try:
        if size is None:
            size = os.path.getsize(tmp_path)
        if digest is None:
            digest = utils.hash_file(tmp_path)

        existing = store.get_file_by_hash(digest)
        if existing is not None:
            if os.path.isfile(os.path.join(upload_root,
                                           existing.rel_path)):
                return FinalizeResult(
                    status="duplicate", filename=filename,
                    rel_path=existing.rel_path, size=size, hash=digest)
            store.delete_file_by_hash(digest)  # stale index entry

        if quota_bytes and store.total_size() + size > quota_bytes:
            raise QuotaExceeded("Upload quota exceeded.")

        dest = claim_temp_file(tmp_path, folder, filename)
        rel_path = f"{category}/{os.path.basename(dest)}"
        try:
            store.add_file(digest, rel_path, size,
                           time.time() if now is None else now)
        except sqlite3.IntegrityError:
            # Lost a dedup race (another worker stored the same
            # content first) or hit a stale path entry.  Remove our
            # copy; if the content now has an owner, it is a
            # duplicate, otherwise surface the failure.
            os.unlink(dest)
            owner = store.get_file_by_hash(digest)
            if owner is not None:
                return FinalizeResult(
                    status="duplicate", filename=filename,
                    rel_path=owner.rel_path, size=size, hash=digest)
            raise
        try:
            utils.update_logfile(dest, log_path=log_path, digest=digest,
                                 max_bytes=log_max_bytes,
                                 backups=log_backups)
        except BaseException:
            # Never leave a half-result: roll back file and index.
            store.delete_file_by_rel(rel_path)
            if os.path.exists(dest):
                os.unlink(dest)
            raise
        return FinalizeResult(
            status="stored", filename=filename, rel_path=rel_path,
            size=size, hash=digest)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def finalize_stream(stream, filename, **kwargs):
    """Simple-upload path: stream -> temp -> finalize."""
    category = utils.folder_name_for(filename, kwargs["folders"])
    folder = os.path.join(kwargs["upload_root"], category)
    tmp_path, size, digest = write_stream_to_temp(stream, folder)
    return finalize_temp_file(tmp_path, filename, size=size,
                              digest=digest, **kwargs)


# --- chunked uploads ------------------------------------------------------

def total_chunks_for(total_size, chunk_size):
    if total_size == 0:
        return 1
    return -(-total_size // chunk_size)


def expected_chunk_size(total_size, chunk_size, index):
    """Exact byte count chunk `index` must carry, or None if invalid."""
    total = total_chunks_for(total_size, chunk_size)
    if index < 0 or index >= total:
        return None
    if index < total - 1:
        return chunk_size
    return total_size - chunk_size * (total - 1)


def chunk_dir_for(chunk_root, upload_id):
    return os.path.join(chunk_root, upload_id)


def sweep_expired_chunks(store, chunk_root, ttl_seconds, now=None):
    """Delete abandoned chunk assemblies older than the TTL.

    Runs at startup and on every init, so no background job is
    needed.  Returns how many uploads were swept.
    """
    now = time.time() if now is None else now
    swept = 0
    for record in store.expired_chunks(now - ttl_seconds):
        shutil.rmtree(chunk_dir_for(chunk_root, record.upload_id),
                      ignore_errors=True)
        store.delete_chunk(record.upload_id)
        swept += 1
    # Orphan directories with no DB record (crash between mkdir and
    # insert) get the same age-based treatment.
    if os.path.isdir(chunk_root):
        for name in os.listdir(chunk_root):
            path = os.path.join(chunk_root, name)
            if not os.path.isdir(path):
                continue
            if store.get_chunk(name) is not None:
                continue
            if os.path.getmtime(path) < now - ttl_seconds:
                shutil.rmtree(path, ignore_errors=True)
                swept += 1
    return swept


def create_chunk_upload(store, chunk_root, sid, filename, total_size,
                        chunk_size, max_upload_bytes, ttl_seconds,
                        now=None):
    """Validate and register a chunked upload; returns the record."""
    now = time.time() if now is None else now
    sweep_expired_chunks(store, chunk_root, ttl_seconds, now)
    if not isinstance(total_size, int) or isinstance(total_size, bool) \
            or total_size < 0:
        raise ChunkError("Invalid file size.")
    if total_size > max_upload_bytes:
        limit_mb = max_upload_bytes // (1024 * 1024)
        raise ChunkError(
            f"File too large: the limit is {limit_mb} MiB per file "
            f"(raise MAX_UPLOAD_MB if you need more).", status=413)
    upload_id = secrets.token_urlsafe(24)
    record = ChunkRecord(
        upload_id=upload_id, sid=sid, filename=filename,
        total_size=total_size,
        total_chunks=total_chunks_for(total_size, chunk_size),
        chunk_size=chunk_size, received_bytes=0,
        created_at=now, updated_at=now)
    os.makedirs(chunk_dir_for(chunk_root, upload_id), exist_ok=True)
    store.create_chunk(record)
    return record


def _owned_chunk(store, upload_id, sid):
    record = store.get_chunk(upload_id)
    if record is None:
        raise ChunkError("Unknown upload session.", status=404)
    if record.sid != sid:
        raise ChunkError("Upload session belongs to another session.",
                         status=403)
    return record


def save_chunk(store, chunk_root, upload_id, sid, index, stream,
               now=None):
    """Store one chunk part after exact size validation.

    Returns (received_bytes, total_size).  Re-sending an index is an
    idempotent replace, so client retries are safe.
    """
    record = _owned_chunk(store, upload_id, sid)
    expected = expected_chunk_size(
        record.total_size, record.chunk_size, index)
    if expected is None:
        raise ChunkError("Chunk index out of range.")
    folder = chunk_dir_for(chunk_root, upload_id)
    os.makedirs(folder, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=folder, prefix=".part-")
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = stream.read(min(64 * 1024,
                                        expected + 1 - size))
                if not chunk:
                    break
                out.write(chunk)
                size += len(chunk)
                if size > expected:
                    break
            out.flush()
            os.fsync(out.fileno())
        if size != expected:
            raise ChunkError(
                f"Chunk {index} must be {expected} bytes, got {size}.")
        os.rename(tmp_path, os.path.join(folder, f"{index}.part"))
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)
    received = store.record_chunk_part(
        upload_id, index, size, time.time() if now is None else now)
    return received, record.total_size


def abort_chunk_upload(store, chunk_root, upload_id, sid):
    _owned_chunk(store, upload_id, sid)
    shutil.rmtree(chunk_dir_for(chunk_root, upload_id),
                  ignore_errors=True)
    store.delete_chunk(upload_id)


def complete_chunk_upload(store, chunk_root, upload_id, sid, **finalize_kwargs):
    """Assemble all parts and run the shared finalize path.

    The assembly streams into a temp file in the destination folder
    while hashing, so the per-file cap is re-checked against actual
    bytes, not just the declared size.
    """
    record = _owned_chunk(store, upload_id, sid)
    parts = dict(store.chunk_parts(upload_id))
    missing = [index for index in range(record.total_chunks)
               if index not in parts]
    if missing:
        raise ChunkError(
            f"Upload incomplete: missing chunk(s) {missing}.")
    folder = os.path.join(
        finalize_kwargs["upload_root"],
        utils.folder_name_for(record.filename, finalize_kwargs["folders"]))
    os.makedirs(folder, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=folder, prefix=".upload-")
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            for index in range(record.total_chunks):
                part_path = os.path.join(
                    chunk_dir_for(chunk_root, upload_id), f"{index}.part")
                with open(part_path, "rb") as part:
                    while chunk := part.read(64 * 1024):
                        out.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        if size != record.total_size:
            raise ChunkError(
                "Assembled size does not match the declared size.")
        result = finalize_temp_file(
            tmp_path, record.filename, store=store, size=size,
            digest=digest.hexdigest(), **finalize_kwargs)
        tmp_path = None  # consumed by finalize
        return result
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)
        shutil.rmtree(chunk_dir_for(chunk_root, upload_id),
                      ignore_errors=True)
        store.delete_chunk(upload_id)


def sync_and_total(upload_root, folders, store):
    """Sync the index with disk, then return indexed total bytes."""
    files_module.sync_index(upload_root, folders, store)
    return store.total_size()
