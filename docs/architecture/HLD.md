# High-Level Design (HLD) — ORM Workbench

## 1. System Overview
ORM Workbench is a browser-based interactive Django ORM playground. Users define custom Django models, inspect dynamically generated database tables, execute ORM queries, and view generated SQL against an isolated SQLite database bound to their browser session.

The application retains a modular Django monolith architecture with no frontend build pipeline, no microservices, and clear separation between:
- **Web/API layer** (`config/`, `applications/*/views.py`)
- **Application services** (`applications/*/services/`)
- **Database isolation layer** (`applications/compiler/services/session_db.py`)
- **Untrusted code execution boundary** (`applications/compiler/sandbox/`)

## 2. Architecture Diagram

```mermaid
flowchart TB
    Browser["Browser (HTML / CSS / Vanilla JS)"]
    Proxy["Reverse Proxy (Nginx / Caddy, TLS termination in prod)"]
    Django["Django Application (WSGI/ASGI)"]
    MW["SecurityHeadersMiddleware (CSP, Permissions-Policy, Referrer-Policy)"]
    Router["URL Router (config/urls.py)"]

    CompilerViews["Compiler Views (/, /reset/, /api/save_models/, /api/execute/)"]
    ContactViews["Contact Views (/contact/, /contact/api/submit/)"]
    DocsViews["Documentation Views (/document/)"]
    SiteViews["Site Views (/about/, /privacy-policy/, /terms/, /sitemap.xml, /robots.txt, /health/)"]

    CompilerSvc["compiler_service.py\n(rate limit, body size, Content-Type, orchestration)"]
    SessionDB["session_db.py\n(SessionDatabaseRouter, locks, quotas, cleanup)"]
    ContactSvc["contact_service.py\n(validation, honeypot, rate limit, SMTP)"]

    Runner["sandbox/runner.py\n(concurrency semaphore, bwrap / subprocess backend)"]
    Worker["sandbox/worker.py inside Bubblewrap\n(--unshare-all, ro mounts, single DB mount, rlimits)"]

    MainDB[("Main App DB\nPostgreSQL or SQLite\n(django_session, auth, admin)")]
    SessionA[("session_<hashA>/session.db\n(mode 0700 / 0600)")]
    SessionB[("session_<hashB>/session.db\n(mode 0700 / 0600)")]
    SMTP["Gmail SMTP / Console EmailBackend"]

    Browser --> Proxy --> Django --> MW --> Router
    Router --> CompilerViews --> CompilerSvc
    Router --> ContactViews --> ContactSvc
    Router --> DocsViews
    Router --> SiteViews

    ContactSvc --> SMTP
    CompilerSvc --> SessionDB
    SessionDB --> MainDB
    CompilerSvc --> Runner --> Worker
    Worker --> SessionA
    Worker -. "isolated — no access" .-> SessionB
```

## 3. Major Components & Responsibilities

| Component | Path | Responsibility |
|---|---|---|
| Core Config | `config/settings.py`, `config/urls.py`, `config/middleware.py`, `config/context_processors.py` | Env-driven config, routing, CSP/security headers, logging, AdSense flags |
| Site & Ops | `config/views.py`, `config/sitemaps.py` | About, Privacy Policy, Terms, `robots.txt`, `/sitemap.xml`, `/health/` |
| Compiler App | `applications/compiler/` | Console UI, session DB management, AST validation, sandboxed execution |
| Session DB Manager | `applications/compiler/services/session_db.py` | Server-derived paths, `0700`/`0600` permissions, symlink rejection, router, locks, cleanup |
| Sandbox Runner | `applications/compiler/sandbox/runner.py` | Runtime backend selection (`bwrap` vs `subprocess`), semaphore, DB quota, timeouts, rlimits |
| Sandbox Worker | `applications/compiler/sandbox/worker.py` | Minimal standalone Django worker executing user code over JSON stdin/stdout |
| AST & Runtime Guard | `applications/compiler/sandbox/validator.py`, `executor.py` | Strict import/attribute allow/block lists, `SAFE_BUILTINS`, `ReadOnlyConnectionView`, `LimitedStringIO` |
| Contact App | `applications/contact/` | Public feedback/bug form, validation, honeypot, rate limiting, email delivery |
| Documentation App | `applications/documentation/` | Static interactive Django ORM reference guide |

## 4. Database Architecture
- **Main Application Database (`DATABASES["default"]`):** Stores Django framework state (`django_session`, `auth_*`, `django_content_type`, `django_admin_log`). Configured via `DATABASE_URL` (PostgreSQL recommended in production; SQLite fallback locally).
- **Per-Session SQLite Databases (`SESSION_DB_DIR/session_<sha256[:32]>/session.db`):** Each session gets a dedicated `0700` directory and `0600` SQLite file holding `compiler_author`, `compiler_book`, `compiler_library`, `compiler_library_books`, and that session's dynamic custom tables.

## 5. Execution & Trust Boundaries
1. **Browser → Django:** Untrusted HTTP input. Protected by TLS (prod), CSRF, `Content-Type` validation, body-size caps, per-IP rate limiting, HTML escaping, and CSP.
2. **Django → Session DB Manager:** Server-derived hashed paths, symlink checks, `0700`/`0600` perms, per-session locking, and in-flight reference counting.
3. **Django → Sandbox Worker (Bubblewrap):**
   - Separate OS user/PID/IPC/UTS/network/mount/cgroup namespaces (`--unshare-all`).
   - Read-only mounts of only OS runtime libs, venv, `applications/__init__.py`, and `applications/compiler/`.
   - Writable mount of **only** the single active session directory at `/sandbox_db`.
   - Zero access to `.env`, `config/`, `applications/contact/`, `/etc/passwd`, sibling session databases, or network sockets.
4. **Worker → User Python Code:** AST allowlist/blocklist, `SAFE_BUILTINS`, `_safe_import`, `ReadOnlyConnectionView`, `LimitedStringIO`, `MAX_RESULT_ROWS`, and SQLite `set_authorizer` denying `ATTACH`, `DETACH`, and `PRAGMA`.

## 6. External Dependencies
- **Runtime:** Python 3.13, Django 6.0.7, `dj-database-url`, `python-decouple`, `sqlparse`, `asgiref`, `psycopg` / `psycopg2-binary`.
- **OS Isolation (Recommended/Active):** Bubblewrap (`bwrap`) for Linux namespace isolation; POSIX `resource` module for `rlimit`s.
- **External Services (Optional):** PostgreSQL (main app DB), Gmail SMTP (contact form), Google Fonts (UI typography), future Google AdSense (disabled by default).

