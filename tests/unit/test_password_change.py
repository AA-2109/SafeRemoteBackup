"""Unit: change-password logic (validation, precedence, state).

The HTTP flow lives in tests/component/test_change_password.py; here
the pure pieces: password rules shared by bootstrap and UI change,
validate_secrets with a stored hash, verify_password failure modes,
the admin_password state table, session invalidation helpers, and
RESET_ADMIN_PASSWORD parsing.
"""
import pytest

GOOD_SECRET = b"sixteenchars1234"


# --- password rules -----------------------------------------------------

@pytest.mark.parametrize("password", [
    "twelvechars1",          # exactly 12 chars
    "x" * 72,                # exactly 72 bytes
    "é" * 36,                # exactly 72 bytes UTF-8
    "a much longer passphrase with spaces",
])
def test_password_problem_accepts(app_mod, password):
    assert app_mod["auth"].password_problem(password) is None


@pytest.mark.parametrize("password,needle", [
    (None, "at least 12"),
    ("", "at least 12"),
    ("elevenchars", "at least 12"),       # 11 chars
    ("x" * 73, "at most 72"),
    ("é" * 37, "at most 72"),             # 74 bytes UTF-8
])
def test_password_problem_rejects(app_mod, password, needle):
    problem = app_mod["auth"].password_problem(password)
    assert problem is not None and needle in problem


def test_validate_secrets_with_stored_password(app_mod):
    auth = app_mod["auth"]
    # Stored (UI-changed) hash: env password may be absent or weak.
    auth.validate_secrets(None, GOOD_SECRET, has_stored_password=True)
    auth.validate_secrets("", GOOD_SECRET, has_stored_password=True)
    auth.validate_secrets("short", GOOD_SECRET,
                          has_stored_password=True)
    auth.validate_secrets("x" * 73, GOOD_SECRET,
                          has_stored_password=True)
    # SECRET_KEY is always required, stored password or not.
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        auth.validate_secrets(None, b"short",
                              has_stored_password=True)
    # Neither stored hash nor valid env password: refuse to start.
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        auth.validate_secrets(None, GOOD_SECRET,
                              has_stored_password=False)
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        auth.validate_secrets("short", GOOD_SECRET)


def test_new_password_problem(app_mod):
    check = app_mod["auth"].new_password_problem
    current = "current-password-123"
    assert check(current, "brand-new-password", "brand-new-password") \
        is None
    assert "at least 12" in check(current, "short", "short")
    assert "at most 72" in check(current, "x" * 73, "x" * 73)
    assert "do not match" in check(
        current, "brand-new-password", "brand-new-passw0rd")
    assert "differ" in check(current, current, current)
    # Length is judged before confirmation/sameness.
    assert "at least 12" in check(current, "short", "different")


# --- verify_password ------------------------------------------------------

class FakeBcrypt:
    def __init__(self, result=True, exc=None):
        self.result = result
        self.exc = exc
        self.calls = []

    def check_password_hash(self, password_hash, password):
        self.calls.append((password_hash, password))
        if self.exc is not None:
            raise self.exc
        return self.result


def test_verify_password(app_mod):
    verify = app_mod["auth"].verify_password
    assert verify(FakeBcrypt(True), "hash", "some-password") is True
    assert verify(FakeBcrypt(False), "hash", "some-password") is False
    # No hash at all (no stored, no valid bootstrap): fail closed.
    fake = FakeBcrypt(True)
    assert verify(fake, None, "some-password") is False
    assert verify(fake, "", "some-password") is False
    assert fake.calls == []
    # Empty / overlong candidates never reach bcrypt (no truncation).
    assert verify(fake, "hash", "") is False
    assert verify(fake, "hash", "x" * 73) is False
    assert fake.calls == []
    # Corrupt stored hash fails closed instead of raising.
    assert verify(FakeBcrypt(exc=ValueError("bad salt")),
                  "not-a-hash", "some-password") is False
    assert verify(FakeBcrypt(exc=TypeError("bad type")),
                  "not-a-hash", "some-password") is False


