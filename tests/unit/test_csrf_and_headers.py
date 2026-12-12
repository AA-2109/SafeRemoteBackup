"""Unit: CSRF check and token injection (M1), security headers."""
import pytest
from flask import Response, session
from werkzeug.exceptions import BadRequest


def check_csrf(app_mod, method="POST", form=None, session_token="tok-123"):
    with app_mod["flask_app"].test_request_context(
            "/login", method=method, data=form or {}):
        if session_token is not None:
            session["csrf_token"] = session_token
        return app_mod["auth"].check_csrf()


def test_valid_token_passes(app_mod):
    assert check_csrf(app_mod, form={"csrf_token": "tok-123"}) is None


@pytest.mark.parametrize("form", [
    {},                              # missing field
    {"csrf_token": ""},              # empty
    {"csrf_token": "tok-124"},       # wrong value
    {"csrf_token": "tok-123 "},      # trailing space
    {"csrf_token": "TOK-123"},       # case differs
])
def test_invalid_token_rejected_400(app_mod, form):
    with pytest.raises(BadRequest):
        check_csrf(app_mod, form=form)


def test_no_session_token_rejected_even_with_form_token(app_mod):
    with pytest.raises(BadRequest):
        check_csrf(app_mod, form={"csrf_token": "anything"},
                   session_token=None)


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_safe_methods_not_checked(app_mod, method):
    assert check_csrf(app_mod, method=method, session_token=None) is None


def test_token_injected_and_stable_within_session(app_mod):
    with app_mod["flask_app"].test_request_context("/"):
        first = app_mod["auth"].inject_csrf_token()["csrf_token"]
        second = app_mod["auth"].inject_csrf_token()["csrf_token"]
    assert first == second
    assert len(first) >= 32


def test_tokens_differ_between_sessions(app_mod):
    tokens = set()
    for _ in range(5):
        with app_mod["flask_app"].test_request_context("/"):
            tokens.add(app_mod["auth"].inject_csrf_token()["csrf_token"])
    assert len(tokens) == 5


# --- security headers --------------------------------------------------------

def test_security_headers_set(app_mod):
    response = app_mod["auth"].security_headers(Response("ok"))
    assert response.headers["Strict-Transport-Security"].startswith(
        "max-age=31536000")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    csp = response.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "img-src 'self' data:" in csp  # QR data URI must render


def test_security_headers_do_not_override_existing(app_mod):
    response = Response("ok")
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response = app_mod["auth"].security_headers(response)
    assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
