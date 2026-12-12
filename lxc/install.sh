#!/bin/bash
# SafeRemoteBackup installer for an existing Debian/Ubuntu LXC
# container with systemd. Run as root inside the container:
#
#   ./install.sh                  # clone/update from GitHub, install, start
#   ./install.sh --from-local DIR # install from a local repo copy
#
# Idempotent: re-running updates the app code and venv, restarts the
# service, and never touches /data or existing values in the env file.
set -euo pipefail

APP_DIR="/opt/saferemote-backup"
DATA_DIR="/data"
ENV_DIR="/etc/saferemote-backup"
ENV_FILE="${ENV_DIR}/env"
UNIT_NAME="saferemote-backup.service"
UNIT_PATH="/etc/systemd/system/${UNIT_NAME}"
APP_USER="appuser"
APP_UID=10001
REPO_URL="https://github.com/AA-2109/SafeRemoteBackup.git"
# Initial password file lives in the data dir (service-user-owned)
# so the panel can delete it automatically on password change.
# Older installs used /root/INITIAL_ADMIN_PASSWORD; cleaned up
# below once the password has been changed in the panel.
INITIAL_PASSWORD_FILE="${DATA_DIR}/INITIAL_ADMIN_PASSWORD"
LEGACY_INITIAL_PASSWORD_FILE="/root/INITIAL_ADMIN_PASSWORD"

SOURCE_DIR="${SRB_SOURCE_DIR:-}"
USE_SYSTEMD=1
GENERATED_PASSWORD=""

log()  { printf '[install] %s\n' "$*"; }
warn() { printf '[install] WARNING: %s\n' "$*" >&2; }
die()  { printf '[install] ERROR: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
Usage: install.sh [--from-local DIR] [--no-systemd]

  --from-local DIR  Install/update from a local copy of the repository
                    instead of cloning from GitHub (also: SRB_SOURCE_DIR).
  --no-systemd      Install files only; do not enable/start the service
                    (for chroots and other non-systemd environments).
  -h, --help        Show this help.

Environment overrides: SRB_HOST_IP (address advertised in the QR code).
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --from-local)
            [[ $# -ge 2 ]] || die "--from-local needs a directory argument"
            SOURCE_DIR="$2"; shift 2 ;;
        --no-systemd)
            USE_SYSTEMD=0; shift ;;
        -h|--help)
            usage; exit 0 ;;
        *)
            die "unknown argument: $1 (try --help)" ;;
    esac
done

# --- Preconditions -------------------------------------------------------
[[ "$(id -u)" -eq 0 ]] || die "must run as root inside the container"

if [[ ! -r /etc/os-release ]]; then
    die "cannot read /etc/os-release; this installer targets Debian/Ubuntu"
fi
# shellcheck disable=SC1091
. /etc/os-release
case "${ID:-}" in
    debian|ubuntu) ;;
    *)
        case " ${ID_LIKE:-} " in
            *" debian "*|*" ubuntu "*) ;;
            *) die "unsupported distro '${ID:-unknown}': this installer targets Debian/Ubuntu" ;;
        esac
        ;;
esac
log "Detected ${PRETTY_NAME:-$ID}"

if [[ "$USE_SYSTEMD" -eq 1 ]]; then
    if [[ ! -d /run/systemd/system ]] || ! command -v systemctl >/dev/null 2>&1; then
        die "systemd does not appear to be running (no /run/systemd/system). \
Use a systemd container, or pass --no-systemd to install files only."
    fi
fi

if [[ -n "$SOURCE_DIR" ]]; then
    [[ -f "$SOURCE_DIR/app/app.py" && -f "$SOURCE_DIR/requirements.txt" ]] \
        || die "--from-local '$SOURCE_DIR' does not look like the saferemoteBackup repo"
    SOURCE_DIR="$(cd "$SOURCE_DIR" && pwd)"
fi

# --- Packages ------------------------------------------------------------
log "Installing system packages..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq \
    || die "apt-get update failed (network/DNS inside the container?)"
PACKAGES=(python3 python3-venv openssl ca-certificates curl)
if [[ -z "$SOURCE_DIR" ]]; then
    PACKAGES+=(git)
fi
apt-get install -y -qq --no-install-recommends "${PACKAGES[@]}" \
    || die "apt-get install failed"

