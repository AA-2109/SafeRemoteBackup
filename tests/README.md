# Tests — all green after the 2026-12-12 fix round

Originally a reproduction suite: each bug test asserted the
secure/correct behaviour, so a **failing** test proved the bug
(41 run, 4 controls passed, 37 bug tests failed, none disproven).
After fixing all 22 bugs the same assertions pass, plus 13 extra
tests for fixes the original suite did not cover.

**Result after fixes: 54 run, 54 passed** (run twice, identical).
Per-bug fix/test mapping: see the Fixes section in `../BUGS.md` and
the explanatory `../REPORT.md`.

## Run

```sh
cd ~/workspace/saferemote-backup
.venv/bin/python -m pytest tests/ -q
```

(Venv: `python3 -m venv .venv && .venv/bin/pip install -r
requirements.txt pytest`. No Docker in this VM, so M5/M8 container
checks are static and H4 runs the real `starting_script.sh` with a
stubbed gunicorn.)

## Layout

- `conftest.py` — harness: temp copy of `app/`, `ADMIN_PASSWORD` /
  `SECRET_KEY` set in env (C4/L4), uploads outside `static/` (C2),
  CSRF tokens fetched like a browser (M1), server-side session/lockout
  state cleared between tests.
- `test_controls.py` — 4 sanity controls.
- `test_critical.py` — C1–C4 (8 tests).
- `test_high.py` — H1–H5 (9 tests; H4 executes `starting_script.sh`).
- `test_medium_low.py` — M1–M8, L1–L5 (20 tests).
- `test_fixes_extra.py` — 13 extra tests (CSRF on login/logout, count
  limit, quota, collision versioning, lockout vs correct password,
  refuse-to-start without `ADMIN_PASSWORD`, ignore-file contents, …).

Test changes made during the fix round (interface changes only,
assertions kept at least as strong) are documented in `../BUGS.md`.
