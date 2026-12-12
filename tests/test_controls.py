"""Sanity controls: these SHOULD pass. They prove the harness runs the
real app correctly, so failures in the bug tests are attributable to
the bugs, not to a broken setup."""
from conftest import uploaded_files


def test_control_index_redirects_when_unauthenticated(client):
    resp = client.get("/")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_control_wrong_password_rejected(client, login):
    resp = login(client, password="not-the-password")
    assert resp.status_code == 200
    assert b"Invalid password" in resp.data
    assert client.get("/").status_code == 302  # still not authenticated


def test_control_login_with_configured_password_works(client, login):
    resp = login(client)
    assert resp.status_code == 302
    assert client.get("/").status_code == 200


def test_control_lowercase_jpg_routed_to_photos(client, login, upload,
                                                app_env):
    login(client)
    resp = upload(client, [("photo.jpg", b"jpeg-bytes")])
    assert resp.status_code == 302
    names = [str(p.relative_to(app_env["uploads"]))
             for p in uploaded_files(app_env["uploads"])]
    assert "photos/photo.jpg" in names
