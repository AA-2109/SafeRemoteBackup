"""E2E layer: the real deployment path -- starting_script.sh
(cert generation + gunicorn over HTTPS) in a subprocess, driven by
stdlib urllib with an unverified TLS context (self-signed cert).

Excluded from the default run (pytest.ini); run explicitly:
    .venv/bin/python -m pytest tests/e2e -m e2e
Each test gets a fresh server on an ephemeral port so lockout/session
state cannot leak between journeys.
"""
import contextlib
import http.cookiejar
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import pytest

from helpers import APP_SRC, CSRF_RE, TEST_PASSWORD, TEST_SECRET

pytestmark = pytest.mark.e2e


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Browser:
    """Minimal cookie-aware HTTPS client (stdlib only)."""

    def __init__(self, base_url):
        self.base_url = base_url
        context = ssl._create_unverified_context()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(self, method, path, data=None, headers=None):
        req = urllib.request.Request(
            self.base_url + path, data=data, method=method,
            headers=headers or {})
        try:
            with self.opener.open(req, timeout=10) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as err:
            return err.code, err.read(), err.headers

    def get(self, path):
        return self.request("GET", path)

    def csrf(self, path="/login"):
        _status, body, _headers = self.get(path)
        match = CSRF_RE.search(body.decode("utf-8", "replace"))
        assert match, f"no CSRF token on {path}"
        return match.group(1)

    def login(self, password=TEST_PASSWORD):
        data = urllib.parse.urlencode(
            {"password": password,
             "csrf_token": self.csrf("/login")}).encode()
        return self.request("POST", "/login", data=data)

    def post_json(self, path, payload):
        return self.request(
            "POST", path, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json",
                     "X-CSRF-Token": self.csrf("/")})

    def post_bytes(self, path, content):
        return self.request(
            "POST", path, data=content,
            headers={"Content-Type": "application/octet-stream",
                     "X-CSRF-Token": self.csrf("/")})

    def chunked_upload(self, filename, content):
        status, body, _ = self.post_json(
            "/upload/chunked/init",
            {"filename": filename, "size": len(content)})
        assert status == 201, body
        init = json.loads(body)
        for index in range(init["total_chunks"]):
            start = index * init["chunk_size"]
            chunk = content[start:start + init["chunk_size"]]
            status, body, _ = self.post_bytes(
                f"/upload/chunked/{init['upload_id']}/chunk/{index}", chunk)
            assert status == 200, body
        status, body, _ = self.post_bytes(
            f"/upload/chunked/{init['upload_id']}/complete", b"")
        assert status == 200, body
        return json.loads(body)

    def upload(self, filename, content):
        boundary = "----srb" + uuid.uuid4().hex
        token = self.csrf("/")
        body = b""
        body += (f"--{boundary}\r\nContent-Disposition: form-data; "
                 f'name="csrf_token"\r\n\r\n{token}\r\n').encode()
        body += (f"--{boundary}\r\nContent-Disposition: form-data; "
                 f'name="files"; filename="{filename}"\r\n'
                 f"Content-Type: application/octet-stream\r\n\r\n"
                 ).encode() + content + b"\r\n"
        body += f"--{boundary}--\r\n".encode()
        return self.request(
            "POST", "/upload", data=body,
            headers={"Content-Type":
                     f"multipart/form-data; boundary={boundary}"})


