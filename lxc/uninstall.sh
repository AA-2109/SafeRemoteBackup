#!/bin/bash
# Remove SafeRemoteBackup from an LXC container (installed by
# lxc/install.sh). By default your backups in /data and the config in
# /etc/saferemote-backup are kept; pass --purge to delete those too.
set -euo pipefail

APP_DIR="/opt/saferemote-backup"
DATA_DIR="/data"
ENV_DIR="/etc/saferemote-backup"
UNIT_NAME="saferemote-backup.service"
UNIT_PATH="/etc/systemd/system/${UNIT_NAME}"
# Legacy location; current installs keep it in $DATA_DIR
# (removed with the purge below).
LEGACY_INITIAL_PASSWORD_FILE="/root/INITIAL_ADMIN_PASSWORD"

PURGE=0
ASSUME_YES=0

log() { printf '[uninstall] %s\n' "$*"; }
die() { printf '[uninstall] ERROR: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
Usage: uninstall.sh [--purge] [--yes]

  (no flags)  Stop/disable the service, remove the unit, app and venv.
              Keeps /data (your backups) and /etc/saferemote-backup.
  --purge     Also delete /data, the config, and the initial-password
              file. THIS DELETES YOUR BACKUPS.
  --yes       Do not ask for confirmation with --purge.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --purge) PURGE=1; shift ;;
        --yes)   ASSUME_YES=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown argument: $1 (try --help)" ;;
    esac
done

[[ "$(id -u)" -eq 0 ]] || die "must run as root inside the container"

if [[ "$PURGE" -eq 1 && "$ASSUME_YES" -ne 1 ]]; then
    printf 'This will DELETE %s (all backups) and %s. Type "purge" to continue: ' \
        "$DATA_DIR" "$ENV_DIR"
    read -r answer
    [[ "$answer" == "purge" ]] || die "aborted"
fi

if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    systemctl stop "$UNIT_NAME" 2>/dev/null || true
    systemctl disable "$UNIT_NAME" 2>/dev/null || true
    log "Service stopped and disabled"
fi

rm -f "$UNIT_PATH"
# Also drop a possibly dangling enable symlink (systemctl disable above
# normally handles this when systemd is running).
rm -f "/etc/systemd/system/multi-user.target.wants/${UNIT_NAME}"
if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    systemctl daemon-reload || true
fi
log "Removed $UNIT_PATH"

rm -rf "$APP_DIR"
log "Removed $APP_DIR (app + venv)"

if [[ "$PURGE" -eq 1 ]]; then
    rm -rf "$DATA_DIR" "$ENV_DIR"
    rm -f "$LEGACY_INITIAL_PASSWORD_FILE"
    log "Purged $DATA_DIR, $ENV_DIR, $LEGACY_INITIAL_PASSWORD_FILE"
    log "Note: the appuser account was left in place (harmless); remove with: userdel appuser"
else
    log "Kept $DATA_DIR (backups) and $ENV_DIR (config/secrets)"
    log "Re-run lxc/install.sh to reinstall; use --purge to delete everything"
fi

log "Done."
