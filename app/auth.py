"""Authentication, CSRF, security headers, and small web helpers."""
import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from functools import wraps

from flask import abort, jsonify, redirect, request, session, url_for

SESSION_TIMEOUT_SECONDS = 30 * 60
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_SECONDS = 15 * 60
MIN_PASSWORD_CHARS = 12
MAX_PASSWORD_BYTES = 72  # bcrypt limit


def password_problem(password):
    """None if password is acceptable, else why not (a fragment).

    Single source of the length rules for the ADMIN_PASSWORD
    bootstrap password and for passwords set in the UI.
    """
    if not password or len(password) < MIN_PASSWORD_CHARS:
        return f"must be at least {MIN_PASSWORD_CHARS} characters"
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return (f"must be at most {MAX_PASSWORD_BYTES} bytes "
                f"(bcrypt limit)")
    return None


def validate_secrets(admin_password, secret_key,
                     has_stored_password=False):
    """Fail closed on missing/weak secrets (C4, L4, M6).

    ADMIN_PASSWORD is the bootstrap password: once a password has
    been changed in the UI its bcrypt hash lives in the state DB and
    takes precedence, so the environment password may then be absent
    or weak.  The app never starts with neither.  SECRET_KEY is
    always required.
    """
    if not has_stored_password:
        problem = password_problem(admin_password)
        if problem:
            raise RuntimeError(
                "ADMIN_PASSWORD environment variable must be set to "
                f"a password that {problem} (see README). "
                "There is no default.")
    if len(secret_key) < 16:
        raise RuntimeError(
            "SECRET_KEY environment variable must be set to at least "
            "16 characters (see README). It must stay stable across "
            "restarts.")


def is_authenticated(store, now=None):
    """Server-side session check with 30-minute inactivity timeout."""
    sid = session.get("sid")
    if not sid or not session.get("authenticated"):
        return False
    return store.touch_session(
        sid, time.time() if now is None else now, SESSION_TIMEOUT_SECONDS)


def login_required(store):
    """Decorator factory: bounce unauthenticated requests to /login.

    Chunked-upload API calls get a clean JSON 401 instead of an HTML
    redirect the fetch() client cannot usefully follow.
    """
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not is_authenticated(store):
                if request.path.startswith("/upload/chunked/"):
                    return jsonify(
                        error="Session expired. Log in again."), 401
                return redirect(url_for("login"))
            return view(*args, **kwargs)
        return wrapped
    return decorator


def inject_csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return {"csrf_token": session["csrf_token"]}


def check_csrf():
    """Require the session CSRF token on every POST (M1).

    HTML forms send it as a field; the vanilla-JS uploader sends it
    as the X-CSRF-Token header.
    """
    if request.method != "POST":
        return None
    expected = session.get("csrf_token", "")
    sent = (request.form.get("csrf_token")
            or request.headers.get("X-CSRF-Token", ""))
    if not expected or not hmac.compare_digest(expected, sent):
        abort(400, "Invalid or missing CSRF token.")
    return None


def security_headers(response):
    response.headers.setdefault(
        "Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
    return response


def public_url(host_ip, app_port, request_host):
    """URL the QR code advertises: configured host/port (M7)."""
    host = host_ip
    if not host or not re.fullmatch(r"[A-Za-z0-9.\-]+", host):
        host = request_host.split(":")[0]
    suffix = "" if app_port == 443 else f":{app_port}"
    return f"https://{host}{suffix}/"


def cert_fingerprint(cert_path):
    """SHA-256 fingerprint of a PEM certificate, or None.

    Shown on the admin page so a new device can verify the
    self-signed certificate instead of blindly accepting it.
    """
    try:
        with open(cert_path, "r", encoding="utf-8") as cert_file:
            pem = cert_file.read()
    except OSError:
        return None
    match = re.search(
        r"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----",
        pem, re.DOTALL)
    if not match:
        return None
    try:
        der = base64.b64decode(re.sub(r"\s+", "", match.group(1)), validate=True)
    except (ValueError, base64.binascii.Error):
        return None
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def password_candidate(password):
    """bcrypt only uses the first 72 bytes; reject longer input
    outright instead of silently truncating (L5/M6)."""
    if 0 < len(password.encode("utf-8")) <= 72:
        return password
    return "invalid-password-placeholder"


def verify_password(bcrypt, password_hash, password):
    """True if password matches the bcrypt hash.

    A missing hash (no stored password and no valid bootstrap) and a
    corrupt stored hash both fail closed instead of raising; the
    recovery path is RESET_ADMIN_PASSWORD (see README).
    """
    if not password_hash:
        return False
    candidate = password_candidate(password)
    if candidate != password:
        return False
    try:
        return bool(bcrypt.check_password_hash(password_hash, candidate))
    except (ValueError, TypeError):
        return False


def new_password_problem(current, new, confirm):
    """None if a UI password change may proceed, else the reason.

    The caller verifies the current password first (wrong-current
    attempts count toward the lockout); this only judges the new
    password itself.
    """
    problem = password_problem(new)
    if problem:
        return f"New password {problem}."
    if new != confirm:
        return "New password and confirmation do not match."
    if new == current:
        return "New password must differ from the current password."
    return None


def start_session(store, now=None):
    """Rotate the Flask session and register a server-side session."""
    session.clear()  # new session id + CSRF token on login
    session.permanent = True
    sid = secrets.token_urlsafe(32)
    store.create_session(sid, time.time() if now is None else now)
    session["sid"] = sid
    session["authenticated"] = True
    session["csrf_token"] = secrets.token_urlsafe(32)
    return sid


def end_session(store):
    store.delete_session(session.get("sid"))
    session.clear()


# The installer writes the generated initial password to a file in
# the state directory (service-user-owned, mode 600) so the panel
# can delete it automatically on the first password change. Older
# installs used /root/INITIAL_ADMIN_PASSWORD, which the unprivileged
# panel cannot remove; the installer (root) cleans that up on
# upgrade once the password has been changed.
INITIAL_PASSWORD_FILENAME = "INITIAL_ADMIN_PASSWORD"
LEGACY_INITIAL_PASSWORD_FILE = "/root/INITIAL_ADMIN_PASSWORD"


def initial_password_file(state_db_path):
    """Path of the initial-password file next to the state DB."""
    return os.path.join(
        os.path.dirname(os.path.abspath(state_db_path)),
        INITIAL_PASSWORD_FILENAME)


def delete_initial_password_files(
        state_db_path, legacy_path=LEGACY_INITIAL_PASSWORD_FILE):
    """Delete stale initial-password files after a password change.

    Returns (deleted_paths, legacy_may_remain). The state-dir file is
    service-user-owned and deletes cleanly. The legacy /root file
    usually cannot even be stat'ed by the panel user, so a
    permission error means it *may* still exist; the caller decides
    whether to mention manual removal.
    """
    deleted = []
    state_file = initial_password_file(state_db_path)
    try:
        os.unlink(state_file)
        deleted.append(state_file)
    except FileNotFoundError:
        pass
    except OSError:
        pass
    legacy_may_remain = False
    if os.path.abspath(legacy_path) != os.path.abspath(state_file):
        try:
            os.unlink(legacy_path)
            deleted.append(legacy_path)
        except FileNotFoundError:
            pass
        except OSError:
            legacy_may_remain = True
    return deleted, legacy_may_remain
