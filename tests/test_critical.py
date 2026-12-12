import pytest
"""Critical bugs C1-C4. Each test asserts the SECURE behaviour;
a failure proves the bug."""
from conftest import DEFAULT_PASSWORD, csrf_token, uploaded_files


# --- C1: /upload has no authentication ---------------------------------

def test_upload_without_login_rejected(client, upload, app_env):
    resp = upload(client, [("secret.txt", b"top secret")])
    files = uploaded_files(app_env["uploads"])
    assert files == [], f"unauthenticated upload wrote {files}"
    assert resp.status_code in (401, 403) or (
        resp.status_code == 302
        and "/login" in resp.headers.get("Location", ""))


# --- C2: uploads + log publicly downloadable via /static/ --------------

def test_uploaded_file_not_publicly_downloadable(client, make_client,
                                                login, upload):
    login(client)
    upload(client, [("secret.txt", b"top secret backup")])
    anon = make_client()
    resp = anon.get("/static/uploads/documents/secret.txt")
    assert resp.status_code in (401, 403, 404), (
        f"backup downloadable without auth: HTTP {resp.status_code}")


def test_upload_log_not_public(client, make_client, login, upload):
    login(client)
    upload(client, [("secret.txt", b"top secret backup")])
    anon = make_client()
    resp = anon.get("/static/uploads/upload_log.log")
    assert resp.status_code in (401, 403, 404), (
        f"upload log downloadable without auth: HTTP {resp.status_code}")
    assert b"secret.txt" not in resp.data


def test_uploaded_html_not_served_same_origin(client, make_client,
                                              login, upload):
    login(client)
    upload(client, [("evil.html", b"<script>alert(1)</script>")])
    anon = make_client()
    resp = anon.get("/static/uploads/unknown_format_files/evil.html")
    served_as_html = (resp.status_code == 200
                      and "text/html" in resp.content_type)
    assert not served_as_html, (
        "uploaded HTML served as text/html from the app origin "
        f"(HTTP {resp.status_code}, {resp.content_type}) -> stored XSS")


# --- C3: brute-force counter lives in the client cookie ----------------

def test_bruteforce_lockout_survives_cookie_drop(make_client):
    outcomes = []
    for _ in range(10):
        fresh = make_client()  # attacker drops cookies every attempt
        token = csrf_token(fresh, "/login")
        resp = fresh.post("/login", data={"password": "guess",
                                          "csrf_token": token})
        locked = (resp.status_code == 429
                  or b"frig" in resp.data.lower()
                  or b"too many" in resp.data.lower())
        outcomes.append(locked)
    assert any(outcomes[4:]), (
        "10 wrong passwords with fresh cookies, never locked out: "
        f"{outcomes}")


# --- C4: known default password committed / baked in -------------------

def test_no_default_password_in_repo(app_env):
    if not DEFAULT_PASSWORD:
        pytest.skip("OLD_DEFAULT_PASSWORD not set")
    settings_py = (app_env["repo_root"] / "app" / "settings.py").read_text()
    assert DEFAULT_PASSWORD not in settings_py, (
        "known default admin password is committed in app/settings.py")


def test_default_password_does_not_authenticate(client, login):
    if not DEFAULT_PASSWORD:
        pytest.skip("OLD_DEFAULT_PASSWORD not set")
    login(client, password=DEFAULT_PASSWORD)
    resp = client.get("/")
    assert resp.status_code != 200, (
        "the published default password from the repo logs in")


def test_secrets_excluded_from_image_and_git(app_env):
    root = app_env["repo_root"]
    missing = [name for name in (".gitignore", ".dockerignore")
               if not (root / name).exists()]
    assert not missing, (
        f"missing {missing}: edited settings.py / cert.pem / key.pem "
        "can be committed and are copied into the Docker image")
