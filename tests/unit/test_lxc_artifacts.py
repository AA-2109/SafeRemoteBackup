"""LXC install package artifacts: unit file, scripts, README.

These tests only inspect files in the repo (no root, no systemd, no
network), so they belong in the fast unit layer. Actually running
install.sh inside a container is verified manually / in a VM, not in
the default suite.
"""
import os
import re
import subprocess

import pytest

from helpers import REPO_ROOT

LXC_DIR = REPO_ROOT / "lxc"
INSTALL = LXC_DIR / "install.sh"
UNINSTALL = LXC_DIR / "uninstall.sh"
UNIT = LXC_DIR / "saferemote-backup.service"


def _read(path):
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("script", [INSTALL, UNINSTALL])
def test_lxc_scripts_exist_executable_and_parse(script):
    assert script.is_file(), f"missing {script}"
    assert os.access(script, os.X_OK), f"{script} is not executable"
    text = _read(script)
    assert text.startswith("#!/bin/bash")
    assert "set -euo pipefail" in text
    result = subprocess.run(["bash", "-n", str(script)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_install_script_covers_the_contract():
    text = _read(INSTALL)
    # App + data layout matches the Docker deployment.
    for needle in ("/opt/saferemote-backup", 'DATA_DIR="/data"',
                   '"$DATA_DIR/uploads"', '"$DATA_DIR/certs"',
                   '"$DATA_DIR/chunk-uploads"',
                   "/etc/saferemote-backup/env",
                   "/root/INITIAL_ADMIN_PASSWORD",
                   "https://github.com/AA-2109/SafeRemoteBackup.git",
                   "--from-local", "--no-systemd",
                   "systemctl enable", "systemctl restart",
                   "chmod 600"):
        assert needle in text, f"install.sh is missing {needle!r}"
    # Secrets are generated, never hardcoded.
    assert "openssl rand" in text
    assert not re.search(r"ADMIN_PASSWORD=[A-Za-z0-9]{8,}", text)
    assert not re.search(r"SECRET_KEY=[A-Za-z0-9]{8,}", text)
    # Env keys the app needs are all ensured.
    for key in ("ADMIN_PASSWORD", "SECRET_KEY", "HOST_IP", "APP_PORT",
                "CONTAINER_PORT", "UPLOAD_DIR", "UPLOAD_LOG",
                "STATE_DB", "CHUNK_DIR", "TLS_CERT", "TLS_KEY"):
        assert key in text, f"install.sh never sets {key}"


def test_uninstall_keeps_data_by_default():
    text = _read(UNINSTALL)
    assert "--purge" in text
    # /data removal must be behind the purge flag, not unconditional:
    # every rm of DATA_DIR appears after the PURGE check.
    purge_check = text.index('if [[ "$PURGE" -eq 1 ]]')
    for match in re.finditer(r'rm -rf "\$DATA_DIR"', text):
        assert match.start() > purge_check


def test_systemd_unit_directives():
    text = _read(UNIT)
    expected = [
        "User=appuser",
        "Group=appuser",
        "WorkingDirectory=/opt/saferemote-backup/app",
        "EnvironmentFile=/etc/saferemote-backup/env",
        "Environment=PATH=/opt/saferemote-backup/.venv/bin:",
        "ExecStart=/bin/bash /opt/saferemote-backup/app/starting_script.sh",
        "Restart=on-failure",
        "NoNewPrivileges=true",
        "ProtectSystem=strict",
        "ReadWritePaths=/data",
        "PrivateTmp=true",
        "ProtectHome=true",
        "WantedBy=multi-user.target",
        "After=network.target",
    ]
    for line in expected:
        assert line in text, f"unit file is missing {line!r}"


def test_installer_embedded_unit_matches_shipped_unit():
    """The curl|bash fallback unit in install.sh must not drift."""
    install_text = _read(INSTALL)
    unit_text = _read(UNIT)
    # Compare directive lines (ignore comments/blank lines).
    def directives(text):
        return sorted(
            line.strip() for line in text.splitlines()
            if "=" in line and not line.strip().startswith("#")
            and not line.strip().startswith("["))
    shipped = directives(unit_text)
    embedded = [d for d in directives(install_text) if d in shipped]
    assert embedded == shipped


def test_readme_documents_lxc_install():
    readme = _read(REPO_ROOT / "README.md")
    assert "existing LXC container" in readme
    assert "./lxc/install.sh" in readme
    assert "./lxc/uninstall.sh" in readme
    assert "/root/INITIAL_ADMIN_PASSWORD" in readme
    assert "1010001" in readme  # Proxmox unprivileged uid mapping note


def test_summary_branches_on_generated_password():
    """Upgrade must not claim a password was printed above."""
    text = _read(INSTALL)
    assert 'if [[ -n "$GENERATED_PASSWORD" ]]; then' in text
    assert "Admin password: (unchanged" in text
    assert "RESET_ADMIN_PASSWORD=1" in text


def test_initial_password_file_in_data_dir():
    text = _read(INSTALL)
    assert 'INITIAL_PASSWORD_FILE="${DATA_DIR}/INITIAL_ADMIN_PASSWORD"' \
        in text
    assert 'LEGACY_INITIAL_PASSWORD_FILE="/root/INITIAL_ADMIN_PASSWORD"' \
        in text
    # Upgrade cleanup of stale files once password changed.
    assert "password_changed_in_panel" in text
    assert "Removed stale initial password file" in text
    assert "deleted automatically" in text
