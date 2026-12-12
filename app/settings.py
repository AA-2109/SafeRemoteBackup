"""Configuration for SafeRemoteBackup.

Secrets come from the environment only -- never commit a real password
or secret key to this file (see README).  Importing this module only
reads configuration; validation and filesystem/database setup happen in
``app.create_app()``.
"""
import os
from dataclasses import dataclass, field

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# folders_dict = {'folder_name': {file extensions routed into that folder}}
# Extensions are matched case-insensitively; multi-part extensions such
# as "tar.gz" are checked before single-part ones.
folders_dict = {
    "photos": {"jpg", "jpeg", "png", "gif", "bmp", "heic"},
    "videos": {"mp4", "avi", "mkv", "mov"},
    "documents": {"pdf", "doc", "docx", "txt", "xls", "xlsx"},
    "logs": {"log"},
    "configuration": {"cfg", "ini", "conf"},
    "books": {"epub", "fb2"},
    "music": {"mp3", "aac", "m4a", "flac", "wav", "alac"},
    "archives": {"zip", "rar", "tar", "tar.bz", "tar.bz2", "tar.gz"},
    "unknown_format_files": set(),
}

# Uploads live OUTSIDE Flask's static/ directory so they can never be
# downloaded through the static route.  In Docker, UPLOAD_DIR points at
# /data/uploads on the mounted volume.
path_to_upload = os.getenv("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))

hash_algo = "sha256"


def get_log_path(upload_dir=None):
    """Upload log location: next to (not inside) the upload tree."""
    env_path = os.getenv("UPLOAD_LOG")
    if env_path:
        return env_path
    root = upload_dir or path_to_upload
    return os.path.join(os.path.dirname(os.path.abspath(root)),
                        "upload_log.log")


def get_state_db_path(upload_dir=None):
    """SQLite state DB location: next to the upload tree by default."""
    env_path = os.getenv("STATE_DB")
    if env_path:
        return env_path
    root = upload_dir or path_to_upload
    return os.path.join(os.path.dirname(os.path.abspath(root)),
                        "state.sqlite3")


# Admin password and session secret: environment only, no defaults.
# ADMIN_PASSWORD is the bootstrap password; a password changed in the
# UI is stored as a bcrypt hash in the state DB and takes precedence.
# create_app() refuses to start with neither a valid ADMIN_PASSWORD
# nor a stored hash, and always requires SECRET_KEY.
strong_password = os.getenv("ADMIN_PASSWORD")
strong_secret = os.getenv("SECRET_KEY", "").encode("utf-8")


def env_flag(name):
    """Boolean environment variable: 1/true/yes/on (any case)."""
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes",
                                                    "on")

# Host/port: HOST_IP + APP_PORT are what the QR code advertises (the
# address a phone should use); CONTAINER_PORT is what the server binds.
HOST_IP = os.getenv("HOST_IP") or None
APP_PORT = int(os.getenv("APP_PORT", os.getenv("CONTAINER_PORT", "5000")))
CONTAINER_PORT = int(os.getenv("CONTAINER_PORT", "5000"))

# Upload limits.  MAX_UPLOAD_MB is now a per-file cap (the browser
# uploader sends large files in chunks); the optional quota caps the
# total size of indexed backups (0 = no quota).
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "1024")) * 1024 * 1024
MAX_UPLOAD_FILES = int(os.getenv("MAX_UPLOAD_FILES", "20"))
UPLOAD_QUOTA_BYTES = int(os.getenv("UPLOAD_QUOTA_MB", "0")) * 1024 * 1024
CHUNK_SIZE_BYTES = int(os.getenv("CHUNK_SIZE_MB", "4")) * 1024 * 1024
CHUNK_TTL_SECONDS = int(os.getenv("CHUNK_TTL_HOURS", "24")) * 60 * 60

# Upload-log rotation (see utils.update_logfile).
LOG_MAX_BYTES = int(os.getenv("LOG_MAX_MB", "5")) * 1024 * 1024
LOG_BACKUPS = int(os.getenv("LOG_BACKUPS", "3"))

# Gunicorn process count.  Session/lockout/index state lives in SQLite,
# so more than one worker is safe now.
GUNICORN_WORKERS = int(os.getenv("GUNICORN_WORKERS", "2"))
GUNICORN_THREADS = int(os.getenv("GUNICORN_THREADS", "4"))

