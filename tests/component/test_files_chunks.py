"""Component: browse/download/delete, dedup, chunked uploads, restart."""
import dataclasses
import io
import os
import time

import pytest

from helpers import TEST_PASSWORD, csrf_token, uploaded_files


def chunk_headers(client):
    return {"X-CSRF-Token": csrf_token(client, "/")}


def init_chunk(client, filename, size):
    return client.post(
        "/upload/chunked/init", json={"filename": filename, "size": size},
        headers=chunk_headers(client))


def send_chunk(client, upload_id, index, data):
    return client.post(
        f"/upload/chunked/{upload_id}/chunk/{index}", data=data,
        content_type="application/octet-stream",
        headers=chunk_headers(client))


def complete_chunk(client, upload_id):
    return client.post(f"/upload/chunked/{upload_id}/complete",
                       headers=chunk_headers(client))


@pytest.fixture()
def small_chunks(app_env):
    config = app_env["config"]
    original = config.chunk_size_bytes
    config.chunk_size_bytes = 4
    yield
    config.chunk_size_bytes = original


def second_app(app_env):
    """A fresh app instance over the same dirs/DB (simulated restart)."""
    overrides = dataclasses.asdict(app_env["config"])
    return app_env["module"].create_app(overrides)


# --- browse / download / delete ----------------------------------------------

def test_files_pages_require_login(client, make_client):
    for path in ("/files", "/files/download/documents/a.txt"):
        resp = client.get(path)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]
    resp = client.post("/files/delete", data={"rel_path": "documents/a.txt"})
    assert resp.status_code in (302, 400)  # CSRF or login bounce, never 200


def test_browse_lists_categories_and_files(client, login, upload):
    login(client)
    upload(client, [("a.txt", b"hello"), ("p.jpg", b"jpeg!")])
    resp = client.get("/files")
    assert resp.status_code == 200
    assert b"documents" in resp.data and b"photos" in resp.data
    assert b"a.txt" in resp.data and b"p.jpg" in resp.data
    resp = client.get("/files?category=photos")
    assert b"p.jpg" in resp.data and b"a.txt" not in resp.data
    assert client.get("/files?category=nope").status_code == 404


def test_download_returns_bytes_as_attachment(client, login, upload):
    login(client)
    upload(client, [("evil.html", b"<script>alert(1)</script>")])
    resp = client.get("/files/download/unknown_format_files/evil.html")
    assert resp.status_code == 200
    assert resp.data == b"<script>alert(1)</script>"
    assert "attachment" in resp.headers["Content-Disposition"]
    assert "text/html" not in resp.content_type


@pytest.mark.parametrize("path", [
    "/files/download/../settings.py",
    "/files/download/documents/../settings.py",
    "/files/download/documents/%2e%2e/settings.py",
    "/files/download/%2e%2e%2fsettings.py",
    "/files/download/nope/a.txt",
    "/files/download/documents/missing.txt",
])
def test_download_traversal_404(client, login, upload, path):
    login(client)
    upload(client, [("a.txt", b"hello")])
    resp = client.get(path)
    assert resp.status_code == 404
    assert b"ADMIN_PASSWORD" not in resp.data


def test_delete_removes_file_and_index_then_reupload(
        client, login, upload, app_env):
    login(client)
    upload(client, [("a.txt", b"hello")])
    resp = client.post("/files/delete", data={
        "csrf_token": csrf_token(client, "/files"),
        "rel_path": "documents/a.txt"})
    assert resp.status_code == 302
    assert uploaded_files(app_env["uploads"]) == []
    assert app_env["store"].file_count() == 0
    resp = upload(client, [("a.txt", b"hello")])
    assert resp.status_code == 302
    assert len(uploaded_files(app_env["uploads"])) == 1


def test_delete_requires_csrf_and_valid_path(client, login, upload, app_env):
    login(client)
    upload(client, [("a.txt", b"hello")])
    resp = client.post("/files/delete",
                       data={"rel_path": "documents/a.txt"})
    assert resp.status_code == 400
    resp = client.post("/files/delete", data={
        "csrf_token": csrf_token(client, "/files"),
        "rel_path": "../settings.py"})
    assert resp.status_code == 404
    assert len(uploaded_files(app_env["uploads"])) == 1


# --- dedup ---------------------------------------------------------------------

