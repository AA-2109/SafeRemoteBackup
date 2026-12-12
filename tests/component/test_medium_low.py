"""Medium (M1-M8) and low (L1-L5) bugs. Each test asserts the
correct/secure behaviour; a failure proves the bug. Docker is not
available in this VM, so M5/M8 are static checks only (noted as such
in BUGS.md)."""
import os
import shutil
import subprocess
import sys

from helpers import TEST_PASSWORD, TEST_SECRET, csrf_token, uploaded_files


def _copy_app(app_env, tmp_path):
    dst = tmp_path / "app"
    shutil.copytree(app_env["repo_root"] / "app", dst,
                    ignore=shutil.ignore_patterns("__pycache__"))
    return dst


def _run_in_app(app_dir, code, extra_env=None):
    env = dict(os.environ)
    env.pop("HOST_IP", None)
    env["PYTHONPATH"] = str(app_dir)
    # Fixed app reads secrets from env (C4/L4) and uploads outside
    # static/ (C2); extra_env value None removes a variable.
    env["ADMIN_PASSWORD"] = TEST_PASSWORD
    env["SECRET_KEY"] = TEST_SECRET
    env["UPLOAD_DIR"] = str(app_dir / "uploads")
    if extra_env:
        for key, value in extra_env.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
    return subprocess.run([sys.executable, "-c", code], cwd=app_dir,
                          env=env, capture_output=True, text=True,
                          timeout=60)


# --- M1: no CSRF protection ------------------------------------------------

def test_upload_without_csrf_token_rejected(client, login, upload):
    login(client)
    resp = upload(client, [("csrf.txt", b"forged")], csrf=False)
    assert resp.status_code in (400, 403), (
        f"upload without CSRF token accepted (HTTP {resp.status_code})")


def test_logout_requires_post(client, login):
    login(client)
    resp = client.get("/logout")
    assert resp.status_code == 405, (
        f"logout via GET works (HTTP {resp.status_code}): forgeable "
        "with a plain <img> tag")


# --- M2: empty-after-sanitization filename crashes upload ------------------

def test_upload_symbol_only_filename_no_500(client, login, upload):
    login(client)
    resp = upload(client, [("...", b"data")])  # secure_filename -> ''
    assert resp.status_code < 500, (
        f"symbol-only filename -> HTTP {resp.status_code}")


def test_partial_batch_failure_reported_per_file(client, login, upload):
    login(client)
    resp = upload(client, [("good.txt", b"ok"), ("...", b"data")])
    assert resp.status_code < 500, (
        f"one bad file in a batch -> HTTP {resp.status_code} for the "
        "whole request (earlier files already saved, no per-file report)")


# --- M3: extension routing ---------------------------------------------------

def test_uppercase_extension_routed(client, login, upload, app_env):
    login(client)
    upload(client, [("PHOTO.JPG", b"jpeg")])
    names = [str(p.relative_to(app_env["uploads"]))
             for p in uploaded_files(app_env["uploads"])]
    assert "photos/PHOTO.JPG" in names, f"PHOTO.JPG routed to {names}"


def test_tar_gz_routed_to_archives(client, login, upload, app_env):
    login(client)
    upload(client, [("archive.tar.gz", b"tarball")])
    names = [str(p.relative_to(app_env["uploads"]))
             for p in uploaded_files(app_env["uploads"])]
    assert "archives/archive.tar.gz" in names, (
        f"archive.tar.gz routed to {names} "
        "(configured tar.gz entry can never match)")


# --- M4: circular import + import-time TLS load ------------------------------

def test_app_importable_without_certs(app_env, tmp_path):
    app_dir = _copy_app(app_env, tmp_path)  # no cert.pem/key.pem inside
    proc = _run_in_app(app_dir, "import app; print('imported')",
                       {"HOST_IP": "192.0.2.10"})
    assert proc.returncode == 0, (
        "importing the app crashes without cert.pem/key.pem in the CWD:\n"
        + proc.stderr.strip().splitlines()[-1] if proc.stderr else "")


# --- M5: Docker hardening (static only, no Docker in this VM) ----------------

def test_dockerfile_runs_as_nonroot(app_env):
    dockerfile = (app_env["repo_root"] / "Dockerfile").read_text()
    assert "\nUSER " in dockerfile, (
        "Dockerfile has no USER directive: container runs as root, "
        "uploads written as root into the host volume")


def test_compose_hardening(app_env):
    compose = (app_env["repo_root"] / "docker-compose.yaml").read_text()
    missing = [k for k in ("read_only", "cap_drop", "security_opt")
               if k not in compose]
    assert not missing, f"docker-compose.yaml lacks hardening: {missing}"


# --- M6: unpinned dependencies ------------------------------------------------

