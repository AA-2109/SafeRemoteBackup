"""High bugs H1-H5. Each test asserts the SECURE behaviour;
a failure proves the bug."""
import subprocess

import pytest

from helpers import csrf_token, uploaded_files


# --- H1: /admin unauthenticated -----------------------------------------

def test_admin_requires_login(client):
    resp = client.get("/admin")
    assert resp.status_code in (401, 403) or (
        resp.status_code == 302
        and "/login" in resp.headers.get("Location", "")), (
        f"/admin served without auth: HTTP {resp.status_code}")


# --- H2: no upload size limit --------------------------------------------

def test_upload_size_limit_enforced(client, login, upload, app_env):
    # Default per-file cap is 1 GiB now (chunked uploads); pin a small
    # cap here to prove MAX_CONTENT_LENGTH still rejects oversize
    # simple uploads with a clean 413.
    login(client)
    config = app_env["flask_app"].config
    original = config["MAX_CONTENT_LENGTH"]
    config["MAX_CONTENT_LENGTH"] = 1024 * 1024
    try:
        big = b"A" * (2 * 1024 * 1024)
        resp = upload(client, [("big.bin", big)])
    finally:
        config["MAX_CONTENT_LENGTH"] = original
    assert resp.status_code == 413, (
        f"oversize upload accepted (HTTP {resp.status_code}); "
        f"MAX_CONTENT_LENGTH={original!r}")


# --- H3: session timeout / logout invalidation / cookie flags ------------

def test_session_expires_after_30min(client, login):
    resp = login(client)
    set_cookie = "; ".join(resp.headers.getlist("Set-Cookie"))
    has_expiry = ("Expires=" in set_cookie or "Max-Age=" in set_cookie)
    with client.session_transaction() as sess:
        permanent = sess.permanent
    assert permanent and has_expiry, (
        "session is not permanent and the cookie has no expiry: "
        f"permanent={permanent}, Set-Cookie={set_cookie!r} "
        "-> the advertised 30-minute timeout is not enforced")


def test_old_cookie_rejected_after_logout(client, make_client, login):
    login(client)
    old_cookie = client.get_cookie("session").value
    # Logout is POST+CSRF now (M1); the replay assertion is unchanged.
    client.post("/logout", data={"csrf_token": csrf_token(client, "/")})
    replay = make_client()
    replay.set_cookie("session", old_cookie)
    resp = replay.get("/")
    assert resp.status_code != 200, (
        "pre-logout session cookie still authenticates after logout")


def test_session_cookie_flags_secure_httponly_samesite(client, login):
    resp = login(client)
    set_cookie = "; ".join(resp.headers.getlist("Set-Cookie"))
    missing = [flag for flag in ("Secure", "HttpOnly", "SameSite")
               if flag not in set_cookie]
    assert not missing, (
        f"session cookie missing flags {missing}: {set_cookie!r}")


# --- H4: cert regenerated every start, CN=localhost, no SAN ---------------
# Docker is unavailable in this VM, so we execute the real
# starting_script.sh with a stubbed gunicorn on PATH: once with an
# existing (sentinel) cert, as on a restart, and once fresh.
# (The old fixture extracted the openssl line and ran it bare; that
# proxy cannot pass once the script guards generation with a
# file-exists check, so the test now runs the script itself -- a
# stronger check of the same behaviour.)

import os
import stat


def _run_start_script(app_env, workdir, cert_dir):
    stub_dir = workdir / "bin"
    stub_dir.mkdir(parents=True, exist_ok=True)
    stub = stub_dir / "gunicorn"
    stub.write_text("#!/bin/sh\nexit 0\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    env = dict(os.environ)
    env["PATH"] = f"{stub_dir}:{env['PATH']}"
    env["TLS_CERT"] = str(cert_dir / "cert.pem")
    env["TLS_KEY"] = str(cert_dir / "key.pem")
    env["HOST_IP"] = "192.0.2.10"
    script = app_env["repo_root"] / "app" / "starting_script.sh"
    return subprocess.run(["bash", str(script)], cwd=workdir, env=env,
                          capture_output=True, text=True, timeout=120)


@pytest.fixture(scope="module")
def cert_regeneration(app_env, tmp_path_factory):
    workdir = tmp_path_factory.mktemp("cert-restart")
    cert_dir = workdir / "certs"
    cert_dir.mkdir()
    (cert_dir / "cert.pem").write_text("SENTINEL-USER-CERT")
    (cert_dir / "key.pem").write_text("SENTINEL-USER-KEY")
    proc = _run_start_script(app_env, workdir, cert_dir)
    return {
        "returncode": proc.returncode,
        "stderr": proc.stderr,
        "overwritten": "SENTINEL" not in (cert_dir / "cert.pem").read_text(),
    }


@pytest.fixture(scope="module")
def cert_fresh(app_env, tmp_path_factory):
    workdir = tmp_path_factory.mktemp("cert-fresh")
    cert_dir = workdir / "certs"
    cert_dir.mkdir()
    proc = _run_start_script(app_env, workdir, cert_dir)
    cert_text = ""
    if (cert_dir / "cert.pem").exists():
        cert_text = subprocess.run(
            ["openssl", "x509", "-in", "cert.pem", "-noout", "-text"],
            cwd=cert_dir, capture_output=True, text=True).stdout
    return {"returncode": proc.returncode, "stderr": proc.stderr,
            "cert_text": cert_text}


def test_cert_not_regenerated_on_restart(cert_regeneration):
    assert not cert_regeneration["overwritten"], (
        "starting_script.sh overwrites cert.pem/key.pem on restart "
        "(existing/user cert clobbered, fingerprint changes)")


def test_cert_has_san_for_host_ip(cert_fresh):
    assert cert_fresh["returncode"] == 0, cert_fresh["stderr"]
    assert "Subject Alternative Name" in cert_fresh["cert_text"], (
        "generated cert has no SAN (CN=localhost only), so it can never "
        "match the host IP the QR code points to")
    assert "192.0.2.10" in cert_fresh["cert_text"], (
        "generated cert SAN does not include the host IP")


# --- H5: silent overwrite / destruction of existing backups ---------------

def test_upload_does_not_overwrite_existing(client, login, upload, app_env):
    login(client)
    upload(client, [("report.txt", b"original backup")])
    resp = upload(client, [("report.txt", b"replacement")])
    contents = [p.read_bytes() for p in uploaded_files(app_env["uploads"])
                if p.name.startswith("report")]
    assert b"original backup" in contents, (
        f"existing backup silently overwritten (HTTP {resp.status_code}), "
        f"remaining contents: {contents}")


def test_failed_upload_preserves_existing_file(client, login, upload,
                                               app_env, monkeypatch):
    login(client)
    upload(client, [("report.txt", b"original backup")])

    def boom(_filepath):
        raise RuntimeError("simulated failure after file write")

    monkeypatch.setattr(app_env["utils"], "update_logfile", boom)
    resp = upload(client, [("report.txt", b"replacement")])
    target = app_env["uploads"] / "documents" / "report.txt"
    # The M2 fix reports per-file failures (207/400) instead of a bare
    # 500; the failure must be reported, the original preserved, and
    # the rolled-back replacement must not be left behind.
    assert resp.status_code in (207, 400), resp.status_code
    assert b"report.txt" in resp.data
    assert target.read_bytes() == b"original backup", (
        "failed upload destroyed the previous backup: "
        f"content is now {target.read_bytes()!r}")
    contents = [p.read_bytes() for p in uploaded_files(app_env["uploads"])]
    assert b"replacement" not in contents
