# Security Architecture — ORM Workbench

## 1. Assets
- Host secrets: `SECRET_KEY`, `DATABASE_URL`, `EMAIL_HOST_PASSWORD`, environment variables.
- Main application database (`django_session`, `auth_*`, `admin`).
- Other users' session SQLite databases and custom models.
- Host filesystem, network interfaces, and compute/disk capacity.
- Browser session integrity (`sessionid`, `csrftoken`) and user DOM (XSS protection).

## 2. Trust Boundaries
1. **Internet / Browser → Django Web Server:** Untrusted requests, JSON bodies, Python code, contact messages.
2. **Django Web Server → Session Storage:** Server-derived paths only, symlink protection, `0700`/`0600` permissions.
3. **Django Web Server → Sandbox Worker (`bwrap`):** Kernel namespace isolation boundary separating untrusted code execution from host secrets, filesystem, network, and sibling session databases.
4. **Sandbox Worker → User Python Code:** Defense-in-depth AST/runtime restrictions and SQLite authorizer inside the worker.

## 3. Multi-Layer Security Controls

### Layer 1 — Web & API Security
- CSRF enforcement on all state-changing routes (`/reset/`, `/api/save_models/`, `/api/execute/`, `/contact/api/submit/`).
- HTTP method restrictions (`@require_POST` / explicit method checks).
- `Content-Type: application/json` enforcement (`415`) and body size caps (`413`: `100 KB` compiler, `16 KB` contact, `256 KB` global `DATA_UPLOAD_MAX_MEMORY_SIZE`).
- Per-IP cache rate limiting independent of session cookies (compiler: `60/60s`; contact: `5/3600s`).
- Security headers via `SecurityHeadersMiddleware`: `Content-Security-Policy` (tight by default; AdSense origins added only when enabled), `Permissions-Policy`, `Referrer-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`.
- Production-mode enforcement when `DEBUG=False`: mandatory `SECRET_KEY` (no fallback), `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_SSL_REDIRECT`, and HSTS (`31536000s`).
- `escapeHtml()` in frontend dynamic table rendering; Django auto-escaping in all templates.

### Layer 2 — OS-Level Execution Isolation (`bwrap`)
- `--unshare-all` (user, PID, IPC, UTS, net, cgroup namespaces).
- `--clearenv` with minimal `PATH`/`LANG`/Python flags (zero host secrets inherited).
- Read-only binds of minimal OS runtime, virtualenv, and `applications/compiler/` ONLY.
- Host `.env`, `config/`, `applications/contact/`, `/etc/passwd`, and sibling session DB directories **do not exist** inside the sandbox mount namespace.
- Single writable bind of only the active session directory at `/sandbox_db`.
- `--die-with-parent` and `os.setsid()` + `os.killpg(..., SIGKILL)` prevent orphaned worker processes.
- POSIX `rlimit`s: `RLIMIT_CORE=0`, `RLIMIT_CPU=4s`, `RLIMIT_AS=256 MB`, `RLIMIT_FSIZE=20 MB`, `RLIMIT_NOFILE=64`.
- Process-level `BoundedSemaphore(4)` caps concurrent worker executions.

### Layer 3 — Python Sandbox (Defense in Depth)
- `validate_code()`: `MAX_CODE_LENGTH=50_000`, strict import allowlist, bans relative/wildcard imports, dunder attributes, dangerous built-ins, frame/generator/coroutine/traceback/MRO introspection, `.format`/`.format_map`, and DB-escape methods (`using`, `raw`, `extra`, `cursor`, `execute`, `get_compiler`, `set_authorizer`, `load_extension`).
- `SAFE_BUILTINS` + `_safe_import` enforce the allowlist at runtime.
- `ReadOnlyConnectionView` replaces raw `DatabaseWrapper` in user `env`.
- `LimitedStringIO` caps stdout (`100 KB`); `MAX_RESULT_ROWS` caps QuerySet evaluation preview (`200`).
- `inject_app_label()` enforces session `Meta.app_label` and rejects reserved `Meta.db_table` names.

### Layer 4 — SQLite Guard
- `sqlite3.Connection.set_authorizer` denies `SQLITE_ATTACH`, `SQLITE_DETACH`, and `SQLITE_PRAGMA` while user code runs.
- Per-session storage quota (`SANDBOX_MAX_DB_SIZE_BYTES`, default `10 MB`).

## 4. Remaining Risks & Infrastructure Requirements
- **Shared Linux kernel & UID on `bwrap`:** Bubblewrap shares the host kernel and does not add seccomp-bpf or microVM isolation. For hostile public multi-tenant traffic at scale, wrap workers inside gVisor (`runsc`), Firecracker microVMs, or dedicated rootless/hardened container runners with `--network=none`, `--read-only`, `--cap-drop=ALL`, and seccomp profiles.
- **No `bwrap` fallback:** On hosts where Bubblewrap is unavailable (e.g., Windows or restricted containers without user namespaces), `runner.py` falls back to `subprocess` with `rlimit`s unless `SANDBOX_BACKEND=bwrap` is forced. Production Linux deployments should explicitly set `SANDBOX_BACKEND=bwrap`.
- **Single-process rate-limit cache:** Default `LocMemCache` is per worker process; configure Redis or database cache for multi-worker deployments.
- **Inline CSP `'unsafe-inline'`:** Existing HTML templates contain inline `<style>`/`<script>` blocks, so CSP currently permits `'unsafe-inline'`. Moving assets to external static files with nonces is recommended in a future release.
- **Google Fonts & future AdSense:** External font requests disclose visitor IP to Google Fonts; future AdSense requires a CMP/consent banner before setting `ADSENSE_ENABLED=True`.

