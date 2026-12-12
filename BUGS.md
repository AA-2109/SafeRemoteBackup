# SafeRemoteBackup — bug hunt report

> **Status: historical record (2026-12-12).** The 22 findings below
> were all fixed and pushed to `main`; the app has since gained
> browse/download/delete, SHA-256 deduplication, chunked uploads,
> SQLite-backed state, a 434-test pyramid, and an LXC install
> package. Test counts, file locations, and "not pushed" statements
> below describe the fix round as it happened. For current
> behaviour see `README.md`, `docs/ARCHITECTURE.md`, and
> `docs/SECURITY.md`. Explanatory companion: `REPORT.md`.

Repository: `AA-2109/SafeRemoteBackup` (at hunt time: read-only;
nothing was pushed, no issues/PRs opened, app code not modified).

## Fixes (2026-12-12) — all 22 fixed, suite green

User ordered: "Fix everything (all 22) in one go" (local copy first;
pushed to `main` later the same day). **Final result: 54 tests run, 54 passed** — the 41
original tests (4 controls + 37 bug tests, assertions kept at least
as strong) plus 13 new tests in `tests/test_fixes_extra.py`. Suite
run twice with identical results. Explanatory report: `REPORT.md`.

| Bug | Fix (one line) | Proving test(s) |
|---|---|---|
| C1 | `login_required` decorator on `/`, `/upload`, `/admin`, `/logout` | `test_upload_without_login_rejected` |
| C2 | Uploads moved out of `static/` (`UPLOAD_DIR`, default `app/uploads`, Docker `/data/uploads`); log next to the tree, not in it; no download route | `test_uploaded_file_not_publicly_downloadable`, `test_upload_log_not_public`, `test_uploaded_html_not_served_same_origin` |
| C3 | Server-side per-IP failure tracking; 5 failures → 15-min lockout (429), reset on success | `test_bruteforce_lockout_survives_cookie_drop`, `test_lockout_blocks_even_correct_password` |
| C4 | `ADMIN_PASSWORD` from env, no default, refuse to start if unset/<12 chars; `.gitignore` + `.dockerignore` added | `test_no_default_password_in_repo`, `test_default_password_does_not_authenticate`, `test_secrets_excluded_from_image_and_git`, `test_app_refuses_to_start_without_admin_password`, `test_ignore_files_cover_secrets` |
| H1 | `/admin` behind login; QR generated in memory as data URI, no `static/qrcode.png` | `test_admin_requires_login` |
| H2 | `MAX_CONTENT_LENGTH` 16 MiB default (`MAX_UPLOAD_MB`), max 20 files/request, optional total quota (`UPLOAD_QUOTA_MB`) | `test_upload_size_limit_enforced`, `test_upload_count_limit`, `test_upload_quota_enforced` |
| H3 | Permanent session, 30-min inactivity (server-side last-seen + cookie lifetime), logout deletes server session, `Secure; HttpOnly; SameSite=Lax` | `test_session_expires_after_30min`, `test_old_cookie_rejected_after_logout`, `test_session_cookie_flags_secure_httponly_samesite` |
| H4 | Cert generated only if missing, never overwritten, SAN `IP:$HOST_IP,DNS:localhost`, key chmod 600, fingerprint printed | `test_cert_not_regenerated_on_restart`, `test_cert_has_san_for_host_ip` (script-level) |
| H5 | Temp file + fsync + atomic `os.link` name claim; collisions get `_1` suffix, both kept; rollback on later failure | `test_upload_does_not_overwrite_existing`, `test_failed_upload_preserves_existing_file`, `test_both_versions_kept_on_name_collision` |
| M1 | Manual CSRF token on every POST (login/upload/logout), logout POST-only, SameSite=Lax | `test_upload_without_csrf_token_rejected`, `test_logout_requires_post`, `test_login_without_csrf_token_rejected`, `test_logout_without_csrf_token_rejected` |
| M2 | Empty-after-sanitize rejected per file; per-file try/except, 207/400 summary with uploaded/failed lists | `test_upload_symbol_only_filename_no_500`, `test_partial_batch_failure_reported_per_file` |
| M3 | Case-insensitive routing, multi-part suffixes first, `tar.bz2` added | `test_uppercase_extension_routed`, `test_tar_gz_routed_to_archives`, `test_tar_bz2_and_no_extension_routing` |
| M4 | `utils` no longer imports `app`; TLS only in server entry point; folders created at startup; paths from settings/env | `test_app_importable_without_certs` |
| M5 | Multi-stage Dockerfile, non-root `appuser` (uid 10001), no build tools in runtime, openssl explicit, healthcheck; compose `read_only`/`cap_drop: ALL`/`no-new-privileges`/tmpfs/restart | `test_dockerfile_runs_as_nonroot`, `test_compose_hardening` (static only) |
| M6 | All deps pinned `==` incl. gunicorn, bcrypt, Pillow; >72-byte passwords rejected | `test_dependencies_pinned`, `test_long_password_rejected_not_500` |
| M7 | `HOST_IP`/`APP_PORT` for QR URL, `CONTAINER_PORT` for bind; fallback to request host, no `None` | `test_qr_url_uses_configured_host_and_port`, `test_admin_page_without_host_ip_not_broken` |
| M8 | gunicorn (1 worker × 4 threads, TLS ciphers) via `exec`, `set -euo pipefail`, openssl installed in image | `test_start_script_execs_and_fails_fast`, `test_no_flask_dev_server` (static only) |
| L1 | Flash messages + per-file results rendered; YouTube iframe removed; authenticated `/login` redirects to `/` | `test_upload_success_message_visible`, `test_login_redirects_when_authenticated` |
| L2 | SHA-256 log, thread lock, fsync, ISO-8601 UTC timestamps | `test_upload_log_uses_strong_hash` |
| L3 | README rewritten to match code (clone URL, env setup, 5 attempts/15 min, 30-min inactivity, QR = upload URL); MIT `LICENSE` added | `test_license_file_exists`, `test_no_default_password_anywhere_in_app_or_docs` |
| L4 | `SECRET_KEY` from env, refuse to start if unset/<16 chars, stable across restarts | `test_secret_key_persistent_across_restarts` |
| L5 | `request.form.get`, password length cap, `create_folders` base fix, duplicate `aac` removed, debug `print` removed, security headers incl. CSP | `test_login_missing_password_field`, `test_security_headers_present`, `test_csp_header_present` |