@contextlib.contextmanager
def running_server(tmp_path, port=None):
    """Real starting_script.sh server over tmp dirs (restartable)."""
    app_dir = tmp_path / "app"
    if not app_dir.exists():
        shutil.copytree(APP_SRC, app_dir,
                        ignore=shutil.ignore_patterns("__pycache__"))
    uploads = tmp_path / "uploads"
    port = port or _free_port()
    env = dict(os.environ)
    env.update({
        "PATH": f"{Path(sys.executable).parent}:{env['PATH']}",
        "ADMIN_PASSWORD": TEST_PASSWORD,
        "SECRET_KEY": TEST_SECRET,
        "UPLOAD_DIR": str(uploads),
        "UPLOAD_LOG": str(tmp_path / "upload_log.log"),
        "STATE_DB": str(tmp_path / "state.sqlite3"),
        "CHUNK_DIR": str(tmp_path / "chunk-uploads"),
        "CHUNK_SIZE_MB": "1",
        "HOST_IP": "127.0.0.1",
        "CONTAINER_PORT": str(port),
        "APP_PORT": str(port),
        "TLS_CERT": str(tmp_path / "cert.pem"),
        "TLS_KEY": str(tmp_path / "key.pem"),
    })
    proc = subprocess.Popen(
        ["bash", str(app_dir / "starting_script.sh")],
        cwd=app_dir, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, start_new_session=True)
    base_url = f"https://127.0.0.1:{port}"
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"server exited early:\n{proc.stdout.read()}")
            try:
                with socket.create_connection(("127.0.0.1", port),
                                              timeout=1):
                    break
            except OSError:
                time.sleep(0.2)
        else:
            raise RuntimeError("server did not start within 60s")
        yield {"base_url": base_url, "uploads": uploads,
               "browser": Browser(base_url), "port": port,
               "tmp_path": tmp_path}
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.fixture()
def server(tmp_path):
    """Fresh app copy + real starting_script.sh on an ephemeral port."""
    with running_server(tmp_path) as running:
        yield running


def test_full_journey_login_upload_logout(server):
    browser = server["browser"]
    # Unauthenticated: index redirects to login, upload impossible.
    status, body, _ = browser.get("/")
    assert status == 200 and b'name="password"' in body  # login page
    # Login with the configured password.
    status, body, _ = browser.login()
    assert status == 200 and b'name="files"' in body  # upload page
    # Upload a photo; bytes land in the photos folder.
    status, _body, _ = browser.upload("holiday.jpg", b"\xff\xd8jpeg-data")
    assert status == 200
    saved = server["uploads"] / "photos" / "holiday.jpg"
    assert saved.read_bytes() == b"\xff\xd8jpeg-data"
    # Logout (POST + CSRF), then the session no longer authenticates.
    token = browser.csrf("/")
    data = urllib.parse.urlencode({"csrf_token": token}).encode()
    browser.request("POST", "/logout", data=data)
    status, body, _ = browser.get("/")
    assert b'name="password"' in body


def test_bruteforce_lockout_over_http(server):
    browser = server["browser"]
    for _ in range(5):
        status, _body, _ = browser.login(password="wrong-guess")
    assert status == 429
    # Even the correct password is refused while locked out.
    status, _body, _ = browser.login()
    assert status == 429


def test_uploaded_file_not_downloadable(server):
    browser = server["browser"]
    browser.login()
    browser.upload("secret.txt", b"top-secret-backup")
    # The authenticated download route works and forces attachment...
    status, body, headers = browser.get(
        "/files/download/documents/secret.txt")
    assert status == 200 and body == b"top-secret-backup"
    assert "attachment" in headers["Content-Disposition"]
    # ...but static/anonymous-style paths still expose nothing.
    assert (server["uploads"] / "documents" / "secret.txt").is_file()
    for path in ("/static/uploads/documents/secret.txt",
                 "/static/documents/secret.txt",
                 "/uploads/documents/secret.txt",
                 "/static/upload_log.log"):
        status, body, _ = browser.get(path)
        assert status == 404, path
        assert b"top-secret-backup" not in body


def test_admin_page_and_qr_after_login(server):
    browser = server["browser"]
    status, body, _ = browser.get("/admin")
    assert b'name="password"' in body  # bounced to login
    browser.login()
    status, body, _ = browser.get("/admin")
    assert status == 200
    assert f"https://127.0.0.1:{server['port']}/".encode() in body
    assert b"data:image/png;base64," in body


