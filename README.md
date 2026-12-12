# Safe Remote Backup

A small self-hosted file-upload backup server: log in from any device,
upload files, and they are sorted into folders by type on your server.
Browse, download, and delete them again from the same UI.

- TLS encryption with a persistent self-signed certificate
- Login with bcrypt-hashed password, server-side brute-force lockout
- Uploads sorted into folders by extension (case-insensitive)
- Chunked browser uploads with drag-and-drop and per-file progress
  (files up to 1 GiB by default); a plain form upload still works
  without JavaScript
- SHA-256 deduplication: identical content is stored once and
  reported as "already backed up"
- Browse/download/delete UI; downloads are always attachments
- QR code on the admin page for opening the upload page on a phone,
  with the certificate fingerprint for trusting it on new devices
- Sessions, lockouts, and the file index live in SQLite, so restarts
  do not log you out and gunicorn can run multiple workers
- Sessions expire after 30 minutes of inactivity; logout really
  invalidates the session

---

## Installation (Docker)

1. Clone the repository:
   ```bash
   git clone https://github.com/AA-2109/saferemoteBackup.git
   cd saferemoteBackup
   ```

2. Create a `.env` file with your secrets and settings. **There is no
   default password** — the app refuses to start without these:
   ```bash
   ADMIN_PASSWORD=choose-a-long-password   # at least 12 characters
   SECRET_KEY=$(openssl rand -hex 32)      # keep stable across restarts
   HOST_IP=192.168.1.10                    # address your phone can reach
   APP_PORT=5000                           # port in the QR code / browser
   UPLOAD_DIR=/mnt/share/uploads           # host folder for backups
   ```
   Generate `SECRET_KEY` once and keep it: changing it logs everyone out.

3. Make the upload folder writable by the container user (uid 10001):
   ```bash
   mkdir -p /mnt/share/uploads
   sudo chown -R 10001:10001 /mnt/share/uploads
   ```

4. Run:
   ```bash
   docker compose up --build -d
   ```

5. Open `https://<HOST_IP>:5000/`, accept the self-signed certificate
   (verify the SHA-256 fingerprint printed in `docker compose logs`
   on first start — it stays the same across restarts), and log in
   with `ADMIN_PASSWORD`.

Uploads land in `$UPLOAD_DIR/uploads/<folder>/`, the upload log in
`$UPLOAD_DIR/upload_log.log` (rotated at 5 MiB, 3 backups kept), the
SQLite state database (sessions, lockouts, dedup index) in
`$UPLOAD_DIR/state.sqlite3`, in-progress chunk assemblies in
`$UPLOAD_DIR/chunk-uploads/`, and the TLS certificate in
`$UPLOAD_DIR/certs/`. To use your own certificate, put `cert.pem` and
`key.pem` in `$UPLOAD_DIR/certs/` before starting; an existing
certificate is never overwritten.

> **Upgrading:** existing upload trees are indexed automatically on
> first start (hashed into the dedup index), so deduplication and
> the files page cover backups made before this version.

> **Upgrading from an older version:** uploads used to live directly
> in the mounted folder (and were web-accessible). Move your existing
> category folders into `$UPLOAD_DIR/uploads/` to keep them.

## Configuration

All configuration is via environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `ADMIN_PASSWORD` | *(required)* | Login password, 12–72 bytes |
| `SECRET_KEY` | *(required)* | Session signing key, ≥16 chars, stable |
| `HOST_IP` | request host | Host advertised in the QR code; also a cert SAN |
| `APP_PORT` | `5000` | Public port in the QR code / browser URL |
| `CONTAINER_PORT` | `5000` | Port the server binds inside the container |
| `UPLOAD_DIR` | `/mnt/share/uploads` (compose) | Host folder mounted at `/data` |
| `MAX_UPLOAD_MB` | `1024` | Max size of one file (MiB); chunked in the browser |
| `MAX_UPLOAD_FILES` | `20` | Max files per simple-form upload request |
| `UPLOAD_QUOTA_MB` | `0` (off) | Max total indexed backup size (MiB) |
| `STATE_DB` | `$UPLOAD_DIR/state.sqlite3` (compose) | SQLite state/index database |
| `CHUNK_DIR` | `$UPLOAD_DIR/chunk-uploads` (compose) | In-progress chunk assemblies |
| `CHUNK_SIZE_MB` | `4` | Browser upload chunk size (MiB) |
| `CHUNK_TTL_HOURS` | `24` | Abandoned chunk assemblies are swept after this |
| `GUNICORN_WORKERS` | `2` | Gunicorn workers (SQLite state makes >1 safe) |
| `GUNICORN_THREADS` | `4` | Threads per worker |
| `LOG_MAX_MB` / `LOG_BACKUPS` | `5` / `3` | Upload-log rotation |

Folder routing by extension is defined in `app/settings.py`
(`folders_dict`); unknown types go to `unknown_format_files`.

## Usage

- **Upload page** (`/`): drag & drop or pick files; each uploads in
  chunks with a progress bar. Files are sorted by extension;
  identical content is deduplicated ("already backed up"), and a
  name collision with different content keeps both copies (the new
  one gets a `_1`, `_2`, … suffix) — nothing is overwritten.
- **Files page** (`/files`, login required): category counts/sizes,
  file list with sizes and upload dates, download (always as an
  attachment), and delete. Deleting also removes the dedup index
  entry, so the same content can be uploaded again afterwards.
- **Admin page** (`/admin`, login required): QR code encoding the
  upload page URL (`https://<HOST_IP>:<APP_PORT>/`) for your phone,
  plus the certificate SHA-256 fingerprint to verify on new devices.
- **Logout** invalidates the session on the server immediately.

## Security notes

- Every page except `/login` requires authentication; uploads are
  stored outside the web root and are only downloadable through the
  authenticated files page, always as attachments (uploaded HTML
  never renders inline).
- After **5 failed login attempts** from one IP, login is locked for
  **15 minutes** (tracked on the server — dropping cookies does not
  reset it).
- Sessions expire after **30 minutes of inactivity**; cookies are
  `Secure; HttpOnly; SameSite=Lax`. All forms carry CSRF tokens.
- TLS 1.2+ with ECDHE ciphers via gunicorn; the container runs as a
  non-root user with a read-only root filesystem and no capabilities.
- This is a single-user home server, not a multi-tenant service:
  anyone with the password has full upload/download/delete access.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest tests/ -q
```

## License

MIT License. See the [LICENSE](LICENSE) file for details.
