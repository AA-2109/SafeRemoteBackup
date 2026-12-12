# SafeRemoteBackup

A small self-hosted backup drop box for one user: log in from any
device (phone included, via QR code), upload files over HTTPS, and
they are sorted into folders by type on your server — deduplicated by
content, never overwritten. Browse, download, and delete them again
from the same UI.

It is deliberately narrow: a safe ingest point plus restore-by-download
for a home server, not a multi-user cloud drive and not a backup
engine (no scheduling, versioning, or off-site replication — pair it
with your usual disk backup for that).

- **Uploads**: drag-and-drop with per-file progress; large files go in
  ~4 MiB chunks (default cap 1 GiB per file). A plain form upload
  still works without JavaScript.
- **Sorting**: files land in category folders by extension
  (photos, videos, documents, music, books, archives, …),
  case-insensitive, multi-part extensions (`tar.gz`) handled.
- **Deduplication**: identical content (SHA-256) is stored once and
  reported as "already backed up"; a name collision with different
  content keeps both copies (`_1`, `_2`, …). Nothing is overwritten.
- **Browse / download / delete**: authenticated files page with
  category counts, sizes, and dates; downloads are always
  attachments, never rendered inline.
- **Auth**: one admin password (bcrypt), changeable on the admin
  page, server-side brute-force lockout (5 failures → 15 minutes),
  30-minute inactivity session timeout, logout that really
  invalidates the session, CSRF tokens on every form.
- **TLS**: persistent self-signed certificate (generated once, never
  overwritten), fingerprint shown on the admin page and in the logs
  so you can verify it on new devices. Bring your own cert if you
  have one.
- **State**: sessions, lockouts, the dedup index, and a changed
  admin password (bcrypt hash) live in SQLite, so restarts don't
  log you out and gunicorn can run multiple workers.
- **QR code**: the admin page shows a QR code for opening the upload
  page on a phone.

Two supported deployments: **Docker Compose** and an **existing
Debian/Ubuntu LXC container** (systemd). Both store everything under
one data directory (`/data` inside the container).

---

## Quick start: Docker Compose

1. Clone the repository:

   ```bash
   git clone https://github.com/AA-2109/SafeRemoteBackup.git
   cd SafeRemoteBackup
   ```

2. Create a `.env` file. **There is no default password** — the app
   refuses to start without `ADMIN_PASSWORD` and `SECRET_KEY`:

   ```bash
   ADMIN_PASSWORD=choose-a-long-password   # 12-72 bytes
   SECRET_KEY=$(openssl rand -hex 32)      # generate once, keep stable
   HOST_IP=192.168.1.10                    # address your phone can reach
   APP_PORT=5000                           # port in the QR code / browser
   UPLOAD_DIR=/mnt/share/uploads           # host folder mounted at /data
   ```

   Changing `SECRET_KEY` later logs everyone out. `ADMIN_PASSWORD`
   is the bootstrap password: you can change the password on the
   admin page instead (see *Changing / resetting the password*
   below), after which the environment value no longer applies.

3. Make the data folder writable by the container user (uid 10001):

   ```bash
   mkdir -p /mnt/share/uploads
   sudo chown -R 10001:10001 /mnt/share/uploads
   ```

4. Run:

   ```bash
   docker compose up --build -d
   ```

5. Open `https://<HOST_IP>:5000/`. On first start a self-signed
   certificate is generated; verify its SHA-256 fingerprint against
   `docker compose logs` (it stays the same across restarts), accept
   it in the browser, and log in with `ADMIN_PASSWORD`.

**Updating:** `git pull && docker compose up --build -d`. Data,
certificate, and state survive in `$UPLOAD_DIR`.
**Uninstalling:** `docker compose down` (add `-v` only if you also
want Docker volumes gone — your backups in `$UPLOAD_DIR` are a bind
mount and are not touched either way; delete that folder manually
when you really mean it).

> **Upgrading from a pre-dedup version:** existing upload trees are
> hashed and indexed automatically on first start, so deduplication
> and the files page cover older backups. Very old versions stored
> uploads directly in the mounted folder; move those category folders
> into `$UPLOAD_DIR/uploads/` to keep them.

