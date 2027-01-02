# Final Independent Security Verification — ORM Workbench

**Branch:** `feat/security`
**Verification Date:** 2026-12-31 (updated post-remediation)
**Scope:** Independent adversarial testing and remediation verification of Bubblewrap isolation, mounts, inherited FDs, secret exposure, subprocess lifecycle, fail-closed config, symlink/TOCTOU risks, SQLite quotas, universal QuerySet row limits, multi-worker limits, CSP/security headers, cross-process cleanup coordination, and full test/deploy checks.

> **Important Security Statement:** Linux namespace isolation via Bubblewrap (`bwrap`) substantially reduces risk compared with host-process execution, **but it shares the host Linux kernel** and does not protect against host-kernel privilege-escalation vulnerabilities. For hostile public multi-tenant workloads at scale, execute workers inside gVisor (`runsc`), Firecracker microVMs, or locked-down hardened containers.

---

## Executive Summary

| Check | Severity (if gap) | Result |
|---|---|---|
| 1. Bubblewrap host FS, sibling DB & network isolation | Critical | **PASS** (`.env`, `config/settings.py`, `/etc/passwd`, sibling DBs absent; `net_ifaces=[]`; TCP blocked) |
| 2. Worker access to Django settings, secrets & env vars | Critical | **PASS** (only 7 scrubbed env vars; no `SECRET_KEY`, `DATABASE_URL`, or `EMAIL_HOST_PASSWORD`) |
| 3. Bubblewrap mount table & writable mounts | Medium | **FIXED & VERIFIED** (`/opt/venv` mount hides `/home/<user>`; `--remount-ro /`; `--size 16M` bounded `/tmp`) |
| 4. Inherited FDs, timeouts & orphan child cleanup | High | **PASS** (only FDs `0,1,2` open; parent leaked fd unreadable; `1.0s` timeout killed in `1.01s`; zero orphan workers) |
| 5. Symlink & TOCTOU safety on session DB dirs | Medium | **PASS with note** (`0700`/`0600` perms + `is_symlink()` + `O_NOFOLLOW` lockfiles; SQLite C `open()` relies on `0700` dir ownership) |
| 6. DB storage quota enforcement | High | **FIXED & VERIFIED** (`PRAGMA max_page_count`, `temp_store = MEMORY`, `journal_size_limit`; `bulk_create` rolled back within quota) |
| 7. QuerySet row limit consistency | Medium | **FIXED & VERIFIED** (`QuerySet._fetch_all` + `QuerySet.iterator` guards cover `list()`, `tuple()`, comprehensions, `values()`, `values_list()`, `iterator()`, loops; bare `eval` preview truncates) |
| 8. Multi-worker rate limiting & semaphore | **High (multi-worker prod)** | **NOT ENFORCED ACROSS WORKERS** (uses `LocMemCache` + per-process `BoundedSemaphore`; requires Redis + reverse-proxy limits in multi-worker prod) |
| 9. Security headers & CSP on rendered pages | Medium | **PASS with accepted limitation** (all 7 routes return `XFO=DENY`, `nosniff`, `Permissions-Policy`, `Referrer-Policy`, `CSP`; `script-src` includes `'unsafe-inline'` for legacy templates) |
| 10. Session expiration & concurrent cleanup | Medium | **FIXED & VERIFIED** (in-process thread locks + cross-process `fcntl.flock` lockfile in `.locks/` + `SESSION_CLEANUP_GRACE_SECONDS=60`) |
| 11. Reclassification of remaining limitations | High | **V-06 resolved**; **V-08 remains High priority before multi-worker public launch** |
| 12. Full test suite & deploy checks | Informational | **PASS** (`53/53` tests passed in 45.575s; `check` & `check --deploy` 0 issues) |
| 13. Regressions, debug output, secrets & fallbacks | Informational | **PASS** (no hardcoded secrets; `git diff --check` OK; `DEBUG=True` only in local `.env`) |
| 14. `SANDBOX_BACKEND=bwrap` fail-closed behavior | Critical | **PASS** (raises `RuntimeError` & returns safe error; never silently falls back to `subprocess`) |

---

