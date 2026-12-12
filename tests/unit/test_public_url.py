"""Unit: QR public URL building (app._public_url, M7)."""
import pytest


def public_url(app_mod, monkeypatch, host_ip, app_port, request_host):
    monkeypatch.setattr(app_mod, "HOST_IP", host_ip)
    monkeypatch.setattr(app_mod.settings, "APP_PORT", app_port)
    with app_mod.app.test_request_context(
            "/admin", headers={"Host": request_host}):
        return app_mod._public_url()


@pytest.mark.parametrize("host_ip,port,expected", [
    ("192.0.2.10", 5000, "https://192.0.2.10:5000/"),
    ("192.0.2.10", 443, "https://192.0.2.10/"),       # 443 omitted
    ("192.0.2.10", 8443, "https://192.0.2.10:8443/"),
    ("backup.example.com", 5000, "https://backup.example.com:5000/"),
    ("my-server", 5000, "https://my-server:5000/"),
])
def test_configured_host_and_port(app_mod, monkeypatch,
                                  host_ip, port, expected):
    assert public_url(app_mod, monkeypatch, host_ip, port,
                      "ignored:1234") == expected


@pytest.mark.parametrize("host_ip", [None, "", "not a host!",
                                     "host:5000", "ho/st", "user@host",
                                     "host_name", "[::1]"])
def test_unusable_host_ip_falls_back_to_request_host(app_mod, monkeypatch,
                                                     host_ip):
    # Never "https://None:5000/" (the M7 bug) and never an injection.
    assert public_url(app_mod, monkeypatch, host_ip, 5000,
                      "10.0.0.5:5000") == "https://10.0.0.5:5000/"


def test_fallback_strips_request_port_and_uses_app_port(app_mod,
                                                        monkeypatch):
    assert public_url(app_mod, monkeypatch, None, 8443,
                      "10.0.0.5:9999") == "https://10.0.0.5:8443/"
