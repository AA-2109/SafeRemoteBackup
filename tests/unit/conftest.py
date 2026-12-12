"""Unit layer: pure logic, no HTTP.

utils.py / settings.py are loaded straight from the repo's app/
directory via importlib (no Flask app, no temp copy), so these tests
stay fast and isolated. app.py internals (session check, CSRF check,
QR URL, upload helpers) cannot be imported without the app's startup
validation and folder creation, so those tests use the already
imported module from the shared app_env harness and call the
functions directly with time mocked -- the smallest seam available
without refactoring the app for testability.
"""
import sys

import pytest

from helpers import (APP_SRC, TEST_PASSWORD, TEST_SECRET,
                     load_module_from, load_settings)




@pytest.fixture(scope="session")
def settings_mod():
    return load_settings({
        "ADMIN_PASSWORD": TEST_PASSWORD,
        "SECRET_KEY": TEST_SECRET,
        "HOST_IP": "192.0.2.10",
    })


@pytest.fixture(scope="session")
def utils_mod(settings_mod):
    # utils.py does `import settings`; give it the real settings code
    # loaded above, without permanently polluting sys.modules.
    previous = sys.modules.get("settings")
    sys.modules["settings"] = settings_mod
    try:
        module = load_module_from("utils_under_test", APP_SRC / "utils.py")
    finally:
        if previous is None:
            sys.modules.pop("settings", None)
        else:
            sys.modules["settings"] = previous
    return module


@pytest.fixture()
def app_mod(app_env):
    """The imported app module, with server-side state cleared."""
    module = app_env["module"]
    for attr in ("_sessions", "_login_failures", "_locked_until"):
        getattr(module, attr, {}).clear()
    return module


class FakeTime:
    """Drop-in for the `time` module as used by app.py (time.time())."""

    def __init__(self, now=1_700_000_000.0):
        self.now = now

    def time(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture()
def fake_time(app_mod, monkeypatch):
    fake = FakeTime()
    monkeypatch.setattr(app_mod, "time", fake)
    return fake
