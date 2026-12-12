import hashlib
import os
import threading
from datetime import datetime, timezone

import settings

_log_lock = threading.Lock()


def get_folder_name_str(filename, folders=None, base=None):
    """Route a filename to its folder by extension.

    Case-insensitive; multi-part extensions (tar.gz, tar.bz2) are
    checked before single-part ones so the configured entries match.
    Config comes from settings, not from app (no circular import).
    """
    folders = settings.folders_dict if folders is None else folders
    base = settings.path_to_upload if base is None else base
    lower = filename.lower()
    for folder, extensions in folders.items():
        for ext in extensions:
            if "." in ext and (lower == ext
                               or lower.endswith("." + ext)):
                return os.path.join(base, folder)
    ext = lower.rsplit(".", 1)[-1] if "." in lower else ""
    for folder, extensions in folders.items():
        if ext and ext in extensions:
            return os.path.join(base, folder)
    return os.path.join(base, "unknown_format_files")


def create_folders(folder_names, base_directory):
    os.makedirs(base_directory, exist_ok=True)
    for folder in folder_names:
        os.makedirs(os.path.join(base_directory, folder), exist_ok=True)


def hash_file(path, algo=None):
    h = hashlib.new(algo or settings.hash_algo)
    with open(path, "rb") as f:
        while chunk := f.read(8192):
            h.update(chunk)
    return h.hexdigest()


def update_logfile(filepath, log_path=None):
    """Append one SHA-256 log line, locked and fsynced."""
    logfile = log_path or settings.get_log_path()
    os.makedirs(os.path.dirname(os.path.abspath(logfile)), exist_ok=True)
    line = (f"{datetime.now(timezone.utc).isoformat()} -- {filepath} -- "
            f"{hash_file(filepath)}\n")
    with _log_lock:
        with open(logfile, "a", encoding="utf-8") as log:
            log.write(line)
            log.flush()
            os.fsync(log.fileno())
