# Database Design — ORM Workbench

## 1. Dual-Database Architecture

ORM Workbench separates framework state from user playground state:

| Store | Engine | Location / Config | Purpose |
|---|---|---|---|
| **Main Application Database** | PostgreSQL (recommended in prod) or SQLite (local fallback) | `DATABASE_URL` (`DATABASES["default"]`) | `django_session`, `auth_*`, `django_content_type`, `django_admin_log`, `django_migrations` |
| **Session SQLite Databases** | SQLite 3 | `SESSION_DB_DIR/session_<sha256[:32]>/session.db` | Per-session `compiler_author`, `compiler_book`, `compiler_library`, `compiler_library_books`, and user custom models |

`settings.DATABASES["default"]` is **never** mutated at runtime.

## 2. Session Mapping
- Django assigns a cryptographically random `session_key` stored in `django_session` and referenced by the `HttpOnly`, `SameSite=Lax` cookie `sessionid`.
- Server computes `digest = sha256(session_key).hexdigest()[:32]`.
- Derived identifiers:
  - Directory: `SESSION_DB_DIR/session_<digest>/` (permissions `0700`)
  - Database file: `SESSION_DB_DIR/session_<digest>/session.db` (permissions `0600`)
  - Dynamic Django alias: `session_<digest>`
  - Dynamic Django `app_label`: `compiler_s_<digest[:16]>`
- Raw session keys never appear on the filesystem or in log messages.

## 3. Default Session Schema (`applications/compiler/models.py`)

```mermaid
erDiagram
    AUTHOR ||--o{ BOOK : writes
    BOOK }o--o{ LIBRARY : stocked_in

    AUTHOR {
        bigint id PK
        varchar(100) name
        varchar(254) email UK
        text bio
        datetime created_at
        datetime updated_at
    }
    BOOK {
        bigint id PK
        varchar(150) title
        varchar(13) isbn UK
        bigint author_id FK
        date published_date
        int pages
        varchar(50) language
        varchar(20) genre
        datetime created_at
        datetime updated_at
    }
    LIBRARY {
        bigint id PK
        varchar(150) name
        varchar(200) location
        date established_at
        datetime created_at
        datetime updated_at
    }
```

Every fresh session is seeded inside `transaction.atomic(using=alias)` with 5 authors, 5 books (including `And Then There Were None` linked to `Agatha Christie`), and 5 libraries with M2M book links.

## 4. Isolation Mechanisms
1. **Filesystem Isolation:** Each session lives in its own `0700` directory with a `0600` DB file. Symlinks are rejected explicitly at every lookup, context entry, and cleanup step.
2. **Mount-Namespace Isolation (`bwrap`):** Only the single active session directory is bind-mounted into the sandbox at `/sandbox_db`. Sibling sessions do not exist inside the worker's mount namespace.
3. **Database Routing:** `SessionDatabaseRouter` routes `compiler` and `compiler_s_*` models strictly to the `ContextVar`-bound alias and prevents migrations on session aliases/labels.
4. **Reserved Table Protection:** `model_service.inject_app_label()` rejects custom models specifying `Meta.db_table` matching any default/Django/SQLite table name (`NON_CUSTOM_TABLES` or `sqlite_*`).
5. **SQLite Authorizer:** During user-code execution, `sqlite3.Connection.set_authorizer` denies `SQLITE_ATTACH`, `SQLITE_DETACH`, and `SQLITE_PRAGMA`.

## 5. Transaction, Locking & Reliability
- `timeout=20` seconds on SQLite connections prevents transient lock failures.
- Rollback journal mode (SQLite default) keeps `session.db-journal` inside the same bind-mounted directory as `session.db`, preserving ACID recovery if a worker is killed via `SIGKILL`.
- Per-session `threading.Lock` serializes concurrent operations against the same session DB inside a Django process.
- In-flight reference counting (`_active_alias_refs`) guarantees cleanup never deletes a session DB that is actively executing.
- Storage quota (`SANDBOX_MAX_DB_SIZE_BYTES`, default `10 MB`) counts `session.db` plus `-wal`, `-shm`, and `-journal` sidecars.
- Corrupted databases raise `SessionDatabaseError`, display a safe banner in the UI without leaking paths, and can be cleared immediately via `POST /reset/`.

## 6. Lifecycle & Cleanup
- **Creation:** Lazy on first visit to `/`, `/api/save_models/`, or `/api/execute/`.
- **Reuse:** Existing initialized databases are never overwritten or re-seeded (even if a user deletes all rows from a default table).
- **Reset (`POST /reset/`):** Flushes old session, deletes old `session_<digest>/` directory, creates new session and fresh DB.
- **Expiration:** Run `python manage.py cleanup_session_dbs --delete-expired-sessions` on a schedule (cron/systemd timer). Handles both current `session_<digest>/` directories and legacy flat `session_<digest>.db` files.

