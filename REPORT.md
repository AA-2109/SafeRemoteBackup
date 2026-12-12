# SafeRemoteBackup — what was wrong, why it mattered, and how it was fixed

> **Status: historical record (2026-12-12).** This report documents
> the 22-bug hunt and fix round. Everything described as fixed here
> was subsequently pushed to `main`, and the app has since gained a
> browse/download/delete UI, SHA-256 deduplication, chunked uploads
> with progress, SQLite-backed state (sessions/lockouts/file index)
> with multi-worker gunicorn, a 434-test pyramid, and an LXC install
> package. For current behaviour see `README.md`,
> `docs/ARCHITECTURE.md`, and `docs/SECURITY.md`; statements below
> about test counts, file layout, and push status describe the app
> as it was during the fix round, not as it is now.

## Summary

SafeRemoteBackup is a small Flask app: you log in with one admin
password and upload files, which are sorted into folders by extension
on your server, over HTTPS, usually in Docker. It has four pages
(login, upload, admin/QR, lockout) and one job: be the safe place
your backups go.

The bug hunt found **22 issues (4 critical, 5 high, 8 medium,
5 low)**, and the uncomfortable headline is that the security was
mostly skin-deep. The login page checked the session, but the upload
endpoint behind it did not. The brute-force counter lived in a cookie
the attacker controls. The backups themselves sat inside Flask's
static folder, downloadable by anyone who could guess — or read from
the equally public upload log — a filename. And the shipped default
password was published in the repo. Any one of the four criticals was
enough to defeat the app's purpose; together they meant an
unauthenticated stranger could upload, download, and delete-by-
overwrite your backups, or simply log in.

