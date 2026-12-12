"""Component layer: Flask test client against the real app.

State isolation between tests: wipe the upload tree, log rotations,
chunk assemblies, and every SQLite state table (sessions, lockouts,
file index, chunk uploads).
"""
import shutil

import pytest


@pytest.fixture(autouse=True)
def clean_state(app_env):
    uploads = app_env["uploads"]
    shutil.rmtree(uploads, ignore_errors=True)
    uploads.mkdir(parents=True, exist_ok=True)
    for suffix in ("", ".1", ".2", ".3", ".lock"):
        (app_env["tmpapp"] / f"upload_log.log{suffix}").unlink(
            missing_ok=True)
    shutil.rmtree(app_env["chunk_dir"], ignore_errors=True)
    app_env["chunk_dir"].mkdir(parents=True, exist_ok=True)
    app_env["store"].clear_all()
    app_env["utils"].create_folders(
        app_env["config"].folders.keys(), str(uploads))
    yield
