"""Test harness for saferemoteBackup.

Updated for the fixed app (interface changes, assertions unchanged in
strength):
- Admin password / secret key come from env vars (C4/L4): the harness
  sets ADMIN_PASSWORD to a test-only password and SECRET_KEY to a
  test-only value before import. The old committed default must NOT
  authenticate (test_default_password_does_not_authenticate).
- Uploads live OUTSIDE static/ (C2): <tempapp>/uploads, log next to it.
- Every POST needs a CSRF token (M1): login/upload fixtures fetch one
  from the form like a browser would; upload(..., csrf=False) omits it
  for the CSRF rejection test.
- Server-side session/lockout state is cleared between tests for
  isolation (the lockout test would otherwise lock out later tests).
"""
import io
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_SRC = REPO_ROOT / "app"
# The pre-fix published default password, kept out of the repo.
# Set OLD_DEFAULT_PASSWORD to run the C4 regression tests.
DEFAULT_PASSWORD = os.environ.get("OLD_DEFAULT_PASSWORD", "")
TEST_PASSWORD = "test-admin-password-123"
TEST_SECRET = "test-secret-key-0123456789abcdef"
HOST_IP = "192.0.2.10"

_CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def csrf_token(client, path="/login"):
    """Fetch a page and extract its CSRF token, like a browser."""
    resp = client.get(path)
    match = _CSRF_RE.search(resp.get_data(as_text=True))
    assert match, f"no CSRF token found on {path} (HTTP {resp.status_code})"
    return match.group(1)


def _make_cert(directory: Path) -> None:
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048",
         "-keyout", "key.pem", "-out", "cert.pem", "-days", "1",
         "-nodes", "-subj", "/CN=localhost"],
        cwd=directory, check=True, capture_output=True,
    )


@pytest.fixture(scope="session")
def app_env(tmp_path_factory):
    tmpapp = tmp_path_factory.mktemp("srb") / "app"
    shutil.copytree(APP_SRC, tmpapp,
                    ignore=shutil.ignore_patterns("__pycache__"))
    uploads = tmpapp / "uploads"  # outside static/ (C2)
    uploads.mkdir(parents=True, exist_ok=True)

    os.environ["HOST_IP"] = HOST_IP
    os.environ["ADMIN_PASSWORD"] = TEST_PASSWORD
    os.environ["SECRET_KEY"] = TEST_SECRET
    sys.path.insert(0, str(tmpapp))
    old_cwd = os.getcwd()
    os.chdir(tmpapp)

    import settings  # from the temp copy
    settings.path_to_upload = str(uploads)  # before utils/app import it

    import app as app_module  # app/app.py from the temp copy
    import utils as utils_module

    app_module.app.config["PROPAGATE_EXCEPTIONS"] = False

    env = {
        "module": app_module,
        "flask_app": app_module.app,
        "utils": utils_module,
        "settings": settings,
        "tmpapp": tmpapp,
        "uploads": uploads,
        "log": tmpapp / "upload_log.log",
        "repo_root": REPO_ROOT,
    }
    yield env
    os.chdir(old_cwd)


@pytest.fixture(autouse=True)
def clean_state(app_env):
    uploads = app_env["uploads"]
    shutil.rmtree(uploads, ignore_errors=True)
    uploads.mkdir(parents=True, exist_ok=True)
    app_env["log"].unlink(missing_ok=True)
    module = app_env["module"]
    for attr in ("_sessions", "_login_failures", "_locked_until"):
        getattr(module, attr, {}).clear()
    yield


@pytest.fixture()
def client(app_env):
    """A fresh client: no cookies, no session."""
    return app_env["flask_app"].test_client()


@pytest.fixture()
def make_client(app_env):
    def _make():
        return app_env["flask_app"].test_client()
    return _make


@pytest.fixture()
def login():
    def _login(client, password=TEST_PASSWORD):
        token = csrf_token(client, "/login")
        return client.post("/login", data={"password": password,
                                           "csrf_token": token})
    return _login


@pytest.fixture()
def upload():
    def _upload(client, files, csrf=True):
        """files: list of (filename, bytes)."""
        data = {"files": [(io.BytesIO(content), name)
                          for name, content in files]}
        if csrf:
            # Token from the upload form if logged in, else login form.
            page = client.get("/")
            match = _CSRF_RE.search(page.get_data(as_text=True))
            if not match:
                match = _CSRF_RE.search(
                    client.get("/login").get_data(as_text=True))
            assert match, "no CSRF token found for upload"
            data["csrf_token"] = match.group(1)
        return client.post("/upload", data=data,
                           content_type="multipart/form-data")
    return _upload


def uploaded_files(uploads: Path):
    return sorted(p for p in uploads.rglob("*") if p.is_file())
