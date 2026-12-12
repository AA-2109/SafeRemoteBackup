"""Unit: SQLite state, file index/dedup, browse paths, chunks, rotation."""
import hashlib
import io
import os
import time

import pytest


def make_store(app_mod, tmp_path):
    store = app_mod["state"].StateStore(str(tmp_path / "state.sqlite3"))
    store.initialize()
    return store


def finalize_kwargs(app_mod, tmp_path, store, quota=0):
    return {
        "upload_root": str(tmp_path / "uploads"),
        "folders": {"documents": {"txt"}, "photos": {"jpg"},
                    "unknown_format_files": set()},
        "store": store,
        "log_path": str(tmp_path / "upload_log.log"),
        "quota_bytes": quota,
    }


# --- SQLite state -----------------------------------------------------------

def test_state_store_persists_sessions_lockouts_and_index(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    store.create_session("sid", 100.0)
    for i in range(5):
        locked = store.record_failure("10.0.0.1", 100.0 + i, 5, 900, 900)
    assert locked is True
    store.add_file("a" * 64, "documents/a.txt", 3, 100.0)

    reopened = app_mod["state"].StateStore(str(tmp_path / "state.sqlite3"))
    reopened.initialize()
    assert reopened.touch_session("sid", 101.0, 1800) is True
    assert reopened.locked_until("10.0.0.1", 101.0) > 101.0
    assert reopened.get_file_by_hash("a" * 64).rel_path == "documents/a.txt"
    assert reopened.total_size() == 3
    assert reopened.file_count() == 1


def test_lockout_window_and_reset_in_store(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    for i in range(4):
        assert store.record_failure("ip", 100.0 + i, 5, 900, 900) is False
    assert store.failure_count("ip", 104.0, 900) == 4
    # Failures slide out after the window.
    assert store.record_failure("ip", 1004.0, 5, 900, 900) is False
    assert store.failure_count("ip", 1004.0, 900) == 1
    store.clear_login_state("ip")
    assert store.failure_count("ip", 1004.0, 900) == 0
    assert store.locked_until("ip", 1004.0) == 0


def test_expired_lockout_is_cleared(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    for i in range(5):
        store.record_failure("ip", 100.0 + i, 5, 900, 900)
    assert store.locked_until("ip", 1003.0) == 104.0 + 900
    assert store.locked_until("ip", 1005.0) == 0


# --- dedup / finalize ---------------------------------------------------------

def test_finalize_deduplicates_by_content(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    kwargs = finalize_kwargs(app_mod, tmp_path, store)
    uploads = app_mod["uploads_module"]
    first = uploads.finalize_stream(io.BytesIO(b"same"), "a.txt", **kwargs)
    second = uploads.finalize_stream(io.BytesIO(b"same"), "b.txt", **kwargs)
    assert first.status == "stored"
    assert second.status == "duplicate"
    assert second.rel_path == "documents/a.txt"
    assert store.file_count() == 1
    assert not (tmp_path / "uploads" / "documents" / "b.txt").exists()


def test_finalize_quota_uses_index_and_allows_duplicate(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    uploads = app_mod["uploads_module"]
    kwargs = finalize_kwargs(app_mod, tmp_path, store, quota=4)
    uploads.finalize_stream(io.BytesIO(b"1234"), "a.txt", **kwargs)
    duplicate = uploads.finalize_stream(io.BytesIO(b"1234"), "b.txt", **kwargs)
    assert duplicate.status == "duplicate"
    with pytest.raises(uploads.QuotaExceeded):
        uploads.finalize_stream(io.BytesIO(b"other"), "c.txt", **kwargs)
    assert store.total_size() == 4


def test_delete_then_reupload_same_content(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    kwargs = finalize_kwargs(app_mod, tmp_path, store)
    uploads = app_mod["uploads_module"]
    files = app_mod["files_module"]
    uploads.finalize_stream(io.BytesIO(b"again"), "a.txt", **kwargs)
    assert files.delete_file(
        kwargs["upload_root"], "documents/a.txt", kwargs["folders"], store)
    result = uploads.finalize_stream(io.BytesIO(b"again"), "a.txt", **kwargs)
    assert result.status == "stored"


# --- index sync / browse ------------------------------------------------------

def test_sync_indexes_existing_tree_and_promotes_duplicate(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    root = tmp_path / "uploads"
    docs = root / "documents"
    docs.mkdir(parents=True)
    (docs / "a.txt").write_bytes(b"dup")
    (docs / "b.txt").write_bytes(b"dup")
    categories = {"documents": {"txt"}, "unknown_format_files": set()}
    files = app_mod["files_module"]
    added, pruned = files.sync_index(str(root), categories, store)
    assert (added, pruned) == (1, 0)
    assert store.file_count() == 1
    canonical = store.list_files()[0].rel_path
    assert files.delete_file(str(root), canonical, categories, store)
    # The surviving duplicate is promoted into the index.
    assert store.file_count() == 1
    assert store.list_files()[0].rel_path != canonical


def test_sync_prunes_missing_and_reindexes_changed(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    root = tmp_path / "uploads"
    docs = root / "documents"
    docs.mkdir(parents=True)
    target = docs / "a.txt"
    target.write_bytes(b"one")
    categories = {"documents": {"txt"}, "unknown_format_files": set()}
    files = app_mod["files_module"]
    files.sync_index(str(root), categories, store)
    target.write_bytes(b"changed!")
    files.sync_index(str(root), categories, store)
    record = store.get_file_by_rel("documents/a.txt")
    assert record.size == 8
    assert record.hash == hashlib.sha256(b"changed!").hexdigest()
    target.unlink()
    _added, pruned = files.sync_index(str(root), categories, store)
    assert pruned == 1
    assert store.file_count() == 0


@pytest.mark.parametrize("rel_path", [
    "../settings.py", "documents/../settings.py", "/etc/passwd",
    "documents\\a.txt", "documents/sub/a.txt", "nope/a.txt",
    "documents/", "documents/.", "", "documents/missing.txt",
])
def test_resolve_upload_path_rejects_traversal(app_mod, tmp_path, rel_path):
    root = tmp_path / "uploads"
    (root / "documents").mkdir(parents=True)
    (root / "documents" / "a.txt").write_bytes(b"x")
    categories = {"documents": {"txt"}}
    assert app_mod["files_module"].resolve_upload_path(
        str(root), rel_path, categories) is None


def test_resolve_upload_path_accepts_stored_file(app_mod, tmp_path):
    root = tmp_path / "uploads"
    (root / "documents").mkdir(parents=True)
    (root / "documents" / "a.txt").write_bytes(b"x")
    resolved = app_mod["files_module"].resolve_upload_path(
        str(root), "documents/a.txt", {"documents": {"txt"}})
    assert resolved == str((root / "documents" / "a.txt").resolve())


def test_list_categories_and_files(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    root = tmp_path / "uploads"
    (root / "documents").mkdir(parents=True)
    (root / "photos").mkdir()
    (root / "documents" / "a.txt").write_bytes(b"12345")
    (root / "photos" / "p.jpg").write_bytes(b"123")
    categories = {"documents": {"txt"}, "photos": {"jpg"}}
    files = app_mod["files_module"]
    files.sync_index(str(root), categories, store)
    stats = {entry["name"]: entry
             for entry in files.list_categories(str(root), categories)}
    assert stats["documents"] == {"name": "documents", "count": 1, "size": 5}
    assert stats["photos"]["size"] == 3
    listed = files.list_files(str(root), categories, store, "photos")
    assert [entry["rel_path"] for entry in listed] == ["photos/p.jpg"]
    assert listed[0]["hash"] == hashlib.sha256(b"123").hexdigest()


# --- chunk validation / assembly ----------------------------------------------

@pytest.mark.parametrize("total,chunk,index,expected", [
    (0, 4, 0, 0), (1, 4, 0, 1), (8, 4, 0, 4), (8, 4, 1, 4),
    (9, 4, 2, 1), (9, 4, 3, None), (9, 4, -1, None),
])
def test_expected_chunk_size(app_mod, total, chunk, index, expected):
    assert app_mod["uploads_module"].expected_chunk_size(
        total, chunk, index) == expected


def test_chunk_create_rejects_oversize_and_bad_size(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    uploads = app_mod["uploads_module"]
    with pytest.raises(uploads.ChunkError) as exc:
        uploads.create_chunk_upload(
            store, str(tmp_path / "chunks"), "sid", "big.bin",
            11, 4, 10, 3600, now=100.0)
    assert exc.value.status == 413
    with pytest.raises(uploads.ChunkError):
        uploads.create_chunk_upload(
            store, str(tmp_path / "chunks"), "sid", "big.bin",
            -1, 4, 10, 3600, now=100.0)
    with pytest.raises(uploads.ChunkError):
        uploads.create_chunk_upload(
            store, str(tmp_path / "chunks"), "sid", "big.bin",
            True, 4, 10, 3600, now=100.0)


def test_chunk_save_validates_owner_index_and_size(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    uploads = app_mod["uploads_module"]
    chunk_root = str(tmp_path / "chunks")
    record = uploads.create_chunk_upload(
        store, chunk_root, "sid-a", "a.txt", 6, 4, 100, 3600, now=100.0)
    with pytest.raises(uploads.ChunkError) as exc:
        uploads.save_chunk(store, chunk_root, record.upload_id, "sid-b",
                           0, io.BytesIO(b"1234"), now=101.0)
    assert exc.value.status == 403
    with pytest.raises(uploads.ChunkError):
        uploads.save_chunk(store, chunk_root, record.upload_id, "sid-a",
                           5, io.BytesIO(b"1234"), now=101.0)
    with pytest.raises(uploads.ChunkError):
        uploads.save_chunk(store, chunk_root, record.upload_id, "sid-a",
                           0, io.BytesIO(b"123"), now=101.0)
    with pytest.raises(uploads.ChunkError):
        uploads.save_chunk(store, chunk_root, record.upload_id, "sid-a",
                           0, io.BytesIO(b"12345"), now=101.0)
    received, total = uploads.save_chunk(
        store, chunk_root, record.upload_id, "sid-a", 0,
        io.BytesIO(b"1234"), now=102.0)
    assert (received, total) == (4, 6)
    # Idempotent retry of the same index does not double-count.
    received, _total = uploads.save_chunk(
        store, chunk_root, record.upload_id, "sid-a", 0,
        io.BytesIO(b"1234"), now=103.0)
    assert received == 4


def test_chunk_complete_requires_all_parts_then_deduplicates(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    uploads = app_mod["uploads_module"]
    chunk_root = str(tmp_path / "chunks")
    kwargs = finalize_kwargs(app_mod, tmp_path, store)
    uploads.finalize_stream(io.BytesIO(b"123456"), "a.txt", **kwargs)
    record = uploads.create_chunk_upload(
        store, chunk_root, "sid", "b.txt", 6, 4, 100, 3600, now=100.0)
    uploads.save_chunk(store, chunk_root, record.upload_id, "sid", 0,
                       io.BytesIO(b"1234"), now=101.0)
    complete_kwargs = {k: v for k, v in kwargs.items() if k != "store"}
    with pytest.raises(uploads.ChunkError):
        uploads.complete_chunk_upload(
            store, chunk_root, record.upload_id, "sid", **complete_kwargs)
    uploads.save_chunk(store, chunk_root, record.upload_id, "sid", 1,
                       io.BytesIO(b"56"), now=102.0)
    result = uploads.complete_chunk_upload(
        store, chunk_root, record.upload_id, "sid", **complete_kwargs)
    assert result.status == "duplicate"
    assert result.rel_path == "documents/a.txt"
    assert store.get_chunk(record.upload_id) is None


def test_sweep_expired_chunks_and_orphans(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    uploads = app_mod["uploads_module"]
    chunk_root = tmp_path / "chunks"
    record = uploads.create_chunk_upload(
        store, str(chunk_root), "sid", "a.txt", 4, 4, 100, 60, now=100.0)
    orphan = chunk_root / "orphan"
    orphan.mkdir(parents=True)
    old = 100.0
    os.utime(orphan, (old, old))
    swept = uploads.sweep_expired_chunks(
        store, str(chunk_root), 60, now=1000.0)
    assert swept == 2
    assert store.get_chunk(record.upload_id) is None
    assert not orphan.exists()


# --- log rotation ---------------------------------------------------------------

def test_log_rotation_keeps_three_backups(utils_mod, tmp_path):
    target = tmp_path / "a.txt"
    target.write_bytes(b"hello")
    log = tmp_path / "upload_log.log"
    for _ in range(6):
        utils_mod.update_logfile(
            str(target), log_path=str(log), max_bytes=10, backups=3)
    assert log.exists()
    assert (tmp_path / "upload_log.log.1").exists()
    assert (tmp_path / "upload_log.log.2").exists()
    assert (tmp_path / "upload_log.log.3").exists()
    assert not (tmp_path / "upload_log.log.4").exists()
    # Current log holds only the newest line after rotation.
    assert len(log.read_text().strip().splitlines()) == 1


def test_log_rotation_disabled_with_zero_max(utils_mod, tmp_path):
    target = tmp_path / "a.txt"
    target.write_bytes(b"hello")
    log = tmp_path / "upload_log.log"
    for _ in range(3):
        utils_mod.update_logfile(
            str(target), log_path=str(log), max_bytes=0, backups=3)
    assert len(log.read_text().strip().splitlines()) == 3
    assert not (tmp_path / "upload_log.log.1").exists()


# --- coverage of error/edge branches -------------------------------------------

def test_validate_secrets_branches(app_mod):
    auth = app_mod["auth"]
    auth.validate_secrets("twelvechars1", b"sixteenchars1234")
    for password, secret in [(None, b"x" * 16), ("short", b"x" * 16),
                             ("x" * 73, b"x" * 16),
                             ("twelvechars1", b"short")]:
        with pytest.raises(RuntimeError):
            auth.validate_secrets(password, secret)


def test_cert_fingerprint_variants(app_mod, tmp_path):
    auth = app_mod["auth"]
    assert auth.cert_fingerprint(str(tmp_path / "missing.pem")) is None
    bad = tmp_path / "bad.pem"
    bad.write_text("not a certificate")
    assert auth.cert_fingerprint(str(bad)) is None
    bad.write_text("-----BEGIN CERTIFICATE-----\n!!!\n"
                   "-----END CERTIFICATE-----\n")
    assert auth.cert_fingerprint(str(bad)) is None
    import base64
    der = b"fake-der-bytes"
    good = tmp_path / "good.pem"
    good.write_text("-----BEGIN CERTIFICATE-----\n"
                    + base64.encodebytes(der).decode()
                    + "-----END CERTIFICATE-----\n")
    expected = hashlib.sha256(der).hexdigest().upper()
    expected = ":".join(expected[i:i + 2] for i in range(0, len(expected), 2))
    assert auth.cert_fingerprint(str(good)) == expected


def test_lazy_app_and_main(app_mod, monkeypatch):
    module = app_mod["module"]
    calls = []

    class FakeApp:
        marker = "real-app"

        def __call__(self, environ, start_response):
            calls.append(environ)
            return ["ok"]

    monkeypatch.setattr(module, "create_app", lambda: FakeApp())
    lazy = module._LazyApp()
    assert lazy.marker == "real-app"
    assert lazy({}, None) == ["ok"]
    assert calls == [{}]

    exec_calls = []
    monkeypatch.setattr(module.os, "execvp",
                        lambda prog, argv: exec_calls.append((prog, argv)))
    module.main()
    assert exec_calls[0][0] == "bash"
    assert exec_calls[0][1][1].endswith("starting_script.sh")


def test_app_config_overrides_derive_paths(app_mod, tmp_path, monkeypatch):
    settings = app_mod["settings"]
    monkeypatch.delenv("UPLOAD_LOG", raising=False)
    monkeypatch.delenv("STATE_DB", raising=False)
    config = settings.AppConfig.from_env({
        "upload_dir": str(tmp_path / "uploads"),
        "secret_key": "sixteenchars1234",
    })
    assert config.secret_key == b"sixteenchars1234"
    assert config.log_path == str(tmp_path / "upload_log.log")
    assert config.state_db == str(tmp_path / "state.sqlite3")
    config = settings.AppConfig.from_env({
        "state_db": str(tmp_path / "db" / "state.sqlite3")})
    assert config.chunk_dir == str(tmp_path / "db" / "chunk-uploads")
    monkeypatch.setenv("STATE_DB", "/elsewhere/state.sqlite3")
    assert settings.get_state_db_path("/data/uploads") == \
        "/elsewhere/state.sqlite3"
    monkeypatch.delenv("STATE_DB")
    assert settings.get_state_db_path("/data/uploads") == \
        "/data/state.sqlite3"


def test_state_rollback_and_small_helpers(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    with pytest.raises(RuntimeError):
        with store._connect() as conn:
            conn.execute(
                "INSERT INTO sessions(sid, last_seen) VALUES ('x', 1)")
            raise RuntimeError("boom")
    assert store.session_last_seen("x") is None  # rolled back
    store.delete_session(None)  # no-op, must not raise
    store.add_file("b" * 64, "documents/b.txt", 1, 1.0)
    assert store.delete_file_by_hash("b" * 64) is True
    assert store.delete_file_by_hash("b" * 64) is False


def test_scan_skips_temp_symlinks_and_subdirs(app_mod, tmp_path):
    root = tmp_path / "uploads"
    docs = root / "documents"
    docs.mkdir(parents=True)
    (docs / "real.txt").write_bytes(b"x")
    (docs / ".upload-temp").write_bytes(b"partial")
    (docs / "subdir").mkdir()
    os.symlink(docs / "real.txt", docs / "link.txt")
    categories = {"documents": {"txt"}, "photos": {"jpg"}}
    listed = app_mod["files_module"].list_files(
        str(root), categories, make_store(app_mod, tmp_path))
    assert [entry["name"] for entry in listed] == ["real.txt"]


def test_sync_changed_file_becoming_duplicate(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    root = tmp_path / "uploads"
    docs = root / "documents"
    docs.mkdir(parents=True)
    (docs / "a.txt").write_bytes(b"alpha")
    (docs / "b.txt").write_bytes(b"beta")
    categories = {"documents": {"txt"}, "unknown_format_files": set()}
    files = app_mod["files_module"]
    files.sync_index(str(root), categories, store)
    assert store.file_count() == 2
    (docs / "b.txt").write_bytes(b"alpha")  # now duplicates a.txt
    files.sync_index(str(root), categories, store)
    assert store.file_count() == 1
    assert store.list_files()[0].rel_path == "documents/a.txt"


def test_finalize_stale_index_and_default_hash(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    kwargs = finalize_kwargs(app_mod, tmp_path, store)
    uploads = app_mod["uploads_module"]
    # Index claims the content exists, but the file is gone.
    digest = hashlib.sha256(b"ghost").hexdigest()
    store.add_file(digest, "documents/ghost.txt", 5, 1.0)
    tmp = tmp_path / "incoming"
    tmp.write_bytes(b"ghost")
    result = uploads.finalize_temp_file(str(tmp), "real.txt", **kwargs)
    assert result.status == "stored"
    assert result.rel_path == "documents/real.txt"


def test_finalize_dedup_race_and_integrity_failure(app_mod, tmp_path,
                                                   monkeypatch):
    store = make_store(app_mod, tmp_path)
    kwargs = finalize_kwargs(app_mod, tmp_path, store)
    uploads = app_mod["uploads_module"]
    digest = hashlib.sha256(b"raced").hexdigest()
    real_add = store.add_file

    def racing_add(d, rel, size, when):
        real_add(d, "documents/winner.txt", size, when)
        raise __import__("sqlite3").IntegrityError("hash exists")

    monkeypatch.setattr(store, "add_file", racing_add)
    result = uploads.finalize_stream(io.BytesIO(b"raced"), "loser.txt",
                                     **kwargs)
    assert result.status == "duplicate"
    assert result.rel_path == "documents/winner.txt"
    assert not (tmp_path / "uploads" / "documents" / "loser.txt").exists()

    def broken_add(d, rel, size, when):
        raise __import__("sqlite3").IntegrityError("path exists")

    monkeypatch.setattr(store, "add_file", broken_add)
    with pytest.raises(Exception):
        uploads.finalize_stream(io.BytesIO(b"unique"), "x.txt", **kwargs)
    assert digest  # silence linter-style unused warnings in readers


def test_write_stream_unseekable(app_mod, tmp_path):
    class Unseekable(io.BytesIO):
        def seek(self, *args):
            raise OSError("cannot seek")

    uploads = app_mod["uploads_module"]
    tmp_path_file, size, digest = uploads.write_stream_to_temp(
        Unseekable(b"data"), str(tmp_path))
    assert size == 4
    assert digest == hashlib.sha256(b"data").hexdigest()
    os.unlink(tmp_path_file)


def test_chunk_unknown_and_size_mismatch_and_sweep_branches(app_mod, tmp_path):
    store = make_store(app_mod, tmp_path)
    uploads = app_mod["uploads_module"]
    chunk_root = tmp_path / "chunks"
    with pytest.raises(uploads.ChunkError) as exc:
        uploads.abort_chunk_upload(store, str(chunk_root), "nope", "sid")
    assert exc.value.status == 404

    kwargs = finalize_kwargs(app_mod, tmp_path, store)
    complete_kwargs = {k: v for k, v in kwargs.items() if k != "store"}
    record = uploads.create_chunk_upload(
        store, str(chunk_root), "sid", "a.txt", 4, 4, 100, 3600, now=100.0)
    uploads.save_chunk(store, str(chunk_root), record.upload_id, "sid", 0,
                       io.BytesIO(b"1234"), now=101.0)
    part = chunk_root / record.upload_id / "0.part"
    part.write_bytes(b"123456")  # tampered after recording
    with pytest.raises(uploads.ChunkError):
        uploads.complete_chunk_upload(
            store, str(chunk_root), record.upload_id, "sid",
            **complete_kwargs)

    fresh = uploads.create_chunk_upload(
        store, str(chunk_root), "sid", "b.txt", 4, 4, 100, 3600,
        now=time.time())
    (chunk_root / "stray-file").write_text("not a dir")
    swept = uploads.sweep_expired_chunks(
        store, str(chunk_root), 3600, now=time.time())
    assert swept == 0
    assert store.get_chunk(fresh.upload_id) is not None
    assert uploads.sync_and_total(
        kwargs["upload_root"], kwargs["folders"], store) == \
        store.total_size()


def test_hash_bytes_and_rotation_guards(utils_mod, tmp_path):
    assert utils_mod.hash_bytes(b"abc") == hashlib.sha256(b"abc").hexdigest()
    log = tmp_path / "upload_log.log"
    log.write_text("x" * 100)
    assert utils_mod.rotate_log_if_needed(str(log), 10, backups=0) is False
    assert utils_mod.rotate_log_if_needed(
        str(tmp_path / "missing.log"), 10, backups=3) is False