def test_dependencies_pinned(app_env):
    lines = [ln.strip() for ln in
             (app_env["repo_root"] / "requirements.txt")
             .read_text().splitlines() if ln.strip()]
    unpinned = [ln for ln in lines if "==" not in ln]
    assert not unpinned, f"unpinned dependencies: {unpinned}"


# --- M7: HOST_IP / port mismatch (QR broken by default) -----------------------

_ADMIN_BODY = (
    "import re; from app import create_app; c = create_app().test_client(); "
    "tok = re.search(r'name=\"csrf_token\" value=\"([^\"]+)\"', "
    "c.get('/login').get_data(as_text=True)).group(1); "
    f"c.post('/login', data={{'password': '{TEST_PASSWORD}', "
    "'csrf_token': tok}); "
    "print(c.get('/admin').get_data(as_text=True))")


def test_qr_url_uses_configured_host_and_port(app_env, tmp_path):
    app_dir = _copy_app(app_env, tmp_path)
    proc = _run_in_app(app_dir, _ADMIN_BODY,
                       {"HOST_IP": "192.0.2.10", "APP_PORT": "8443",
                        "CONTAINER_PORT": "8443"})
    assert proc.returncode == 0, proc.stderr
    assert "192.0.2.10:8443" in proc.stdout, (
        "admin/QR URL ignores configured port, hardcodes 5000: "
        + [ln for ln in proc.stdout.splitlines() if "192.0.2.10" in ln]
        .__repr__())


def test_admin_page_without_host_ip_not_broken(app_env, tmp_path):
    app_dir = _copy_app(app_env, tmp_path)
    proc = _run_in_app(app_dir, _ADMIN_BODY)  # HOST_IP unset
    assert proc.returncode == 0, proc.stderr
    assert "https://None" not in proc.stdout, (
        "without HOST_IP the QR/admin URL is https://None:5000/")


# --- M8: dev server + shell PID 1 (static only) --------------------------------

def test_start_script_execs_and_fails_fast(app_env):
    script = (app_env["repo_root"] / "app"
              / "starting_script.sh").read_text()
    problems = []
    if "exec " not in script:
        problems.append("no exec: bash stays PID 1, docker stop signals "
                        "may not reach Python")
    if "set -e" not in script:
        problems.append("no set -e: cert generation failure is silent")
    assert not problems, "; ".join(problems)


def test_no_flask_dev_server(app_env):
    app_py = (app_env["repo_root"] / "app" / "app.py").read_text()
    assert "app.run(" not in app_py, (
        "Werkzeug development server (app.run) serves the app in "
        "production")


# --- L1: flash message never rendered -------------------------------------------

def test_upload_success_message_visible(client, login, upload):
    login(client)
    resp = upload(client, [("note.txt", b"hi")])
    page = client.get(resp.headers["Location"])
    assert b"Files uploaded successfully" in page.data, (
        "flash message is set but never rendered by upload.html")


# --- L2: MD5 upload log -----------------------------------------------------------

def test_upload_log_uses_strong_hash(client, login, upload, app_env):
    login(client)
    upload(client, [("note.txt", b"hi")])
    log = app_env["log"].read_text()
    digest = log.strip().rsplit("--", 1)[-1].strip()
    assert len(digest) >= 64, (
        f"log digest is {len(digest)} hex chars (MD5), not SHA-256")


# --- L3: README claims vs repo -----------------------------------------------------

def test_license_file_exists(app_env):
    assert (app_env["repo_root"] / "LICENSE").exists(), (
        "README says 'MIT License, see the LICENSE file' but there is "
        "no LICENSE file in the repo")


# --- L4: secret key rotates every restart -------------------------------------------

def test_secret_key_persistent_across_restarts(app_env, tmp_path):
    app_dir = _copy_app(app_env, tmp_path)
    code = "import settings; print(settings.strong_secret.hex())"
    first = _run_in_app(app_dir, code).stdout.strip()
    second = _run_in_app(app_dir, code).stdout.strip()
    assert first and first == second, (
        "secret differs across restarts with the same SECRET_KEY env")
    assert first == TEST_SECRET.encode().hex(), (
        "secret key is regenerated on every start: all sessions die on "
        "restart, replicas reject each other's cookies")


# --- L5: misc nits ---------------------------------------------------------------------

def test_login_missing_password_field(client):
    resp = client.post("/login",
                       data={"csrf_token": csrf_token(client, "/login")})
    assert resp.status_code == 200 and b"Invalid" in resp.data, (
        f"missing password field -> bare HTTP {resp.status_code}")


def test_security_headers_present(client):
    resp = client.get("/login")
    missing = [h for h in ("Strict-Transport-Security",
                           "X-Content-Type-Options",
                           "X-Frame-Options")
               if h not in resp.headers]
    assert not missing, f"missing security headers: {missing}"