## Detailed Findings & Remediation Status

### V-01 — Bubblewrap Filesystem, Sibling DB & Network Isolation (**PASS**)
- **Severity:** Critical
- **Evidence:** Inside `_build_bwrap_command(sa.db_path)`, `.env`, `config/settings.py`, `/etc/passwd`, and sibling `session.db` do not exist; `applications/` contains only `['__init__.py', 'compiler']` (read-only); `net_ifaces=[]`; TCP `127.0.0.1:5432` blocked (`BLOCKED:111`).
- **Recommended Action:** Keep `SANDBOX_BACKEND=bwrap` mandatory on Linux production hosts.

### V-02 — Worker Environment, Secrets & Settings Exposure (**PASS**)
- **Severity:** Critical
- **Evidence:** `env_keys` contains only `["LANG", "LC_ALL", "PATH", "PWD", "PYTHONDONTWRITEBYTECODE", "PYTHONNOUSERSITE", "PYTHONUNBUFFERED"]`. No `SECRET_KEY`, `DATABASE_URL`, or `EMAIL_HOST_PASSWORD`.

### V-03 — Bubblewrap Mount Table & Unintended Writable/Info-Leak Mounts (**FIXED & VERIFIED**)
- **Severity:** Medium (resolved)
- **Remediation:** Mounted `_VENV_DIR` at `/opt/venv` (removing `/home/<user>` from the sandbox namespace), added `--size` cap on `--tmpfs /tmp` (`SANDBOX_TMPFS_SIZE_BYTES`, default `16 MB`), and applied `--remount-ro /` after constructing all mounts.
- **Verification:** `test_bwrap_namespace_isolation_hides_host_and_other_sessions` verified inside live Bubblewrap that `home_exists=False`, `opt_venv_exists=True`, `root_writable=False`, and writing `2 MB` into a `1 MB` bounded `/tmp` fails cleanly with `OSError` (`BOUNDED_OK`).

### V-04 — Inherited File Descriptors, Subprocess Lifecycle & Timeouts (**PASS**)
- **Severity:** High
- **Evidence:** Only FDs `0, 1, 2` visible inside sandbox; parent leaked file descriptor unreadable (`leaked_fd_readable=false`); `1.0s` infinite-loop timeout terminated in `1.01s` with zero orphan worker processes.

### V-05 — Symlink & TOCTOU Attacks on Session Directories (**PASS with note**)
- **Severity:** Medium
- **Evidence:** `test_symlink_attack_rejected_and_legacy_file_cleaned` confirmed symlinked directories raise `SessionDatabaseError` and are skipped during cleanup; directories are `0700`, DB files `0600`, lockfiles opened with `O_NOFOLLOW`.
- **Note:** Keep `SESSION_DB_DIR` on a dedicated volume owned exclusively by the app UID.

### V-06 — Database Storage Quota Bypass via Single-Shot Write (**FIXED & VERIFIED**)
- **Severity:** High (resolved)
- **Remediation:** Passed `max_db_size_bytes` to `worker.py` and executed `PRAGMA temp_store = MEMORY`, `PRAGMA journal_size_limit`, and `PRAGMA max_page_count` **before** enabling `set_authorizer`. Mapped SQLite `"database or disk is full"` errors to `"Execution stopped: session database storage limit exceeded."`.
- **Verification:** `test_sqlite_max_page_count_blocks_single_shot_quota_bypass` attempted a `bulk_create` of 250 rows with 2 KB `bio` strings against a `128 KB` quota; SQLite aborted the write, rolled back the transaction (`Author.objects.count() == 5`), and kept total DB size within `quota + 4096`.
- **Operational note:** Creating fresh sessions via `/reset/` still receives a fresh per-session quota; monitor aggregate `SESSION_DB_DIR` disk usage.

