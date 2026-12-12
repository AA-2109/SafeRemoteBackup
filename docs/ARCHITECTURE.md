# SafeRemoteBackup — architecture

A single Flask application, served by gunicorn over HTTPS, with all
persistent state in one data directory. No external services, no
database server, no JavaScript framework.

```
phone / browser
      │  HTTPS (self-signed cert, fingerprint pinned by the user)
      ▼
gunicorn (2 workers × 4 threads, TLS termination)
      │
      ▼
Flask app (create_app factory)
  routes.py ── auth.py (sessions, lockout, CSRF, headers)
      │    └─ files.py (browse / download / delete)
      │    └─ uploads.py (atomic store, dedup, chunk assembly)
      ▼
state.py ── SQLite (WAL): sessions, login_failures, lockouts,
      │                      files (dedup index), chunk_uploads/parts
      ▼
/data/  uploads/<category>/…  state.sqlite3  upload_log.log
        chunk-uploads/        certs/
```

## Modules

| Module | Responsibility |
|---|---|
| `app/app.py` | `create_app()` factory: config validation, folder/DB/index setup, chunk sweep, route registration. Module-level lazy WSGI proxy so `gunicorn app:app` works without import-time side effects. `main()` execs `starting_script.sh`. |
| `app/settings.py` | Environment configuration (`AppConfig.from_env`), folder routing table (`folders_dict`). Importing it only reads config. |
| `app/auth.py` | Secret/password validation and verification, server-side session checks, `login_required`, CSRF token injection/checking, security headers, QR public-URL building, cert fingerprint. |
| `app/routes.py` | HTTP surface: `/`, `/login`, `/logout`, `/admin`, `/admin/change-password`, `/files`, `/files/download/<path>`, `/files/delete`, `/upload`, `/upload/chunked/{init,<id>/chunk/<n>,<id>/complete,<id>/abort}`. |
| `app/uploads.py` | Storage engine: temp-file write + fsync, atomic no-overwrite name claim, SHA-256 dedup finalize path, quota check, chunked-upload lifecycle, index sync with the tree. |
| `app/files.py` | Browse listing, strict download/delete path resolution inside the upload tree. |
| `app/state.py` | SQLite wrapper; one fresh connection per operation, WAL mode, safe across workers/threads without lock management. |
| `app/utils.py` | Extension→folder routing, SHA-256 hashing, append-only upload log with size rotation. |
| `app/starting_script.sh` | Single source of server config: generate TLS cert if missing (never overwrite), print fingerprint, `exec` gunicorn. Used by Docker and LXC alike. |

Templates are Jinja (`base.html` + per-page); static assets are one
stylesheet and vanilla JS (`upload.js` chunked uploader, `app.js`).

## Request flows

**Login / lockout.** `POST /login` checks the per-IP lockout table
first (locked → 429 lockout page, even for the correct password).
The candidate password is length-checked (bcrypt's 72-byte limit —
longer input is rejected, never truncated) and verified against the
effective bcrypt hash: the `admin_password` row if the password was
changed in the UI, else the hash computed at startup from the
`ADMIN_PASSWORD` bootstrap password. The lookup is per request, so a
change takes effect in every worker without a restart. Failure is
recorded in `login_failures`; 5 failures within the window set
`lockouts.locked_until = now + 15 min`. Success clears the IP's
failure state, rotates the session, and creates a server-side session
row (`sessions.sid`, `last_seen`). Every authenticated request
touches `last_seen`; 30 minutes of inactivity expires the session.
Logout deletes the session row, so a captured cookie dies with it.
All state is in SQLite, so lockouts and sessions survive restarts
and are shared between workers.

**Password change / reset.** `POST /admin/change-password` (login +
CSRF) verifies the current password against the effective hash —
wrong-current attempts record login failures and share the lockout —
validates the new password (12–72 bytes, confirmation, differs from
current), stores its bcrypt hash in `admin_password`, deletes every
other session, and logs the event. Startup (`create_app`) reads the
stored hash before validating secrets: with a stored hash,
`ADMIN_PASSWORD` may be absent/weak; with neither, startup refuses.
`RESET_ADMIN_PASSWORD=1` is the recovery path: after validating the
bootstrap password it clears the stored hash, all sessions, and all
lockouts, so the environment password applies again.

**Simple upload.** `POST /upload` (multipart, CSRF, login required,
≤ `MAX_UPLOAD_FILES` files, request capped by
`MAX_CONTENT_LENGTH = MAX_UPLOAD_MB`). Each file is sanitized
(`secure_filename`), routed by extension, and pushed through the
finalize path below. Per-file results: full success redirects with
flash messages; partial success returns 207 with uploaded/duplicate/
failed lists; quota-only failure returns 413.

