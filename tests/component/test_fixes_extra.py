import pytest
"""Extra tests for fixes the original suite did not cover."""
import os
import shutil
import subprocess
import sys

from helpers import TEST_PASSWORD, csrf_token, uploaded_files


def test_login_without_csrf_token_rejected(client):
    resp = client.post("/login", data={"password": TEST_PASSWORD})
    assert resp.status_code == 400
    assert client.get("/").status_code == 302  # not authenticated


def test_logout_without_csrf_token_rejected(client, login):
    login(client)
    resp = client.post("/logout", data={})
    assert resp.status_code == 400
    assert client.get("/").status_code == 200  # still authenticated


def test_upload_count_limit(client, login, upload, app_env):
    login(client)
    files = [(f"f{i}.txt", b"x") for i in range(21)]
    resp = upload(client, files)
    assert resp.status_code == 400
    assert uploaded_files(app_env["uploads"]) == []


def test_upload_quota_enforced(client, login, upload, app_env):
    login(client)
    app_env["flask_app"].config["UPLOAD_QUOTA_BYTES"] = 10
    try:
        resp = upload(client, [("note.txt", b"x" * 100)])
        assert resp.status_code == 413
    finally:
        app_env["flask_app"].config["UPLOAD_QUOTA_BYTES"] = 0


def test_both_versions_kept_on_name_collision(client, login, upload,
                                              app_env):
    login(client)
    upload(client, [("report.txt", b"original backup")])
    upload(client, [("report.txt", b"replacement")])
    contents = sorted(p.read_bytes()
                      for p in uploaded_files(app_env["uploads"]))
    assert contents == [b"original backup", b"replacement"]


def test_lockout_blocks_even_correct_password(client, make_client, login):
    for _ in range(5):
        fresh = make_client()
        token = csrf_token(fresh, "/login")
        fresh.post("/login", data={"password": "guess",
                                   "csrf_token": token})
    resp = login(client)  # correct password, same IP, still locked
    assert resp.status_code == 429
    assert client.get("/").status_code == 302


def test_app_refuses_to_start_without_admin_password(app_env, tmp_path):
    dst = tmp_path / "app"
    shutil.copytree(app_env["repo_root"] / "app", dst,
                    ignore=shutil.ignore_patterns("__pycache__"))
    env = dict(os.environ)
    env.pop("ADMIN_PASSWORD", None)
    env["SECRET_KEY"] = "test-secret-key-0123456789abcdef"
    env["UPLOAD_DIR"] = str(dst / "uploads")
    env["PYTHONPATH"] = str(dst)
    proc = subprocess.run(
        [sys.executable, "-c", "from app import create_app; create_app()"],
        cwd=dst,
                          env=env, capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode != 0
    assert "ADMIN_PASSWORD" in proc.stderr


def test_ignore_files_cover_secrets(app_env):
    root = app_env["repo_root"]
    gitignore = (root / ".gitignore").read_text()
    dockerignore = (root / ".dockerignore").read_text()
    for needle in (".env", "key.pem", "cert.pem"):
        assert needle in gitignore
    for needle in (".env", "app/key.pem", "app/cert.pem"):
        assert needle in dockerignore


def test_no_default_password_anywhere_in_app_or_docs(app_env):
    from helpers import DEFAULT_PASSWORD
    if not DEFAULT_PASSWORD:
        pytest.skip("OLD_DEFAULT_PASSWORD not set")
    root = app_env["repo_root"]
    checked = [root / "README.md", root / "Dockerfile",
               root / "docker-compose.yaml"]
    checked += [p for p in (root / "app").rglob("*") if p.is_file()]
    for path in checked:
        assert DEFAULT_PASSWORD not in path.read_text(errors="ignore"), path


def test_login_redirects_when_authenticated(client, login):
    login(client)
    resp = client.get("/login")
    assert resp.status_code == 302
    assert "/" == resp.headers["Location"].rstrip("/login") or \
        resp.headers["Location"].endswith("/")


def test_csp_header_present(client):
    resp = client.get("/login")
    csp = resp.headers.get("Content-Security-Policy", "")
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp


def test_long_password_rejected_not_500(client, login):
    resp = login(client, password="x" * 200)
    assert resp.status_code == 200
    assert b"Invalid password" in resp.data


def test_tar_bz2_and_no_extension_routing(app_env):
    utils = app_env["utils"]
    assert utils.get_folder_name_str("a.tar.bz2").endswith("archives")
    assert utils.get_folder_name_str("README").endswith(
        "unknown_format_files")
    assert utils.get_folder_name_str("PHOTO.JPG").endswith("photos")
