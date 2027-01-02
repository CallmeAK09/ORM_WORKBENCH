# Security Audit Report — ORM Workbench

**Branch:** `feat/security`
**Audit Date:** 2026-12-31
**Scope:** Django application (`config/`, `applications/compiler/`, `applications/contact/`, `applications/documentation/`, `templates/`), sandbox execution runtime, session SQLite storage, web security headers, API validation, dependencies.

## Severity Summary

| ID | Finding | Severity | Status |
|---|---|---|---|
| SEC-01 | User-code worker ran on host filesystem/network with host UID & `.env` visibility | **Critical** | Fixed and verified (Bubblewrap `--unshare-all` + minimal ro mounts + single DB bind) |
| SEC-02 | Missing request body size caps & `Content-Type` validation on JSON API endpoints | **High** | Fixed and verified (`415` / `413` before `json.loads`) |
| SEC-03 | No concurrent sandbox execution cap or per-IP compiler rate limiting (DoS / session-rotation bypass) | **High** | Fixed and verified (`BoundedSemaphore` + IP-keyed rate limit) |
| SEC-04 | Unbounded `QuerySet` preview evaluation & missing per-session SQLite disk quota | **High** | Fixed and verified (`MAX_RESULT_ROWS=200`, `SANDBOX_MAX_DB_SIZE_BYTES=10 MB`) |
| SEC-05 | Missing `Content-Security-Policy`, `Permissions-Policy`, `Referrer-Policy`, and production HSTS | **Medium** | Fixed and verified (`SecurityHeadersMiddleware` + production settings) |
| SEC-06 | Flat session DB layout prevented safe single-session Bubblewrap journal isolation; missing `0700`/`0600` perms & symlink checks | **Medium** | Fixed and verified (`session_<digest>/session.db`, `0700`/`0600`, symlink rejection) |
| SEC-07 | Frame, generator, coroutine, traceback, MRO, and `get_compiler` attribute introspection not blocked in AST validator | **Medium** | Fixed and verified (`validator.py`) |
| SEC-08 | Frontend `apiFetch` lacked network-error handling, double-submit guards, and leaked up to 400 chars of non-JSON error HTML; slow typing animation on large output | **Low** | Fixed and verified (`templates/compiler.html`) |
| SEC-09 | No `/health/` readiness endpoint or Django `LOGGING` configuration | **Low** | Fixed and verified (`config/views.py`, `config/settings.py`) |
| SEC-10 | CSP requires `'unsafe-inline'` due to existing inline `<style>`/`<script>` blocks | **Low** | Accepted architectural limitation (no frontend redesign scope) |
| SEC-11 | Bubblewrap shares host Linux kernel (no seccomp-bpf/microVM) | **Informational** | Accepted architectural limitation — gVisor/Firecracker recommended for hostile internet scale |
| SEC-12 | Default `LocMemCache` rate-limit store is per-worker process | **Medium** | Infrastructure requirement — use Redis/DB cache in multi-worker prod |
| SEC-13 | Offline dependency CVE scanner unavailable (`pip-audit`/`safety` not installed) | **Informational** | Documented — run `pip-audit` in CI with internet access |

## Detailed Findings & Verifications

### SEC-01 — Host Filesystem & Network Exposure in Subprocess Worker (**Critical**)
- **Affected:** `applications/compiler/sandbox/runner.py`
- **Issue:** Previously spawned `python -I worker.py` directly on the host mount/network namespace; a hypothetical Python escape could read `.env`, `config/settings.py`, `/etc/passwd`, sibling session DBs, or reach localhost/internet services.
- **Fix:** Implemented `bwrap` (Bubblewrap) runtime backend with `--unshare-all`, `--die-with-parent`, `--new-session`, `--clearenv`, read-only mounts of only runtime libs, venv, and `applications/compiler/`, and a single writable bind of only the active session directory at `/sandbox_db`. Retains a `subprocess` fallback where `bwrap` is unavailable; production should set `SANDBOX_BACKEND=bwrap`.
- **Verification:** `test_bwrap_namespace_isolation_hides_host_and_other_sessions` verified inside the real Bubblewrap sandbox that `.env`, `config/settings.py`, `/etc/passwd`, and sibling DB files do not exist, `SECRET_KEY`/`DATABASE_URL` are absent from `os.environ`, outbound TCP sockets fail, and legitimate ORM queries execute normally.

