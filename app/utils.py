"""Filesystem helpers: extension routing, hashing, upload log."""
import hashlib
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

import settings

_log_lock = threading.Lock()


def get_folder_name_str(filename, folders=None, base=None):
    """Route a filename to its folder by extension.

    Case-insensitive; multi-part extensions (tar.gz, tar.bz2) are
    checked before single-part ones so the configured entries match.
    Config comes from settings, not from app (no circular import).
    """
    folders = settings.folders_dict if folders is None else folders
    base = settings.path_to_upload if base is None else base
    lower = filename.lower()
    for folder, extensions in folders.items():
        for ext in extensions:
            if "." in ext and (lower == ext
                               or lower.endswith("." + ext)):
                return os.path.join(base, folder)
    ext = lower.rsplit(".", 1)[-1] if "." in lower else ""
    for folder, extensions in folders.items():
        if ext and ext in extensions:
            return os.path.join(base, folder)
    return os.path.join(base, "unknown_format_files")


def folder_name_for(filename, folders=None):
    """Just the category folder name for a filename."""
    path = get_folder_name_str(filename, folders=folders, base="")
    return os.path.basename(path)


def create_folders(folder_names, base_directory):
    os.makedirs(base_directory, exist_ok=True)
    for folder in folder_names:
        os.makedirs(os.path.join(base_directory, folder), exist_ok=True)


def hash_file(path, algo=None):
    h = hashlib.new(algo or settings.hash_algo)
    with open(path, "rb") as f:
        while chunk := f.read(64 * 1024):
            h.update(chunk)
    return h.hexdigest()


def hash_bytes(data, algo=None):
    return hashlib.new(algo or settings.hash_algo, data).hexdigest()


@contextmanager
def _log_file_lock(logfile):
    """Cross-process lock around log append/rotation.

    Multiple gunicorn workers append to the same log; flock keeps
    lines and rotation from interleaving.  The threading lock covers
    threads inside one worker.
    """
    with _log_lock:
        if fcntl is None:
            yield
            return
        lock_path = logfile + ".lock"
        with open(lock_path, "a", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def rotate_log_if_needed(logfile, max_bytes, backups=3):
    """Rotate upload_log.log -> .1 -> .2 -> .3 once it reaches max_bytes.

    Returns True if a rotation happened.  Caller must hold the log
    lock (update_logfile does).
    """
    if not max_bytes or backups < 1:
        return False
    try:
        if os.path.getsize(logfile) < max_bytes:
            return False
    except OSError:
        return False
    oldest = f"{logfile}.{backups}"
    if os.path.exists(oldest):
        os.unlink(oldest)
    for index in range(backups - 1, 0, -1):
        source = f"{logfile}.{index}"
        if os.path.exists(source):
            os.rename(source, f"{logfile}.{index + 1}")
    os.rename(logfile, f"{logfile}.1")
    return True


def update_logfile(filepath, log_path=None, digest=None,
                   max_bytes=None, backups=None):
    """Append one SHA-256 log line, locked, rotated, and fsynced.

    The log is the append-only audit trail: deduplicated uploads and
    deletions do not add lines, and rotation only renames whole files.
    """
    logfile = log_path or settings.get_log_path()
    os.makedirs(os.path.dirname(os.path.abspath(logfile)), exist_ok=True)
    line = (f"{datetime.now(timezone.utc).isoformat()} -- {filepath} -- "
            f"{digest or hash_file(filepath)}\n")
    if max_bytes is None:
        max_bytes = settings.LOG_MAX_BYTES
    if backups is None:
        backups = settings.LOG_BACKUPS
    with _log_file_lock(logfile):
        rotate_log_if_needed(logfile, max_bytes, backups)
        with open(logfile, "a", encoding="utf-8") as log:
            log.write(line)
            log.flush()
            os.fsync(log.fileno())