## Quick start: existing LXC container (Debian/Ubuntu + systemd)

Already have a Debian/Ubuntu LXC container (e.g. on Proxmox)? Install
into it directly — no Docker, no image building. Run as root **inside
the container**:

```bash
apt-get update && apt-get install -y git
git clone https://github.com/AA-2109/SafeRemoteBackup.git
cd SafeRemoteBackup
./lxc/install.sh
```

The installer is idempotent. It installs `python3`, `python3-venv`,
`openssl`, and `curl` via apt; creates the unprivileged `appuser`
(uid/gid 10001, same as Docker); installs the app in
`/opt/saferemote-backup` with a venv using the pinned
`requirements.txt`; creates the data layout in `/data` (same as the
Docker volume, owned by `appuser`, existing data never deleted);
writes `/etc/saferemote-backup/env` (mode 600) with a generated
`SECRET_KEY` and — if no `ADMIN_PASSWORD` is set — a strong random
admin password that is printed once and saved in
`/data/INITIAL_ADMIN_PASSWORD` (mode 600, service-user-owned); installs and starts the
hardened `saferemote-backup` systemd service; waits until
`https://127.0.0.1:5000/login` answers; and prints the URL, the
initial password, and the certificate fingerprint. `HOST_IP`
defaults to the container's first IP address (override with
`SRB_HOST_IP=... ./lxc/install.sh`); existing env values are
preserved on re-runs.

Then open `https://<container-IP>:5000/`, verify the fingerprint when
accepting the self-signed certificate, and log in. **Change the
initial password:** Admin page → *Change password*. The initial
password file is then deleted automatically (the changed password
is stored in the state database and overrides `ADMIN_PASSWORD`).
Older installs saved it to `/root/INITIAL_ADMIN_PASSWORD`; the
installer removes that stale copy on the next upgrade once the
password has been changed.

```bash
systemctl status saferemote-backup
journalctl -u saferemote-backup -f
./lxc/install.sh        # update: re-run any time (keeps data + config)
./lxc/uninstall.sh      # remove app/service, keep /data and config
./lxc/uninstall.sh --purge   # also delete /data and config (backups!)
```

Installing from a local copy instead of GitHub (e.g. an unpushed
checkout): `./lxc/install.sh --from-local /path/to/repo`.

**Proxmox notes.** An unprivileged container is fine. If you
bind-mount a host directory at `/data` (e.g.
`pct set <vmid> -mp0 /mnt/share/backups,mp=/data`), remember the uid
mapping: files owned by uid 10001 inside the container appear as uid
1010001 on the host (default mapping offset 100000). If the service
cannot write to `/data`, fix ownership on the host
(`chown -R 1010001:1010001 /mnt/share/backups`) or inside the
container (`chown -R appuser:appuser /data`). Give the container a
static IP or DHCP reservation so `HOST_IP` (used in the QR code and
the certificate SAN) stays valid; if the IP changes, update `HOST_IP`
in the env file, delete `/data/certs/cert.pem` and `key.pem` to
regenerate the certificate, and restart the service.

## Data layout

Everything persistent lives under one directory — `$UPLOAD_DIR` on
the Docker host, `/data` in LXC (the same tree either way):

```
/data/
├── uploads/            # backups, sorted into category folders
│   ├── photos/  videos/  documents/  music/  books/
│   ├── archives/  logs/  configuration/  unknown_format_files/
├── state.sqlite3       # sessions, lockouts, dedup index, chunk state
├── upload_log.log      # append-only audit log (rotated, see below)
├── chunk-uploads/      # in-progress chunked-upload assemblies
└── certs/              # cert.pem + key.pem (self-signed or yours)
```

To use your own TLS certificate, put `cert.pem` and `key.pem` in
`certs/` before starting; an existing certificate is never
overwritten. The upload log records timestamp, path, and SHA-256 of
every stored file; it rotates at 5 MiB keeping 3 backups
(`LOG_MAX_MB` / `LOG_BACKUPS`).

Back up `/data` itself with whatever you already use — that one
directory is the whole state of the app.

## Configuration

All configuration is via environment variables (`.env` for Docker
Compose, `/etc/saferemote-backup/env` for LXC). Defaults below are
the application's; deployment-specific values are noted.

