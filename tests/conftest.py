"""Shared harness for the saferemoteBackup test pyramid.

Layers:
- tests/unit/      pure logic, no HTTP (see tests/unit/conftest.py)
- tests/component/ Flask test client against the real app (the
                   original 54-test suite plus gap-fillers)
- tests/e2e/       real gunicorn subprocess over HTTPS, marker `e2e`,
                   excluded from the default run (see pytest.ini)

The component harness (app_env and friends) is unchanged from the
original suite:
- Admin password / secret key come from env vars (C4/L4): the harness
  sets ADMIN_PASSWORD to a test-only password and SECRET_KEY to a
  test-only value before import. The old committed default must NOT
  authenticate (test_default_password_does_not_authenticate).
- Uploads live OUTSIDE static/ (C2): <tempapp>/uploads, log next to it.
- Every POST needs a CSRF token (M1): login/upload fixtures fetch one
  from the form like a browser would; upload(..., csrf=False) omits it
  for the CSRF rejection test.
- Server-side session/lockout/index state lives in SQLite and is
  cleared between component tests (tests/component/conftest.py).
"""
import io
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import (APP_SRC, CSRF_RE, HOST_IP, REPO_ROOT, TEST_PASSWORD,
                     TEST_SECRET, csrf_token)

# Re-exported for backwards compatibility with older imports.
__all__ = ["csrf_token"]


def pytest_collection_modifyitems(items):
    """Tag every test with its pyramid layer marker by directory."""
    for item in items:
        parts = Path(str(item.fspath)).parts
        for layer in ("unit", "component", "e2e"):
            if layer in parts:
                item.add_marker(getattr(pytest.mark, layer))
                break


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
    os.environ["UPLOAD_DIR"] = str(uploads)
    os.environ["UPLOAD_LOG"] = str(tmpapp / "upload_log.log")
    os.environ["STATE_DB"] = str(tmpapp / "state.sqlite3")
    os.environ["CHUNK_DIR"] = str(tmpapp / "chunk-uploads")
    sys.path.insert(0, str(tmpapp))
    old_cwd = os.getcwd()
    os.chdir(tmpapp)

    import settings  # from the temp copy
    settings.path_to_upload = str(uploads)

    import app as app_module  # app/app.py from the temp copy
    import auth as auth_module
    import files as files_module
    import routes as routes_module
    import state as state_module
    import uploads as uploads_module
    import utils as utils_module

    flask_app = app_module.create_app()
    flask_app.config["PROPAGATE_EXCEPTIONS"] = False

    env = {
        "module": app_module,
        "flask_app": flask_app,
        "auth": auth_module,
        "files_module": files_module,
        "routes": routes_module,
        "state": state_module,
        "uploads_module": uploads_module,
        "utils": utils_module,
        "settings": settings,
        "store": flask_app.extensions["state_store"],
        "config": flask_app.extensions["app_config"],
        "tmpapp": tmpapp,
        "uploads": uploads,
        "log": tmpapp / "upload_log.log",
        "state_db": tmpapp / "state.sqlite3",
        "chunk_dir": tmpapp / "chunk-uploads",
        "repo_root": REPO_ROOT,
    }
    yield env
    os.chdir(old_cwd)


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
            match = CSRF_RE.search(page.get_data(as_text=True))
            if not match:
                match = CSRF_RE.search(
                    client.get("/login").get_data(as_text=True))
            assert match, "no CSRF token found for upload"
            data["csrf_token"] = match.group(1)
        return client.post("/upload", data=data,
                           content_type="multipart/form-data")
    return _upload
