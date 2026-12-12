# Tests — testing pyramid (484 tests)

Originally a 54-test reproduction/regression suite for the 22-bug
fix round (see `../BUGS.md` / `../REPORT.md`). Expanded 2026-12-12
into a full testing pyramid, then extended for the browse/dedup/
chunked-upload/SQLite upgrade, LXC install-package
artifact tests, and change-password tests:

```
            /\        e2e       11 tests  (3%)   real gunicorn + HTTPS
           /  \       component 152 tests (31%)   Flask test client
          /____\      unit      321 tests (66%)  pure logic, no HTTP
```

| Layer | Tests | Duration | What it covers |
|---|---|---|---|
| `tests/unit/` | 321 | ~8 s | Extension routing, filename sanitization, `utils` (folders/hash/log format + rotation), `settings` env parsing + `AppConfig` overrides, startup secret validation, QR URL building, session/CSRF/header logic, atomic no-overwrite saves, SQLite state (sessions/lockouts/index/chunks, persistence + rollback), dedup finalize + quota-via-index, index sync (existing tree, duplicates, promotion), browse path resolution, chunk validation/assembly/sweep, cert fingerprint, password-change validation/precedence/reset-flag parsing, lazy app entry point, LXC install artifacts (scripts parse/executable, unit directives, embedded-unit drift) |
| `tests/component/` | 152 | ~70 s | The original 54 (controls, C1–C4, H1–H5, M1–M8, L1–L5, fix extras) plus gap-fillers and upgrade tests: browse/download/delete (auth, traversal, attachment), dedup (simple, in-batch, pre-existing tree, quota-full duplicate), chunked upload endpoints (flow, owner/size/index validation, abort, quota, sweep), session/lockout/index persistence across app restart, quota accounting, lockout timing, headers, 404/405, change password (flow, session invalidation, wrong-current lockout, startup/reset rules) |
| `tests/e2e/` | 11 | ~45 s | Real deployment path: `starting_script.sh` (cert generation + gunicorn HTTPS, 2 workers) in a subprocess on an ephemeral port, driven by stdlib `urllib`. Journeys: login→upload→logout, brute-force lockout, uploaded file not publicly downloadable but downloadable authenticated, admin+QR, wrong password/CSRF, TLS security headers, collision versioning, clean JSON 413 on oversize chunked init, chunked upload→browse→download→delete, dedup second upload, session surviving a server restart |

Component duration is dominated by real bcrypt hashing on every
login attempt — that is the app working as intended, not test waste.

## Run

```sh
cd SafeRemoteBackup
.venv/bin/python -m pytest tests/ -q              # unit + component (default)
.venv/bin/python -m pytest tests/unit -q          # fast layer only
.venv/bin/python -m pytest tests/component -q
.venv/bin/python -m pytest tests/e2e -m e2e -q    # real server, opt-in
.venv/bin/python -m pytest tests/ -m unit -q      # markers work too
```

e2e is excluded from the default run via `addopts` in `../pytest.ini`
(it starts a real server per test); an explicit `-m e2e` overrides.

Venv: `python3 -m venv .venv && .venv/bin/pip install -r
requirements.txt pytest pytest-cov`. No Docker in this VM, so
container checks (M5/M8) stay static and H4 runs the real
`starting_script.sh` with a stubbed gunicorn at component level;
the e2e layer runs the same script for real.

## Environment variables

- `OLD_DEFAULT_PASSWORD` — the pre-fix committed default password,
  kept out of the repo. The 3 C4 regression tests skip without it
  (the only skips in the suite) and run with it:
  `OLD_DEFAULT_PASSWORD=... .venv/bin/python -m pytest tests/ -q`

## Coverage (branch coverage, unit+component)

Before pyramid (original 54): **89%** total — `app.py` 87%,
`settings.py` 91%, `utils.py` 100%.
After pyramid (341 tests): **96%** total.
After the browse/dedup/chunked/SQLite upgrade (416 unit+component
tests at measurement time; 423 collected then including LXC artifact
tests, which cover scripts/docs rather than app modules): **99%**
total — `app.py` 96%, `auth.py` 98%, `files.py` 98%,
`routes.py` 99%, `settings.py` 100%, `state.py` 100%,
`uploads.py` 99%, `utils.py` 97%.
After change-password (473 unit+component collected): still **99%**
total — `app.py` 97%, `auth.py` 99%, `files.py` 98%,
`routes.py` 99%, `settings.py` 100%, `state.py` 100%,
`uploads.py` 99%, `utils.py` 97%.

```sh
.venv/bin/coverage run -m pytest tests/unit tests/component -q \
    --basetemp=.pytest-tmp
.venv/bin/coverage report -m
```

(The component harness imports the app from a temp copy; `.coveragerc`
maps that path back to `app/` and includes both in the source set.
Remaining misses are the `__main__` guard, the chunked-API 401
branch line, a symlink-escape guard, and the non-POSIX flock
fallback.)

## Layout / seams

- `conftest.py` — shared harness: temp copy of `app/`,
  `ADMIN_PASSWORD`/`SECRET_KEY` in env (C4/L4), uploads outside
  `static/` (C2), CSRF tokens fetched like a browser (M1), layer
  markers assigned by directory.
- `helpers.py` — shared constants/helpers (avoids conftest-module
  shadowing between layer directories).
- `component/conftest.py` — per-test state isolation (wipe uploads,
  log rotations, chunk assemblies; clear every SQLite state table).
- `unit/conftest.py` — `utils`/`settings` loaded straight from
  `app/` via importlib; auth/upload/files/state helpers are called
  directly on the harness-imported modules with time mocked.
  Importing `app.py` is side-effect free now (factory + lazy WSGI
  proxy); `create_app()` is the startup-validation point.

## Findings from writing these tests

- A file literally named `tar.gz` (or `.tar.gz` after sanitization)
  routed to `unknown_format_files`: the multi-part extension check
  required a stem. Fixed in `app/utils.py` (exact multi-part name
  now matches), covered by unit routing tests.
- Oversize upload over real gunicorn/HTTPS used to close the
  connection (client saw TLS EOF) instead of returning the friendly
  413 page. Fixed by chunked uploads: the client validates size up
  front and chunked init returns a clean JSON 413, proven in e2e.