python3 - <<'PYEOF' || die "python3 >= 3.10 is required (Debian 12+/Ubuntu 22.04+)"
import sys
sys.exit(0 if sys.version_info >= (3, 10) else 1)
PYEOF
log "Python: $(python3 --version)"

# --- App user -------------------------------------------------------------
if getent group "$APP_USER" >/dev/null; then
    :
else
    groupadd --gid "$APP_UID" "$APP_USER"
fi
if id "$APP_USER" >/dev/null 2>&1; then
    existing_uid="$(id -u "$APP_USER")"
    if [[ "$existing_uid" -ne "$APP_UID" ]]; then
        warn "user $APP_USER exists with uid $existing_uid (expected $APP_UID); continuing"
    fi
else
    useradd --uid "$APP_UID" --gid "$APP_USER" \
        --no-create-home --shell /usr/sbin/nologin "$APP_USER"
    log "Created user $APP_USER (uid $APP_UID)"
fi

# --- App code -------------------------------------------------------------
if [[ -n "$SOURCE_DIR" ]]; then
    log "Installing app from local copy: $SOURCE_DIR"
    mkdir -p "$APP_DIR"
    # Copy the repo, preserving an existing venv; never copy data/secrets.
    (cd "$SOURCE_DIR" && tar cf - \
        --exclude='./.git' --exclude='./.venv' --exclude='./__pycache__' \
        --exclude='*/__pycache__' --exclude='./.pytest_cache' \
        --exclude='./.pytest-tmp' --exclude='./uploads' \
        --exclude='./app/uploads' --exclude='./chunk-uploads' \
        --exclude='./app/chunk-uploads' --exclude='./state.sqlite3*' \
        --exclude='./app/state.sqlite3*' --exclude='./*.pem' \
        --exclude='./app/*.pem' --exclude='./.env' \
        .) | (cd "$APP_DIR" && tar xf -)
elif [[ -d "$APP_DIR/.git" ]]; then
    log "Updating existing checkout in $APP_DIR..."
    git -C "$APP_DIR" pull --ff-only \
        || die "git pull failed in $APP_DIR (local changes?); resolve manually or remove $APP_DIR and re-run"
elif [[ -e "$APP_DIR" ]] && [[ -n "$(ls -A "$APP_DIR" 2>/dev/null)" ]]; then
    die "$APP_DIR exists but is not a git checkout; move it aside and re-run, or use --from-local"
else
    log "Cloning $REPO_URL..."
    git clone --depth 1 "$REPO_URL" "$APP_DIR" \
        || die "git clone failed (network/DNS inside the container?)"
fi

# Code stays root-owned (read-only for the service user), but must be
# readable/executable by appuser even if the source copy had
# restrictive permissions (e.g. --from-local from a private checkout).
chown -R root:root "$APP_DIR"
chmod -R a+rX "$APP_DIR"
chmod +x "$APP_DIR/app/starting_script.sh" 2>/dev/null || true

# --- Virtualenv -----------------------------------------------------------
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
    log "Creating virtualenv..."
    python3 -m venv "$APP_DIR/.venv" \
        || die "python3 -m venv failed (python3-venv package missing?)"
fi
log "Installing Python dependencies (pinned)..."
PIP_DISABLE_PIP_VERSION_CHECK=1 "$APP_DIR/.venv/bin/pip" install \
    --quiet --no-cache-dir -r "$APP_DIR/requirements.txt" \
    || die "pip install failed (network to PyPI inside the container?)"
chmod -R a+rX "$APP_DIR/.venv"

# --- Data layout (matches the Docker volume layout) -----------------------
# Never deletes anything: /data may be a bind mount with real backups.
mkdir -p "$DATA_DIR/uploads" "$DATA_DIR/certs" "$DATA_DIR/chunk-uploads"
chown -R "$APP_USER:$APP_USER" "$DATA_DIR"
chmod 750 "$DATA_DIR"

# --- Environment file -----------------------------------------------------
# Existing values are always preserved; only missing/empty keys are filled.
mkdir -p "$ENV_DIR"
touch "$ENV_FILE"
chmod 600 "$ENV_FILE"
chown root:root "$ENV_FILE"

env_get() {
    # Print value of KEY from the env file (empty if absent).
    local key="$1" line
    line="$(grep -E "^${key}=" "$ENV_FILE" | tail -n 1 || true)"
    printf '%s' "${line#*=}"
}