def test_wrong_password_and_csrf_over_http(server):
    browser = server["browser"]
    status, body, _ = browser.login(password="not-the-password")
    assert status == 200 and b"Invalid password" in body
    # POST without a CSRF token is rejected even with right password.
    data = urllib.parse.urlencode({"password": TEST_PASSWORD}).encode()
    status, _body, _ = browser.request("POST", "/login", data=data)
    assert status == 400


def test_security_headers_over_https(server):
    browser = server["browser"]
    status, _body, headers = browser.get("/login")
    assert status == 200
    assert headers["Strict-Transport-Security"].startswith("max-age=")
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    set_cookie = headers.get("Set-Cookie", "")
    for flag in ("Secure", "HttpOnly", "SameSite=Lax"):
        assert flag in set_cookie


def test_collision_versioning_over_http(server):
    browser = server["browser"]
    browser.login()
    browser.upload("report.txt", b"original")
    browser.upload("report.txt", b"replacement")
    docs = server["uploads"] / "documents"
    assert (docs / "report.txt").read_bytes() == b"original"
    assert (docs / "report_1.txt").read_bytes() == b"replacement"


def test_oversize_upload_rejected_over_http(server):
    # Chunked init validates the declared size up front, so an
    # oversize file gets a clean JSON 413 instead of the old
    # connection-close wart -- and nothing is stored.
    browser = server["browser"]
    browser.login()
    status, body, _ = browser.post_json(
        "/upload/chunked/init",
        {"filename": "big.bin", "size": 2 * 1024 * 1024 * 1024})
    assert status == 413
    assert b"too large" in body.lower()
    assert not list(server["uploads"].rglob("big.bin"))
    status, body, _ = browser.get("/")
    assert status == 200 and b'name="files"' in body


def test_chunked_upload_browse_download_delete(server):
    browser = server["browser"]
    browser.login()
    content = os.urandom(2 * 1024 * 1024 + 12345)  # 3 chunks at 1 MiB
    result = browser.chunked_upload("movie.mp4", content)
    assert result["status"] == "stored"
    assert result["rel_path"] == "videos/movie.mp4"
    assert (server["uploads"] / "videos" / "movie.mp4").read_bytes() == content
    status, body, _ = browser.get("/files?category=videos")
    assert status == 200 and b"movie.mp4" in body
    status, body, headers = browser.get("/files/download/videos/movie.mp4")
    assert status == 200 and body == content
    assert "attachment" in headers["Content-Disposition"]
    data = urllib.parse.urlencode(
        {"csrf_token": browser.csrf("/files"),
         "rel_path": "videos/movie.mp4"}).encode()
    status, _body, _ = browser.request("POST", "/files/delete", data=data)
    assert status == 200
    assert not (server["uploads"] / "videos" / "movie.mp4").exists()
    status, _body, _ = browser.get("/files/download/videos/movie.mp4")
    assert status == 404


def test_dedup_second_upload_over_http(server):
    browser = server["browser"]
    browser.login()
    first = browser.chunked_upload("a.txt", b"same-bytes")
    second = browser.chunked_upload("b.txt", b"same-bytes")
    assert first["status"] == "stored"
    assert second["status"] == "duplicate"
    assert second["rel_path"] == "documents/a.txt"
    docs = server["uploads"] / "documents"
    assert [p.name for p in docs.iterdir()] == ["a.txt"]


def test_session_survives_server_restart(tmp_path):
    with running_server(tmp_path) as first:
        browser = first["browser"]
        browser.login()
        browser.upload("keep.txt", b"persisted")
        port = first["port"]
    # Same dirs/DB/port, new process: the session cookie still works
    # because sessions live in SQLite now.
    with running_server(tmp_path, port=port) as second:
        browser.base_url = second["base_url"]
        status, body, _ = browser.get("/")
        assert status == 200 and b'name="files"' in body
        status, body, _ = browser.get("/files")
        assert status == 200 and b"keep.txt" in body