| Variable | Default | Meaning |
|---|---|---|
| `ADMIN_PASSWORD` | *(required)* | Bootstrap login password, 12–72 bytes, until changed on the admin page (the changed password, stored hashed in the state DB, then takes precedence and this may be removed). LXC installer generates one if unset; Docker refuses to start with neither this nor a stored password. |
| `RESET_ADMIN_PASSWORD` | off | One-shot recovery: set to `1` and restart to clear a password changed in the UI (and all sessions/lockouts) so `ADMIN_PASSWORD` applies again; remove it afterwards. See *Changing / resetting the password*. |
| `SECRET_KEY` | *(required)* | Session signing key, ≥16 chars. Keep stable across restarts. LXC installer generates one if unset. |
| `HOST_IP` | request host | Host advertised in the QR code; also a certificate SAN. Compose defaults it to `127.0.0.1` — set it to your LAN address. LXC installer auto-detects the container IP. |
| `APP_PORT` | `5000` | Public port in the QR code / browser URL. |
| `CONTAINER_PORT` | `5000` | Port the server binds inside the container. |
| `UPLOAD_DIR` | `app/uploads` (app) | Upload tree root. In Docker the image sets `/data/uploads`; in Compose the same name in `.env` is the **host** folder mounted at `/data`. LXC installer sets `/data/uploads`. |
| `UPLOAD_LOG` | next to upload tree | Upload audit log path. Docker/LXC: `/data/upload_log.log`. |
| `STATE_DB` | next to upload tree | SQLite state/index database. Docker/LXC: `/data/state.sqlite3`. |
| `CHUNK_DIR` | next to state DB | In-progress chunk assemblies. Docker/LXC: `/data/chunk-uploads`. |
| `TLS_CERT` / `TLS_KEY` | `app/cert.pem`, `app/key.pem` | Certificate and key. Docker/LXC: `/data/certs/cert.pem`, `/data/certs/key.pem`. Generated once if missing. |
| `MAX_UPLOAD_MB` | `1024` | Max size of one file (MiB). |
| `MAX_UPLOAD_FILES` | `20` | Max files per simple-form upload request. |
| `UPLOAD_QUOTA_MB` | `0` (off) | Max total size of indexed backups (MiB). Duplicates don't consume quota. |
| `CHUNK_SIZE_MB` | `4` | Browser upload chunk size (MiB). |
| `CHUNK_TTL_HOURS` | `24` | Abandoned chunk assemblies are swept after this. |
| `LOG_MAX_MB` | `5` | Upload-log rotation size (MiB). |
| `LOG_BACKUPS` | `3` | Rotated upload logs kept. |
| `GUNICORN_WORKERS` | `2` | Gunicorn workers (SQLite state makes >1 safe). |
| `GUNICORN_THREADS` | `4` | Threads per worker. |

Folder routing by extension is defined in `app/settings.py`
(`folders_dict`); unknown types go to `unknown_format_files`.
Changing categories means editing that dict and restarting.

## Usage