### SEC-02 — Unbounded JSON Request Bodies & Missing `Content-Type` Check (**High**)
- **Affected:** `applications/compiler/services/compiler_service.py`, `applications/contact/services/contact_service.py`
- **Fix:** Enforced `Content-Type: application/json` (`415`) and byte-length caps (`100 KB` compiler, `16 KB` contact, `256 KB` global `DATA_UPLOAD_MAX_MEMORY_SIZE`) prior to `json.loads`.
- **Verification:** Verified by `test_api_enforces_content_type_body_limit_and_rate_limit` and `test_csrf_and_http_method_enforced`.

### SEC-03 — Concurrency Exhaustion & Session-Rotation Rate-Limit Bypass (**High**)
- **Affected:** `applications/compiler/sandbox/runner.py`, `applications/compiler/services/compiler_service.py`
- **Fix:** Added `BoundedSemaphore(SANDBOX_MAX_CONCURRENT_EXECUTIONS)` (default `4`) and per-IP rate limiting (`COMPILER_RATE_LIMIT_MAX=60` / `60s`) keyed on SHA-256 of `REMOTE_ADDR`, independent of session cookies.
- **Verification:** Verified flooding across 3 newly created sessions triggers HTTP `429`.

### SEC-04 — Unbounded QuerySet Evaluation & Disk Exhaustion (**High**)
- **Affected:** `applications/compiler/sandbox/worker.py`, `applications/compiler/sandbox/runner.py`
- **Fix:** Added `SANDBOX_MAX_RESULT_ROWS` (default `200`) truncation on direct QuerySet evaluation and `SANDBOX_MAX_DB_SIZE_BYTES` (default `10 MB`) check counting `session.db` plus sidecar files before execution.
- **Verification:** Verified by `test_db_size_quota_and_result_row_truncation`.

### SEC-05 — Missing Security Headers & HSTS (**Medium**)
- **Affected:** `config/middleware.py`, `config/settings.py`
- **Fix:** Added `SecurityHeadersMiddleware` emitting `Content-Security-Policy`, `Permissions-Policy`, `Referrer-Policy`, and `X-Content-Type-Options`, plus production HSTS (`SECURE_HSTS_SECONDS=31536000`, `INCLUDE_SUBDOMAINS`, `PRELOAD`) when `DEBUG=False`. AdSense origins are included in CSP **only** when `ADSENSE_ENABLED=True` and `ADSENSE_PUBLISHER_ID` is set.
- **Verification:** Verified by `test_health_endpoint_and_security_headers`.

### SEC-06 — Session Directory Isolation, Permissions & Symlink Protection (**Medium**)
- **Affected:** `applications/compiler/services/session_db.py`
- **Fix:** Moved session DBs into `session_<digest>/session.db` (`0700` dir, `0600` file), added explicit symlink rejection on lookup/entry/cleanup, and preserved backward-compatible cleanup of legacy flat `session_<digest>.db` files.
- **Verification:** Verified by `test_two_sessions_get_distinct_safe_db_files` and `test_symlink_attack_rejected_and_legacy_file_cleaned`.

### SEC-07 — Additional Python Introspection / DB Compiler Attributes (**Medium**)
- **Affected:** `applications/compiler/sandbox/validator.py`
- **Fix:** Blocked `f_globals`, `f_builtins`, `f_locals`, `f_back`, `f_code`, `gi_frame`, `gi_code`, `cr_frame`, `cr_code`, `ag_frame`, `ag_code`, `tb_frame`, `tb_next`, `func_globals`, `im_func`, `mro`, `get_compiler`, `set_authorizer`, `load_extension`, `enable_load_extension`, `create_function`, `create_aggregate`, `create_collation`.
- **Verification:** Verified by `test_security_blocks_introspection_and_db_compiler_escapes`.

## Dependency & Supply Chain Audit
`requirements.txt` contains 9 pinned packages (`asgiref==3.12.1`, `dj-database-url==3.1.2`, `Django==6.0.7`, `psycopg==3.3.4`, `psycopg-binary==3.3.4`, `psycopg2-binary==2.9.12`, `python-decouple==3.8`, `python-dotenv==1.2.2`, `sqlparse==0.5.5`).
- `pip-audit`, `safety`, and `bandit` are not installed in this environment, so live CVE database scanning must be run in CI (`pip-audit -r requirements.txt`).
- Minor cleanup opportunity (deferred to avoid breaking unknown env setups): `python-dotenv` appears unused (config uses `python-decouple`), and both `psycopg` (v3) and `psycopg2-binary` (v2) are installed.

