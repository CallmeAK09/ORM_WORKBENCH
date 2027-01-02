# Low-Level Design (LLD) — ORM Workbench

## 1. Module Structure

```text
applications/compiler/
├── management/commands/cleanup_session_dbs.py   # Cron/manual expired session DB cleanup
├── sandbox/
│   ├── validator.py      # ASTValidator, validate_code, is_import_allowed
│   ├── executor.py       # SAFE_BUILTINS, _safe_import, ReadOnlyConnectionView, LimitedStringIO, enforce_validation, capture_stdout
│   ├── runner.py         # is_bwrap_available, get_sandbox_backend, run_in_sandbox
│   └── worker.py         # Standalone minimal Django worker reading/writing JSON on stdio
├── serializers/
│   └── serializer.py     # serialize_value, get_record_dict, get_field_names
├── services/
│   ├── session_db.py     # SessionDatabaseRouter, session_db_context, delete_session_db, cleanup_expired_session_dbs
│   ├── database.py       # initialize_session_database, reset_default_tables, drop_temp_tables
│   ├── model_service.py  # inject_app_label (AST), get_tables_data
│   └── compiler_service.py  # Request validation, rate limiting, orchestration
├── models.py             # Author, Book, Library
├── views.py              # Thin HTTP handlers
└── urls.py               # Route bindings
```

## 2. Important Interfaces & Contracts

### `runner.run_in_sandbox(...) -> dict`
- Inputs: `mode` (`"inspect" | "save_models" | "execute_query"`), `db_path: Path`, `app_label: str`, `models_code`, `old_models_code`, `query_code`.
- Enforces before spawning:
  1. Per-session SQLite storage quota (`SANDBOX_MAX_DB_SIZE_BYTES`, default `10 MB`, skipped for `inspect`).
  2. Process-level concurrency cap (`BoundedSemaphore(SANDBOX_MAX_CONCURRENT_EXECUTIONS)`, default `4`, wait timeout `2s`).
- Selects runtime backend (`SANDBOX_BACKEND`: `auto | bwrap | subprocess`):
  - `bwrap`: maps `db_path.parent` → `/sandbox_db`, mounts only `applications/compiler` → `/app/applications/compiler` read-only, runs `python -I /app/applications/compiler/sandbox/worker.py`.
  - `subprocess`: runs `python -I worker.py` in an empty temp cwd with scrubbed env.
- Applies POSIX `rlimit`s (`RLIMIT_CORE=0`, `RLIMIT_CPU`, `RLIMIT_AS`, `RLIMIT_FSIZE`, `RLIMIT_NOFILE`) and `os.setsid()` for clean process-group kill on timeout.
- Communicates single JSON request over `stdin` and single JSON response over `stdout`.

### `session_db.session_db_context(session_key, initialize=True)`
- Ensures `SESSION_DB_DIR` exists (`0700`, non-symlink).
- Creates `session_<sha256[:32]>/` (`0700`, non-symlink) and `session.db` (`0600`, non-symlink).
- Increments `_active_alias_refs[alias]` before acquiring per-session `_session_locks[alias]`.
- Dynamically registers alias in `connections.databases` without touching `settings.DATABASES["default"]`.
- Binds `ContextVar`s `_current_db_alias` and `_current_session_app_label`.
- Calls `initialize_session_database(conn)` if missing tables.
- On exit: enforces `0600` on `session.db`, clears debug cursors, closes SQLite connection, removes thread-local wrapper, resets `ContextVar`s, decrements `_active_alias_refs`, and evicts alias when refcount reaches 0.

## 3. Sequence Diagrams

### 3.1 User Code Execution
```mermaid
sequenceDiagram
    actor User
    participant Browser
    participant View as compiler.views.execute_query
    participant Svc as compiler_service.execute_query_service
    participant RL as Cache Rate Limiter
    participant SDB as session_db_context
    participant Runner as sandbox.runner
    participant Worker as bwrap -> worker.py
    participant SQLite as session_<hash>/session.db

    User->>Browser: Click Run Query
    Browser->>View: POST /api/execute/ (JSON + X-CSRFToken)
    View->>Svc: execute_query_service(request)
    Svc->>RL: check per-IP quota
    RL-->>Svc: allowed
    Svc->>Svc: check Content-Type, body size, JSON, validate_code()
    Svc->>SDB: enter(session_key)
    SDB->>SQLite: ensure initialized (0700/0600)
    Svc->>Runner: run_in_sandbox(mode="execute_query")
    Runner->>Runner: check DB quota & acquire semaphore
    Runner->>Worker: spawn bwrap + python -I worker.py (JSON stdin)
    Worker->>Worker: AST validate + enable SQLite set_authorizer
    Worker->>SQLite: execute ORM query (capped rows & stdout)
    SQLite-->>Worker: rows + captured SQL
    Worker->>Worker: disable authorizer, close conn, JSON stdout
    Worker-->>Runner: exit 0
    Runner-->>Svc: {status, output, tables_data}
    SDB->>SDB: close conn, reset ContextVar, evict alias
    Svc-->>Browser: JsonResponse
```

