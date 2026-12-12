"""Component: change password from the admin page.

Covers the full flow against the real app: form rendering, CSRF,
successful change (new password logs in, old/env password stops
working, other sessions invalidated, current session kept), every
rejection (wrong current, weak/overlong new, mismatch, same as
current), wrong-current lockout shared with login, corrupt stored
hash failing closed, and the startup/reset rules via fresh
create_app() instances on the same state DB.
"""
import pytest

from helpers import TEST_PASSWORD, csrf_token

NEW_PASSWORD = "brand-new-password-456"


def change(client, current=TEST_PASSWORD, new=NEW_PASSWORD,
           confirm=None, csrf=True):
    data = {"current_password": current, "new_password": new,
            "confirm_password": new if confirm is None else confirm}
    if csrf:
        data["csrf_token"] = csrf_token(client, "/admin")
    return client.post("/admin/change-password", data=data)


def logout(client):
    token = csrf_token(client, "/")
    return client.post("/logout", data={"csrf_token": token})


def make_app(app_env, **overrides):
    """Fresh app instance on the harness state DB / upload tree."""
    config = app_env["config"]
    values = {
        "admin_password": TEST_PASSWORD,
        "secret_key": config.secret_key,
        "upload_dir": config.upload_dir,
        "log_path": config.log_path,
        "state_db": config.state_db,
        "chunk_dir": config.chunk_dir,
        "tls_cert": config.tls_cert,
        "tls_key": config.tls_key,
        "reset_admin_password": False,
    }
    values.update(overrides)
    flask_app = app_env["module"].create_app(values)
    flask_app.config["PROPAGATE_EXCEPTIONS"] = False
    return flask_app


def login_as(flask_app, password):
    client = flask_app.test_client()
    token = csrf_token(client, "/login")
    resp = client.post("/login", data={"password": password,
                                       "csrf_token": token})
    return client, resp


# --- form + access control -------------------------------------------------

def test_admin_page_shows_change_form(client, login):
    assert login(client).status_code == 302
    page = client.get("/admin").get_data(as_text=True)
    assert 'action="/admin/change-password"' in page
    for field in ("current_password", "new_password",
                  "confirm_password"):
        assert f'name="{field}"' in page
    # Before any change the env bootstrap password is in effect.
    assert "currently in effect" in page
    assert "deleted automatically" in page


def test_admin_page_note_after_change(client, login, app_env):
    login(client)
    assert change(client).status_code == 302
    page = client.get("/admin").get_data(as_text=True)
    assert "stored in" in page and "state database" in page
    assert "no longer applies" in page
    assert "INITIAL_ADMIN_PASSWORD" in page
    assert "currently in effect" not in page


def test_change_password_requires_login(client, app_env):
    token = csrf_token(client, "/login")
    resp = client.post("/admin/change-password", data={
        "current_password": TEST_PASSWORD,
        "new_password": NEW_PASSWORD,
        "confirm_password": NEW_PASSWORD,
        "csrf_token": token})
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]
    assert app_env["store"].get_admin_password_hash() is None


def test_change_password_requires_csrf(client, login, app_env):
    login(client)
    assert change(client, csrf=False).status_code == 400
    assert app_env["store"].get_admin_password_hash() is None


# --- successful change -------------------------------------------------------

def test_change_password_flow(client, login, make_client, app_env):
    # Env bootstrap password works before any change.
    assert login(client).status_code == 302
    resp = change(client)
    assert resp.status_code == 302
    page = client.get("/admin").get_data(as_text=True)
    assert "Password changed." in page
    stored = app_env["store"].get_admin_password_hash()
    assert stored and NEW_PASSWORD not in stored  # bcrypt hash only
    # Current session survives the change.
    assert client.get("/").status_code == 200
    logout(client)
    # Old (env bootstrap) password no longer logs in...
    other = make_client()
    resp = login(other, TEST_PASSWORD)
    assert resp.status_code == 200
    assert "Invalid password" in resp.get_data(as_text=True)
    # ...the new one does.
    assert login(other, NEW_PASSWORD).status_code == 302


def test_change_password_invalidates_other_sessions(
        client, login, make_client):
    other = make_client()
    assert login(other).status_code == 302
    assert other.get("/").status_code == 200
    login(client)
    assert change(client).status_code == 302
    # Other session is signed out, the changing session is not.
    resp = other.get("/")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]
    assert client.get("/").status_code == 200


def test_changed_password_survives_restart(client, login, app_env):
    login(client)
    change(client)
    restarted = make_app(app_env)  # same DB, env password unchanged
    _, resp = login_as(restarted, NEW_PASSWORD)
    assert resp.status_code == 302
    _, resp = login_as(restarted, TEST_PASSWORD)
    assert resp.status_code == 200  # bootstrap no longer applies


# --- rejections --------------------------------------------------------------

def test_wrong_current_password(client, login, make_client, app_env):
    login(client)
    resp = change(client, current="not-the-password-123")
    assert resp.status_code == 302
    page = client.get("/admin").get_data(as_text=True)
    assert "Current password is incorrect." in page
    assert app_env["store"].get_admin_password_hash() is None
    # Password unchanged: env bootstrap still logs in.
    assert login(make_client(), TEST_PASSWORD).status_code == 302


