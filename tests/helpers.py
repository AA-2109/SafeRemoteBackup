"""Shared test constants and small helpers for all pyramid layers.

Kept out of conftest.py so unit/component/e2e tests can import them
without conftest-module shadowing between layer directories.
"""
import importlib.util
import os
import re
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_SRC = REPO_ROOT / "app"
# The pre-fix published default password, kept out of the repo.
# Set OLD_DEFAULT_PASSWORD to run the C4 regression tests.
DEFAULT_PASSWORD = os.environ.get("OLD_DEFAULT_PASSWORD", "")
TEST_PASSWORD = "test-admin-password-123"
TEST_SECRET = "test-secret-key-0123456789abcdef"
HOST_IP = "192.0.2.10"

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def csrf_token(client, path="/login"):
    """Fetch a page and extract its CSRF token, like a browser."""
    resp = client.get(path)
    match = CSRF_RE.search(resp.get_data(as_text=True))
    assert match, f"no CSRF token found on {path} (HTTP {resp.status_code})"
    return match.group(1)


def uploaded_files(uploads: Path):
    return sorted(p for p in uploads.rglob("*") if p.is_file())


def load_module_from(name, path):
    """Import a module straight from a file path (no sys.path games)."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_settings(env):
    """Import a fresh settings.py under exactly the given environment."""
    with mock.patch.dict(os.environ, env, clear=True):
        return load_module_from("settings_under_test",
                                APP_SRC / "settings.py")