- **Upload page** (`/`): drag & drop or pick files; each uploads in
  chunks with a progress bar and can be queued. Files are sorted by
  extension; identical content is deduplicated ("already backed
  up"); a name collision with different content keeps both copies
  (`_1`, `_2`, …). The plain form (no JavaScript) uploads up to
  `MAX_UPLOAD_FILES` files per request and reports per-file results
  (207 on partial success).
- **Files page** (`/files`): category counts/sizes, file list with
  sizes and upload dates, download (always as an attachment), and
  delete. Deleting also removes the dedup index entry, so the same
  content can be uploaded again afterwards.
- **Admin page** (`/admin`): QR code encoding the upload-page URL
  (`https://<HOST_IP>:<APP_PORT>/`) for your phone, the certificate
  SHA-256 fingerprint and trust guidance for new devices, and the
  change-password form.
- **Login/logout**: sessions expire after 30 minutes of inactivity;
  logout invalidates the session on the server immediately. Five
  failed logins from one IP lock login for 15 minutes — the lockout
  page will tell you to frig off.

### Changing / resetting the password

`ADMIN_PASSWORD` is the **bootstrap** password. To change it, log in
and use Admin page → *Change password* (current password required;
new password 12–72 bytes). The new password is stored as a bcrypt
hash in the state database (`STATE_DB`, on the `/data` volume in
Docker/LXC) and takes precedence over `ADMIN_PASSWORD` immediately,
in every worker, with no restart. Other sessions are signed out;
yours stays. Wrong-current-password attempts count toward the same
per-IP lockout as failed logins. After a change, `ADMIN_PASSWORD`
may be removed from the environment (the app then starts on the
stored hash alone, but still requires `SECRET_KEY`), and the
initial password file (`/data/INITIAL_ADMIN_PASSWORD` on LXC) is
deleted automatically.

**Forgot the changed password?** Set `RESET_ADMIN_PASSWORD=1` in the
environment (`.env` for Docker, `/etc/saferemote-backup/env` for
LXC), make sure `ADMIN_PASSWORD` is set to a valid password, and
restart. Startup clears the stored hash, all sessions, and all
lockouts, so you can log in with `ADMIN_PASSWORD` and change it
again. Remove `RESET_ADMIN_PASSWORD` afterwards — while it is set,
every restart resets the password. The reset refuses to run if
`ADMIN_PASSWORD` is missing/weak, so it can never leave the app
without a password.

## Security model

Single user, home-network threat model: the password is the only
credential, and whoever has it has full upload/download/delete
access. Within that model the app is hardened — auth on every route
except `/login`, uploads stored outside the web root and served only
through the authenticated files page as attachments, server-side
lockout and sessions, CSRF tokens, `Secure; HttpOnly; SameSite=Lax`
cookies, security headers, TLS with ECDHE ciphers, non-root
container with read-only root filesystem (Docker) or hardened
systemd unit (LXC). Read [docs/SECURITY.md](docs/SECURITY.md) for
the full model, including what is **not** protected (self-signed
certificate trust, password reuse, physical access).

## Limitations

- One shared password, no per-user accounts, no 2FA.
- Self-signed TLS by default: every new device needs a one-time
  fingerprint check; there is no public-CA automation.
- No scheduling, sync, versioning, or retention — it stores what you
  upload, deduplicated, until you delete it.
- The dedup index reconciles external changes (files added/removed
  behind the app's back) on startup/sync, detected by size: replacing
  a file externally with different content of exactly the same size
  is not noticed until a later sync trigger.
- Folder categories are fixed in code (`app/settings.py`).

## Development

```bash
git clone https://github.com/AA-2109/SafeRemoteBackup.git
cd SafeRemoteBackup
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest pytest-cov

.venv/bin/python -m pytest tests/ -q            # unit + component (default)
.venv/bin/python -m pytest tests/unit -q        # fast layer only
.venv/bin/python -m pytest tests/component -q
.venv/bin/python -m pytest tests/e2e -m e2e -q  # real gunicorn + HTTPS
```

489 tests in a pyramid (324 unit / 154 component / 11 e2e), 99%
branch coverage (unit+component). Details, including the
`OLD_DEFAULT_PASSWORD` regression tests and coverage commands, are
in [tests/README.md](tests/README.md). Architecture notes live in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). `REPORT.md` and
`BUGS.md` are the historical record of the 2026-12-12 bug hunt that
produced the current security posture.

### Project layout

```
app/
├── app.py              # create_app() factory + lazy WSGI entry point
├── settings.py         # env config (AppConfig), folder routing table
├── auth.py             # sessions, lockout, CSRF, security headers
├── routes.py           # HTTP routes (login, upload, files, admin)
├── uploads.py          # atomic store, dedup finalize, chunked assembly
├── files.py            # browse/download/delete path handling
├── state.py            # SQLite store (sessions, lockouts, index, chunks, password)
├── utils.py            # routing, hashing, upload log + rotation
├── starting_script.sh  # cert generation + gunicorn (single config source)
├── templates/          # Jinja templates
└── static/             # one stylesheet + vanilla JS uploader
lxc/                    # install/uninstall scripts + systemd unit
tests/                  # unit / component / e2e pyramid
docs/                   # ARCHITECTURE.md, SECURITY.md
```

## License

MIT License. See the [LICENSE](LICENSE) file for details.