### 3.2 Session Creation
```mermaid
sequenceDiagram
    participant Browser
    participant MW as SessionMiddleware
    participant Svc as build_context_service
    participant MainDB as Main App DB
    participant SDB as session_db_context

    Browser->>MW: GET / (no sessionid cookie)
    MW->>Svc: request.session (empty)
    Svc->>MW: ensure_session_key() -> session.create()
    MW->>MainDB: INSERT INTO django_session
    Svc->>SDB: session_db_context(new_key)
    SDB-->>Svc: new isolated session_<hash>/session.db
    Svc-->>Browser: 200 HTML + Set-Cookie: sessionid (HttpOnly, SameSite=Lax)
```

### 3.3 Database Initialization
```mermaid
sequenceDiagram
    participant SDB as session_db_context
    participant DB as database.initialize_session_database
    participant SQLite as session.db

    SDB->>DB: initialize_session_database(conn)
    DB->>SQLite: introspection.table_names()
    alt Missing Author/Book/Library tables
        DB->>SQLite: schema_editor.create_model(Author, Book, Library)
        DB->>SQLite: atomic seed (5 Authors, 5 Books, 5 Libraries)
    else Already initialized
        DB-->>SDB: return False (preserve all existing data)
    end
```

### 3.4 Dynamic ORM Model Registration
```mermaid
sequenceDiagram
    participant Svc as save_model_service
    participant Worker as worker.py (isolated process)
    participant MS as model_service.inject_app_label
    participant SQLite as session.db

    Svc->>Worker: mode="save_models", app_label="compiler_s_<16hex>"
    Worker->>MS: AST parse + inject Meta.app_label + reject reserved db_table
    Worker->>Worker: exec(scoped_code) with SAFE_BUILTINS & SQLite authorizer
    alt Code changed
        Worker->>SQLite: drop_temp_tables(is_session_db=True)
    end
    Worker->>SQLite: get_tables_data() -> create_model / add_field
    Worker-->>Svc: {status: "success", tables_data}
    Note over Worker: Process exits; Django app registry is discarded.<br/>Zero cross-session reverse-relation conflicts.
```

### 3.5 Database Access Routing
```mermaid
sequenceDiagram
    participant ORM as Django ORM (Main Process)
    participant Router as SessionDatabaseRouter
    participant CV as ContextVar(_current_db_alias)
    participant MainDB as default DB
    participant SessDB as session_<hash> DB

    ORM->>Router: db_for_read(Session)
    Router-->>ORM: None (uses default)
    ORM->>MainDB: SELECT django_session

    ORM->>Router: db_for_read(Author)
    Router->>CV: get()
    CV-->>Router: "session_<hash>"
    Router-->>ORM: "session_<hash>"
    ORM->>SessDB: SELECT compiler_author
```

### 3.6 Execution Timeout
```mermaid
sequenceDiagram
    participant Runner as sandbox.runner
    participant PG as Process Group (bwrap + worker)
    participant Svc as compiler_service

    Runner->>PG: Popen(..., preexec_fn=setsid + rlimits)
    Runner->>PG: communicate(timeout=SANDBOX_TIMEOUT_SECONDS)
    Note over PG: Infinite loop exceeds timeout
    Runner->>PG: os.killpg(proc.pid, SIGKILL)
    PG-->>Runner: terminated
    Runner->>Runner: release semaphore & log warning
    Runner-->>Svc: {status: "error", output: "Execution timed out..."}
```

### 3.7 Worker Failure / Memory Limit
```mermaid
sequenceDiagram
    participant Runner as sandbox.runner
    participant Worker as bwrap / worker.py
    participant Svc as compiler_service

    Runner->>Worker: spawn with RLIMIT_AS=256MB, RLIMIT_CPU=4s
    alt MemoryError caught inside Python
        Worker-->>Runner: exit 0, {status: "error", output: "Execution stopped: memory limit exceeded."}
    else Killed by OS signal (SIGKILL / SIGXCPU / SIGXFSZ)
        Worker-->>Runner: returncode < 0
        Runner->>Runner: _describe_termination(returncode)
        Runner-->>Svc: {status: "error", output: generic limit message}
    else Invalid/empty stdout
        Runner-->>Svc: {status: "error", output: safe fallback message}
    end
```

### 3.8 Session Cleanup
```mermaid
sequenceDiagram
    participant Cmd as manage.py cleanup_session_dbs
    participant Cleanup as cleanup_expired_session_dbs
    participant MainDB as django_session
    participant Lock as _session_locks / _active_alias_refs
    participant FS as session_database/

    Cmd->>Cleanup: run(delete_expired_sessions)
    Cleanup->>MainDB: query active session_keys (expire_date > now)
    loop Each entry in session_database/
        alt Entry is symlink
            Cleanup->>Cleanup: skip & record error
        else Active session
            Cleanup->>Cleanup: keep
        else Expired/orphan session
            Cleanup->>Lock: acquire(blocking=False)
            alt In-flight request holds lock/ref
                Cleanup->>Cleanup: keep (never delete active DB)
            else Idle
                Cleanup->>FS: close conn, clear models, rmtree/unlink
            end
        end
    end
    opt --delete-expired-sessions
        Cleanup->>MainDB: DELETE expired session rows
    end
```