env_set() {
    # Set KEY=VALUE, replacing an existing (possibly empty) line.
    local key="$1" value="$2"
    if grep -qE "^${key}=" "$ENV_FILE"; then
        # Values we generate/set here contain no sed-special chars
        # except '/' in paths; use | as delimiter and escape it.
        local escaped="${value//|/\\|}"
        sed -i "s|^${key}=.*|${key}=${escaped}|" "$ENV_FILE"
    else
        printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE"
    fi
}

env_ensure() {
    # env_ensure KEY VALUE -- set only if missing or empty.
    local key="$1" value="$2"
    if [[ -z "$(env_get "$key")" ]]; then
        env_set "$key" "$value"
    fi
}

if [[ ! -s "$ENV_FILE" ]]; then
    cat > "$ENV_FILE" <<'EOF'
# SafeRemoteBackup configuration (systemd EnvironmentFile).
# Edit, then: systemctl restart saferemote-backup
# ADMIN_PASSWORD: 12-72 bytes. SECRET_KEY: >=16 chars, keep stable
# (changing it logs everyone out).
EOF
    chmod 600 "$ENV_FILE"
fi

if [[ -z "$(env_get SECRET_KEY)" ]]; then
    env_set SECRET_KEY "$(openssl rand -hex 32)"
    log "Generated SECRET_KEY"
fi

if [[ -z "$(env_get ADMIN_PASSWORD)" ]]; then
    GENERATED_PASSWORD="$(openssl rand -hex 16)"
    env_set ADMIN_PASSWORD "$GENERATED_PASSWORD"
    printf '%s\n' "$GENERATED_PASSWORD" > "$INITIAL_PASSWORD_FILE"
    chown "$APP_USER:$APP_USER" "$INITIAL_PASSWORD_FILE"
    chmod 600 "$INITIAL_PASSWORD_FILE"
    log "Generated initial admin password (see summary below)"
fi

# Upgrade cleanup: if the password was already changed in the
# panel, any initial-password file is stale - remove it (the panel
# cannot delete the legacy /root copy itself).
password_changed_in_panel() {
    local db="$1"
    [[ -f "$db" ]] || return 1
    python3 - "$db" <<'PYEOF'
import sqlite3
import sys

try:
    conn = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    row = conn.execute(
        "SELECT 1 FROM admin_password WHERE id = 1").fetchone()
except sqlite3.Error:
    sys.exit(1)
sys.exit(0 if row else 1)
PYEOF
}
STATE_DB_PATH="$(env_get STATE_DB)"
STATE_DB_PATH="${STATE_DB_PATH:-$DATA_DIR/state.sqlite3}"
if password_changed_in_panel "$STATE_DB_PATH"; then
    for stale in "$INITIAL_PASSWORD_FILE" \
            "$LEGACY_INITIAL_PASSWORD_FILE"; do
        if [[ -f "$stale" ]]; then
            rm -f "$stale"
            log "Removed stale initial password file $stale" \
                "(password was changed in the panel)"
        fi
    done
fi

DETECTED_IP="${SRB_HOST_IP:-}"
if [[ -z "$DETECTED_IP" ]]; then
    DETECTED_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
fi
env_ensure HOST_IP "${DETECTED_IP:-127.0.0.1}"
env_ensure APP_PORT 5000
env_ensure CONTAINER_PORT 5000
env_ensure UPLOAD_DIR "$DATA_DIR/uploads"
env_ensure UPLOAD_LOG "$DATA_DIR/upload_log.log"
env_ensure STATE_DB "$DATA_DIR/state.sqlite3"
env_ensure CHUNK_DIR "$DATA_DIR/chunk-uploads"
env_ensure TLS_CERT "$DATA_DIR/certs/cert.pem"
env_ensure TLS_KEY "$DATA_DIR/certs/key.pem"
env_ensure MAX_UPLOAD_MB 1024
env_ensure GUNICORN_WORKERS 2
env_ensure GUNICORN_THREADS 4
chmod 600 "$ENV_FILE"

HOST_IP_VALUE="$(env_get HOST_IP)"
PORT_VALUE="$(env_get CONTAINER_PORT)"
APP_PORT_VALUE="$(env_get APP_PORT)"

