<div align="center">

<img width="100%" src="https://capsule-render.vercel.app/api?type=waving&color=0:020B12,20:061722,40:07303A,60:005C68,75:00A6A6,88:00D9C0,100:063B42&height=130&section=header&animation=fadeIn"/>

</div>

# ⚡ ORM Workbench

### Interactive Browser-Based Django ORM Playground

<p align="center">
  <strong>Learn • Experiment • Query • Inspect Generated SQL</strong>
</p>

<p align="center">
  Define Django models, inspect dynamically created tables, run ORM queries, and view
  the generated SQL directly in the browser — with an isolated SQLite database and
  sandboxed subprocess worker for every browser session.
</p>

<p align="center">

![Python](https://img.shields.io/badge/Python-3.x-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Django](https://img.shields.io/badge/Django-6.x-092E20?style=for-the-badge&logo=django&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-Session_DB-003B57?style=for-the-badge&logo=sqlite&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Main_DB-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)
![JavaScript](https://img.shields.io/badge/JavaScript-Vanilla-F7DF1E?style=for-the-badge&logo=javascript&logoColor=black)
![License: MIT](https://img.shields.io/badge/License-MIT-00A6A6?style=for-the-badge)

</p>

---

# 🌌 Project Preview

<p align="center">
  <img
    src="https://res.cloudinary.com/xpehvn66/image/upload/v1786135608/Screenshot_From_2026-08-08_02-13-53_zefyyg.png"
    alt="ORM Workbench Compiler Interface"
    width="100%"
  >
</p>

---

# ✨ Features

### 🔒 Per-Session Isolated SQLite Databases
- Every Django browser session automatically receives its own SQLite database file in `session_database/`.
- File names use a deterministic SHA-256 hash (`session_<digest>.db`); raw session keys are never written to disk paths.
- Existing session databases are reused across requests, preserving user records and custom tables.
- Dynamic models are scoped to a per-session `app_label` (`compiler_s_<digest>`) via AST transformation, so different sessions can define models with identical names without collisions.
- A `ContextVar`-backed database router (`SessionDatabaseRouter`) keeps compiler models on the active session alias while Django's main database (`django_session`, `auth`, `admin`, `contenttypes`) remains untouched.

### 🧩 Live Model Playground & Default Seed Data
Define custom Django models in the browser without creating migrations manually:

```python
class Student(models.Model):
    name = models.CharField(max_length=100)
    grade = models.IntegerField()
```

Every new session is initialized with three default models and sample records:
- **`Author`** — `name`, `email` (unique), `bio`, `created_at`, `updated_at`
- **`Book`** — `title`, `isbn` (unique), `author` (`ForeignKey` → `Author`), `published_date`, `pages`, `language`, `genre`, `created_at`, `updated_at`
- **`Library`** — `name`, `location`, `books` (`ManyToManyField` ↔ `Book`), `established_at`, `created_at`, `updated_at`

### 🔎 Interactive ORM Query Console & Generated SQL
Run queries directly against your session database and inspect evaluated results alongside the generated SQL:

```python
Author.objects.all()
Book.objects.select_related("author").filter(pages__gt=300)
Library.objects.prefetch_related("books")
Author.objects.annotate(book_count=Count("books"))
```

### 🛡️ Multi-Layer Validation & Isolated Subprocess Sandbox
- **Input validation:** JSON object/type checks and `MAX_CODE_LENGTH = 50,000`.
- **AST validation (`sandbox/validator.py`):**
  - Strict import allowlist (`django.db.models`, `django.core.exceptions`, `django.utils.timezone`, `applications.compiler.models`, and selected symbols from `django.db`).
  - Blocked builtins (`open`, `eval`, `exec`, `getattr`, `setattr`, `delattr`, `vars`, `dir`, `type`, `compile`, `input`, `breakpoint`, `memoryview`, `exit`, `quit`, `help`, `__import__`).
  - Blocked DB/sandbox escape attributes (`using`, `raw`, `extra`, `cursor`, `execute`, `executemany`, `executescript`, `schema_editor`, `connections`, `settings_dict`, `save_base`, `format`, `format_map`, and all dunder `__*` attributes).
  - Protection against reserved `Meta.db_table` names (`compiler_*`, `django_*`, `auth_*`, `sqlite_*`).
- **Restricted runtime (`sandbox/executor.py`):** Allowlisted `SAFE_BUILTINS`, `_safe_import`, read-only `connection` facade (`alias`, `vendor`, `queries`), and bounded `LimitedStringIO` stdout buffer (`100 KB` default).
- **Subprocess isolation (`sandbox/runner.py` + `sandbox/worker.py`):**
  - Runs `save_models`, `execute_query`, and custom-model `inspect` in a short-lived Python `-I` process outside the main Django worker.
  - Scrubbed environment (no `SECRET_KEY`, `DATABASE_URL`, or host credentials), empty temporary working directory, and minimal standalone Django configuration pointing **only** to the active session's SQLite file.
  - Eliminates shared reverse-relation descriptor conflicts across sessions (identical `related_name` values targeting `Author`, `Book`, or `Library` stay completely isolated).
  - POSIX resource limits: wall-clock timeout (`5s`), `RLIMIT_CPU` (`4s`), `RLIMIT_AS` (`256 MB`), `RLIMIT_FSIZE` (`20 MB`), `RLIMIT_NOFILE` (`64`), `RLIMIT_CORE` (`0`).
  - SQLite `set_authorizer` denies `ATTACH`, `DETACH`, and `PRAGMA` statements while user code executes.
- **Frontend safety:** HTML escaping in dynamically rendered table cells (`escapeHtml()`) and an inline error banner when a session database is corrupted or inaccessible.

### 🔄 Session Reset & Expired Session Cleanup
- **Reset (`POST /reset/`, CSRF-protected):** Flushes the current session, deletes its old SQLite database file, creates a new session, and initializes a fresh database with default tables and sample data without affecting other sessions. `GET /reset/` returns HTTP `405`.
- **Explicit termination:** `terminate_session_service(request)` and `delete_session_db(session_key)` safely close connections, unregister aliases, clear dynamic models, and remove the SQLite file and sidecar files.
- **Scheduled cleanup command:** `python manage.py cleanup_session_dbs` (with optional `--delete-expired-sessions`) removes SQLite files belonging to expired or missing Django sessions while skipping active and in-flight sessions.

### 📬 Built-In Contact Form
- Public page at `/contact/` and CSRF-protected JSON API at `POST /contact/api/submit/`.
- Categories: **Bug Report**, **Feature Request**, **Feedback**, **General Inquiry**, **Other**.
- Sends formatted emails to **`contact.ormworkbench@gmail.com`** with `Reply-To` set to the submitter's address.
- Server-side validation, max-length checks, header-injection checks, hidden honeypot field, and per-IP cache rate limiting (default: 5 submissions/hour).

### 🌐 Website Pages, SEO & Future AdSense Preparation
- Public pages: **About** (`/about/`), **Contact** (`/contact/`), **Privacy Policy** (`/privacy-policy/`), **Terms and Conditions** (`/terms/`).
- Shared responsive footer linking all four pages across every route.
- Unique `<title>`, `<meta name="description">`, and `<link rel="canonical">` tags, semantic HTML, `/sitemap.xml` (public pages only), and `/robots.txt`.
- Reusable disabled-by-default AdSlot (`templates/partials/ad_slot.html`) and head integration point (`templates/partials/adsense_head.html`). **AdSense is currently disabled** — zero scripts load, zero fake ads or blank spaces appear, and the ORM editor/results stay ad-free.

---

# 🛠️ Technology Stack

| Layer | Technology | Purpose |
|---|---|---|
| Backend | Python 3.x, Django 6.x | Web framework, sessions, routing, sitemaps |
| ORM | Django ORM | Models, QuerySets, schema editor, database router |
| Session DBs | SQLite (`session_database/`) | Isolated per-session databases |
| Main App DB | PostgreSQL (via `DATABASE_URL`) or SQLite fallback | Sessions, auth, contenttypes, admin |
| Sandbox | `ast`, `SAFE_BUILTINS`, `subprocess` (`python -I`), POSIX `rlimit`, SQLite authorizer | Multi-layer execution isolation |
| Email | Django Email (`smtp.gmail.com` or `console.EmailBackend`) | Contact form delivery |
| Frontend | HTML5, CSS3, Vanilla JavaScript | Console, documentation, contact, and info pages |

---

# 🏗️ Architecture

```text
Browser (Session A / Session B / ...)
                │
                ▼
     Django Views (urls.py / views.py)
                │
                ▼
   Compiler Service (compiler_service.py)
     ├── Input validation & concise error formatting
     ├── AST Validator (sandbox/validator.py)
     └── Session DB Manager (session_db.py)
           ├── ContextVar alias & app_label
           ├── SessionDatabaseRouter
           ├── Per-session lock + connection lifecycle
           └── Initialize / reset / cleanup
                │
                ▼
   Subprocess Runner (sandbox/runner.py)
     └── python -I sandbox/worker.py
           ├── Scrubbed env & empty temp cwd
           ├── POSIX rlimits + wall-clock timeout
           ├── SAFE_BUILTINS + _safe_import
           ├── ReadOnlyConnectionView + LimitedStringIO
           └── SQLite set_authorizer (no ATTACH/DETACH/PRAGMA)
                │
      ┌─────────┴──────────┐
      ▼                    ▼
session_<hashA>.db   session_<hashB>.db   (isolated SQLite)
```

---

# 🔌 Routes & API Reference

| Route | Method | Auth / CSRF | Description |
|---|---|---|---|
| `/` | `GET` | Public | Interactive ORM Workbench console |
| `/reset/` | `POST` | CSRF required | Reset current session & recreate clean SQLite DB (`GET` → `405`) |
| `/api/save_models/` | `POST` | CSRF required | Validate, compile, and persist custom models for the current session |
| `/api/execute/` | `POST` | CSRF required | Execute ORM query/code in isolated worker and return output + SQL |
| `/document/` | `GET` | Public | Built-in Django ORM documentation guide |
| `/contact/` | `GET` | Public | Contact & feedback form |
| `/contact/api/submit/` | `POST` | CSRF required | Validate & email contact form submission (rate-limited) |
| `/about/` | `GET` | Public | About ORM Workbench |
| `/privacy-policy/` | `GET` | Public | Privacy Policy (includes future AdSense disclosure) |
| `/terms/` | `GET` | Public | Terms and Conditions |
| `/sitemap.xml` | `GET` | Public | XML sitemap of public informational pages |
| `/robots.txt` | `GET` | Public | Crawler rules (disallows `/admin/`, `/reset/`, `/api/`, `/contact/api/`) |
| `/admin/` | `GET` | Django Admin | Admin site |

---

# 📁 Project Structure

```text
orm_workbench/
├── manage.py
├── requirements.txt
├── .env.example                      # Template environment variables
├── .gitignore                        # Excludes .env, venv/, session_database/
├── config/
│   ├── context_processors.py         # Non-secret site metadata & AdSense flags
│   ├── settings.py                   # Env-driven Django configuration
│   ├── sitemaps.py                   # Public-page XML sitemap
│   ├── tests.py                      # Pages, SEO, sitemap, robots.txt & AdSense tests
│   ├── urls.py                       # Root URL routing
│   ├── views.py                      # About, Privacy Policy, Terms & robots.txt
│   ├── wsgi.py
│   └── asgi.py
├── session_database/                 # Created at runtime (gitignored)
├── templates/
│   ├── partials/
│   │   ├── ad_slot.html              # Reusable disabled-by-default AdSlot component
│   │   ├── adsense_head.html         # Future AdSense <head> script integration point
│   │   └── footer.html               # Shared responsive footer navigation
│   ├── about.html
│   ├── base_page.html                # Shared layout for informational/legal pages
│   ├── compiler.html
│   ├── contact.html
│   ├── documentation.html
│   ├── privacy_policy.html
│   └── terms.html
├── static/
└── applications/
    ├── compiler/
    │   ├── management/commands/
    │   │   └── cleanup_session_dbs.py
    │   ├── migrations/
    │   │   └── 0001_initial.py
    │   ├── sandbox/
    │   │   ├── executor.py           # Safe builtins, read-only connection, bounded stdout
    │   │   ├── runner.py             # Isolated subprocess launcher with POSIX rlimits
    │   │   ├── validator.py          # AST allowlist/blocklist validation
    │   │   └── worker.py             # Standalone minimal Django sandbox worker
    │   ├── serializers/
    │   │   └── serializer.py
    │   ├── services/
    │   │   ├── compiler_service.py   # Compiler orchestration & error handling
    │   │   ├── database.py           # Default table init, seeding & temp table drop
    │   │   ├── model_service.py      # AST app_label injection & schema inspection
    │   │   └── session_db.py         # Per-session SQLite lifecycle & router
    │   ├── models.py                 # Author, Book, Library
    │   ├── views.py
    │   ├── urls.py
    │   └── tests.py                  # Isolation, concurrency, sandbox & regression tests
    ├── contact/
    │   ├── services/
    │   │   └── contact_service.py    # Validation, rate limiting & email delivery
    │   ├── apps.py
    │   ├── views.py
    │   ├── urls.py
    │   └── tests.py                  # Contact form API & security tests
    └── documentation/
        ├── views.py
        └── urls.py
```

---

# 🚀 Getting Started

## Prerequisites
- Python 3.x (Django 6.0 compatible)
- Git and `pip`
- Optional: PostgreSQL (defaults to local SQLite `db.sqlite3` if `DATABASE_URL` is omitted)

## 1. Install

```bash
git clone https://github.com/YOUR_USERNAME/orm-workbench.git
cd orm_workbench
python3 -m venv venv
source venv/bin/activate      # Linux/macOS (Windows: venv\Scripts\activate)
pip install -r requirements.txt
```

## 2. Configure Environment

```bash
cp .env.example .env
```

Edit `.env` with your local or production values. **Never commit `.env`.**

## 3. Migrate and Run

```bash
python manage.py migrate
python manage.py runserver
```

Open:
- Console: `http://127.0.0.1:8000/`
- Documentation: `http://127.0.0.1:8000/document/`
- About: `http://127.0.0.1:8000/about/`
- Contact: `http://127.0.0.1:8000/contact/`
- Privacy Policy: `http://127.0.0.1:8000/privacy-policy/`
- Terms: `http://127.0.0.1:8000/terms/`

## 4. Clean Up Expired Session Databases

Run manually or schedule via cron:

```bash
# Delete SQLite files for expired/missing sessions
python manage.py cleanup_session_dbs

# Also delete expired rows from django_session
python manage.py cleanup_session_dbs --delete-expired-sessions
```

---

# ⚙️ Environment Variables Reference

All configuration lives in `.env` (see [`.env.example`](.env.example)).

| Variable | Default | Notes |
|---|---|---|
| `SECRET_KEY` | Dev fallback only when `DEBUG=True` | **Required** when `DEBUG=False` |
| `DEBUG` | `True` | Set `False` in production |
| `ALLOWED_HOSTS` | `127.0.0.1,localhost` | Comma-separated hostnames |
| `CSRF_TRUSTED_ORIGINS` | `""` | Comma-separated HTTPS origins for production |
| `LANGUAGE_CODE` | `en-us` | Django language code |
| `TIME_ZONE` | `UTC` | Django time zone |
| `DATABASE_URL` | `sqlite:///BASE_DIR/db.sqlite3` | PostgreSQL URL recommended in production |
| `DB_CONN_MAX_AGE` | `600` | Persistent connection age in seconds |
| `SESSION_DB_DIR` | `BASE_DIR/session_database` | Directory storing isolated session SQLite files |
| `STATIC_URL` | `/static/` | Static assets URL prefix |
| `SESSION_COOKIE_SECURE` | `True` (when `DEBUG=False`) | Require HTTPS for session cookies |
| `CSRF_COOKIE_SECURE` | `True` (when `DEBUG=False`) | Require HTTPS for CSRF cookies |
| `SECURE_SSL_REDIRECT` | `True` (when `DEBUG=False`) | Redirect HTTP → HTTPS |
| `EMAIL_BACKEND` | `console.EmailBackend` | Set `smtp.EmailBackend` to send real Gmail emails |
| `EMAIL_HOST` | `smtp.gmail.com` | SMTP server host |
| `EMAIL_PORT` | `587` | SMTP server port |
| `EMAIL_USE_TLS` | `True` | Enable TLS for SMTP |
| `EMAIL_HOST_USER` | `""` | Gmail sender account (`contact.ormworkbench@gmail.com`) |
| `EMAIL_HOST_PASSWORD` | `""` | **Google App Password** (not your account password) |
| `EMAIL_TIMEOUT` | `10` | SMTP timeout in seconds |
| `DEFAULT_FROM_EMAIL` | `contact.ormworkbench@gmail.com` | Sender address |
| `CONTACT_EMAIL` | `contact.ormworkbench@gmail.com` | Recipient for contact form submissions |
| `CONTACT_RATE_LIMIT_MAX` | `5` | Max contact submissions per IP per window |
| `CONTACT_RATE_LIMIT_WINDOW_SECONDS` | `3600` | Rate-limit window in seconds |
| `SANDBOX_TIMEOUT_SECONDS` | `5.0` | Wall-clock limit per compiler run |
| `SANDBOX_CPU_LIMIT_SECONDS` | `4` | `RLIMIT_CPU` per worker |
| `SANDBOX_MEMORY_LIMIT_BYTES` | `268435456` (256 MB) | `RLIMIT_AS` per worker |
| `SANDBOX_FSIZE_LIMIT_BYTES` | `20971520` (20 MB) | `RLIMIT_FSIZE` per worker |
| `SANDBOX_NOFILE_LIMIT` | `64` | `RLIMIT_NOFILE` per worker |
| `SANDBOX_MAX_OUTPUT_BYTES` | `100000` (100 KB) | Captured stdout limit |
| `ADSENSE_ENABLED` | `False` | Keep `False` until AdSense approval |
| `ADSENSE_PUBLISHER_ID` | `""` | Real `ca-pub-...` ID after approval |
| `ADSENSE_SLOT_HOMEPAGE` | `""` | Optional ad-unit slot ID |
| `ADSENSE_SLOT_DOCUMENTATION` | `""` | Optional ad-unit slot ID |
| `ADSENSE_SLOT_ARTICLE` | `""` | Optional ad-unit slot ID |
| `ADSENSE_SLOT_SIDEBAR` | `""` | Optional ad-unit slot ID |

---

# 📬 Contact Form & Gmail SMTP Setup

Direct email: **`contact.ormworkbench@gmail.com`**

> **Why wasn't my test email received?**
> If `EMAIL_BACKEND` is missing from `.env`, Django defaults to `console.EmailBackend`, which prints the email to the `runserver` terminal and returns success **without** sending anything to Gmail. Always add the SMTP variables below to `.env` and **restart `runserver`**.

### Gmail SMTP Configuration (`.env`)
```env
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_HOST_USER=contact.ormworkbench@gmail.com
EMAIL_HOST_PASSWORD=your_16_char_google_app_password
DEFAULT_FROM_EMAIL=contact.ormworkbench@gmail.com
CONTACT_EMAIL=contact.ormworkbench@gmail.com
```

### Creating a Google App Password
1. Sign in to `contact.ormworkbench@gmail.com`.
2. Go to **Google Account → Security** and enable **2-Step Verification**.
3. Open **Security → App passwords** (or search `"App passwords"` in Account settings).
4. Create an app password named `ORM Workbench` and copy the 16-character password (remove spaces).
5. Paste it into `.env` as `EMAIL_HOST_PASSWORD` and restart the server.

### Testing Locally Without SMTP
```env
EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend
```
Submit the form at `http://127.0.0.1:8000/contact/` and inspect the full rendered email in your terminal output.

---

# 🌐 Future Google AdSense Integration

**AdSense is disabled by default.** Before enabling ads after hosting and approval:
1. Serve your exact Google-provided `ads.txt` entry at `/ads.txt` (no fake entries are committed).
2. Implement a cookie/consent management platform (CMP) where required for visitors and update the Privacy Policy date.
3. Set `ADSENSE_ENABLED=True`, `ADSENSE_PUBLISHER_ID=ca-pub-...`, and your real ad-unit IDs in `.env`.
4. Submit `/sitemap.xml` in Google Search Console.

Integration files:
- `<head>` verification/loader script: [`templates/partials/adsense_head.html`](templates/partials/adsense_head.html)
- Reusable AdSlot component: [`templates/partials/ad_slot.html`](templates/partials/ad_slot.html)

---

# 🧪 Running Tests

Run the full automated test suite (44 tests across `config`, `applications.contact`, and `applications.compiler`):

```bash
python manage.py test
```

If `.env` points `DATABASE_URL` to a remote PostgreSQL database and you want to run tests locally against a temporary SQLite main database:

```bash
TEST_DB=$(mktemp /tmp/orm_wb_test_XXXXXX.sqlite3)
DATABASE_URL="sqlite:///$TEST_DB" python manage.py test --verbosity=2
rm -f "$TEST_DB"
```

System & diff checks:
```bash
python manage.py check
git diff --check
```

Coverage includes:
- Per-session SQLite file creation, reuse, CRUD isolation, custom models, same-name models, and reverse-relation isolation
- Session reset (`POST` + CSRF), expired DB cleanup command, in-flight cleanup protection, and 6-way concurrent isolation
- Subprocess timeout, memory limit, output truncation, AST/runtime security blocks, SQLite authorizer, reserved `db_table`, error formatting, and corrupted DB recovery
- Contact form rendering, email delivery with `Reply-To`, validation, header injection, honeypot, rate limiting, CSRF, SMTP failure handling, and console backend
- Public pages (About, Contact, Privacy Policy, Terms), footer navigation, SEO metadata, `/sitemap.xml`, `/robots.txt`, and AdSense-disabled verification

---

# 🔐 Security Notes & Known Limitations

> ⚠️ **Important:** Subprocess isolation with POSIX `rlimit`s, AST validation, restricted built-ins, and a SQLite authorizer is **much stronger** than in-process `exec()`, but **it is not a complete container/kernel security boundary** against determined attackers on the public internet.

1. **No container/kernel namespace isolation:** The sandbox worker runs under the same OS UID without seccomp, mount/network namespaces, or chroot. `RLIMIT_NPROC` is intentionally not lowered because Linux applies it per UID across all processes. For untrusted public multi-tenant hosting, run user code inside a locked-down container or microVM (e.g., Docker with `--network=none`, read-only rootfs, non-root user, or Firecracker/gVisor).
2. **Per-request subprocess startup cost:** Spawning a short-lived Python + Django worker per `save_models`, `execute_query`, and custom-model `inspect` adds startup overhead (~0.2–0.5s) in exchange for strong process and reverse-relation isolation.
3. **Rate-limit cache backend:** Default `LocMemCache` is per-process and resets on restart. For multi-worker deployments, configure a shared cache backend (e.g., Redis or database cache).
4. **Main DB concurrency on SQLite:** Per-session SQLite files isolate concurrent users completely, while `default` stores `django_session`. Use PostgreSQL for `DATABASE_URL` under heavy concurrent traffic.
5. **Pre-existing `Book.genre` default:** Default seeded books omit `genre` (stored as `""` because `Book.genre` has no `blank=True`/`default`), which does not affect queries but fails `full_clean()` if a seeded `Book` is re-saved unmodified.

---

# 📸 Screenshots

<p align="center">
  <img
    src="https://res.cloudinary.com/xpehvn66/image/upload/v1786135608/Screenshot_From_2026-08-08_02-13-53_zefyyg.png"
    alt="ORM Workbench Compiler"
    width="100%"
  >
</p>

<p align="center">
  <img
    src="https://res.cloudinary.com/xpehvn66/image/upload/v1786135800/Screenshot_From_2026-08-08_02-19-07_jxdwhr.png"
    alt="ORM Workbench Compiler"
    width="100%"
  >
</p>

---

# 📜 License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.

---

# 👨‍💻 Author

## Ambadi Kannan M

**Python Developer • Django Developer • Backend Enthusiast**

<div align="center">

<img width="100%" src="https://capsule-render.vercel.app/api?type=waving&color=0:063B42,12:00D9C0,25:00A6A6,40:005C68,60:07303A,80:061722,100:020B12&height=130&section=footer&animation=fadeIn"/>

</div>