def test_duplicate_upload_reported_not_stored(client, login, upload, app_env):
    login(client)
    upload(client, [("a.txt", b"same-content")])
    resp = upload(client, [("b.txt", b"same-content")])
    assert resp.status_code == 302
    page = client.get("/")
    assert b"Already backed up" in page.data
    assert [p.name for p in uploaded_files(app_env["uploads"])] == ["a.txt"]
    assert app_env["store"].file_count() == 1


def test_duplicate_inside_one_batch(client, login, upload, app_env):
    login(client)
    resp = upload(client, [("a.txt", b"same"), ("b.txt", b"same")])
    assert resp.status_code == 302
    assert len(uploaded_files(app_env["uploads"])) == 1


def test_existing_tree_indexed_on_startup_deduplicates(
        client, login, upload, app_env):
    # A file that predates the index (e.g. from before the upgrade).
    docs = app_env["uploads"] / "documents"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "old.txt").write_bytes(b"pre-existing")
    restarted = second_app(app_env)
    client2 = restarted.test_client()
    token = csrf_token(client2, "/login")
    client2.post("/login", data={"password": TEST_PASSWORD,
                                 "csrf_token": token})
    token = csrf_token(client2, "/")
    resp = client2.post(
        "/upload",
        data={"csrf_token": token,
              "files": [(io.BytesIO(b"pre-existing"), "new.txt")]},
        content_type="multipart/form-data")
    assert resp.status_code == 302
    assert [p.name for p in uploaded_files(app_env["uploads"])] == ["old.txt"]


def test_duplicate_allowed_when_quota_full(client, login, upload, app_env):
    login(client)
    upload(client, [("a.txt", b"1234")])
    app_env["flask_app"].config["UPLOAD_QUOTA_BYTES"] = 4
    try:
        resp = upload(client, [("b.txt", b"1234")])  # duplicate: no quota use
        assert resp.status_code == 302
        resp = upload(client, [("c.txt", b"other")])
        assert resp.status_code == 413
    finally:
        app_env["flask_app"].config["UPLOAD_QUOTA_BYTES"] = 0


# --- chunked uploads -------------------------------------------------------------

def test_chunked_upload_flow(client, login, app_env, small_chunks):
    login(client)
    resp = init_chunk(client, "big.txt", 10)
    assert resp.status_code == 201
    payload = resp.get_json()
    assert payload["total_chunks"] == 3
    upload_id = payload["upload_id"]
    assert send_chunk(client, upload_id, 0, b"1234").status_code == 200
    assert send_chunk(client, upload_id, 1, b"5678").status_code == 200
    resp = send_chunk(client, upload_id, 2, b"90")
    assert resp.get_json()["received_bytes"] == 10
    resp = complete_chunk(client, upload_id)
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "stored"
    saved = app_env["uploads"] / "documents" / "big.txt"
    assert saved.read_bytes() == b"1234567890"
    assert app_env["store"].file_count() == 1


def test_chunked_duplicate_reported(client, login, upload, small_chunks):
    login(client)
    upload(client, [("a.txt", b"123456")])
    upload_id = init_chunk(client, "b.txt", 6).get_json()["upload_id"]
    send_chunk(client, upload_id, 0, b"1234")
    send_chunk(client, upload_id, 1, b"56")
    resp = complete_chunk(client, upload_id)
    assert resp.get_json()["status"] == "duplicate"
    assert resp.get_json()["rel_path"] == "documents/a.txt"


def test_chunked_requires_login_and_csrf(client, login):
    resp = client.post("/upload/chunked/init",
                       json={"filename": "a.txt", "size": 1})
    assert resp.status_code in (400, 401)
    login(client)
    resp = client.post("/upload/chunked/init",
                       json={"filename": "a.txt", "size": 1})
    assert resp.status_code == 400  # no CSRF header


def test_chunked_oversize_init_clean_413(client, login, app_env):
    login(client)
    config = app_env["flask_app"].config
    original = config["MAX_UPLOAD_BYTES"]
    config["MAX_UPLOAD_BYTES"] = 10
    try:
        resp = init_chunk(client, "big.bin", 11)
    finally:
        config["MAX_UPLOAD_BYTES"] = original
    assert resp.status_code == 413
    assert "too large" in resp.get_json()["error"].lower()


def test_chunked_wrong_size_index_and_owner(
        client, make_client, login, small_chunks):
    login(client)
    upload_id = init_chunk(client, "a.txt", 6).get_json()["upload_id"]
    assert send_chunk(client, upload_id, 0, b"123").status_code == 400
    assert send_chunk(client, upload_id, 9, b"1234").status_code == 400
    other = make_client()
    login(other)
    assert send_chunk(other, upload_id, 0, b"1234").status_code == 403
    assert complete_chunk(other, upload_id).status_code == 403