# --- Systemd unit ---------------------------------------------------------
# Prefer the unit shipped in the repo copy; fall back to an embedded
# copy so a bare `curl install.sh | bash` still works.
if [[ -f "$APP_DIR/lxc/saferemote-backup.service" ]]; then
    install -m 644 "$APP_DIR/lxc/saferemote-backup.service" "$UNIT_PATH"
else
    cat > "$UNIT_PATH" <<'EOF'
[Unit]
Description=SafeRemoteBackup file-upload backup server
After=network.target

[Service]
Type=simple
User=appuser
Group=appuser
WorkingDirectory=/opt/saferemote-backup/app
EnvironmentFile=/etc/saferemote-backup/env
Environment=PATH=/opt/saferemote-backup/.venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/bin/bash /opt/saferemote-backup/app/starting_script.sh
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/data
PrivateTmp=true
ProtectHome=true

[Install]
WantedBy=multi-user.target
EOF
    chmod 644 "$UNIT_PATH"
fi

# --- Start ----------------------------------------------------------------
if [[ "$USE_SYSTEMD" -eq 1 ]]; then
    systemctl daemon-reload
    systemctl enable "$UNIT_NAME" >/dev/null
    systemctl restart "$UNIT_NAME" \
        || die "service failed to start; check: journalctl -u $UNIT_NAME -n 50"

    log "Waiting for https://127.0.0.1:${PORT_VALUE}/login ..."
    ok=0
    for _ in $(seq 1 60); do
        if curl -k -s -o /dev/null "https://127.0.0.1:${PORT_VALUE}/login"; then
            ok=1; break
        fi
        sleep 1
    done
    if [[ "$ok" -ne 1 ]]; then
        systemctl --no-pager --full status "$UNIT_NAME" || true
        die "service did not answer on port ${PORT_VALUE}; check: journalctl -u $UNIT_NAME -n 50"
    fi
    log "Service is up."
else
    warn "--no-systemd: files installed, service not started."
    warn "Start manually as $APP_USER with the env file loaded, e.g.:"
    warn "  set -a; . $ENV_FILE; set +a; PATH=$APP_DIR/.venv/bin:\$PATH $APP_DIR/app/starting_script.sh"
fi

# --- Summary --------------------------------------------------------------
echo
echo "=============================================================="
echo "SafeRemoteBackup installed."
echo "  URL:            https://${HOST_IP_VALUE}:${APP_PORT_VALUE}/"
if [[ -n "$GENERATED_PASSWORD" ]]; then
    echo "  Admin password: ${GENERATED_PASSWORD}"
    echo "                  (also saved in ${INITIAL_PASSWORD_FILE})"
    echo "  Change it:      log in, Admin page -> Change password"
    echo "                  (the initial password file is then"
    echo "                  deleted automatically; the changed"
    echo "                  password is stored in the state DB and"
    echo "                  overrides ADMIN_PASSWORD)"
else
    echo "  Admin password: (unchanged - log in with your existing"
    echo "                  password: the one you set on the Admin"
    echo "                  page if you changed it, otherwise"
    echo "                  ADMIN_PASSWORD in ${ENV_FILE}, or"
    echo "                  ${INITIAL_PASSWORD_FILE} if still present)"
    echo "  Forgotten it?   set a new ADMIN_PASSWORD and"
    echo "                  RESET_ADMIN_PASSWORD=1 in ${ENV_FILE},"
    echo "                  restart the service, log in, then remove"
    echo "                  RESET_ADMIN_PASSWORD (see README)"
fi
if [[ -f "$DATA_DIR/certs/cert.pem" ]]; then
    FINGERPRINT="$(openssl x509 -in "$DATA_DIR/certs/cert.pem" -noout \
        -fingerprint -sha256 2>/dev/null | cut -d= -f2- || true)"
    if [[ -n "$FINGERPRINT" ]]; then
        echo "  Cert SHA-256:   ${FINGERPRINT}"
        echo "                  (verify this fingerprint in your browser"
        echo "                   when accepting the self-signed certificate)"
    fi
fi
echo "  Data:           ${DATA_DIR} (uploads, state DB, certs, log)"
echo "  Config:         ${ENV_FILE}"
echo "  Logs:           journalctl -u ${UNIT_NAME} -f"
echo "=============================================================="
