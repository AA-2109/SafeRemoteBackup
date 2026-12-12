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


def validate_secrets(admin_password, secret_key):
    """Fail closed on missing/weak secrets (C4, L4, M6)."""
    if not admin_password or len(admin_password) < 12:
        raise RuntimeError(
            "ADMIN_PASSWORD environment variable must be set to a "
            "password of at least 12 characters (see README). "
            "There is no default.")
    if len(admin_password.encode("utf-8")) > 72:
        raise RuntimeError(
            "ADMIN_PASSWORD must be at most 72 bytes (bcrypt limit).")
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
