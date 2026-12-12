import os

# Configuration. Secrets come from the environment only -- never commit
# a real password or secret key to this file (see README).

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
# downloaded through the static route. In Docker, UPLOAD_DIR points at
# the mounted volume (/data/uploads).
path_to_upload = os.getenv("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))

hash_algo = "sha256"


def get_log_path():
    """Upload log location: next to (not inside) the upload tree."""
    env_path = os.getenv("UPLOAD_LOG")
    if env_path:
        return env_path
    return os.path.join(os.path.dirname(os.path.abspath(path_to_upload)),
                        "upload_log.log")


# Admin password and session secret: environment only, no defaults.
# app.py refuses to start if these are unset or too weak.
strong_password = os.getenv("ADMIN_PASSWORD")
strong_secret = os.getenv("SECRET_KEY", "").encode("utf-8")

# Host/port: HOST_IP + APP_PORT are what the QR code advertises (the
# address a phone should use); CONTAINER_PORT is what the server binds.
HOST_IP = os.getenv("HOST_IP") or None
APP_PORT = int(os.getenv("APP_PORT", os.getenv("CONTAINER_PORT", "5000")))
CONTAINER_PORT = int(os.getenv("CONTAINER_PORT", "5000"))

# Upload limits. MAX_UPLOAD_MB caps a single request; the optional
# quota caps the total size of the upload tree (0 = no quota).
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "16")) * 1024 * 1024
MAX_UPLOAD_FILES = int(os.getenv("MAX_UPLOAD_FILES", "20"))
UPLOAD_QUOTA_BYTES = int(os.getenv("UPLOAD_QUOTA_MB", "0")) * 1024 * 1024

# TLS certificate locations (generated once by starting_script.sh if
# missing; never overwritten).
TLS_CERT = os.getenv("TLS_CERT", os.path.join(BASE_DIR, "cert.pem"))
TLS_KEY = os.getenv("TLS_KEY", os.path.join(BASE_DIR, "key.pem"))
