"""Component gap-fillers: boundaries and behaviours the original
54-test suite did not pin down (quota accounting, lockout timing,
session inactivity over HTTP, error responses, header coverage)."""
import base64
import io

import pytest

from helpers import TEST_PASSWORD, csrf_token, uploaded_files


class FakeTime:
    def __init__(self, now=1_700_000_000.0):
        self.now = now

    def time(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture()
def fake_time(app_env, monkeypatch):
    fake = FakeTime()
    monkeypatch.setattr(app_env["auth"], "time", fake)
    monkeypatch.setattr(app_env["routes"], "time", fake)
    return fake


def wrong_login(client, ip=None):
    kwargs = {"environ_base": {"REMOTE_ADDR": ip}} if ip else {}
    token = csrf_token(client, "/login")
    return client.post("/login", data={"password": "guess",
                                       "csrf_token": token}, **kwargs)


# --- upload limits: boundaries ----------------------------------------------

def test_upload_exactly_max_files_ok(client, login, upload, app_env):
    login(client)
    files = [(f"f{i}.txt", f"content-{i}".encode()) for i in range(20)]
    resp = upload(client, files)
    assert resp.status_code == 302
    assert len(uploaded_files(app_env["uploads"])) == 20


def test_quota_counts_existing_tree(client, login, upload, app_env):
    login(client)
    upload(client, [("a.txt", b"x" * 500)])
    app_env["flask_app"].config["UPLOAD_QUOTA_BYTES"] = 600
    try:
        # Tree already holds 500 bytes; another 500 busts the quota
        # even though the request alone is under it.
        resp = upload(client, [("b.txt", b"y" * 500)])
        assert resp.status_code == 413
    finally:
        app_env["flask_app"].config["UPLOAD_QUOTA_BYTES"] = 0
    names = [p.name for p in uploaded_files(app_env["uploads"])]
    assert names == ["a.txt"]


def test_quota_zero_means_unlimited(client, login, upload, app_env):
    login(client)
    assert app_env["flask_app"].config["UPLOAD_QUOTA_BYTES"] == 0
    resp = upload(client, [("a.txt", b"x" * 100_000)])
    assert resp.status_code == 302


def test_collision_suffix_sequence_over_http(client, login, upload, app_env):
    login(client)
    for i in range(3):
        upload(client, [("report.txt", f"v{i}".encode())])
    names = sorted(p.name for p in uploaded_files(app_env["uploads"]))
    assert names == ["report.txt", "report_1.txt", "report_2.txt"]


def test_same_name_twice_in_one_batch_both_kept(client, login, upload,
                                                app_env):
    login(client)
    resp = upload(client, [("a.txt", b"first"), ("a.txt", b"second")])
    assert resp.status_code == 302
    contents = sorted(p.read_bytes()
                      for p in uploaded_files(app_env["uploads"]))
    assert contents == [b"first", b"second"]


def test_partial_batch_207_lists_uploaded_and_errors(client, login, upload,
                                                     app_env):
    login(client)
    resp = upload(client, [("good.txt", b"ok"), ("...", b"bad")])
    assert resp.status_code == 207
    assert b"good.txt" in resp.data
    assert b"..." in resp.data
    assert [p.name for p in uploaded_files(app_env["uploads"])] == \
        ["good.txt"]


def test_all_files_invalid_is_400_not_500(client, login, upload, app_env):
    login(client)
    resp = upload(client, [("...", b"bad"), ("///", b"bad")])
    assert resp.status_code == 400
    assert uploaded_files(app_env["uploads"]) == []


def test_upload_without_file_part_400(client, login):
    login(client)
    token = csrf_token(client, "/")
    resp = client.post("/upload", data={"csrf_token": token},
                       content_type="multipart/form-data")
    assert resp.status_code == 400


def test_upload_only_empty_filename_400(client, login, upload):
    login(client)
    resp = upload(client, [("", b"")])
    assert resp.status_code == 400


def test_upload_very_long_filename_reported_not_500(client, login, upload,
                                                    app_env):
    login(client)
    resp = upload(client, [("a" * 300 + ".txt", b"x"),
                           ("ok.txt", b"y")])
    assert resp.status_code == 207  # long name fails per-file, ok.txt saved
    assert [p.name for p in uploaded_files(app_env["uploads"])] == ["ok.txt"]


@pytest.mark.parametrize("filename,folder", [
    ("p.jpg", "photos"), ("v.mp4", "videos"), ("d.pdf", "documents"),
    ("l.log", "logs"), ("c.ini", "configuration"), ("b.epub", "books"),
    ("m.flac", "music"), ("a.zip", "archives"),
    ("x.unknownext", "unknown_format_files"),
])
def test_upload_routed_to_each_category(client, login, upload, app_env,
                                        filename, folder):
    login(client)
    resp = upload(client, [(filename, b"data")])
    assert resp.status_code == 302
    assert (app_env["uploads"] / folder / filename).is_file()


# --- lockout timing / isolation ----------------------------------------------

def test_lockout_expires_after_window(client, make_client, login, fake_time):
    for _ in range(5):
        wrong_login(make_client())
    assert login(client).status_code == 429
    fake_time.advance(15 * 60 + 1)
    assert login(client).status_code == 302
    assert client.get("/").status_code == 200


def test_old_failures_slide_out_of_window(make_client, login, client,
                                          fake_time):
    for _ in range(4):
        wrong_login(make_client())
    fake_time.advance(15 * 60 + 1)  # first 4 failures expire
    for _ in range(4):
        wrong_login(make_client())
    # Only 4 failures inside the window: not locked yet.
    assert login(client).status_code == 302


def test_success_resets_failure_counter(make_client, login, client):
    for _ in range(4):
        wrong_login(make_client())
    assert login(client).status_code == 302  # success clears counter
    client.post("/logout", data={"csrf_token": csrf_token(client, "/")})
    for _ in range(4):
        wrong_login(make_client())
    assert login(client).status_code == 302  # still not locked


def test_lockout_is_per_ip(make_client, login, client):
    for _ in range(5):
        wrong_login(make_client(), ip="10.0.0.1")
    # Attacker IP locked; a different IP can still log in.
    token = csrf_token(client, "/login")
    resp = client.post(
        "/login", data={"password": TEST_PASSWORD, "csrf_token": token},
        environ_base={"REMOTE_ADDR": "10.0.0.2"})
    assert resp.status_code == 302


def test_four_failures_do_not_lock(make_client, login, client):
    for _ in range(4):
        assert wrong_login(make_client()).status_code == 200
    assert login(client).status_code == 302


# --- session inactivity over HTTP ----------------------------------------------

def test_session_inactivity_timeout_over_http(client, login, fake_time):
    login(client)
    assert client.get("/").status_code == 200
    fake_time.advance(30 * 60 + 1)
    resp = client.get("/")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_activity_keeps_session_alive_over_http(client, login, fake_time):
    login(client)
    for _ in range(4):
        fake_time.advance(29 * 60)
        assert client.get("/").status_code == 200


def test_session_id_rotates_on_login(client, login):
    client.get("/login")
    before = client.get_cookie("session").value
    login(client)
    after = client.get_cookie("session").value
    assert before != after


# --- responses: headers, errors, methods ---------------------------------------

@pytest.mark.parametrize("path", ["/login", "/no-such-page", "/admin"])
def test_security_headers_on_all_responses(client, path):
    resp = client.get(path)
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert "max-age=" in resp.headers["Strict-Transport-Security"]


def test_cookie_flags_on_login_page(client):
    resp = client.get("/login")
    set_cookie = "; ".join(resp.headers.getlist("Set-Cookie"))
    for flag in ("Secure", "HttpOnly", "SameSite=Lax"):
        assert flag in set_cookie


def test_unknown_route_404(client):
    assert client.get("/definitely-not-here").status_code == 404


@pytest.mark.parametrize("method,path", [
    ("GET", "/upload"), ("PUT", "/upload"), ("DELETE", "/"),
    ("POST", "/admin"), ("PUT", "/login"), ("GET", "/logout"),
])
def test_method_not_allowed(client, login, method, path):
    login(client)
    token = csrf_token(client, "/")
    resp = client.open(path, method=method,
                       data={"csrf_token": token})
    assert resp.status_code == 405


def test_static_css_served_but_no_traversal(client):
    assert client.get("/static/styles.css").status_code == 200
    for path in ("/static/../settings.py", "/static/%2e%2e/settings.py",
                 "/static/../app.py"):
        resp = client.get(path)
        assert resp.status_code == 404, path
        assert b"ADMIN_PASSWORD" not in resp.data


# --- pages / admin ---------------------------------------------------------------

def test_login_page_has_password_form_and_csrf(client):
    resp = client.get("/login")
    assert resp.status_code == 200
    assert b'name="password"' in resp.data
    assert b'name="csrf_token"' in resp.data


def test_index_has_upload_form(client, login):
    login(client)
    resp = client.get("/")
    assert resp.status_code == 200
    assert b'enctype="multipart/form-data"' in resp.data
    assert b'name="files"' in resp.data


def test_admin_page_qr_data_uri_and_url(client, login):
    login(client)
    resp = client.get("/admin")
    assert resp.status_code == 200
    assert b"https://192.0.2.10:5000/" in resp.data
    marker = b"data:image/png;base64,"
    assert marker in resp.data
    encoded = resp.data.split(marker, 1)[1].split(b'"', 1)[0]
    png = base64.b64decode(encoded)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")


def test_flash_message_after_upload(client, login, upload):
    login(client)
    resp = upload(client, [("note.txt", b"hi")])
    assert resp.status_code == 302
    page = client.get("/")
    assert b"Files uploaded successfully" in page.data


def test_login_empty_password_rejected(client, login):
    resp = login(client, password="")
    assert resp.status_code == 200
    assert b"Invalid password" in resp.data
    assert client.get("/").status_code == 302


def test_upload_wrong_csrf_value_rejected(client, login, app_env):
    login(client)
    resp = client.post(
        "/upload",
        data={"files": [(io.BytesIO(b"x"), "a.txt")],
              "csrf_token": "forged-token"},
        content_type="multipart/form-data")
    assert resp.status_code == 400
    assert uploaded_files(app_env["uploads"]) == []
