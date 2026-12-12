import base64
import hmac
import io
import os
import re
import secrets
import tempfile
import threading
import time
from datetime import timedelta
from functools import wraps

import qrcode
from flask import (Flask, abort, flash, redirect, render_template, request,
                   session, url_for)
from flask_bcrypt import Bcrypt
from werkzeug.utils import secure_filename

import settings
import utils

UPLOAD_FOLDER = settings.path_to_upload
DICT_STRUCT = settings.folders_dict
HOST_IP = settings.HOST_IP

# --- Secrets: environment only, refuse to start without them (C4, L4) ---
_admin_password = settings.strong_password
if not _admin_password or len(_admin_password) < 12:
    raise RuntimeError(
        "ADMIN_PASSWORD environment variable must be set to a password "
        "of at least 12 characters (see README). There is no default.")
if len(_admin_password.encode("utf-8")) > 72:
    raise RuntimeError(
        "ADMIN_PASSWORD must be at most 72 bytes (bcrypt limit).")
if len(settings.strong_secret) < 16:
    raise RuntimeError(
        "SECRET_KEY environment variable must be set to at least 16 "
        "characters (see README). It must stay stable across restarts.")

app = Flask(__name__)
app.secret_key = settings.strong_secret
app.config.update(
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
    SESSION_REFRESH_EACH_REQUEST=True,  # 30 min of *inactivity* (H3)
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=settings.MAX_UPLOAD_BYTES,  # H2
    UPLOAD_QUOTA_BYTES=settings.UPLOAD_QUOTA_BYTES,
    MAX_UPLOAD_FILES=settings.MAX_UPLOAD_FILES,
)
bcrypt = Bcrypt(app)
admin_password_hash = bcrypt.generate_password_hash(
    _admin_password).decode("utf-8")
del _admin_password

# Create the folder tree at startup, whatever the entry point (M4).
utils.create_folders(DICT_STRUCT.keys(), UPLOAD_FOLDER)

# --- Server-side state ---------------------------------------------------
# Sessions and login attempts are tracked on the server, so logout
# really invalidates a cookie (H3) and dropping cookies does not reset
# the brute-force counter (C3). State is in-memory: run ONE worker
# (gunicorn --workers 1, see starting_script.sh).
SESSION_TIMEOUT_SECONDS = 30 * 60
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_SECONDS = 15 * 60

_sessions = {}        # sid -> last-seen timestamp
_login_failures = {}  # ip -> [failure timestamps]
_locked_until = {}    # ip -> unlock timestamp
_state_lock = threading.Lock()


def _is_authenticated():
    sid = session.get("sid")
    if not sid or not session.get("authenticated"):
        return False
    now = time.time()
    with _state_lock:
        last_seen = _sessions.get(sid)
        if last_seen is None or now - last_seen > SESSION_TIMEOUT_SECONDS:
            _sessions.pop(sid, None)
            return False
        _sessions[sid] = now
    return True


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not _is_authenticated():
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


# --- CSRF (M1): token in the session, required on every POST -------------
@app.context_processor
def _inject_csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return {"csrf_token": session["csrf_token"]}


@app.before_request
def _check_csrf():
    if request.method != "POST":
        return None
    expected = session.get("csrf_token", "")
    sent = request.form.get("csrf_token", "")
    if not expected or not hmac.compare_digest(expected, sent):
        abort(400, "Invalid or missing CSRF token.")
    return None


@app.after_request
def _security_headers(response):
    response.headers.setdefault(
        "Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
    return response


@app.errorhandler(413)
def _too_large(_error):
    limit_mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    return (f"Upload too large: the limit is {limit_mb} MiB per request "
            f"(raise MAX_UPLOAD_MB if you need more).", 413)


# --- Routes ---------------------------------------------------------------
@app.route("/")
@login_required
def index():
    return render_template("upload.html", ip=HOST_IP)


@app.route("/login", methods=["GET", "POST"])
def login():
    if _is_authenticated():
        return redirect(url_for("index"))
    if request.method == "POST":
        ip = request.remote_addr or "unknown"
        now = time.time()
        with _state_lock:
            locked_until = _locked_until.get(ip, 0)
        if locked_until > now:
            return render_template(
                "frig-off.html",
                error="Too many wrong passwords, frig off"), 429
        password = request.form.get("password", "")
        # bcrypt only uses the first 72 bytes; reject longer input
        # outright instead of silently truncating (L5/M6).
        candidate = password if 0 < len(password.encode("utf-8")) <= 72 \
            else "invalid-password-placeholder"
        if hmac.compare_digest(candidate, password) and \
                bcrypt.check_password_hash(admin_password_hash, candidate):
            with _state_lock:
                _login_failures.pop(ip, None)
                _locked_until.pop(ip, None)
            session.clear()  # new session id + CSRF token on login
            session.permanent = True
            sid = secrets.token_urlsafe(32)
            with _state_lock:
                _sessions[sid] = now
            session["sid"] = sid
            session["authenticated"] = True
            session["csrf_token"] = secrets.token_urlsafe(32)
            return redirect(url_for("index"))
        with _state_lock:
            failures = [t for t in _login_failures.get(ip, [])
                        if now - t < LOCKOUT_SECONDS]
            failures.append(now)
            _login_failures[ip] = failures
            if len(failures) >= MAX_LOGIN_ATTEMPTS:
                _locked_until[ip] = now + LOCKOUT_SECONDS
                _login_failures.pop(ip, None)
                return render_template(
                    "frig-off.html",
                    error="Too many wrong passwords, frig off"), 429
        return render_template("login.html", error="Invalid password.")
    return render_template("login.html")


def _public_url():
    """URL the QR code advertises: configured host/port (M7)."""
    host = HOST_IP
    if not host or not re.fullmatch(r"[A-Za-z0-9.\-]+", host):
        host = request.host.split(":")[0]
    port = settings.APP_PORT
    suffix = "" if port == 443 else f":{port}"
    return f"https://{host}{suffix}/"


@app.route("/admin")
@login_required
def get_admin_page():
    url = _public_url()
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=10,
        border=4,
    )
    qr.add_data(url)
    qr.make(fit=True)
    buffer = io.BytesIO()  # in memory, no file in static/ (H1)
    qr.make_image(fill_color="black", back_color="white").save(
        buffer, format="PNG")
    qr_data_uri = "data:image/png;base64," + base64.b64encode(
        buffer.getvalue()).decode("ascii")
    return render_template("admin.html", url=url, qr_code=qr_data_uri)