**Chunked upload.** The browser uploader slices each file into
`CHUNK_SIZE_MB` chunks:
`POST /upload/chunked/init` (filename + declared size; oversize is a
clean JSON 413 before any data moves) →
`POST /upload/chunked/<id>/chunk/<n>` per chunk (session ownership,
index, and exact chunk size validated; parts recorded in
`chunk_parts`) →
`POST /upload/chunked/<id>/complete` assembles and finalizes, or
`…/abort` discards. Assemblies live under `CHUNK_DIR`; abandoned
ones are swept after `CHUNK_TTL_HOURS` (at startup and on init).

**Dedup finalize path** (shared by simple and chunked uploads):
write to temp file in the target folder → fsync → SHA-256 → index
lookup by hash (hit → discard temp, report "already backed up", no
quota consumed) → quota check against indexed total → atomic name
claim via `os.link` (collision → `_1`, `_2`, …; an existing backup
is never truncated) → insert index row (unique hash constraint
resolves cross-worker dedup races) → append audit-log line
(timestamp, path, hash) → fsync directory. Any failure rolls back
the stored file; a half-result is never left behind.

**Download / delete.** `/files/download/<rel_path>` resolves the
path strictly inside the upload tree (traversal, unknown category,
nested paths, and symlink escapes → 404) and serves it as
`application/octet-stream` with `Content-Disposition: attachment`,
so uploaded HTML/SVG can never render in the app's origin.
`POST /files/delete` (CSRF) removes the file and its index entry;
the audit log is append-only and keeps the historical line.

**Index sync.** At startup the index is reconciled with the tree:
existing files are hashed and indexed (first run after upgrade),
missing entries pruned, arrivals indexed, and if the canonical copy
of duplicated content was deleted externally, a surviving copy is
promoted. External changes are detected by size — a same-size
external replacement is not noticed until a later sync trigger.

## State model

One SQLite database (`STATE_DB`, WAL journal mode):

| Table | Contents |
|---|---|
| `sessions` | `sid` → `last_seen` (30-min inactivity expiry) |
| `login_failures` | per-IP failure timestamps (lockout window) |
| `lockouts` | per-IP `locked_until` |
| `files` | dedup index: `hash` (PK), `rel_path` (unique), `size`, `uploaded_at` |
| `chunk_uploads` / `chunk_parts` | in-progress chunked uploads and received parts |
| `admin_password` | single row: bcrypt hash of the UI-changed password (overrides `ADMIN_PASSWORD`) |

A fresh connection per operation keeps the store safe to share
between gunicorn workers and threads; WAL allows concurrent readers
with one writer, which matches the workload (writes are small and
infrequent relative to upload bandwidth).

## Storage layout

```
/data/                       (Docker volume / LXC data dir)
├── uploads/<category>/…     # the backups themselves
├── state.sqlite3            # SQLite state + dedup index
├── upload_log.log           # audit log, rotated (LOG_MAX_MB × LOG_BACKUPS)
├── chunk-uploads/           # transient chunk assemblies
└── certs/cert.pem, key.pem  # TLS (generated once or user-supplied)
```

Uploads live outside Flask's `static/` tree; the only way to read a
backup over HTTP is the authenticated download route. Backing up
`/data` backs up everything.

## Security boundaries

- **Network**: TLS terminated by gunicorn (ECDHE ciphers); the app
  itself speaks only HTTPS in deployment. Self-signed by default —
  trust is established by fingerprint comparison, not a CA.
- **Auth**: one shared password; every route except `/login`
  requires a server-side session; CSRF token on every POST;
  `Secure; HttpOnly; SameSite=Lax` cookies; security headers
  (HSTS, CSP, `X-Frame-Options: DENY`, `nosniff`, no-referrer).
- **Process**: non-root `appuser` (uid 10001); Docker adds read-only
  rootfs, `cap_drop: ALL`, `no-new-privileges`; LXC unit adds
  `ProtectSystem=strict` with writes only under `/data`.
- **Secrets**: `SECRET_KEY` from the environment, always validated
  at startup (≥16 chars); the password is the `ADMIN_PASSWORD`
  bootstrap (12–72 bytes) until changed in the UI, after which only
  its bcrypt hash in the state DB matters. Never committed, never
  logged. See [SECURITY.md](SECURITY.md) for the threat model.