# TLS certificate locations (generated once by starting_script.sh if
# missing; never overwritten).
TLS_CERT = os.getenv("TLS_CERT", os.path.join(BASE_DIR, "cert.pem"))
TLS_KEY = os.getenv("TLS_KEY", os.path.join(BASE_DIR, "key.pem"))


@dataclass
class AppConfig:
    """Resolved configuration for one create_app() call."""

    admin_password: str | None
    secret_key: bytes
    upload_dir: str
    log_path: str
    state_db: str
    chunk_dir: str
    host_ip: str | None
    app_port: int
    container_port: int
    max_upload_bytes: int
    max_upload_files: int
    upload_quota_bytes: int
    chunk_size_bytes: int
    chunk_ttl_seconds: int
    log_max_bytes: int
    log_backups: int
    tls_cert: str
    tls_key: str
    # One-shot recovery: clear a UI-changed password at startup so
    # the ADMIN_PASSWORD bootstrap password applies again.
    reset_admin_password: bool = False
    folders: dict = field(default_factory=lambda: folders_dict)

    @classmethod
    def from_env(cls, overrides=None):
        """Build config from the current environment plus overrides.

        Reading the environment at factory time (not only at import)
        lets tests and embedders create isolated app instances.
        """
        upload_dir = os.getenv("UPLOAD_DIR", path_to_upload)
        state_db = get_state_db_path(upload_dir)
        values = {
            "admin_password": os.getenv("ADMIN_PASSWORD", strong_password),
            "secret_key": os.getenv("SECRET_KEY", "").encode("utf-8")
            if "SECRET_KEY" in os.environ else strong_secret,
            "upload_dir": upload_dir,
            "log_path": get_log_path(upload_dir),
            "state_db": state_db,
            "chunk_dir": os.getenv(
                "CHUNK_DIR",
                os.path.join(os.path.dirname(os.path.abspath(state_db)),
                             "chunk-uploads")),
            "host_ip": os.getenv("HOST_IP") or None
            if "HOST_IP" in os.environ else HOST_IP,
            "app_port": int(os.getenv(
                "APP_PORT", os.getenv("CONTAINER_PORT", str(APP_PORT)))),
            "container_port": int(os.getenv(
                "CONTAINER_PORT", str(CONTAINER_PORT))),
            "max_upload_bytes": int(os.getenv(
                "MAX_UPLOAD_MB", str(MAX_UPLOAD_BYTES // (1024 * 1024))))
            * 1024 * 1024,
            "max_upload_files": int(os.getenv(
                "MAX_UPLOAD_FILES", str(MAX_UPLOAD_FILES))),
            "upload_quota_bytes": int(os.getenv(
                "UPLOAD_QUOTA_MB",
                str(UPLOAD_QUOTA_BYTES // (1024 * 1024)))) * 1024 * 1024,
            "chunk_size_bytes": int(os.getenv(
                "CHUNK_SIZE_MB",
                str(CHUNK_SIZE_BYTES // (1024 * 1024)))) * 1024 * 1024,
            "chunk_ttl_seconds": int(os.getenv(
                "CHUNK_TTL_HOURS",
                str(CHUNK_TTL_SECONDS // 3600))) * 60 * 60,
            "log_max_bytes": int(os.getenv(
                "LOG_MAX_MB", str(LOG_MAX_BYTES // (1024 * 1024))))
            * 1024 * 1024,
            "log_backups": int(os.getenv("LOG_BACKUPS", str(LOG_BACKUPS))),
            "tls_cert": os.getenv("TLS_CERT", TLS_CERT),
            "tls_key": os.getenv("TLS_KEY", TLS_KEY),
            "reset_admin_password": env_flag("RESET_ADMIN_PASSWORD"),
            "folders": folders_dict,
        }
        if overrides:
            values.update(overrides)
        if isinstance(values["secret_key"], str):
            values["secret_key"] = values["secret_key"].encode("utf-8")
        # Derived paths follow an overridden upload/state location
        # unless they were overridden explicitly too.
        overrides = overrides or {}
        if "upload_dir" in overrides and "log_path" not in overrides:
            values["log_path"] = get_log_path(values["upload_dir"])
        if "upload_dir" in overrides and "state_db" not in overrides:
            values["state_db"] = get_state_db_path(values["upload_dir"])
        if "state_db" in overrides and "chunk_dir" not in overrides:
            values["chunk_dir"] = os.path.join(
                os.path.dirname(os.path.abspath(values["state_db"])),
                "chunk-uploads")
        return cls(**values)