def test_chunked_complete_missing_parts_then_abort(
        client, login, app_env, small_chunks):
    login(client)
    upload_id = init_chunk(client, "a.txt", 6).get_json()["upload_id"]
    send_chunk(client, upload_id, 0, b"1234")
    resp = complete_chunk(client, upload_id)
    assert resp.status_code == 400
    assert "missing" in resp.get_json()["error"]
    resp = client.post(f"/upload/chunked/{upload_id}/abort",
                       headers=chunk_headers(client))
    assert resp.status_code == 200
    assert app_env["store"].get_chunk(upload_id) is None
    assert not (app_env["chunk_dir"] / upload_id).exists()


def test_chunked_quota_enforced_on_complete(
        client, login, app_env, small_chunks):
    login(client)
    app_env["flask_app"].config["UPLOAD_QUOTA_BYTES"] = 4
    try:
        upload_id = init_chunk(client, "a.txt", 6).get_json()["upload_id"]
        send_chunk(client, upload_id, 0, b"1234")
        send_chunk(client, upload_id, 1, b"56")
        resp = complete_chunk(client, upload_id)
        assert resp.status_code == 413
    finally:
        app_env["flask_app"].config["UPLOAD_QUOTA_BYTES"] = 0
    assert uploaded_files(app_env["uploads"]) == []


def test_abandoned_chunks_swept_on_init(client, login, app_env, small_chunks):
    login(client)
    old_id = init_chunk(client, "old.txt", 4).get_json()["upload_id"]
    # Age the assembly beyond the TTL, then start a new upload.
    store = app_env["store"]
    with store._connect() as conn:
        conn.execute(
            "UPDATE chunk_uploads SET updated_at = ? WHERE upload_id = ?",
            (time.time() - app_env["config"].chunk_ttl_seconds - 10, old_id))
    init_chunk(client, "new.txt", 4)
    assert store.get_chunk(old_id) is None
    assert not (app_env["chunk_dir"] / old_id).exists()


def test_upload_page_has_drop_zone_progress_and_files_link(client, login):
    login(client)
    page = client.get("/")
    assert b'id="drop-zone"' in page.data
    assert b"upload.js" in page.data
    assert b'href="/files"' in page.data
    assert client.get("/static/upload.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200


def test_admin_page_shows_fingerprint_guidance(client, login, app_env, tmp_path):
    login(client)
    page = client.get("/admin")
    assert b"Trust this certificate" in page.data
    assert b"fingerprint" in page.data.lower()


# --- restart persistence ---------------------------------------------------------

def test_session_survives_restart(client, login, app_env):
    login(client)
    cookie = client.get_cookie("session").value
    restarted_client = second_app(app_env).test_client()
    restarted_client.set_cookie("session", cookie)
    assert restarted_client.get("/").status_code == 200
    assert restarted_client.get("/files").status_code == 200


def test_lockout_survives_restart(make_client, login, app_env):
    for _ in range(5):
        fresh = make_client()
        token = csrf_token(fresh, "/login")
        fresh.post("/login", data={"password": "guess",
                                   "csrf_token": token})
    restarted_client = second_app(app_env).test_client()
    token = csrf_token(restarted_client, "/login")
    resp = restarted_client.post(
        "/login", data={"password": TEST_PASSWORD, "csrf_token": token})
    assert resp.status_code == 429


def test_index_survives_restart(client, login, upload, app_env):
    login(client)
    upload(client, [("a.txt", b"persisted")])
    restarted = second_app(app_env)
    store = restarted.extensions["state_store"]
    assert store.file_count() == 1
    assert store.total_size() == len(b"persisted")


def test_human_size_units(app_env):
    human = app_env["routes"]._human_size
    assert human(0) == "0 B"
    assert human(512) == "512 B"
    assert human(1536) == "1.5 KiB"
    assert human(5 * 1024 * 1024) == "5.0 MiB"
    assert human(3 * 1024 ** 3) == "3.0 GiB"
    assert human(2 * 1024 ** 4) == "2.0 TiB"


def test_chunked_init_invalid_filename_and_abort_unknown(client, login):
    login(client)
    resp = init_chunk(client, "...", 4)
    assert resp.status_code == 400
    resp = client.post("/upload/chunked/nope/abort",
                       headers=chunk_headers(client))
    assert resp.status_code == 404
