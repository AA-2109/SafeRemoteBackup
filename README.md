# Safe Remote Backup

A small self-hosted file-upload backup server: log in from any device,
upload files, and they are sorted into folders by type on your server.

- TLS encryption with a persistent self-signed certificate
- Login with bcrypt-hashed password, server-side brute-force lockout
- Uploads sorted into folders by extension (case-insensitive)
- QR code on the admin page for opening the upload page on a phone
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
`$UPLOAD_DIR/upload_log.log`, and the TLS certificate in
`$UPLOAD_DIR/certs/`. To use your own certificate, put `cert.pem` and
`key.pem` in `$UPLOAD_DIR/certs/` before starting; an existing
certificate is never overwritten.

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
| `MAX_UPLOAD_MB` | `16` | Max size of one upload request (MiB) |
| `MAX_UPLOAD_FILES` | `20` | Max files per upload request |
| `UPLOAD_QUOTA_MB` | `0` (off) | Max total size of the upload tree (MiB) |

Folder routing by extension is defined in `app/settings.py`
(`folders_dict`); unknown types go to `unknown_format_files`.

## Usage

- **Upload page** (`/`): pick files and upload. Files are sorted by
  extension; uploading a name that already exists keeps both copies
  (the new one gets a `_1`, `_2`, … suffix) — nothing is overwritten.
- **Admin page** (`/admin`, login required): QR code encoding the
  upload page URL (`https://<HOST_IP>:<APP_PORT>/`) for your phone.
- **Logout** invalidates the session on the server immediately.

## Security notes

- Every page except `/login` requires authentication; uploads are
  stored outside the web root and are not downloadable over HTTP.
- After **5 failed login attempts** from one IP, login is locked for
  **15 minutes** (tracked on the server — dropping cookies does not
  reset it).
- Sessions expire after **30 minutes of inactivity**; cookies are
  `Secure; HttpOnly; SameSite=Lax`. All forms carry CSRF tokens.
- TLS 1.2+ with ECDHE ciphers via gunicorn; the container runs as a
  non-root user with a read-only root filesystem and no capabilities.
- This is a single-user home server, not a multi-tenant service:
  anyone with the password has full upload access, and there is no
  download UI — retrieve backups from the upload folder directly.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest tests/ -q
```

## License

MIT License. See the [LICENSE](LICENSE) file for details.
