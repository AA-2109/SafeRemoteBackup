"""Unit: settings.py environment parsing (fresh import per case)."""
import os

import pytest

from helpers import load_settings

BASE_ENV = {"ADMIN_PASSWORD": "test-admin-password-123",
            "SECRET_KEY": "test-secret-key-0123456789abcdef"}


def env(**overrides):
    merged = dict(BASE_ENV)
    merged.update(overrides)
    return {k: v for k, v in merged.items() if v is not None}


def test_defaults():
    s = load_settings(env())
    assert s.HOST_IP is None
    assert s.APP_PORT == 5000
    assert s.CONTAINER_PORT == 5000
    assert s.MAX_UPLOAD_BYTES == 1024 * 1024 * 1024
    assert s.MAX_UPLOAD_FILES == 20
    assert s.UPLOAD_QUOTA_BYTES == 0  # quota off by default
    assert s.hash_algo == "sha256"


def test_secrets_come_from_env_only():
    s = load_settings(env())
    assert s.strong_password == BASE_ENV["ADMIN_PASSWORD"]
    assert s.strong_secret == BASE_ENV["SECRET_KEY"].encode("utf-8")


def test_missing_secrets_are_empty_not_defaulted():
    s = load_settings({})
    assert s.strong_password is None
    assert s.strong_secret == b""


def test_upload_dir_env_override():
    s = load_settings(env(UPLOAD_DIR="/data/uploads"))
    assert s.path_to_upload == "/data/uploads"


def test_upload_dir_default_is_next_to_app():
    s = load_settings(env())
    assert s.path_to_upload.endswith(os.path.join("app", "uploads"))


def test_log_path_defaults_next_to_upload_tree(monkeypatch):
    monkeypatch.delenv("UPLOAD_LOG", raising=False)
    s = load_settings(env(UPLOAD_DIR="/data/uploads"))
    assert s.get_log_path() == "/data/upload_log.log"


def test_log_path_env_override():
    # get_log_path() reads the env at call time, so keep it patched.
    import os
    from unittest import mock
    with mock.patch.dict(os.environ,
                         env(UPLOAD_DIR="/data/uploads",
                             UPLOAD_LOG="/var/log/srb.log"), clear=True):
        s = load_settings(env(UPLOAD_DIR="/data/uploads",
                              UPLOAD_LOG="/var/log/srb.log"))
        assert s.get_log_path() == "/var/log/srb.log"


def test_host_ip_empty_string_means_none():
    assert load_settings(env(HOST_IP="")).HOST_IP is None
    assert load_settings(env(HOST_IP="192.0.2.10")).HOST_IP == "192.0.2.10"


def test_app_port_defaults_to_container_port():
    s = load_settings(env(CONTAINER_PORT="8443"))
    assert s.CONTAINER_PORT == 8443
    assert s.APP_PORT == 8443


def test_app_port_explicit_wins_over_container_port():
    s = load_settings(env(CONTAINER_PORT="5000", APP_PORT="443"))
    assert s.APP_PORT == 443
    assert s.CONTAINER_PORT == 5000


@pytest.mark.parametrize("var,value,attr,expected", [
    ("MAX_UPLOAD_MB", "1", "MAX_UPLOAD_BYTES", 1024 * 1024),
    ("MAX_UPLOAD_MB", "100", "MAX_UPLOAD_BYTES", 100 * 1024 * 1024),
    ("MAX_UPLOAD_FILES", "1", "MAX_UPLOAD_FILES", 1),
    ("MAX_UPLOAD_FILES", "100", "MAX_UPLOAD_FILES", 100),
    ("UPLOAD_QUOTA_MB", "50", "UPLOAD_QUOTA_BYTES", 50 * 1024 * 1024),
])
def test_numeric_limits_parse(var, value, attr, expected):
    assert getattr(load_settings(env(**{var: value})), attr) == expected


@pytest.mark.parametrize("var", ["APP_PORT", "CONTAINER_PORT",
                                 "MAX_UPLOAD_MB", "MAX_UPLOAD_FILES",
                                 "UPLOAD_QUOTA_MB"])
def test_non_numeric_env_fails_fast(var):
    with pytest.raises(ValueError):
        load_settings(env(**{var: "not-a-number"}))


def test_tls_paths_env_override():
    s = load_settings(env(TLS_CERT="/etc/srb/cert.pem",
                          TLS_KEY="/etc/srb/key.pem"))
    assert s.TLS_CERT == "/etc/srb/cert.pem"
    assert s.TLS_KEY == "/etc/srb/key.pem"


def test_tls_paths_default_next_to_app():
    s = load_settings(env())
    assert s.TLS_CERT.endswith(os.path.join("app", "cert.pem"))
    assert s.TLS_KEY.endswith(os.path.join("app", "key.pem"))


def test_folders_dict_shape():
    s = load_settings(env())
    assert "unknown_format_files" in s.folders_dict
    assert s.folders_dict["unknown_format_files"] == set()
    # No extension is claimed by two folders (routing is unambiguous).
    seen = {}
    for folder, extensions in s.folders_dict.items():
        for ext in extensions:
            assert ext not in seen, f"{ext} in {seen.get(ext)} and {folder}"
            seen[ext] = folder
    # All configured extensions are lowercase (matching lowercases input).
    assert all(ext == ext.lower() for ext in seen)
