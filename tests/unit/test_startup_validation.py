"""Unit: app startup validation of secrets (C4/L4/M6).

create_app() validates ADMIN_PASSWORD / SECRET_KEY and refuses to
start otherwise; importing app.py itself is side-effect free. Each
case builds the app in a subprocess with a controlled environment.
"""
import os
import shutil
import subprocess
import sys

import pytest

from helpers import APP_SRC

GOOD = {"ADMIN_PASSWORD": "test-admin-password-123",
        "SECRET_KEY": "test-secret-key-0123456789abcdef"}


def import_app(tmp_path, env_overrides):
    dst = tmp_path / "app"
    if not dst.exists():
        shutil.copytree(APP_SRC, dst,
                        ignore=shutil.ignore_patterns("__pycache__"))
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(dst),
           "UPLOAD_DIR": str(dst / "uploads")}
    env.update({k: v for k, v in env_overrides.items() if v is not None})
    return subprocess.run(
        [sys.executable, "-c", "from app import create_app; create_app()"],
        cwd=dst,
                          env=env, capture_output=True, text=True,
                          timeout=60)


@pytest.mark.parametrize("overrides,needle", [
    ({"ADMIN_PASSWORD": None}, "ADMIN_PASSWORD"),
    ({"ADMIN_PASSWORD": ""}, "ADMIN_PASSWORD"),
    ({"ADMIN_PASSWORD": "short"}, "ADMIN_PASSWORD"),
    ({"ADMIN_PASSWORD": "elevenchars"}, "ADMIN_PASSWORD"),  # 11 chars
    ({"ADMIN_PASSWORD": "x" * 73}, "72"),                    # bcrypt limit
    ({"ADMIN_PASSWORD": "é" * 37}, "72"),  # 74 bytes UTF-8
    ({"SECRET_KEY": None}, "SECRET_KEY"),
    ({"SECRET_KEY": ""}, "SECRET_KEY"),
    ({"SECRET_KEY": "fifteenchars123"}, "SECRET_KEY"),       # 15 chars
])
def test_refuses_to_start_with_weak_secrets(tmp_path, overrides, needle):
    env = dict(GOOD)
    env.update(overrides)
    proc = import_app(tmp_path, env)
    assert proc.returncode != 0
    assert needle in proc.stderr


@pytest.mark.parametrize("overrides", [
    {},                                            # baseline good env
    {"ADMIN_PASSWORD": "twelvechars1"},            # exactly 12 chars
    {"ADMIN_PASSWORD": "x" * 72},                  # exactly 72 bytes
    {"ADMIN_PASSWORD": "é" * 36},                  # exactly 72 bytes UTF-8
    {"SECRET_KEY": "sixteenchars1234"},            # exactly 16 chars
])
def test_starts_with_valid_secrets(tmp_path, overrides):
    env = dict(GOOD)
    env.update(overrides)
    proc = import_app(tmp_path, env)
    assert proc.returncode == 0, proc.stderr
