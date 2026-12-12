"""SafeRemoteBackup entry point: app factory + lazy WSGI app.

Importing this module has no side effects beyond reading config.
Secret validation, folder creation, database setup, index sync, and
chunk cleanup all happen in create_app().  The module-level ``app``
is a lazy proxy so the gunicorn target ``app:app`` keeps working
without paying those costs (or failing validation) at import time.
"""
import os
from datetime import timedelta

from flask import Flask
from flask_bcrypt import Bcrypt

import auth
import files as files_module
import routes
import settings
import uploads
import utils
from state import StateStore


def create_app(overrides=None):
    """Build a fully wired Flask app from env config + overrides."""
    config = settings.AppConfig.from_env(overrides)

    # The state DB decides which password rules apply: a password
    # changed in the UI (bcrypt hash in the DB) takes precedence
    # over the ADMIN_PASSWORD bootstrap password, which may then be
    # absent/weak.  RESET_ADMIN_PASSWORD is the one-shot recovery
    # path back to the bootstrap password; it only clears the stored
    # hash after the bootstrap password has been validated, so a
    # reset can never leave the app with no password at all.
    store = StateStore(config.state_db)
    store.initialize()
    stored_hash = store.get_admin_password_hash()
    auth.validate_secrets(
        config.admin_password, config.secret_key,
        has_stored_password=bool(stored_hash)
        and not config.reset_admin_password)

    flask_app = Flask(__name__)
    flask_app.secret_key = config.secret_key
    flask_app.config.update(
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        SESSION_REFRESH_EACH_REQUEST=True,  # 30 min of *inactivity*
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # Per-file cap; chunked uploads stay far below it per
        # request, the simple form path is bounded by it directly.
        MAX_CONTENT_LENGTH=config.max_upload_bytes,
        MAX_UPLOAD_BYTES=config.max_upload_bytes,
        UPLOAD_QUOTA_BYTES=config.upload_quota_bytes,
        MAX_UPLOAD_FILES=config.max_upload_files,
    )

    bcrypt = Bcrypt(flask_app)
    if config.reset_admin_password:
        if stored_hash:
            store.clear_admin_password_hash()
            store.delete_other_sessions(None)
            store.clear_all_login_state()
            flask_app.logger.warning(
                "RESET_ADMIN_PASSWORD is set: the password changed "
                "in the UI was cleared and all sessions invalidated; "
                "ADMIN_PASSWORD applies again. Remove "
                "RESET_ADMIN_PASSWORD from the environment.")
        else:
            flask_app.logger.warning(
                "RESET_ADMIN_PASSWORD is set but no UI-changed "
                "password is stored; nothing to reset. Remove "
                "RESET_ADMIN_PASSWORD from the environment.")
    # Bootstrap hash, only when the environment password is usable;
    # with a stored hash it may legitimately be absent/weak (None
    # then simply never matches -- the stored hash is checked first).
    bootstrap_password_hash = None
    if auth.password_problem(config.admin_password) is None:
        bootstrap_password_hash = bcrypt.generate_password_hash(
            config.admin_password).decode("utf-8")

    utils.create_folders(config.folders.keys(), config.upload_dir)
    os.makedirs(config.chunk_dir, exist_ok=True)
    # Index any pre-existing tree (first start after upgrade) and
    # sweep abandoned chunk assemblies.
    files_module.sync_index(config.upload_dir, config.folders, store)
    uploads.sweep_expired_chunks(
        store, config.chunk_dir, config.chunk_ttl_seconds)

    flask_app.extensions["app_config"] = config
    flask_app.extensions["state_store"] = store

    flask_app.context_processor(auth.inject_csrf_token)
    flask_app.before_request(auth.check_csrf)
    flask_app.after_request(auth.security_headers)

    @flask_app.errorhandler(413)
    def _too_large(_error):
        limit_mb = flask_app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
        return (f"Upload too large: the limit is {limit_mb} MiB per "
                f"file (raise MAX_UPLOAD_MB if you need more).", 413)

    routes.register_routes(
        flask_app, config, store, bcrypt, bootstrap_password_hash)
    return flask_app


class _LazyApp:
    """WSGI proxy that builds the real app on first use.

    Keeps ``gunicorn app:app`` working while importing this module
    stays side-effect free.
    """

    def __init__(self):
        self._real = None

    def _get(self):
        if self._real is None:
            self._real = create_app()
        return self._real

    def __call__(self, environ, start_response):
        return self._get()(environ, start_response)

    def __getattr__(self, name):
        return getattr(self._get(), name)


app = _LazyApp()


def main():
    """Serve via starting_script.sh -- the single source of truth
    for cert handling and gunicorn flags."""
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "starting_script.sh")
    os.execvp("bash", ["bash", script])


if __name__ == "__main__":
    main()
