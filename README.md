<div align="center">

<img width="100%" src="https://capsule-render.vercel.app/api?type=waving&color=0:020B12,20:061722,40:07303A,60:005C68,75:00A6A6,88:00D9C0,100:063B42&height=130&section=header&animation=fadeIn"/>

</div>

# ⚡ ORM Workbench

### A Dynamic Django ORM Playground

<p align="center">
  <strong>Learn • Experiment • Query • Understand Django ORM</strong>
</p>

<p align="center">
  A browser-based interactive playground for experimenting with Django ORM,
  models, relationships, database schemas, and queries — with isolated SQLite
  databases per browser session so multiple users can experiment simultaneously.
</p>

<p align="center">

![Python](https://img.shields.io/badge/Python-3.x-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Django](https://img.shields.io/badge/Django-6.x-092E20?style=for-the-badge&logo=django&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-Session_DB-003B57?style=for-the-badge&logo=sqlite&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Main_DB-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)
![JavaScript](https://img.shields.io/badge/JavaScript-Vanilla-F7DF1E?style=for-the-badge&logo=javascript&logoColor=black)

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

Define Django models, save them, inspect the generated tables, run ORM queries, and immediately see both the output and the generated SQL.

---

# ✨ Features

### 🔒 Per-Session Isolated SQLite Databases
- Every Django browser session automatically receives its own SQLite database file inside `session_database/`.
- File names use a deterministic SHA-256 hash (`session_<digest>.db`); raw session keys are never written to disk paths.
- Existing session databases are reused across requests without losing user records or custom tables.
- Dynamic models are scoped to a per-session `app_label` (`compiler_s_<digest>`) via AST transformation, allowing different sessions to define custom models with the exact same name without colliding in Django's global app registry.
- A `ContextVar`-backed database router routes compiler models strictly to the current session's alias while keeping Django's main database (`django_session`, `auth`, `admin`, `contenttypes`) untouched.

### 🧩 Live Model Playground
Define custom Django models directly in the browser without creating migrations manually:

```python
class Student(models.Model):
    name = models.CharField(max_length=100)
    grade = models.IntegerField()
```

### 🌱 Default Sample Models & Seed Data
Every new session is automatically initialized with three default models and sample records:

- **`Author`** (`name`, `email`, `bio`, `created_at`, `updated_at`)
- **`Book`** (`title`, `isbn`, `author` FK → `Author`, `published_date`, `pages`, `language`, `genre`, `created_at`, `updated_at`)
- **`Library`** (`name`, `location`, `books` M2M ↔ `Book`, `established_at`, `created_at`, `updated_at`)

### 🔎 Interactive ORM Query Console & Generated SQL
Run ORM queries and inspect both the evaluated result and the SQL executed against the current session's SQLite database:

```python
Author.objects.all()
Book.objects.select_related("author").filter(pages__gt=300)
Library.objects.prefetch_related("books")
Author.objects.annotate(book_count=Count("books"))
```

### 🛡️ Multi-Layer Code Validation & Isolated Subprocess Execution
- Input length (`50,000` chars) and JSON schema validation.
- AST validation (`applications/compiler/sandbox/validator.py`) enforcing:
  - Strict module import allowlist (`django.db.models`, `django.core.exceptions`, `django.utils.timezone`, `applications.compiler.models`, and specific safe symbols from `django.db`).
  - Blocked dangerous builtins (`open`, `eval`, `exec`, `getattr`, `setattr`, `delattr`, `vars`, `dir`, `type`, `compile`, `input`, `breakpoint`, `memoryview`, `exit`, `quit`, `help`, `__import__`).
  - Blocked DB/sandbox escape attributes and methods (`using`, `raw`, `extra`, `cursor`, `execute`, `executemany`, `executescript`, `schema_editor`, `connections`, `settings_dict`, `save_base`, `format`, `format_map`, and all dunder `__*` attributes).
  - Protection against custom models using reserved table names (`compiler_*` default tables, `django_*`, `auth_*`, `sqlite_*`).
- **Isolated subprocess worker** (`sandbox/runner.py` + `sandbox/worker.py`):
  - Every `save_models`, `execute_query`, and custom-model `inspect` runs in a short-lived Python `-I` subprocess outside the main Django process.
  - Scrubbed environment (no `SECRET_KEY`, `DATABASE_URL`, or host credentials), empty temporary working directory, and standalone minimal Django config pointing **only** to that session's SQLite file.
  - Because each session runs in its own process, dynamic models and reverse relations (even identical `related_name` values targeting `Author`, `Book`, or `Library`) are completely isolated across sessions.
  - POSIX resource limits: wall-clock timeout (`5s`), `RLIMIT_CPU` (`4s`), `RLIMIT_AS` (`256 MB`), `RLIMIT_FSIZE` (`20 MB`), `RLIMIT_NOFILE` (`64`), `RLIMIT_CORE` (`0`), plus `100 KB` captured stdout cap.
  - SQLite `set_authorizer` denies `ATTACH`, `DETACH`, and `PRAGMA` statements while user code executes.
- Restricted runtime `__builtins__` and `_safe_import` wrapper (`applications/compiler/sandbox/executor.py`).
- Read-only `connection` facade inside the execution environment (exposing only `alias`, `vendor`, and `queries`).
- HTML escaping in dynamically rendered frontend table cells (`templates/compiler.html`) and a clear inline error banner when a session database is corrupted or inaccessible.

### 🔄 Session Reset & Expired Session Cleanup
- **Reset (`POST /reset/` with CSRF):** Flushes the current session, deletes its old SQLite database file, creates a new session, and initializes a clean database with default tables and sample data — without affecting any other active session. Ordinary `GET /reset/` requests return HTTP 405.
- **Explicit Termination:** `terminate_session_service(request)` and `delete_session_db(session_key)` safely close connections, unregister the dynamic alias, clear session dynamic models, and remove the database file and SQLite sidecar files.
- **Cleanup Command:** `python manage.py cleanup_session_dbs` removes SQLite files belonging to expired or missing Django sessions without touching active or in-flight sessions.

---

# 🛠️ Technology Stack

| Layer | Technology | Purpose |
|---|---|---|
| Backend | Python 3.x, Django 6.x | Web framework, session management, routing |
| ORM | Django ORM | Models, QuerySets, schema editor, database router |
| Session DBs | SQLite (`session_database/`) | Isolated per-session databases |
| Main App DB | PostgreSQL (via `DATABASE_URL`) or SQLite fallback | Django sessions, auth, contenttypes, admin |
| Frontend | HTML5, CSS3, Vanilla JavaScript | Existing Workbench UI and documentation pages |

---

# 🏗️ Architecture

```text
Browser (Session A / Session B / ...)
                │
                ▼
     Django Views (views.py)
                │
                ▼
   Compiler Service (compiler_service.py)
     ├── Input validation & error formatting
     ├── AST Validator + Safe Builtins (sandbox/)
     ├── Model Service (model_service.py)
     ├── Database Service (database.py)
     └── Serializer (serializers/serializer.py)
                │
                ▼
   Session DB Manager (session_db.py)
     ├── ContextVar DB alias & app_label
     ├── SessionDatabaseRouter
     ├── Per-session lock + connection lifecycle
     └── Dynamic model registry cleanup
                │
      ┌─────────┴──────────┐
      ▼                    ▼
session_<hashA>.db   session_<hashB>.db   (SQLite, isolated)
```

---

# 📁 Project Structure

```text
orm_workbench/
├── manage.py
├── requirements.txt
├── config/
│   ├── settings.py
│   ├── urls.py
│   ├── wsgi.py
│   └── asgi.py
├── session_database/                 # Created at runtime (gitignored)
├── templates/
│   ├── compiler.html
│   └── documentation.html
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
    │   └── tests.py                  # Isolation, concurrency, security & regression tests
    └── documentation/
        ├── views.py
        └── urls.py
```

---

# 🚀 Getting Started

## Prerequisites
- Python 3.x (Django 6.0 compatible)
- Git
- `pip` / virtual environment
- Optional: PostgreSQL (if using `DATABASE_URL` for the main Django DB; SQLite is used automatically if unset)

## Installation

```bash
git clone https://github.com/YOUR_USERNAME/orm-workbench.git
cd orm_workbench
python3 -m venv venv
source venv/bin/activate      # Linux/macOS (Windows: venv\Scripts\activate)
pip install -r requirements.txt
```

## Environment Configuration

Create a `.env` file in the project root (`orm_workbench/.env`). Never commit `.env`.

```env
SECRET_KEY=replace-with-a-strong-secret-key
DEBUG=True
ALLOWED_HOSTS=127.0.0.1,localhost
TIME_ZONE=UTC

# Optional: defaults to sqlite:///BASE_DIR/db.sqlite3 if omitted
# DATABASE_URL=postgresql://user:password@host:5432/dbname?sslmode=require

# Optional when DEBUG=False (both default to True in production mode)
# SESSION_COOKIE_SECURE=True
# CSRF_COOKIE_SECURE=True
```

## Running Locally

```bash
python manage.py migrate
python manage.py runserver
```

Open:

- Compiler console: `http://127.0.0.1:8000/`
- Documentation: `http://127.0.0.1:8000/document/`

## Cleaning Up Expired Session Databases

Run manually or schedule via cron:

```bash
# Delete SQLite files for expired/missing sessions
python manage.py cleanup_session_dbs

# Also delete expired rows from django_session
python manage.py cleanup_session_dbs --delete-expired-sessions
```

---

# 🧪 Running Tests

Run the full test suite:

```bash
python manage.py test
```

If your `.env` points `DATABASE_URL` to a remote PostgreSQL database and you want to run tests locally against a temporary SQLite main database:

```bash
TEST_DB=$(mktemp /tmp/orm_wb_test_XXXXXX.sqlite3)
DATABASE_URL="sqlite:///$TEST_DB" python manage.py test --verbosity=2
rm -f "$TEST_DB"
```

The test suite covers:
- Distinct safe SQLite files per session (no raw session keys on disk)
- Default model/sample data initialization and database reuse
- Independent inserts, updates, and deletes on default tables
- Custom model isolation and identical custom model names across sessions
- Session reset isolation and old DB file deletion
- Expired session cleanup command and in-flight session protection
- Explicit session termination (`terminate_session_service`)
- 6-way concurrent request isolation (`ThreadPoolExecutor`)
- AST & runtime security restrictions (imports, builtins, `.using()`, `.raw()`, `.extra()`, `cursor()`, `ATTACH DATABASE`, reserved `db_table`)
- Malformed JSON, non-string inputs, empty/oversized code, invalid model preservation, empty tables, missing records, and corrupted session database handling

---

# 🔐 Security Notes & Known Limitations

> ⚠️ **Important:** A hardened subprocess with POSIX `rlimit`s, AST validation, restricted built-ins, and a SQLite authorizer is **significantly stronger** than in-process `exec()`, but **it is still not a complete container/kernel security boundary** against determined attackers on the public internet.

Known limitations:
1. **No kernel/network namespace or container isolation:** The subprocess worker runs under the same OS UID as the web server without seccomp, mount namespaces, network namespaces, or chroot. It can theoretically read world-readable files on the host if an unknown Python sandbox bypass were found, and `RLIMIT_NPROC` is intentionally not lowered because Linux counts it per UID across all workers/services. For public untrusted multi-tenant hosting, run the worker inside a locked-down container or microVM (e.g., Docker with `--network=none`, read-only rootfs, non-root user, or Firecracker/gVisor).
2. **Per-request subprocess startup latency:** Spawning a short-lived Python + Django worker per `save_models`/`execute_query`/custom-model `inspect` adds startup overhead (~0.2–0.5s) in exchange for strong isolation and zero reverse-relation conflicts.
3. **Configurable sandbox limits:** Override `SANDBOX_TIMEOUT_SECONDS`, `SANDBOX_CPU_LIMIT_SECONDS`, `SANDBOX_MEMORY_LIMIT_BYTES`, `SANDBOX_FSIZE_LIMIT_BYTES`, `SANDBOX_NOFILE_LIMIT`, or `SANDBOX_MAX_OUTPUT_BYTES` in Django settings if needed.
4. **Main DB concurrency on SQLite:** Per-session SQLite files isolate concurrent users completely, while Django's `default` database stores `django_session`. Under heavy concurrent session-write traffic, PostgreSQL is recommended for the main `default` database.
5. **Pre-existing `Book.genre` default:** Default seeded books omit `genre` (stored as empty string `""` because `Book.genre` has no `blank=True` / `default`). This does not affect queries but would fail `full_clean()` if a seeded `Book` is re-saved unmodified under strict validation.

---

# 📸 Screenshots

## Compiler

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