def _tree_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _save_without_overwrite(file, folder, filename):
    """Write to a temp file, fsync, then atomically claim a free name.

    An existing backup is never truncated or replaced (H5): on a name
    collision the new file gets a _1, _2, ... suffix. os.link fails if
    the destination exists, so concurrent uploads cannot interleave.
    Returns the final path.
    """
    os.makedirs(folder, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=folder, prefix=".upload-")
    try:
        with os.fdopen(fd, "wb") as out:
            file.stream.seek(0)
            while chunk := file.stream.read(64 * 1024):
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        stem, ext = os.path.splitext(filename)
        candidate = filename
        counter = 0
        while True:
            dest = os.path.join(folder, candidate)
            try:
                os.link(tmp_path, dest)
                break
            except FileExistsError:
                counter += 1
                candidate = f"{stem}_{counter}{ext}"
        dir_fd = os.open(folder, os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        return dest
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


@app.route("/upload", methods=["POST"])
@login_required
def upload_file():
    if "files" not in request.files:
        return "No file part", 400
    files = [f for f in request.files.getlist("files") if f.filename != ""]
    if not files:
        return "No files selected", 400
    if len(files) > app.config["MAX_UPLOAD_FILES"]:
        return (f"Too many files: at most "
                f"{app.config['MAX_UPLOAD_FILES']} per request.", 400)
    quota = app.config["UPLOAD_QUOTA_BYTES"]
    if quota and _tree_size(settings.path_to_upload) + \
            (request.content_length or 0) > quota:
        return "Upload quota exceeded.", 413

    uploaded, errors = [], []
    for file in files:
        filename = secure_filename(file.filename)
        if not filename:  # e.g. "..." sanitizes to empty (M2)
            errors.append((file.filename, "invalid filename"))
            continue
        dest = None
        try:
            folder = utils.get_folder_name_str(filename)
            dest = _save_without_overwrite(file, folder, filename)
            utils.update_logfile(dest)
            uploaded.append(os.path.basename(dest))
        except Exception as exc:  # per-file report, no bare 500 (M2)
            if dest and os.path.exists(dest):
                os.unlink(dest)  # roll back: never leave a half-result
            errors.append((file.filename, str(exc) or exc.__class__.__name__))

    if uploaded and not errors:
        flash("Files uploaded successfully!", "success")
        return redirect(url_for("index"))
    status = 207 if uploaded else 400
    return render_template("upload.html", ip=HOST_IP,
                           uploaded=uploaded, errors=errors), status


@app.route("/logout", methods=["POST"])  # POST only (M1)
@login_required
def logout():
    sid = session.get("sid")
    with _state_lock:
        _sessions.pop(sid, None)  # captured cookies die here (H3)
    session.clear()
    return redirect(url_for("login"))


def main():
    """Serve with gunicorn (M8); TLS context is built here, not at
    import time, so importing the app needs no certificates (M4)."""
    utils.create_folders(DICT_STRUCT.keys(), UPLOAD_FOLDER)
    os.execvp("gunicorn", [
        "gunicorn",
        "--bind", f"0.0.0.0:{settings.CONTAINER_PORT}",
        "--workers", "1",  # in-memory session/lockout state
        "--threads", "4",
        "--timeout", "120",
        "--certfile", settings.TLS_CERT,
        "--keyfile", settings.TLS_KEY,
        "--ciphers", "ECDHE+AESGCM:ECDHE+CHACHA20",
        "app:app",
    ])


if __name__ == "__main__":
    main()
