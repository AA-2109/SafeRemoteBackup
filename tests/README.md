# Tests — testing pyramid (349 tests)

Originally a 54-test reproduction/regression suite for the 22-bug
fix round (see `../BUGS.md` / `../REPORT.md`). Expanded 2026-12-12
into a full testing pyramid:

```
            /\        e2e        8 tests  (2%)   real gunicorn + HTTPS
           /  \       component 99 tests (28%)   Flask test client
          /____\      unit      242 tests (69%)  pure logic, no HTTP
```

| Layer | Tests | Duration | What it covers |
|---|---|---|---|
| `tests/unit/` | 242 | ~7 s | Extension routing (every configured extension, both cases, multi-part `tar.gz`/`tar.bz2`, unknown/dotfile/empty), filename sanitization, `utils` (folders/hash/log format), `settings` env parsing, startup secret validation (subprocess import), QR URL building, session validity + inactivity (mocked time), CSRF check, security headers, atomic no-overwrite saves, tree size |
| `tests/component/` | 99 | ~56 s | The original 54 (controls, C1–C4, H1–H5, M1–M8, L1–L5, fix extras) plus 45 gap-fillers: quota accounting vs existing tree, count-limit boundary, collision sequence `_1/_2`, partial-batch 207 details, lockout expiry/sliding window/per-IP/reset-on-success (mocked time), session inactivity over HTTP, cookie flags, headers on error/redirect responses, 404/405, static traversal, admin QR PNG, per-category routing, 300-char filename |
| `tests/e2e/` | 8 | ~30 s | Real deployment path: `starting_script.sh` (cert generation + gunicorn HTTPS) in a subprocess on an ephemeral port, driven by stdlib `urllib`. Journeys: login→upload→logout, brute-force lockout, uploaded file not downloadable, admin+QR, wrong password/CSRF, TLS security headers, collision versioning, oversize rejection |

Component duration is dominated by real bcrypt hashing on every
login attempt — that is the app working as intended, not test waste.

## Run

```sh
cd ~/workspace/saferemote-backup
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
After pyramid (341 tests): **96%** total — `app.py` 96%,
`settings.py` 91%, `utils.py` 100%.

```sh
.venv/bin/python -m pytest tests/ -q --basetemp=.pytest-tmp \
    --cov=.pytest-tmp/srb0/app --cov-report=term-missing
```

(The component harness imports the app from a temp copy; `.coveragerc`
maps that path back to `app/`. Remaining uncovered lines are the
startup-validation raises and `main()`'s gunicorn `exec` — both
exercised in subprocesses, which coverage cannot see — plus the
`_tree_size` unreadable-file branch.)

## Layout / seams

- `conftest.py` — shared harness: temp copy of `app/`,
  `ADMIN_PASSWORD`/`SECRET_KEY` in env (C4/L4), uploads outside
  `static/` (C2), CSRF tokens fetched like a browser (M1), layer
  markers assigned by directory.
- `helpers.py` — shared constants/helpers (avoids conftest-module
  shadowing between layer directories).
- `component/conftest.py` — per-test state isolation (wipe uploads,
  clear server-side session/lockout state).
- `unit/conftest.py` — `utils`/`settings` loaded straight from
  `app/` via importlib; `app.py` internals (session/CSRF/QR-URL/
  upload helpers) are called directly on the harness-imported module
  with time mocked, since importing `app.py` standalone triggers
  startup validation and folder creation. Lockout logic lives inside
  the `login()` route, so it is tested at component level with
  mocked time rather than by refactoring the app for testability.

## Findings from writing these tests

- A file literally named `tar.gz` (or `.tar.gz` after sanitization)
  routed to `unknown_format_files`: the multi-part extension check
  required a stem. Fixed in `app/utils.py` (exact multi-part name
  now matches), covered by unit routing tests.
- Oversize upload over real gunicorn/HTTPS closes the connection
  (client sees TLS EOF) instead of returning the friendly 413 page;
  the 413 logic itself is proven at component level. UX wart, not a
  security issue — noted in the e2e test.