@pytest.mark.parametrize("new,confirm,needle", [
    ("short", "short", "at least 12"),
    ("elevenchars", "elevenchars", "at least 12"),
    ("x" * 73, "x" * 73, "at most 72"),
    ("é" * 37, "é" * 37, "at most 72"),
    (NEW_PASSWORD, "brand-new-passw0rd", "do not match"),
    (TEST_PASSWORD, TEST_PASSWORD, "must differ"),
])
def test_invalid_new_password_rejected(
        client, login, app_env, new, confirm, needle):
    login(client)
    resp = change(client, new=new, confirm=confirm)
    assert resp.status_code == 302
    page = client.get("/admin").get_data(as_text=True)
    assert needle in page
    assert app_env["store"].get_admin_password_hash() is None


def test_wrong_current_counts_toward_lockout(
        client, login, make_client):
    login(client)
    for _ in range(4):
        assert change(client,
                      current="wrong-password-123").status_code == 302
    # Fifth failure locks the IP, like failed logins.
    resp = change(client, current="wrong-password-123")
    assert resp.status_code == 429
    # Even the correct current password is refused while locked...
    assert change(client).status_code == 429
    # ...and so is a correct login from the same IP.
    resp = login(make_client(), TEST_PASSWORD)
    assert resp.status_code == 429


def test_corrupt_stored_hash_fails_closed(client, login, make_client,
                                          app_env):
    app_env["store"].set_admin_password_hash("not-a-bcrypt-hash", 1.0)
    # Login fails cleanly (no 500), env password does not sneak in.
    resp = login(make_client(), TEST_PASSWORD)
    assert resp.status_code == 200
    assert "Invalid password" in resp.get_data(as_text=True)


# --- startup + reset rules -----------------------------------------------------

def test_startup_with_stored_hash_and_no_env_password(
        client, login, app_env):
    login(client)
    change(client)
    for env_password in (None, "", "short", "x" * 73):
        restarted = make_app(app_env, admin_password=env_password)
        _, resp = login_as(restarted, NEW_PASSWORD)
        assert resp.status_code == 302, env_password
        _, resp = login_as(restarted, TEST_PASSWORD)
        assert resp.status_code == 200, env_password


def test_startup_refuses_with_neither_password(app_env):
    # clean_state wiped the DB: no stored hash.
    for env_password in (None, "", "short"):
        with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
            make_app(app_env, admin_password=env_password)


def test_startup_stored_hash_still_needs_secret_key(
        client, login, app_env):
    login(client)
    change(client)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        make_app(app_env, admin_password=None, secret_key=b"short")


def test_reset_admin_password_recovers_bootstrap(
        client, login, app_env):
    login(client)
    change(client)
    assert app_env["store"].get_admin_password_hash() is not None
    restarted = make_app(app_env, reset_admin_password=True)
    # Stored hash cleared; env bootstrap password applies again.
    assert app_env["store"].get_admin_password_hash() is None
    _, resp = login_as(restarted, TEST_PASSWORD)
    assert resp.status_code == 302
    _, resp = login_as(restarted, NEW_PASSWORD)
    assert resp.status_code == 200
    # The pre-reset session was invalidated too.
    resp = client.get("/")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_reset_clears_lockout(client, login, app_env):
    login(client)
    change(client)
    for _ in range(5):  # lock 127.0.0.1 via wrong-current attempts
        change(client, current="wrong-password-123")
    restarted = make_app(app_env, reset_admin_password=True)
    _, resp = login_as(restarted, TEST_PASSWORD)
    assert resp.status_code == 302


def test_reset_with_weak_env_password_keeps_stored_hash(
        client, login, app_env):
    login(client)
    change(client)
    stored = app_env["store"].get_admin_password_hash()
    # Reset must never leave the app with no password at all.
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        make_app(app_env, reset_admin_password=True,
                 admin_password="short")
    assert app_env["store"].get_admin_password_hash() == stored
    restarted = make_app(app_env, admin_password=None)
    _, resp = login_as(restarted, NEW_PASSWORD)
    assert resp.status_code == 302


def test_reset_without_stored_hash_is_harmless(app_env):
    restarted = make_app(app_env, reset_admin_password=True)
    _, resp = login_as(restarted, TEST_PASSWORD)
    assert resp.status_code == 302


def test_change_password_deletes_initial_password_file(
        client, login, app_env):
    import os
    initial = os.path.join(
        os.path.dirname(app_env["config"].state_db),
        "INITIAL_ADMIN_PASSWORD")
    with open(initial, "w", encoding="utf-8") as fh:
        fh.write(TEST_PASSWORD + "\n")
    login(client)
    assert change(client).status_code == 302
    assert not os.path.exists(initial)
    page = client.get("/admin").get_data(as_text=True)
    assert "applies. The initial password file was deleted" in page


def test_change_password_without_initial_file(client, login):
    login(client)
    assert change(client).status_code == 302
    page = client.get("/admin").get_data(as_text=True)
    assert "Password changed." in page
    assert "applies. The initial password file was deleted" not in page