### V-07 — QuerySet Row-Limit Consistency (**FIXED & VERIFIED**)
- **Severity:** Medium (resolved)
- **Remediation:** Installed `ContextVar`-scoped wrappers around `QuerySet._fetch_all` and `QuerySet.iterator` inside `worker.py` that fetch at most `max_result_rows + 1` rows and raise `ValueError` when exceeded across `list()`, `tuple()`, comprehensions, `values()`, `values_list()`, `iterator()`, and `for` loops. Bare `eval()` QuerySet previews slice to `max_result_rows + 1` and print a clean truncation notice.
- **Verification:** `test_queryset_row_limit_enforced_across_all_evaluation_paths` confirmed slices within limit and `count()` work normally, direct preview truncates, and all 7 alternate evaluation paths return `"Query result limit exceeded"`.

### V-08 — Multi-Worker Rate Limiting & Concurrency Semaphore (**UNRESOLVED — Infra Required**)
- **Severity:** **High (multi-worker production)**
- **Evidence:** `CACHES` defaults to `LocMemCache` and `_exec_semaphore` in `runner.py` is process-local. With *N* Gunicorn workers, effective compiler rate limits, contact rate limits, and concurrent worker caps multiply by *N*.
- **Recommended Action:** Configure a shared Redis cache for Django `CACHES` and upstream rate limiting/concurrency caps in Nginx/Caddy before running >1 Gunicorn worker publicly.

### V-09 — Security Headers & CSP on Rendered Pages (**PASS with accepted limitation**)
- **Severity:** Medium
- **Evidence:** All 7 HTTP `200` routes return `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Permissions-Policy`, `Referrer-Policy: strict-origin-when-cross-origin`, and `Content-Security-Policy` (`object-src 'none'`, `frame-ancestors 'none'`, no AdSense origins while disabled). `script-src` retains `'unsafe-inline'` due to existing inline `<script>` blocks.

### V-10 — Session Expiration, Cleanup & Active Execution Coordination (**FIXED & VERIFIED**)
- **Severity:** Medium (resolved)
- **Remediation:** Added per-session POSIX advisory locking (`fcntl.flock`) on `SESSION_DB_DIR/.locks/<alias>.lock` (`O_NOFOLLOW`, `0700` dir, `0600` file) with consistent lock ordering `(thread_lock, flock)` across `session_db_context`, `delete_session_db`, and non-blocking `cleanup_expired_session_dbs()`, plus configurable `SESSION_CLEANUP_GRACE_SECONDS` (default `60`).
- **Verification:** `test_cross_process_flock_protects_active_session_from_cleanup` launched a separate OS Python process attempting `cleanup_expired_session_dbs()` while the parent process held `session_db_context`; the child skipped the locked session (`kept_files`), and cleanup removed it only after the lock was released.
- **Operational note:** Long-running deployments may periodically prune orphaned 0-byte `.locks/*.lock` files whose session directory no longer exists.

### V-12 — Test Suite & Production Checks (**PASS**)
- Full suite (`config`, `applications.contact`, `applications.compiler`): `Ran 53 tests in 45.575s — OK` (**53 / 53 passed**, including all four new regression tests for V-03, V-06, V-07, and V-10).
- `manage.py check`: `System check identified no issues (0 silenced).`
- `manage.py check --deploy` (mock prod env): `System check identified no issues (0 silenced).`
- `git diff --check`: `OK`.

### V-13 & V-14 — Secrets, Regressions & Fail-Closed `bwrap` (**PASS**)
- No hardcoded secrets or stray `print()` calls.
- When `SANDBOX_BACKEND='bwrap'` and `is_bwrap_available()` returns `False`, `get_sandbox_backend()` raises `RuntimeError` and `run_in_sandbox()` returns `{'status': 'error', 'output': 'Execution sandbox is currently unavailable.'}` with zero silent fallback.

---

## Overall Verdict
`V-03`, `V-06`, `V-07`, and `V-10` are **fixed and verified**. Before exposing a multi-worker deployment to the public internet, complete the infrastructure requirements: **V-08** (Redis shared cache + Nginx/Caddy rate limits), `SANDBOX_BACKEND=bwrap`, `DEBUG=False`, PostgreSQL `DATABASE_URL`, scheduled `cleanup_session_dbs`, and CI `pip-audit`. Remember that Bubblewrap shares the host Linux kernel; use gVisor (`runsc`) or Firecracker microVMs for hostile multi-tenant workloads at scale.