Test changes (interface changes only; no assertion weakened):
- `conftest.py`: env-var password/secret (C4/L4), uploads outside
  `static/` (C2), CSRF tokens fetched like a browser (M1),
  session/lockout state cleared between tests for isolation.
- Brute-force, missing-field, M7 admin and old-cookie tests now send
  CSRF tokens / log in first (M1/H1); assertions unchanged.
- H4 tests execute the real `starting_script.sh` with stubbed
  gunicorn instead of extracting the openssl line (the old proxy
  cannot pass a guarded script; the new check is stronger and also
  asserts the SAN contains the host IP).
- H5 failed-upload test expects the M2 per-file report (207/400 +
  filename in body) instead of a bare 500, and additionally asserts
  the rolled-back replacement is not left on disk.
- L2 test reads the log at its new location next to the upload tree;
  L4 test asserts the secret equals the `SECRET_KEY` env value;
  M7 tests no longer generate certs (import needs none, M4).

Deviations from suggested fixes: no authenticated download route was
added for C2 (the app never had a download UI; uploads are simply not
web-accessible — retrieve from the folder). No literal denylist for
the old default password in code (would re-commit the string); the
env-only requirement removes it. Quota (H2) is opt-in via
`UPLOAD_QUOTA_MB` (default off; request/file-count limits always on).
Base image pinned to `python:3.11-slim-bookworm` tag, not by digest
(digest could not be verified without Docker/network registry access).
Session/lockout state is in-memory, so gunicorn runs 1 worker.

Still unverifiable here: Docker build/runtime (M5, M8, H4 container
restart, C4 image layers), TLS handshake/cipher negotiation, and
real-browser cookie/XSS behaviour (no Docker/browser in this VM).

---

## Verification (2026-12-12) — bugs proven by tests

