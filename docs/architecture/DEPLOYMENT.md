# Deployment Architecture — ORM Workbench

## 1. Local Development

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py runserver
```

- Uses local SQLite `db.sqlite3` if `DATABASE_URL` is unset.
- Uses `console.EmailBackend` if `EMAIL_BACKEND` is unset (emails print to terminal).
- Automatically selects `bwrap` sandbox backend when Bubblewrap is available (verify via `GET /health/`).

## 2. Recommended Production Topology

```text
Internet (HTTPS 443)
   │
   ▼
Reverse Proxy (Nginx / Caddy)
   - TLS termination, HTTP→HTTPS redirect
   - Request body limit (client_max_body_size 512k)
   - Upstream rate limiting / DDoS protection
   - Serves /static/ directly from STATIC_ROOT
   │
   ▼
Gunicorn (non-root OS user `ormwb`)
   - Managed by systemd (Restart=always)
   - SANDBOX_BACKEND=bwrap (explicit fail-closed)
   - Shared cache (Redis) for cross-worker rate limiting
   │
   ├── PostgreSQL (Main App DB: sessions, auth, admin)
   ├── Local SSD Volume: SESSION_DB_DIR (mode 0700, quota-monitored)
   └── Ephemeral Bubblewrap Sandbox Workers (no net, ro mounts, rlimits)
```

## 3. Required Production Environment Variables
```env
DEBUG=False
SECRET_KEY=<64+ char random secret>
ALLOWED_HOSTS=ormworkbench.example.com
CSRF_TRUSTED_ORIGINS=https://ormworkbench.example.com
DATABASE_URL=postgresql://user:pass@host:5432/dbname?sslmode=require
SESSION_DB_DIR=/var/lib/ormworkbench/session_database
SANDBOX_BACKEND=bwrap
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_HOST_USER=contact.ormworkbench@gmail.com
EMAIL_HOST_PASSWORD=<16-char Google App Password>
DEFAULT_FROM_EMAIL=contact.ormworkbench@gmail.com
CONTACT_EMAIL=contact.ormworkbench@gmail.com
ADSENSE_ENABLED=False
```

## 4. Operational Tasks
- **Migrations & static files:**
  ```bash
  python manage.py migrate --noinput
  python manage.py collectstatic --noinput
  python manage.py check --deploy
  ```
- **Expired session DB cleanup (cron / systemd timer, e.g., every 15 minutes):**
  ```bash
  python manage.py cleanup_session_dbs --delete-expired-sessions
  ```
- **Health check endpoint:** `GET /health/` returns HTTP `200` when main DB, `SESSION_DB_DIR`, and sandbox backend are healthy (or `503` if degraded).
- **Logging:** Structured stdout logs controlled via `DJANGO_LOG_LEVEL` and `APP_LOG_LEVEL`. Ship stdout to journald/Loki/CloudWatch.
- **Disk monitoring:** Alert when `SESSION_DB_DIR` volume exceeds 75% usage.
- **Firewall:** Allow only ports `80`/`443` publicly; block direct access to Gunicorn, PostgreSQL, and Redis.
- **Backup & recovery:** Back up PostgreSQL daily with point-in-time recovery. Session SQLite databases are intentionally ephemeral playground data and do not require backups.
- **Graceful shutdown:** Send `SIGTERM` to Gunicorn; `--die-with-parent` ensures any active Bubblewrap workers terminate cleanly.

## 5. Container / Stronger Isolation Note
If running Django itself inside Docker, note that Bubblewrap requires user-namespace creation inside the container (often restricted by default seccomp profiles). In container platforms, prefer either:
- Running Django on a hardened VM with `bwrap` enabled, OR
- Dispatching untrusted worker jobs to dedicated rootless container/gVisor/Firecracker execution infrastructure without exposing the Docker socket to user code.