# --- state: admin password + session invalidation -------------------------

def test_admin_password_state_roundtrip(app_mod):
    store = app_mod["store"]
    assert store.get_admin_password_hash() is None
    store.set_admin_password_hash("hash-one", 1000.0)
    assert store.get_admin_password_hash() == "hash-one"
    store.set_admin_password_hash("hash-two", 2000.0)  # replace
    assert store.get_admin_password_hash() == "hash-two"
    assert store.clear_admin_password_hash() is True
    assert store.get_admin_password_hash() is None
    assert store.clear_admin_password_hash() is False


def test_clear_all_wipes_admin_password(app_mod):
    store = app_mod["store"]
    store.set_admin_password_hash("hash", 1000.0)
    store.clear_all()
    assert store.get_admin_password_hash() is None


def test_delete_other_sessions(app_mod):
    store = app_mod["store"]
    for sid in ("sid-a", "sid-b", "sid-c"):
        store.create_session(sid, 1000.0)
    assert store.delete_other_sessions("sid-b") == 2
    assert store.session_last_seen("sid-b") == 1000.0
    assert store.session_last_seen("sid-a") is None
    assert store.session_last_seen("sid-c") is None
    # keep_sid=None invalidates everything (password reset).
    store.create_session("sid-d", 1000.0)
    assert store.delete_other_sessions(None) == 2
    assert store.session_last_seen("sid-b") is None
    assert store.session_last_seen("sid-d") is None


def test_clear_all_login_state(app_mod):
    store = app_mod["store"]
    for _ in range(5):
        store.record_failure("192.0.2.1", 1000.0, 5, 900, 900)
    assert store.locked_until("192.0.2.1", 1000.0) > 1000.0
    store.clear_all_login_state()
    assert store.locked_until("192.0.2.1", 1000.0) == 0
    assert store.failure_count("192.0.2.1", 1000.0, 900) == 0


# --- RESET_ADMIN_PASSWORD parsing ------------------------------------------

@pytest.mark.parametrize("value,expected", [
    ("1", True), ("true", True), ("TRUE", True), ("yes", True),
    ("on", True), (" 1 ", True),
    ("0", False), ("false", False), ("", False), ("banana", False),
])
def test_reset_flag_env_parsing(app_mod, monkeypatch, value, expected):
    monkeypatch.setenv("RESET_ADMIN_PASSWORD", value)
    settings = app_mod["settings"]
    assert settings.env_flag("RESET_ADMIN_PASSWORD") is expected
    config = settings.AppConfig.from_env()
    assert config.reset_admin_password is expected


def test_reset_flag_defaults_off(app_mod, monkeypatch):
    monkeypatch.delenv("RESET_ADMIN_PASSWORD", raising=False)
    settings = app_mod["settings"]
    assert settings.AppConfig.from_env().reset_admin_password is False
    # Explicit override wins over the environment.
    monkeypatch.setenv("RESET_ADMIN_PASSWORD", "1")
    config = settings.AppConfig.from_env(
        {"reset_admin_password": False})
    assert config.reset_admin_password is False


def test_delete_initial_password_files_helper(app_mod, tmp_path):
    auth = app_mod["auth"]
    state_db = tmp_path / "state.sqlite3"
    initial = tmp_path / "INITIAL_ADMIN_PASSWORD"
    legacy = tmp_path / "legacy" / "INITIAL_ADMIN_PASSWORD"
    legacy.parent.mkdir()
    initial.write_text("secret\n")
    legacy.write_text("secret\n")
    deleted, may_remain = auth.delete_initial_password_files(
        str(state_db), legacy_path=str(legacy))
    assert not initial.exists() and not legacy.exists()
    assert len(deleted) == 2 and may_remain is False
    deleted, may_remain = auth.delete_initial_password_files(
        str(state_db), legacy_path=str(legacy))
    assert deleted == [] and may_remain is False
