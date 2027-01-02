# Production Readiness Assessment — ORM Workbench

**Assessment Date:** 2026-12-31
**Branch:** `feat/security`
**Overall Verdict:** **Ready for controlled/staging deployment with Bubblewrap (`SANDBOX_BACKEND=bwrap`); complete the infrastructure checklist below before public internet launch.**

## 1. Readiness Matrix

| Area | Status | Notes |
|---|---|---|
| Per-session SQLite isolation | **Ready** | `0700`/`0600` per-session dirs, symlink rejection, router, locks, cleanup command |
| OS-level code execution isolation | **Ready (Linux w/ bwrap)** | Verified Bubblewrap `--unshare-all`, minimal ro mounts, no net, rlimits; host kernel still shared |
| DoS / resource limits | **Ready (single-node)** | Timeout, CPU, AS, FSIZE, NOFILE, stdout cap, row cap, DB quota, concurrency semaphore, IP rate limit |
| Web & API security | **Ready** | CSRF, `415`/`413`, CSP, Permissions-Policy, Referrer-Policy, `X-Frame-Options: DENY`, HSTS & Secure cookies when `DEBUG=False` |
| Observability & health check | **Ready** | `GET /health/` (no sensitive data), structured `LOGGING` config |
| Contact form & legal pages | **Ready (pending SMTP env)** | Functional API, honeypot, rate limit, About/Privacy/Terms, sitemap, `robots.txt` |
| AdSense preparation | **Ready (disabled)** | Zero ad scripts, zero fake slots, CSP toggles automatically when enabled post-approval |
| Multi-worker rate limiting | **Infra required** | Configure shared cache (Redis/DB cache) in place of default `LocMemCache` |
| Dependency CVE scanning | **CI required** | Run `pip-audit -r requirements.txt` in CI (offline in current environment) |

## 2. Pre-Launch Checklist
- [ ] Set `DEBUG=False`, strong random `SECRET_KEY`, exact `ALLOWED_HOSTS`, and `CSRF_TRUSTED_ORIGINS`.
- [ ] Set `SANDBOX_BACKEND=bwrap` on Linux production hosts and confirm `GET /health/` reports `"sandbox_backend": "bwrap"`.
- [ ] Point `DATABASE_URL` to managed PostgreSQL (recommended over SQLite for concurrent `django_session` traffic).
- [ ] Configure Gmail SMTP credentials (`EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend` + Google App Password) in production env.
- [ ] Configure a shared Django cache (e.g., Redis) if running more than one Gunicorn worker.
- [ ] Put Nginx/Caddy in front with TLS, `client_max_body_size 512k`, and upstream rate limiting.
- [ ] Schedule `python manage.py cleanup_session_dbs --delete-expired-sessions` every 15 minutes.
- [ ] Set disk-usage alerts on `SESSION_DB_DIR` (e.g., 75% warning / 90% critical).
- [ ] Run `python manage.py migrate --noinput`, `collectstatic --noinput`, and `check --deploy`.
- [ ] Run `pip-audit -r requirements.txt` in CI and test against a disposable PostgreSQL database.
- [ ] Keep `ADSENSE_ENABLED=False` until approved; then configure real `ads.txt`, CMP/consent banner, publisher ID, and slot IDs.

## 3. Classification of Remaining Limitations
- **Application-level (accepted):** CSP `'unsafe-inline'` for legacy inline CSS/JS; pre-existing empty `Book.genre` default on seeded books; per-request subprocess startup overhead (~0.2–0.5s).
- **Infrastructure-level (deployment):** Shared Linux kernel under `bwrap` (use gVisor/Firecracker for hostile multi-tenant scale); reverse-proxy TLS/DDoS protection; shared cache backend for multi-worker rate limiting; live CVE scanning.

