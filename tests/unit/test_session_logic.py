"""Unit: server-side session validity (app._is_authenticated, H3)
and lockout/session constants. Time is mocked via fake_time."""
import pytest
from flask import session


def authenticate(app_mod, fake_time, sid="sid-1"):
    app_mod._sessions[sid] = fake_time.now
    return sid


def check(app_mod, sid="sid-1", authenticated=True):
    with app_mod.app.test_request_context("/"):
        if sid is not None:
            session["sid"] = sid
        if authenticated is not None:
            session["authenticated"] = authenticated
        return app_mod._is_authenticated()


def test_valid_session_authenticates(app_mod, fake_time):
    authenticate(app_mod, fake_time)
    assert check(app_mod) is True


def test_no_sid_rejected(app_mod, fake_time):
    assert check(app_mod, sid=None) is False


def test_not_flagged_authenticated_rejected(app_mod, fake_time):
    authenticate(app_mod, fake_time)
    assert check(app_mod, authenticated=False) is False
    assert check(app_mod, authenticated=None) is False


def test_unknown_sid_rejected(app_mod, fake_time):
    # Forged/old cookie: sid not in the server-side registry.
    assert check(app_mod, sid="forged") is False


def test_session_expires_after_30_minutes_idle(app_mod, fake_time):
    authenticate(app_mod, fake_time)
    fake_time.advance(30 * 60 + 1)
    assert check(app_mod) is False
    assert "sid-1" not in app_mod._sessions  # evicted, not just rejected


def test_session_valid_at_exactly_30_minutes(app_mod, fake_time):
    authenticate(app_mod, fake_time)
    fake_time.advance(30 * 60)
    assert check(app_mod) is True


def test_activity_refreshes_inactivity_window(app_mod, fake_time):
    authenticate(app_mod, fake_time)
    fake_time.advance(29 * 60)
    assert check(app_mod) is True          # refreshes last-seen
    fake_time.advance(29 * 60)             # 58 min since login, 29 idle
    assert check(app_mod) is True
    fake_time.advance(30 * 60 + 1)         # now idle too long
    assert check(app_mod) is False


def test_sessions_are_independent(app_mod, fake_time):
    authenticate(app_mod, fake_time, sid="sid-a")
    fake_time.advance(10 * 60)
    authenticate(app_mod, fake_time, sid="sid-b")
    fake_time.advance(21 * 60)  # a idle 31 min, b idle 21 min
    assert check(app_mod, sid="sid-a") is False
    assert check(app_mod, sid="sid-b") is True


def test_security_constants(app_mod):
    assert app_mod.MAX_LOGIN_ATTEMPTS == 5
    assert app_mod.LOCKOUT_SECONDS == 15 * 60
    assert app_mod.SESSION_TIMEOUT_SECONDS == 30 * 60
