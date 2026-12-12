"""Component layer: Flask test client against the real app.

State isolation between tests (moved here from the original
tests/conftest.py so unit/e2e tests do not pay for it): wipe the
upload tree and log, clear server-side session/lockout state.
"""
import shutil

import pytest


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