The user explicitly approved executing the code ("Yes, run the code and
prove the bugs with tests"). The reproduction suite in `tests/` was then
created and run. Each bug test asserts the **secure/correct** behaviour,
so a **failing test proves the bug**. Four sanity controls (index
redirect, wrong password rejected, login works, lowercase `.jpg` routed
to `photos/`) pass, showing the harness runs the real app correctly.

**Result: 41 tests run — 4 passed (controls), 37 failed (every bug test
failed for exactly the bug behaviour described below). No finding was
disproven.**

Environment: Python 3.12.3, Flask 3.1.3, Werkzeug 3.1.9,
Flask-Bcrypt 1.0.1, bcrypt 5.1.0, qrcode 8.2, pytest 9.2.0, in
`.venv/`. **No Docker in this VM** (not installed, per instructions), so
container-runtime checks remain unverified. Harness notes (app code
unmodified, verified byte-identical to the clone): tests run against a
temp copy of `app/` with a throwaway cert in the CWD (needed because of
M4) and `path_to_upload` relocated to `<tempapp>/static/uploads` —
the same layout relative to Flask's static folder as production's
`/app/static/uploads` under WORKDIR `/app`, which is what C2 is about.
Run with: `.venv/bin/python -m pytest tests/ -v`

| Bug | Status | Proving test(s) / observed behaviour |
|---|---|---|
| C1 | **Proven** | `test_upload_without_login_rejected` — unauthenticated POST wrote `documents/secret.txt` + log |
| C2 | **Proven** | `test_uploaded_file_not_publicly_downloadable` (anon GET 200), `test_upload_log_not_public` (200), `test_uploaded_html_not_served_same_origin` (200, `text/html`) |
| C3 | **Proven** | `test_bruteforce_lockout_survives_cookie_drop` — 10 wrong passwords, fresh cookies, never locked |
| C4 | **Proven** | `test_no_default_password_in_repo`, `test_default_password_does_not_authenticate` (published default logs in), `test_secrets_excluded_from_image_and_git` (no `.gitignore`/`.dockerignore`). Image-layer baking not runtime-tested (no Docker); `COPY app/ /app/` is static evidence |
| H1 | **Proven** | `test_admin_requires_login` — `/admin` HTTP 200 unauthenticated. QR-file race not tested |
| H2 | **Proven** | `test_upload_size_limit_enforced` — 20 MiB upload accepted, `MAX_CONTENT_LENGTH=None`. Count/quota not separately tested |
| H3 | **Proven** | `test_session_expires_after_30min` (`permanent=False`, no cookie expiry), `test_old_cookie_rejected_after_logout` (replayed cookie still 200), `test_session_cookie_flags_secure_httponly_samesite` (Secure+SameSite missing, HttpOnly present as expected) |
| H4 | **Proven (script level)** | `test_cert_not_regenerated_on_restart`, `test_cert_has_san_for_host_ip` — the exact openssl command from `starting_script.sh` was executed over a sentinel cert: overwritten, no SAN. Container restart itself not tested (no Docker) |
| H5 | **Proven** | `test_upload_does_not_overwrite_existing` (original replaced), `test_failed_upload_preserves_existing_file` (failure after write left replacement, original destroyed). Concurrent-upload interleave not tested |
| M1 | **Proven** | `test_upload_without_csrf_token_rejected` (accepted), `test_logout_requires_post` (GET logout works) |
| M2 | **Proven** | `test_upload_symbol_only_filename_no_500` (HTTP 500), `test_partial_batch_failure_reported_per_file` (HTTP 500) |
| M3 | **Proven** | `test_uppercase_extension_routed` (`PHOTO.JPG` → unknown), `test_tar_gz_routed_to_archives` (`archive.tar.gz` → unknown) |
| M4 | **Proven** | `test_app_importable_without_certs` — subprocess import crashes `FileNotFoundError: cert.pem`. Double-execution under `__main__` not tested |
| M5 | Static only | `test_dockerfile_runs_as_nonroot` (no `USER`), `test_compose_hardening` (no read_only/cap_drop/security_opt). Runtime user/caps unverified (no Docker) |
| M6 | **Proven (static)** | `test_dependencies_pinned` — all 4 requirements unpinned. Actual breakage/supply-chain impact not demonstrated |
| M7 | **Proven** | `test_qr_url_uses_configured_host_and_port` (URL stays `:5000` with `APP_PORT=8443`), `test_admin_page_without_host_ip_not_broken` (`https://None:5000/`) |
| M8 | Static only | `test_start_script_execs_and_fails_fast` (no `exec`, no `set -e`), `test_no_flask_dev_server` (`app.run` present). `docker stop` behaviour and whether `openssl` exists in `python:3.11-slim` remain **unverified** (no Docker) |
| L1 | **Proven** | `test_upload_success_message_visible` — flash never rendered. Iframe/login-while-authenticated parts static only |
| L2 | Partly proven | `test_upload_log_uses_strong_hash` — 32-hex MD5 digest in log. Locking/fsync not tested |
| L3 | Partly proven | `test_license_file_exists` (no LICENSE); "5 attempts"/"30-min timeout" claims disproven by C3/H3 tests; clone-URL mismatch static |
| L4 | **Proven** | `test_secret_key_persistent_across_restarts` — secret differs between two imports |
| L5 | Partly proven | `test_login_missing_password_field` (bare 400), `test_security_headers_present` (HSTS/nosniff/frame headers missing); `print(HOST_IP)` observed in M7 subprocess output; remaining nits static |

Still unverifiable in this environment: Docker image build/runtime
(M5, M8, H4 restart, C4 image layers), TLS handshake/cipher behaviour,
real-browser cookie/XSS execution (serving `text/html` from the app
origin is proven; script execution in a browser is not), `openssl`
presence in `python:3.11-slim`, DoS thresholds beyond the 20 MiB probe,
and whether any deployed instance changed the default password.

The original static-analysis report follows unchanged; its
"Execution blocked" section is superseded by the approval above.

## ⚠️ Execution blocked — read this first

The cloned repository content **failed an execution-risk check** in this
environment. Per the resulting security notice, the code must not be run,
imported, installed, built, tested, copied into the workspace, or processed
with git/package-manager commands without explicit user approval, because
processing it can run code.

Therefore this report is **static analysis only**: every file was read as
plain text (README, Dockerfile, docker-compose.yaml, requirements.txt,
app/app.py, app/settings.py, app/utils.py, app/starting_script.sh, all
templates and CSS). **No reproduction test was executed** (0 run), contrary
to the original proof requirement. Each bug below is labelled
`code-evident (not executed)` and gives the exact test that should be run
once the user approves executing the code. Treat severity as assessed from
the code, not from a live exploit.

Counts: **4 critical, 5 high, 8 medium, 5 low** (22 findings, some grouped).

---

## Critical

### C1. `/upload` has no authentication at all
- **Location:** `app/app.py:95-123` (`upload_file`)
- **Status:** code-evident (not executed)
- **Description:** `index()` checks `session['authenticated']`, but
  `upload_file()` never does. Anyone who can reach the port can POST files
  with no password, no session.
- **Impact:** unauthenticated arbitrary file upload into the backup store;
  combined with C2/H2 this is unauthenticated write + public read + disk-fill.
- **Proposed test:** `test_upload_without_login_rejected` — fresh test
  client, POST a file to `/upload`, assert 401/302 and no file on disk.
  (Expected to FAIL today: file is written.)
- **Suggested fix:** require authentication on every non-login route
  (decorator / `before_request`), return 401 for unauthenticated POSTs.

### C2. Uploads (and the upload log) are publicly downloadable via `/static/`
- **Location:** `app/settings.py:19` (`path_to_upload = '/app/static/uploads'`),
  `app/app.py:22` (default Flask static route), `app/utils.py:30-33`
  (log at `<uploads>/upload_log.log`), `docker-compose.yaml:10`
- **Status:** code-evident (not executed)
- **Description:** uploads live **inside Flask's static directory**, so
  `GET /static/uploads/photos/<name>` is served with no auth. The log
  `/static/uploads/upload_log.log` lists every uploaded path, timestamp and
  MD5, which helps an attacker enumerate filenames. Uploaded `.html`/`.svg`
  files are also served from the app origin → stored XSS in the admin's
  browser (can then issue authenticated requests; cookie is HttpOnly by
  Flask default, so direct cookie theft is mitigated, request forgery is not).
- **Impact:** confidentiality of all backups is void for anyone who knows or
  guesses a filename (log file removes the guessing); stored XSS.
- **Proposed tests:** `test_uploaded_file_not_publicly_downloadable`,
  `test_upload_log_not_public`, `test_uploaded_html_not_served_same_origin`.
- **Suggested fix:** store uploads **outside** `static/` (e.g. `/data/uploads`),
  serve downloads only through an authenticated route with
  `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`;
  move the log out of the upload tree.

### C3. Brute-force lockout is trivially bypassed (counter lives in the client cookie)
- **Location:** `app/app.py:49-63`
- **Status:** code-evident (not executed)
- **Description:** `failed_login_counter` is stored in the Flask session
  cookie. An attacker simply drops the cookie (or uses a fresh client) for
  every attempt, so the counter is always 0 and guessing is unlimited.
  There is no per-IP or server-side state, no delay, no lockout timeout.
  Secondary issues: threshold is `> 3` (blocks on the 5th request after 4
  failures; README claims 5 attempts), the counter is never reset on
  success, and once tripped it blocks even the correct password for that
  session forever.
- **Impact:** the advertised brute-force protection does not exist; the only
  barrier is bcrypt cost per guess.
- **Proposed test:** `test_bruteforce_lockout_survives_cookie_drop` — 10
  wrong-password POSTs, each with a fresh client/no cookies, assert the
  server eventually refuses/locks. (Expected to FAIL today.)
- **Suggested fix:** server-side attempt tracking keyed by IP (and global),
  exponential backoff/lockout window, reset on success.

### C4. Known default admin password committed in the repo and baked into the image
- **Location:** `app/settings.py:21` (`strong_password = "<old-default-password>"`),
  `Dockerfile:17` (`COPY app/ /app/`)
- **Status:** code-evident (not executed)
- **Description:** README tells the user to edit `settings.py`, but the
  shipped default is a published, known password; anyone who deploys
  unchanged (or whose edit is lost on rebuild) is wide open. The plaintext
  password also sits in the Docker image layers, so bcrypt hashing at
  startup (`app/app.py:25`) protects nothing against image/repo readers.
  There is no `.dockerignore`/`.gitignore`, so a locally edited
  `settings.py` (real password) and any local `cert.pem`/`key.pem` are
  copied into the image and can be committed by accident.
- **Impact:** full admin compromise for default deployments; secret leakage
  via image layers / accidental commits.
- **Proposed test:** `test_no_default_password_in_repo` (grep) +
  `test_app_refuses_to_start_with_default_password`.
- **Suggested fix:** read password/secret from environment or a mounted
  secret file, refuse to start if unset/default, add `.gitignore` +
  `.dockerignore` for `settings.py`, `cert.pem`, `key.pem`, uploads.

---

## High

### H1. `/admin` is unauthenticated and writes a file into `static/`
- **Location:** `app/app.py:68-92`
- **Status:** code-evident (not executed)
- **Description:** no session check. Anyone can open the admin page, learn
  `HOST_IP`, and trigger a write of `static/qrcode.png` (relative path —
  depends on CWD). Concurrent requests race on the same file. The QR code
  itself only encodes `https://<HOST_IP>:5000/` — no credentials leak —
  but the route should not be public.
- **Proposed test:** `test_admin_requires_login`.
- **Suggested fix:** same auth guard as C1; generate QR in memory
  (`send_file(BytesIO)`) instead of writing to `static/`.

### H2. No upload size / count / quota limits → disk-fill DoS
- **Location:** `app/app.py:95-123` (no `MAX_CONTENT_LENGTH` anywhere)
- **Status:** code-evident (not executed)
- **Description:** unlimited file size and file count, chunked writing
  (memory is fine, disk is not). Combined with C1 this is an
  unauthenticated disk-exhaustion attack against the backup volume.
- **Proposed test:** `test_upload_size_limit_enforced`.
- **Suggested fix:** `app.config['MAX_CONTENT_LENGTH']`, per-file and total
  quotas, reject with 413, check free space before writing.

### H3. Session timeout not enforced; logout does not invalidate the cookie
- **Location:** `app/app.py:26` (`PERMANENT_SESSION_LIFETIME` set but
  `session.permanent` never set to `True`), `app/app.py:58`,
  `app/app.py:126-129` (logout only pops one key),
  no `SESSION_COOKIE_SECURE`/`SAMESITE` config anywhere
- **Status:** code-evident (not executed)
- **Description:** the advertised "30 minutes inactivity" timeout does not
  apply because the session is never marked permanent. Logout only edits
  the cookie the browser presents next; a previously captured cookie still
  contains `authenticated=True` and remains valid (stateless signed cookie,
  no server-side revocation). Cookie flags rely on Flask defaults
  (HttpOnly on, **Secure off**, SameSite unset) despite HTTPS-only serving.
- **Proposed tests:** `test_session_expires_after_30min`,
  `test_old_cookie_rejected_after_logout`,
  `test_session_cookie_flags_secure_httponly_samesite`.
- **Suggested fix:** `session.permanent = True` on login (or server-side
  sessions), clear the whole session on logout + rotate secret/session id,
  set `SESSION_COOKIE_SECURE=True`, `SAMESITE='Lax'` (or Strict).

### H4. TLS identity is broken by design: self-signed cert regenerated every start, CN=localhost, no SAN
- **Location:** `app/starting_script.sh:5-10`, `app/app.py:36`
  (relative `cert.pem`/`key.pem`), `app/app.py:29-35` (TLS 1.2–1.3,
  ECDHE ciphers — that part is fine)
- **Status:** code-evident (not executed)
- **Description:** every container start overwrites `cert.pem`/`key.pem`
  with a fresh self-signed RSA-4096 cert for `CN=localhost` (no SAN for the
  host IP the QR code points to). Browsers/phones will always warn, users
  are trained to click through, fingerprint pinning/TOFU is impossible, and
  a user-supplied real certificate (README: "Store cert.pem and key.pem
  securely") is silently clobbered on restart. Private key is unencrypted
  (`-nodes`) and the process runs as root (see M5). No HSTS header.
- **Proposed tests:** `test_cert_not_regenerated_on_restart` (integration),
  `test_cert_has_san_for_host_ip`.
- **Suggested fix:** generate once into a persistent volume only if missing,
  include SANs (IP + hostname), never overwrite an existing cert, document
  fingerprint verification; add HSTS.

### H5. Silent overwrite / destruction of existing backups
- **Location:** `app/app.py:108-115` (`open(filepath, 'wb')`)
- **Status:** code-evident (not executed)
- **Description:** uploading a file whose sanitized name already exists in
  the target folder truncates and replaces the old backup with no warning,
  no versioning, no `O_EXCL`. If the upload then fails mid-stream, the old
  file is already destroyed. Two concurrent uploads of the same name
  interleave/truncate each other; the log hash may not match either.
  Sanitization collisions make this easy to hit accidentally
  (e.g. `my photo.jpg` vs `my_photo.jpg`, unicode-stripped names).
- **Proposed tests:** `test_upload_does_not_overwrite_existing`,
  `test_failed_upload_preserves_existing_file`.
- **Suggested fix:** write to a temp file in the same directory, fsync,
  then rename; on name collision keep both (timestamp suffix) or reject
  with 409 — never truncate in place.

---

## Medium

### M1. No CSRF protection (login, upload, GET logout)
- **Location:** `app/templates/login.html:13`, `app/templates/upload.html:14,21`,
  `app/app.py:54,95,126`
- **Status:** code-evident (not executed)
- **Description:** no CSRF token on any form; logout is a GET. Modern
  browsers' default Lax handling mitigates cross-site POST cookies, but
  SameSite is not set explicitly and GET logout is trivially forgeable
  (`<img src="https://host:5000/logout">`).
- **Proposed test:** `test_upload_without_csrf_token_rejected`.
- **Suggested fix:** CSRF tokens (Flask-WTF or manual), logout via POST,
  explicit `SESSION_COOKIE_SAMESITE`.

### M2. Empty-after-sanitization filename crashes the upload (500)
- **Location:** `app/app.py:106-112`, `app/utils.py:8-12`
- **Status:** code-evident (not executed)
- **Description:** only `filename == ''` is skipped *before*
  `secure_filename`. A name that sanitizes to empty (e.g. `...`, symbols
  only) yields `filepath = <folder>/` and `open(..., 'wb')` raises
  `IsADirectoryError` → 500 for the whole batch (earlier files already
  saved, no rollback, no per-file error reporting). Same partial-failure
  shape if hashing/logging fails after a file is saved
  (`app/utils.py:30-33`): client sees 500, file is on disk, retry overwrites.
- **Proposed tests:** `test_upload_symbol_only_filename_no_500`,
  `test_partial_batch_failure_reported_per_file`.
- **Suggested fix:** validate sanitized name non-empty, per-file try/except
  with a result list, return 207-style summary instead of bare 500.

### M3. Extension routing is case-sensitive and `tar.gz`/`tar.bz` can never match
- **Location:** `app/utils.py:8-12` (`filename.split(".")[-1]`),
  `app/settings.py:7-15`
- **Status:** code-evident (not executed)
- **Description:** `PHOTO.JPG` → `unknown_format_files` (no `.lower()`).
  `archive.tar.gz` → extension `gz`, so the configured `tar.gz`/`tar.bz`
  entries are dead config. No-extension and dotfiles fall through to
  unknown (acceptable, but undocumented).
- **Proposed tests:** `test_uppercase_extension_routed`,
  `test_tar_gz_routed_to_archives`.
- **Suggested fix:** lower-case the suffix; check multi-part suffixes
  (`.tar.gz`, `.tar.bz2`) before single-part.

### M4. Circular import + import-time TLS load makes the app fragile / untestable
- **Location:** `app/app.py:3` (`import utils`), `app/utils.py:2`
  (`import app`), `app/app.py:29-36` (cert loaded at import),
  `app/app.py:132-134` (folders created only under `__main__`)
- **Status:** code-evident (not executed)
- **Description:** running `python3 app.py` executes the module twice
  (once as `app` via `utils`, once as `__main__`), including bcrypt hashing
  and `load_cert_chain`. Importing the app (tests, WSGI server) crashes
  unless `cert.pem`/`key.pem` exist in the **current working directory**
  (relative paths), and folder creation never runs outside `__main__`.
- **Proposed test:** `test_app_importable_without_certs` (expected to FAIL).
- **Suggested fix:** remove the `utils → app` import (pass config in),
  build the TLS context in `main()` only, resolve paths relative to the
  app directory, create folders at startup regardless of entry point.

### M5. Docker: runs as root, build tools in runtime image, no hardening
- **Location:** `Dockerfile:2,5-11,17,24,30`, `docker-compose.yaml:1-10`
- **Status:** code-evident (not executed)
- **Description:** no `USER` (root in container, uploads written as root
  into the host volume), `gcc`/`python3-dev`/`*-dev` packages remain in
  the runtime image, base image and apt packages unpinned, no
  `read_only`/`cap_drop`/`security_opt`, no healthcheck/restart policy,
  port published on all interfaces. `chmod -R 755` on uploads is moot
  under root + volume mount.
- **Proposed test:** static checks (hadolint-style) + `docker inspect`
  user/caps in an integration test.
- **Suggested fix:** multi-stage build, non-root user owning the upload
  volume, pin base image by digest, drop capabilities, read-only rootfs
  with explicit writable mounts.

### M6. Dependencies completely unpinned
- **Location:** `requirements.txt:1-4` (`Flask`, `flask-bcrypt`,
  `qrcode[pil]`, `werkzeug` — no versions, no hashes)
- **Status:** code-evident (not executed)
- **Description:** every build resolves whatever is current: silent
  breakage (e.g. bcrypt >72-byte password behaviour changes across
  versions — login passwords are unbounded, `app/app.py:55`) and
  supply-chain exposure. `qrcode[pil]` also duplicates the apt
  `python3-pillow` in the Dockerfile.
- **Proposed test:** CI build reproducibility check / `pip-audit` in CI.
- **Suggested fix:** pin exact versions (ideally with hashes), update
  deliberately.

### M7. HOST_IP / port configuration does not match reality (QR code broken by default)
- **Location:** `app/app.py:19,73,134`, `app/templates/admin.html:14`,
  `docker-compose.yaml:6,8`
- **Status:** code-evident (not executed)
- **Description:** port `5000` is hardcoded in `app.run`, the QR URL and
  the template, while compose exposes `${APP_PORT}:${CONTAINER_PORT}` —
  changing `CONTAINER_PORT` breaks the mapping (app still listens on
  5000), changing `APP_PORT` makes the QR code point at the wrong port.
  `HOST_IP` defaults to `127.0.0.1` in compose (QR sends the phone to
  itself) and to `None` without compose (`https://None:5000/`).
- **Proposed test:** `test_qr_url_uses_configured_host_and_port`.
- **Suggested fix:** single source of truth for host/port from env, validate
  `HOST_IP` at startup, build QR from the same values the server binds.

### M8. Flask development server in production; shell script as PID 1
- **Location:** `app/app.py:134`, `app/starting_script.sh:1-16`,
  `Dockerfile:30`
- **Status:** code-evident (not executed); `openssl` availability in the
  slim image is a **suspicion** (not verified — could not run the image)
- **Description:** Werkzeug dev server serves the app (not hardened, no
  request limits/timeouts configured). `bash starting_script.sh` is PID 1
  and `python3 app.py` is a child — `docker stop` signals may not reach
  Python (no `exec`). The script has no `set -e`: if `openssl` is absent
  from `python:3.11-slim` (it is not installed explicitly in the
  Dockerfile), cert generation fails silently and the app then crashes in
  `load_cert_chain` with a confusing error.
- **Proposed tests:** integration: `docker compose up` → HTTPS GET /login;
  `docker stop` graceful-shutdown timing.
- **Suggested fix:** real WSGI server (waitress/gunicorn) or at least
  `exec python3 app.py`, `set -euo pipefail`, install `openssl`
  explicitly if the script needs it.

---

## Low

### L1. Flash message is set but never rendered; minor UX dead ends
- **Location:** `app/app.py:122`, `app/templates/upload.html` (no
  `get_flashed_messages`), `app/templates/frig-off.html` (`error` unused,
  loads an external YouTube iframe on the lockout page),
  `app/app.py:47-65` (login form shown even when already authenticated)
- **Proposed test:** `test_upload_success_message_visible`.
- **Fix:** render flashed messages; drop the external iframe (privacy/
  offline); redirect authenticated users away from `/login`.

### L2. MD5 upload log, no locking, no fsync
- **Location:** `app/settings.py:20`, `app/utils.py:22-33`
- **Description:** MD5 is not an integrity guarantee; concurrent appends
  can interleave; no `fsync` on uploaded files or the log, so a crash can
  leave a "successful" backup truncated. (Log exposure itself is C2.)
- **Fix:** SHA-256, append with locking, fsync file + directory.

### L3. README claims that do not match the code
- **Location:** `README.md` vs `app/app.py`
- **Description:** "5 attempts before locking" (code: 4 failures, and
  bypassable — C3); "session timeout after 30 minutes of inactivity"
  (not enforced — H3); clone URL points to `Obluchatel/SafeRemoteBackup`
  (repo under review is `AA-2109/saferemoteBackup`); "MIT License, see
  LICENSE" but no LICENSE file in the repo; QR described as "accessing
  the admin portal" (it encodes the root URL).
- **Fix:** align docs with behaviour after fixing C3/H3.

### L4. Secret key rotates every restart (all sessions die), multi-instance unsafe
- **Location:** `app/settings.py:22` (`strong_secret = os.urandom(24)`)
- **Description:** entropy is fine, but every restart invalidates all
  sessions and two replicas would reject each other's cookies. Acceptable
  for a single home instance; surprising otherwise.
- **Fix:** load secret from env/secret file; document the restart behaviour.

### L5. Misc correctness nits
- `app/app.py:55`: `request.form['password']` → bare 400 if the field is
  missing; unbounded password length into bcrypt (see M6).
- `app/utils.py:15-19`: `create_folders` ignores its `base_directory`
  argument for the root folder (uses `app.UPLOAD_FOLDER`).
- `app/settings.py:13`: duplicate `aac` in music set (harmless).
- `app/app.py:70`: `print(HOST_IP)` debug output in production.
- No security headers anywhere (HSTS, nosniff, frame-ancestors, CSP).
- **Proposed tests:** `test_login_missing_password_field`,
  `test_security_headers_present`.

---

## What could not be verified

- **Everything dynamic** (see the execution block at the top): no test was
  run, the Flask app was never started, no request was sent. All findings
  are static, code-evident readings.
- TLS handshake/cipher behaviour, Docker image build, whether `openssl`
  exists in `python:3.11-slim`, real browser cookie handling, and
  performance/DoS thresholds.
- Whether the deployed instance (if any) changed the default password —
  the repo default is known either way (C4).

## Recommended order of fixes (not applied)

1. C1 + H1: auth guard on `/upload` and `/admin`.
2. C2: move uploads + log out of `static/`.
3. C4 + C3: no default password; server-side brute-force protection.
4. H2 + H5: size limits; no-overwrite atomic writes.
5. H3 + M1: session flags/timeout/logout invalidation; CSRF.
6. H4 + M7 + M8: persistent cert with SAN; host/port single source of
   truth; production server + `exec`.
7. The rest.
