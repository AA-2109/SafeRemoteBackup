# SafeRemoteBackup — security model

## Threat model

SafeRemoteBackup is a **single-user, home-network** service. The
assumed deployment is a LAN (or a VPN into it) with one trusted
operator. The threats it is built to resist:

- **Unauthenticated network attackers** on the same network (or the
  internet, if you port-forward — see the checklist) trying to read,
  write, or delete backups, or guess the password.
- **Malicious or compromised devices/browsers** on the LAN abusing a
  logged-in session (CSRF), or uploaded content attacking the
  operator's browser (stored XSS via uploaded HTML/SVG).
- **Accidental data loss** through the app itself: overwrites,
  partial writes, duplicate storage filling the disk.

Out of scope: multi-user authorization, protection against someone
with physical/root access to the server, and availability attacks
beyond basic size/count/quota limits.

## Authentication and sessions

- One admin password. `ADMIN_PASSWORD` supplies the bootstrap
  password; changing it on the admin page stores a bcrypt hash in
  the state DB which then takes precedence (the plaintext is never
  stored). Startup refuses to run with neither a valid
  `ADMIN_PASSWORD` nor a stored hash, and refuses passwords under
  12 characters or over 72 bytes (bcrypt's limit — longer input at
  login is rejected, never silently truncated). A password change
  requires the current password, signs out all other sessions, and
  wrong-current attempts count toward the login lockout. Recovery
  from a forgotten changed password is the operator-only
  `RESET_ADMIN_PASSWORD=1` startup flag (clears the stored hash,
  sessions, and lockouts; refuses to run without a valid
  `ADMIN_PASSWORD`; remove it after use — see README).
- **Brute-force lockout is server-side and per-IP**: 5 failed
  attempts lock login for 15 minutes, including for the correct
  password. Dropping cookies does not reset it; restarting the
  server does not reset it (state is in SQLite).
- Sessions are server-side rows keyed by a random session id in a
  `Secure; HttpOnly; SameSite=Lax` cookie. 30 minutes of inactivity
  expires a session; logout deletes the server row immediately, so
  a captured cookie is useless afterwards. Login rotates the
  session id and CSRF token.
- Every POST requires a CSRF token bound to the session. Logout is
  POST-only.

## Transport security

- HTTPS only in deployment (gunicorn terminates TLS, ECDHE cipher
  suites). HSTS, CSP (`default-src 'self'`), `X-Frame-Options: DENY`,
  `X-Content-Type-Options: nosniff`, and `Referrer-Policy: no-referrer`
  are set on every response.
- The default certificate is **self-signed**, generated once on
  first start (RSA 4096, SAN = `HOST_IP` + `localhost`, key mode
  600) and never overwritten, so its SHA-256 fingerprint is stable
  and can be pinned. The fingerprint is printed in the logs at
  every start and shown on the admin page.
- You can supply your own `cert.pem`/`key.pem` (e.g. from a real CA
  or your LAN PKI) in the certs directory; it will be used as-is.

## Upload and download safety

- Every route except `/login` requires authentication — including
  upload, files, download, delete, and admin.
- Backups are stored **outside the web root**; there is no static
  route to them. Downloads go through an authenticated route that
  resolves paths strictly inside the upload tree (traversal and
  symlink escapes return 404) and always serves
  `Content-Disposition: attachment` as `application/octet-stream`,
  so uploaded HTML/SVG never executes in the app's origin.
- Filenames are sanitized; writes are atomic (temp file + fsync +
  `os.link` name claim) and never overwrite an existing backup.
- Limits: per-file size (`MAX_UPLOAD_MB`, default 1 GiB), files per
  simple-form request (`MAX_UPLOAD_FILES`, default 20), optional
  total quota (`UPLOAD_QUOTA_MB`). Chunked uploads validate session
  ownership, chunk index/size, and declared total before assembly;
  abandoned assemblies are swept after `CHUNK_TTL_HOURS`.

## Secret handling

- `ADMIN_PASSWORD` and `SECRET_KEY` come from the environment only;
  the app refuses to start without `SECRET_KEY`, and without either
  `ADMIN_PASSWORD` or a password previously changed in the UI
  (bcrypt hash in the state DB). There is no default password
  anywhere in the code or image.
- Docker: secrets live in your `.env` (keep it out of git — it is
  gitignored). LXC: `/etc/saferemote-backup/env`, mode 600,
  root-owned; the installer-generated initial password is also in
  `/data/INITIAL_ADMIN_PASSWORD` (600, service-user-owned — no more
  exposure than the env file the service already reads). Changing
  the password in the UI deletes that file automatically (the
  legacy `/root/INITIAL_ADMIN_PASSWORD` from older installs is
  removed by the installer on upgrade); the state DB hash is the
  credential now, so protect `state.sqlite3` like a password file.
- Secrets are never logged. The upload audit log records timestamps,
  paths, and content hashes — treat it as sensitive metadata anyway.
  Password changes and resets are logged (timestamp/IP only).
- Rotating `SECRET_KEY` invalidates all sessions. Changing the
  password in the UI takes effect immediately and invalidates all
  other sessions; editing `ADMIN_PASSWORD` only matters while no
  UI-changed password is stored (or after a
  `RESET_ADMIN_PASSWORD=1` reset).

## What is NOT protected

- **Password reuse / weak password**: the password is the only
  credential and grants full upload/download/delete. Use a long,
  unique one. There is no 2FA and no per-device revocation.
- **Self-signed trust on first use**: if you click through the
  browser warning without comparing the fingerprint, a LAN attacker
  could MITM that first connection. Compare the fingerprint from
  the server logs/admin page on every new device — or supply a
  CA-issued certificate.
- **Anyone with the password or a live session** can download and
  delete everything. There is no audit trail of downloads/deletes
  beyond server logs, and no trash/undo for deletes.
- **Physical/host access**: backups and the state DB are plaintext
  on disk. Encrypt the volume/host if that matters to you, and back
  up `/data` — this app does not replicate anywhere.
- **Lockout collateral**: lockout is per source IP; users behind the
  same NAT share fate, and an attacker who can rotate source IPs
  (e.g. IPv6 privacy addresses) gets more guesses — another reason
  for a long password. Do not expose the login page to the open
  internet without additional protection (VPN, reverse-proxy auth,
  or firewall allowlist).
- **Metadata**: file names, sizes, and upload times are visible to
  anyone who can read `/data` or the audit log.

## Deployment hardening checklist

1. Long, unique `ADMIN_PASSWORD`; stable random `SECRET_KEY`.
2. Keep the service on the LAN or behind a VPN; if you must expose
   it, put a reverse proxy with its own auth/rate-limiting in front.
3. Verify the certificate fingerprint on each new device, or
   install a CA-issued certificate.
4. Restrict `/data` permissions to the app user (uid 10001); on
   Proxmox unprivileged containers mind the uid mapping (see README).
5. Back up `/data` (uploads + `state.sqlite3` + certs) with your
   normal backup tooling; test a restore.
6. Keep the host/container updated; re-run `lxc/install.sh` or
   rebuild the Docker image to update the app.
7. Change the initial password on the admin page; the initial
   password file is deleted automatically.

## Reporting issues

Open an issue on the GitHub repository:
<https://github.com/AA-2109/SafeRemoteBackup/issues>. For anything
sensitive, avoid posting real passwords, secret keys, certificate
keys, or unredacted logs. The 2026-12-12 bug hunt and its fixes are
documented in `../REPORT.md` and `../BUGS.md`.