All 22 were fixed in the local copy (and later pushed). The proof is the test suite:
each bug test asserts the secure behaviour, so before the fixes
**37 of 41 tests failed** (the 4 passes were sanity controls), and
after the fixes **54 of 54 pass** (the original 41 plus 13 new tests
for fixes the original suite didn't cover), run twice with identical
results. (At the time of writing nothing had been pushed;
the fixes were pushed to `main` later the same day.)

Below, per bug: what was wrong, a concrete scenario, the fix, and
the test that now proves it.

---

## Critical

### C1 — `/upload` had no authentication at all

**What was wrong.** `index()` checked `session['authenticated']`,
but `upload_file()` never did. The login wall protected the *page*,
not the *action*.

**Why it matters.** Anyone who can reach the port — anyone on your
LAN, or the whole internet if you port-forwarded it — could
`curl -F files=@anything https://your-server:5000/upload` with no
password and write arbitrary files into your backup store. Combined
with C2 (public downloads) and H2 (no size limit), that's
unauthenticated write + public read + disk-fill in one endpoint.

**Fix.** A `login_required` decorator now guards `/`, `/upload`,
`/admin`, and `/logout`. Unauthenticated requests redirect to login.

**Proof.** `test_upload_without_login_rejected` — an unauthenticated
POST writes nothing and redirects to `/login`. Before the fix it
wrote the file and a log entry.

### C2 — Uploads and the upload log were publicly downloadable

**What was wrong.** Uploads lived in `/app/static/uploads` — inside
Flask's static directory, which is served to anyone without auth.
The upload log (every path, timestamp, and hash) was in the same
place.

**Why it matters.** `GET /static/uploads/documents/tax-return.pdf`
needed no login; the only obstacle was guessing the filename, and
`GET /static/uploads/upload_log.log` removed even that by listing
every uploaded file. Worse, an uploaded `.html` file was served as
`text/html` from the app's own origin: if you (logged in) opened
that link, the attacker's script ran in your session's origin —
stored XSS, able to issue authenticated requests as you.

**Fix.** Uploads moved out of the web root entirely: `UPLOAD_DIR`
(default `app/uploads`, in Docker `/data/uploads` on the volume).
The log sits next to the upload tree, not inside it. There is no
download route at all — the app never had a download UI, so backups
are retrieved from the folder, and nothing uploaded is reachable
over HTTP.

**Proof.** `test_uploaded_file_not_publicly_downloadable`,
`test_upload_log_not_public`, `test_uploaded_html_not_served_same_origin`
— all now 404 for anonymous requests.

### C3 — Brute-force lockout was bypassed by dropping a cookie

**What was wrong.** The failed-login counter was stored in the Flask
session cookie — i.e., on the attacker's machine, under the
attacker's control.

**Why it matters.** A guessing script that simply doesn't send
cookies back gets a fresh counter on every attempt: unlimited
password guesses, forever. The advertised protection did not exist;
the only speed bump was bcrypt's cost per guess. Secondary flaws:
the threshold blocked after 4 failures (README said 5), the counter
never reset on success, and once tripped it blocked even the correct
password for that session permanently.

**Fix.** Attempts are tracked server-side, keyed by IP. Five failures
within the window lock login for that IP for 15 minutes (HTTP 429,
the frig-off page); a successful login clears the counter. Dropping
cookies changes nothing.

**Proof.** `test_bruteforce_lockout_survives_cookie_drop` (10 fresh-
cookie attempts now hit the lockout) and the new
`test_lockout_blocks_even_correct_password`.

### C4 — Known default admin password, committed and baked into the image

**What was wrong.** `settings.py` shipped a published default
password; the README told you to edit it, but anyone who deployed
unchanged — or whose edit was lost on a rebuild — was wide open.
The plaintext also sat in the Docker image layers, so bcrypt hashing
at startup protected nothing against anyone who could pull the image
or read the repo. There was no `.gitignore`/`.dockerignore`, so a
locally edited `settings.py` (real password) or `cert.pem`/`key.pem`
could be committed or copied into the image by accident.

**Why it matters.** Full admin compromise of any default deployment,
with a password printed in the source. This is the classic
"the manual said to change it" failure — defaults are what actually
gets deployed.

**Fix.** The password comes from the `ADMIN_PASSWORD` environment
variable only; there is no default, and the app refuses to start if
it's unset or under 12 characters. `.gitignore` and `.dockerignore`
exclude `.env`, certificates, keys, and uploads. (No denylist of the
old password in code — that would re-commit the string; requiring
the env var removes it.)

**Proof.** `test_no_default_password_in_repo`,
`test_default_password_does_not_authenticate`,
`test_secrets_excluded_from_image_and_git`, plus new
`test_app_refuses_to_start_without_admin_password` and
`test_ignore_files_cover_secrets`. Image-layer contents remain
static-only (no Docker here to inspect a built image).

---

## High

### H1 — `/admin` was unauthenticated and wrote into `static/`

**What was wrong.** No session check on the admin page; it also
wrote the QR code to `static/qrcode.png` on every visit (relative
path, races between concurrent requests).

**Why it matters.** Anyone could open the admin page, learn your
`HOST_IP`, and trigger file writes. The QR code itself leaked no
credentials, but an "admin" page being public is exactly the kind
of inconsistency that bites later when something sensitive is added
to it.

**Fix.** Behind login; the QR PNG is generated in memory and embedded
as a data URI. No file is written, and the committed
`static/qrcode.png` was deleted.

**Proof.** `test_admin_requires_login`.

### H2 — No upload size, count, or quota limits

**What was wrong.** No `MAX_CONTENT_LENGTH`, no file-count limit, no
quota. Chunked writing kept memory safe; the disk had no such luck.

**Why it matters.** With C1, this was an unauthenticated
disk-exhaustion attack against the backup volume: one endless upload
fills the disk, and your backup server (and possibly the host) stops
working — a backup system that dies exactly when you fill it is a
special kind of irony. Even authenticated, a runaway client could do
the same by accident.

**Fix.** Request size capped at 16 MiB by default (`MAX_UPLOAD_MB`,
HTTP 413 above it), at most 20 files per request
(`MAX_UPLOAD_FILES`), and an optional total quota for the upload
tree (`UPLOAD_QUOTA_MB`, off by default since only you know your
disk size). If you back up large videos, raise `MAX_UPLOAD_MB`.

**Proof.** `test_upload_size_limit_enforced` (20 MiB now gets 413),
new `test_upload_count_limit` and `test_upload_quota_enforced`.

### H3 — Session timeout not enforced; logout didn't invalidate the cookie

**What was wrong.** `PERMANENT_SESSION_LIFETIME` was set but
`session.permanent` never was, so the advertised 30-minute timeout
did nothing. Logout only removed a key from the cookie the browser
presented next; a previously captured cookie still said
`authenticated=True` and kept working — signed-cookie sessions have
no server-side revocation. Cookie flags relied on defaults: HttpOnly
on, but **Secure off** and SameSite unset, despite HTTPS-only serving.

**Why it matters.** Log in on a shared computer, log out, and anyone
who copied the cookie (or the browser profile) still has your
session. Sessions also lived effectively forever, so one stolen
cookie was a permanent key.

**Fix.** Sessions are tracked server-side with a last-seen timestamp:
30 minutes of inactivity expires them, logout deletes the server
record so captured cookies die immediately, login rotates the
session id and CSRF token, and the cookie is
`Secure; HttpOnly; SameSite=Lax` with a real expiry.

**Proof.** `test_session_expires_after_30min`,
`test_old_cookie_rejected_after_logout` (replayed pre-logout cookie
now rejected), `test_session_cookie_flags_secure_httponly_samesite`.

### H4 — TLS certificate regenerated on every start, CN=localhost, no SAN

**What was wrong.** `starting_script.sh` overwrote `cert.pem`/
`key.pem` with a fresh self-signed cert on every container start,
for `CN=localhost` with no Subject Alternative Names. A
user-supplied real certificate (which the README told you to store
securely) was silently clobbered on restart.

**Why it matters.** The cert never matched the IP your phone
connects to, and its fingerprint changed every restart, so browsers
always warned and you were trained to click through — which is
precisely the habit a man-in-the-middle attack needs. Pinning or
trust-on-first-use was impossible.

**Fix.** The certificate is generated only if missing, never
overwritten, with SANs `IP:$HOST_IP,DNS:localhost`, the key is
`chmod 600`, it lives on the persistent volume
(`$UPLOAD_DIR/certs/`), and its SHA-256 fingerprint is printed at
startup so you can verify it on your devices once.

**Proof.** `test_cert_not_regenerated_on_restart` and
`test_cert_has_san_for_host_ip` now execute the real start script
(with a stubbed gunicorn): a sentinel cert survives a "restart", and
a fresh cert carries the host IP in its SAN. A real container
restart is static-only (no Docker here).

### H5 — Uploads silently overwrote (and could destroy) existing backups

**What was wrong.** Uploading a name that already existed truncated
and replaced the old file in place — no warning, no versioning. If
the upload then failed mid-stream, the old backup was already gone.
Concurrent same-name uploads interleaved. Sanitization collisions
(`my photo.jpg` vs `my_photo.jpg`) made accidental overwrites easy.

**Why it matters.** A backup tool whose failure mode is destroying
the previous backup: re-upload a corrupted file over the good copy,
or have an upload die halfway, and both versions are lost.

**Fix.** Each file is written to a temp file in the target folder,
fsynced, then atomically claims a free name via `os.link` (which
fails if the name exists, so races can't interleave). Collisions get
a `_1`, `_2`, … suffix — both copies are kept. If anything after the
write fails (e.g. logging), the new file is rolled back.

**Proof.** `test_upload_does_not_overwrite_existing`,
`test_failed_upload_preserves_existing_file`, new
`test_both_versions_kept_on_name_collision`.

---

## Medium

### M1 — No CSRF protection; logout was a GET

**What was wrong.** No CSRF token on any form, and logout was a GET
request.

**Why it matters.** `<img src="https://your-server:5000/logout">` on
any page you visit logs you out (annoying); a forged cross-site POST
to `/upload` from a malicious page in your logged-in browser could
upload files as you (worse). Browsers' default Lax handling blunted
some of this, but SameSite wasn't set explicitly, so you were
relying on browser defaults.

**Fix.** A per-session CSRF token is required on every POST (login,
upload, logout), logout is POST-only, and SameSite=Lax is explicit.

**Proof.** `test_upload_without_csrf_token_rejected`,
`test_logout_requires_post`, new login/logout CSRF tests.

### M2 — Symbol-only filename crashed the whole upload (500)

**What was wrong.** Only `filename == ''` was skipped before
`secure_filename`. A name like `...` sanitizes to empty, the path
became the folder itself, and `open(..., 'wb')` raised
`IsADirectoryError` — HTTP 500 for the whole batch, earlier files
already saved, no per-file report, and a retry would overwrite them
(H5).

**Why it matters.** One weird filename in a batch of fifty photos:
you get a 500, no idea what was saved, and a retry that silently
replaces the ones that were.

**Fix.** Empty-after-sanitization is rejected per file; every file is
handled in its own try/except with rollback; the response lists what
uploaded and what failed (207 for partial success, 400 if nothing
did).

**Proof.** `test_upload_symbol_only_filename_no_500`,
`test_partial_batch_failure_reported_per_file`.

### M3 — Extension routing was case-sensitive; `tar.gz` could never match

**What was wrong.** Routing compared the raw suffix against lowercase
config, so `PHOTO.JPG` went to `unknown_format_files`. And
`archive.tar.gz` has suffix `gz`, so the configured `tar.gz`/`tar.bz`
entries were dead config that could never match.

**Why it matters.** Phone cameras produce `.JPG`; your photos folder
quietly missed them, and archives piled into unknown. The folder
structure you rely on to find things was lying.

**Fix.** Matching is case-insensitive, multi-part suffixes are
checked before single-part ones, and `tar.bz2` was added.

**Proof.** `test_uppercase_extension_routed`,
`test_tar_gz_routed_to_archives`, new routing test for
`tar.bz2`/no-extension.

### M4 — Circular import + import-time TLS load

**What was wrong.** `utils` imported `app`, `app` imported `utils`;
running `python3 app.py` executed the module twice. The TLS context
loaded `cert.pem`/`key.pem` from the current directory at import
time, so importing the app (tests, a WSGI server) crashed unless
certs happened to be in the CWD, and folder creation only ran under
`__main__`.

**Why it matters.** The app couldn't be tested or served by a real
WSGI server without fragile workarounds — which is how the other 21
bugs survived: nothing could be exercised automatically.

**Fix.** `utils` reads config from `settings` (no circular import),
TLS is configured only in the server entry point, folders are
created at startup regardless of entry point, and paths come from
settings/environment instead of the CWD.

**Proof.** `test_app_importable_without_certs`.

### M5 — Docker: root, build tools in runtime, no hardening

**What was wrong.** No `USER` (root in the container, uploads written
as root into your host volume), `gcc` and `-dev` packages in the
runtime image, unpinned base, no `read_only`/`cap_drop`/
`security_opt`, no healthcheck or restart policy.

**Why it matters.** If the app is ever compromised, root-in-container
plus a writable host volume is a short path to owning the backups
and pivoting. Build tools in the runtime image are free tooling for
an attacker.

**Fix.** Multi-stage build (build tools stay in the builder),
non-root `appuser` (uid 10001), `openssl` installed explicitly,
healthcheck; compose adds `read_only`, `cap_drop: ALL`,
`no-new-privileges`, tmpfs `/tmp`, and `restart: unless-stopped`.
Note the upload folder must be writable by uid 10001 (README shows
the `chown`). Base image is pinned to the `python:3.11-slim-bookworm`
tag, not by digest — the digest couldn't be verified without Docker.

**Proof.** `test_dockerfile_runs_as_nonroot`,
`test_compose_hardening` — static checks only; container runtime is
unverifiable in this VM.

### M6 — Dependencies completely unpinned

**What was wrong.** `requirements.txt` listed bare names; every build
resolved whatever was current that day.

**Why it matters.** Silent breakage (bcrypt's >72-byte password
behaviour has changed across versions — and login passwords were
unbounded) and supply-chain exposure: a compromised or yanked
release flows straight into your next build.

**Fix.** Exact `==` pins for everything, including the new gunicorn
and the transitive bcrypt/Pillow; passwords over 72 bytes are
rejected explicitly instead of being silently truncated by bcrypt.

**Proof.** `test_dependencies_pinned`,
`test_long_password_rejected_not_500`.

### M7 — HOST_IP/port mismatch: QR code broken by default

**What was wrong.** Port 5000 was hardcoded in the server, the QR
URL, and the template, while compose exposed
`${APP_PORT}:${CONTAINER_PORT}` — change either and something broke:
the QR pointed at the wrong port, or the mapping pointed at a port
nothing listened on. `HOST_IP` defaulted to `127.0.0.1` in compose
(QR sends your phone to itself) and to `None` without compose
(`https://None:5000/`).

**Why it matters.** The headline phone workflow — scan, upload —
produced a dead link in the default configuration.

**Fix.** One source of truth: `HOST_IP` + `APP_PORT` build the QR
URL, `CONTAINER_PORT` is what the server binds, and without
`HOST_IP` the URL falls back to the request host instead of `None`.

**Proof.** `test_qr_url_uses_configured_host_and_port`,
`test_admin_page_without_host_ip_not_broken`.

### M8 — Flask dev server in production; shell script as PID 1

**What was wrong.** The Werkzeug development server served the app.
`bash starting_script.sh` was PID 1 with Python as a child and no
`exec`, so `docker stop` signals might never reach Python. No
`set -e`: if `openssl` were absent from the slim image (it was never
installed explicitly), cert generation failed silently and the app
crashed later with a confusing error.

**Why it matters.** The dev server is explicitly not hardened for
production; ungraceful shutdown can corrupt an in-flight upload;
and a silent cert failure looks like a random crash.

**Fix.** gunicorn (1 worker × 4 threads — one worker because
session/lockout state is in memory) with the ECDHE cipher list,
launched via `exec` so it is PID 1; `set -euo pipefail`; `openssl`
installed explicitly in the image.

**Proof.** `test_start_script_execs_and_fails_fast`,
`test_no_flask_dev_server` — static only (no Docker here).

---

## Low

### L1 — Flash message never rendered; YouTube iframe on the lockout page

**What was wrong.** "Files uploaded successfully!" was flashed but
no template rendered flashed messages. The lockout page embedded an
external YouTube iframe (privacy leak, broken offline), and the
login form showed even when already authenticated.

**Why it matters.** You got no confirmation your backup landed —
for a backup tool, silent success and silent failure look the same.

**Fix.** Flash messages and per-file results render on the upload
page; the iframe is gone (the frig-off page now just says so, with
the lockout duration); authenticated users hitting `/login` are
redirected to the upload page.

**Proof.** `test_upload_success_message_visible`,
`test_login_redirects_when_authenticated`.

### L2 — MD5 upload log, no locking, no fsync

**What was wrong.** The log recorded MD5 hashes, concurrent appends
could interleave, and neither files nor log were fsynced — a crash
could leave a "successful" backup truncated.

**Why it matters.** MD5 is not an integrity guarantee, and a log
that claims a file arrived intact when it didn't is worse than no
log.

**Fix.** SHA-256 digests, a lock around appends, fsync of file and
log, ISO-8601 UTC timestamps. (Log *exposure* was C2.)

**Proof.** `test_upload_log_uses_strong_hash` (64-hex digest).

### L3 — README claims didn't match the code

**What was wrong.** "5 attempts" (code: 4, and bypassable), "30-minute
timeout" (not enforced), clone URL pointing at a different repo,
"MIT, see LICENSE" with no LICENSE file, QR described as accessing
"the admin portal" (it encodes the upload page URL).

**Why it matters.** You configure and trust a security tool based on
its README; every claim above was wrong in the reassuring direction.

**Fix.** README rewritten to describe the fixed behaviour (env-var
setup, 5 attempts/15-minute lockout, 30-minute inactivity timeout,
QR = upload URL, upgrade note for the moved upload folder) and a
real MIT `LICENSE` added.

**Proof.** `test_license_file_exists`,
`test_no_default_password_anywhere_in_app_or_docs`.

### L4 — Secret key rotated every restart

**What was wrong.** `strong_secret = os.urandom(24)` at import: fine
entropy, but every restart invalidated all sessions and replicas
would reject each other's cookies.

**Why it matters.** Restart the container and everyone is logged out
mid-work; surprising, and it makes the session behaviour impossible
to reason about.

**Fix.** `SECRET_KEY` from the environment, refuse to start if unset
or under 16 characters, stable across restarts (changing it
deliberately logs everyone out — documented in the README).

**Proof.** `test_secret_key_persistent_across_restarts` (now also
asserts the secret equals the env value).

### L5 — Misc correctness nits

**What was wrong.** Missing password field → bare 400; unbounded
password length into bcrypt; `create_folders` ignored its
`base_directory` for the root folder; duplicate `aac` in the music
set; `print(HOST_IP)` debug output in production; no security
headers anywhere.

**Why it matters.** Individually small; together they're the
difference between "works on my machine" and predictable behaviour —
and missing HSTS/nosniff/frame headers left the HTTPS story
incomplete.

**Fix.** `request.form.get` with a proper "Invalid password"
response, 72-byte password cap, `create_folders` honours its base,
duplicate removed, debug print removed, and `Strict-Transport-
Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options:
DENY`, `Referrer-Policy`, and a `default-src 'self'` CSP on every
response (inline styles were moved to CSS so the CSP holds).

**Proof.** `test_login_missing_password_field`,
`test_security_headers_present`, `test_csp_header_present`.

---

## What remains unverifiable

This VM has no Docker and no browser, so these are fixed in code and
checked statically or at script level, but not exercised end-to-end:

- **Docker build/runtime** (M5, M8): non-root user, read-only rootfs,
  capability drops, healthcheck, graceful `docker stop`, and whether
  the pinned wheels install cleanly for your architecture.
- **Container restart with the persistent cert** (H4) and **image
  layers containing no secrets** (C4) — the start script itself was
  executed and verified; the container around it was not.
- **TLS handshake and cipher negotiation** with gunicorn, and
  **real-browser behaviour**: cookie handling, CSP, and that the
  previously-provable stored XSS (C2) is gone in a browser, not just
  at the HTTP level.
- Whether any already-deployed instance still runs the old code with
  the published default password — if so, treat it as compromised
  until updated and re-passworded.

## Behaviour changes you must know about

1. **`ADMIN_PASSWORD` and `SECRET_KEY` are required env vars** (put
   them in `.env`); the app refuses to start without them. There is
   no default password anymore, and `settings.py` no longer holds
   secrets.
2. **Uploads moved**: in Docker they now land in
   `$UPLOAD_DIR/uploads/<folder>/` (log at `$UPLOAD_DIR/upload_log.log`,
   certs in `$UPLOAD_DIR/certs/`), not directly in the mounted folder.
   Move existing category folders into `uploads/` when upgrading.
   The folder must be writable by uid 10001.
3. **Uploads are not downloadable over HTTP at all.** There never was
   a download UI; now the accidental static route is gone too.
   Retrieve backups from the folder.
4. **Name collisions keep both files** (`report.txt`, `report_1.txt`)
   instead of overwriting.
5. **Limits**: 16 MiB per request and 20 files by default
   (`MAX_UPLOAD_MB` / `MAX_UPLOAD_FILES` to change); optional total
   quota via `UPLOAD_QUOTA_MB`.
6. **Lockout is real**: 5 failed logins from one IP lock login for
   15 minutes, including for the correct password.
7. **Sessions**: 30 minutes of inactivity logs you out; logout
   invalidates the session server-side immediately; changing
   `SECRET_KEY` logs everyone out.
8. **Certificate persists** across restarts (fingerprint printed at
   startup); drop your own `cert.pem`/`key.pem` into
   `$UPLOAD_DIR/certs/` to use it — it will not be overwritten.
9. **QR code** now uses `HOST_IP` + `APP_PORT`; set `HOST_IP` to an
   address your phone can reach.
10. **One gunicorn worker** by design (in-memory session/lockout
    state); don't scale workers without moving that state out.
