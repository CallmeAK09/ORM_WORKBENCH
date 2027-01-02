# Threat Model — ORM Workbench

## 1. Assets
1. Server credentials & secrets (`SECRET_KEY`, `DATABASE_URL`, `EMAIL_HOST_PASSWORD`).
2. Main application database (`django_session`, `auth_*`, `django_admin_log`).
3. Session SQLite databases belonging to other users.
4. Host operating system, filesystem, internal/external network, CPU/RAM/disk.
5. Integrity of browser UI & cookies (XSS / CSRF / clickjacking).
6. Availability of web server and contact email inbox.

## 2. Threat Actors
- **Anonymous curious learner:** Accidentally runs infinite loops or invalid queries.
- **Malicious external user:** Deliberately submits Python escape payloads, SQL attacks, XSS payloads, CSRF links, or flooding requests.
- **Automated spam bots:** Target `/contact/api/submit/` or create massive numbers of playground sessions.

## 3. Trust Boundaries
- Browser ↔ Django HTTP layer
- Django ↔ Session DB filesystem (`SESSION_DB_DIR`)
- Django ↔ Bubblewrap sandbox worker (`stdin`/`stdout` JSON)
- Sandbox worker ↔ User Python code
- Django ↔ Main app DB / SMTP server

## 4. Abuse Scenarios & Mitigations

| Attack Path | Mitigation | Residual Risk |
|---|---|---|
| Arbitrary Python reads `.env` or `/etc/passwd` | `bwrap --unshare-all` mount namespace excludes host paths entirely + `SAFE_BUILTINS` + AST allowlist | Host kernel vulnerability or misconfigured host running `subprocess` fallback |
| Code connects to PostgreSQL or internet | `bwrap --unshare-all` creates isolated empty network namespace + env scrubbed | Only if `bwrap` disabled (`subprocess` fallback) |
| Cross-session SQLite read/write/ATTACH | Single session dir bind-mounted + `SQLITE_ATTACH`/`PRAGMA` denied by `set_authorizer` + hashed server paths | None inside `bwrap` |
| Symlink attack in `SESSION_DB_DIR` | `0700`/`0600` perms + explicit `is_symlink()` rejection in lookup, entry, and cleanup | Requires local write access to `SESSION_DB_DIR` |
| Infinite loop / CPU / memory bomb | `5s` timeout + `killpg(SIGKILL)` + `RLIMIT_CPU=4s` + `RLIMIT_AS=256MB` | Coordinated bursts bounded by semaphore (`4`) and per-IP rate limit |
| Disk exhaustion via huge DB inserts | `SANDBOX_MAX_DB_SIZE_BYTES=10 MB` + `RLIMIT_FSIZE=20 MB` + scheduled cleanup | Many distinct IPs creating sessions; requires volume quota & monitoring |
| Stored XSS via custom model data | `escapeHtml()` in JS `renderTables()` + Django template auto-escape + CSP | CSP allows `'unsafe-inline'` for legacy templates |
| CSRF on reset / API / contact | `@require_POST` + Django CSRF middleware + `SameSite=Lax` | None for standard browsers |
| Email header injection & spam | `\r`/`\n`/`\x00` checks + `validate_email` + `BadHeaderError` + honeypot + per-IP rate limit | Shared cache needed for multi-worker rate limiting |
| Reverse-relation collision across sessions | Each execution runs in a fresh isolated process | None |

## 5. Residual Risks Requiring Operational Controls
1. Multi-worker deployments require Redis/shared cache for consistent rate limiting.
2. Public internet exposure should pair `SANDBOX_BACKEND=bwrap` with reverse-proxy DDoS/rate limiting and disk alerting.
3. For hostile multi-tenant workloads beyond educational playgrounds, consider gVisor (`runsc`) or Firecracker microVMs.

