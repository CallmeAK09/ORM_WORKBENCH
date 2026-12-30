import contextlib
import contextvars
import hashlib
import logging
import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.db import DatabaseError, connections
from django.utils import timezone

logger = logging.getLogger(__name__)


class SessionDatabaseError(Exception):
    """Raised when a session SQLite database is corrupted or inaccessible."""

DEFAULT_APP_LABEL = "compiler"
SESSION_APP_LABEL_PREFIX = "compiler_s_"
SESSION_ALIAS_PREFIX = "session_"
DEFAULT_MODEL_NAMES = frozenset({"author", "book", "library"})
SQLITE_SIDECAR_SUFFIXES = ("", "-wal", "-shm", "-journal")
_DIGEST_LENGTH = 32
_APP_LABEL_DIGEST_LENGTH = 16
_SESSION_DB_FILENAME_RE = re.compile(rf"^session_([0-9a-f]{{{_DIGEST_LENGTH}}})\.db$")

# Per-thread / per-async-task context (never shared mutable globals)
_current_db_alias: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "compiler_session_db_alias", default=None
)
_current_session_app_label: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "compiler_session_app_label", default=None
)

# Synchronizes dynamic alias registry mutations and per-session lock lookup
_registry_lock = threading.Lock()
_session_locks: dict[str, threading.Lock] = {}
_active_alias_refs: dict[str, int] = {}


@dataclass(frozen=True)
class SessionDBInfo:
    session_key: str
    alias: str
    db_path: Path
    app_label: str
    connection: object


def get_session_db_dir() -> Path:
    configured = getattr(settings, "SESSION_DB_DIR", None)
    if configured is not None:
        return Path(configured).resolve()
    return (Path(settings.BASE_DIR) / "session_database").resolve()


def ensure_session_db_dir() -> Path:
    db_dir = get_session_db_dir()
    db_dir.mkdir(parents=True, exist_ok=True)
    return db_dir


def get_session_digest(session_key: str) -> str:
    if not session_key or not isinstance(session_key, str):
        raise ValueError("A non-empty string session_key is required.")
    return hashlib.sha256(session_key.encode("utf-8")).hexdigest()[:_DIGEST_LENGTH]


def get_session_db_filename(session_key: str) -> str:
    return f"{SESSION_ALIAS_PREFIX}{get_session_digest(session_key)}.db"


def get_session_db_path(session_key: str) -> Path:
    db_dir = get_session_db_dir()
    filename = get_session_db_filename(session_key)
    db_path = (db_dir / filename).resolve()
    if db_path.parent != db_dir:
        raise ValueError("Resolved session database path escapes session database directory.")
    return db_path


def get_session_alias(session_key: str) -> str:
    return f"{SESSION_ALIAS_PREFIX}{get_session_digest(session_key)}"


def get_session_app_label(session_key: str) -> str:
    return f"{SESSION_APP_LABEL_PREFIX}{get_session_digest(session_key)[:_APP_LABEL_DIGEST_LENGTH]}"


def get_current_db_alias() -> str | None:
    return _current_db_alias.get()


def get_current_session_app_label() -> str | None:
    return _current_session_app_label.get()


def get_current_session_connection():
    alias = _current_db_alias.get()
    if alias is None:
        return None
    return connections[alias]


def session_db_exists(session_key: str) -> bool:
    return get_session_db_path(session_key).exists()


def ensure_session_key(request) -> str:
    """
    Guarantee that the request has a persisted Django session key.
    """
    if not request.session.session_key:
        request.session.create()
    return request.session.session_key


def _get_session_lock(alias: str) -> threading.Lock:
    with _registry_lock:
        lock = _session_locks.get(alias)
        if lock is None:
            lock = threading.Lock()
            _session_locks[alias] = lock
        return lock


def _build_sqlite_config(db_path: Path) -> dict:
    return {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": str(db_path),
        "ATOMIC_REQUESTS": False,
        "AUTOCOMMIT": True,
        "CONN_MAX_AGE": 0,
        "CONN_HEALTH_CHECKS": False,
        "DISABLE_SERVER_SIDE_CURSORS": False,
        "OPTIONS": {"timeout": 20},
        "TIME_ZONE": None,
        "TEST": {
            "CHARSET": None,
            "COLLATION": None,
            "MIGRATE": False,
            "MIRROR": None,
            "NAME": None,
        },
        "USER": "",
        "PASSWORD": "",
        "HOST": "",
        "PORT": "",
    }


def register_session_alias(alias: str, db_path: Path) -> None:
    """
    Register a SQLite database alias in Django's ConnectionHandler without
    mutating settings.DATABASES['default'].
    """
    with _registry_lock:
        existing = connections.databases.get(alias)
        db_name = str(db_path)
        if existing is None or existing.get("NAME") != db_name:
            connections.databases[alias] = _build_sqlite_config(db_path)


def close_session_connection(alias: str) -> None:
    """
    Safely close the connection for `alias` on the current thread if it has
    been initialized.
    """
    if alias in connections.databases:
        try:
            conn = connections[alias]
            if conn.connection is not None:
                conn.close()
        except Exception:
            logger.debug("Ignoring error while closing connection for alias %s", alias, exc_info=True)


def _clear_thread_local_wrapper(alias: str) -> None:
    try:
        if hasattr(connections, "_connections") and hasattr(connections._connections, alias):
            wrapper = getattr(connections._connections, alias)
            try:
                if wrapper.connection is not None:
                    wrapper.close()
            except Exception:
                pass
            delattr(connections._connections, alias)
    except Exception:
        logger.debug("Unable to clear thread-local wrapper for %s", alias, exc_info=True)


def _evict_alias_unlocked(alias: str) -> None:
    _clear_thread_local_wrapper(alias)
    connections.databases.pop(alias, None)
    _active_alias_refs.pop(alias, None)


def _remove_alias_if_idle(alias: str) -> bool:
    """
    Close the current thread's connection for `alias` and remove the alias from
    Django's ConnectionHandler when no requests are actively using it.
    """
    close_session_connection(alias)
    with _registry_lock:
        if _active_alias_refs.get(alias, 0) > 0:
            return False
        _evict_alias_unlocked(alias)
        return True


def _is_session_routed_model(model) -> bool:
    app_label = model._meta.app_label
    return app_label == DEFAULT_APP_LABEL or app_label.startswith(SESSION_APP_LABEL_PREFIX)


class SessionDatabaseRouter:
    """
    Routes compiler default models (Author, Book, Library) and per-session
    dynamic models to the session SQLite alias bound to the active ContextVar.
    Leaves Django's auth/sessions/contenttypes/admin apps on 'default'.
    """

    def db_for_read(self, model, **hints):
        alias = _current_db_alias.get()
        if alias and _is_session_routed_model(model):
            return alias
        return None

    def db_for_write(self, model, **hints):
        alias = _current_db_alias.get()
        if alias and _is_session_routed_model(model):
            return alias
        return None

    def allow_relation(self, obj1, obj2, **hints):
        if _is_session_routed_model(obj1) and _is_session_routed_model(obj2):
            return True
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if app_label.startswith(SESSION_APP_LABEL_PREFIX):
            return False
        if db.startswith(SESSION_ALIAS_PREFIX):
            return False
        return None


def clear_session_custom_models(app_label: str) -> None:
    """
    Remove all dynamically registered models belonging to `app_label` from
    Django's app registry without affecting default models or other sessions.
    """
    if not app_label or not app_label.startswith(SESSION_APP_LABEL_PREFIX):
        return

    removed_models = []
    with apps._lock:
        app_models = apps.all_models.pop(app_label, None)
        if app_models:
            removed_models = list(app_models.values())

    if not removed_models:
        return

    removed_set = set(removed_models)

    # Remove stale reverse descriptors attached to default models by this session's models
    from applications.compiler.models import Author, Book, Library

    for default_model in (Author, Book, Library):
        for attr_name in list(default_model.__dict__.keys()):
            descriptor = default_model.__dict__.get(attr_name)
            rel = getattr(descriptor, "rel", None)
            related_model = getattr(rel, "related_model", None)
            if related_model in removed_set:
                try:
                    delattr(default_model, attr_name)
                except AttributeError:
                    pass
            elif related_model is not None and getattr(getattr(related_model, "_meta", None), "app_label", None) == app_label:
                try:
                    delattr(default_model, attr_name)
                except AttributeError:
                    pass

    apps.clear_cache()


@contextlib.contextmanager
def session_db_context(session_key: str, initialize: bool = True):
    """
    Context manager that binds the current thread/async-task to the isolated
    SQLite database for `session_key`, initializes default tables and seed data
    if the database is new, and closes the SQLite connection on exit.
    """
    alias = get_session_alias(session_key)
    db_path = get_session_db_path(session_key)
    app_label = get_session_app_label(session_key)

    ensure_session_db_dir()
    lock = _get_session_lock(alias)

    with _registry_lock:
        _active_alias_refs[alias] = _active_alias_refs.get(alias, 0) + 1

    try:
        with lock:
            register_session_alias(alias, db_path)
            alias_token = _current_db_alias.set(alias)
            app_label_token = _current_session_app_label.set(app_label)
            conn = connections[alias]
            try:
                if initialize:
                    from .database import initialize_session_database

                    try:
                        initialize_session_database(conn)
                    except (DatabaseError, sqlite3.DatabaseError, OSError) as exc:
                        logger.exception(
                            "Failed to initialize session database for alias %s", alias
                        )
                        raise SessionDatabaseError(
                            "Your session database is corrupted or inaccessible. Please reset your session."
                        ) from exc

                yield SessionDBInfo(
                    session_key=session_key,
                    alias=alias,
                    db_path=db_path,
                    app_label=app_label,
                    connection=conn,
                )
            finally:
                try:
                    conn.force_debug_cursor = False
                    conn.queries_log.clear()
                except Exception:
                    pass
                close_session_connection(alias)
                _clear_thread_local_wrapper(alias)
                _current_db_alias.reset(alias_token)
                _current_session_app_label.reset(app_label_token)
    finally:
        with _registry_lock:
            remaining = _active_alias_refs.get(alias, 1) - 1
            if remaining <= 0:
                _evict_alias_unlocked(alias)
                _session_locks.pop(alias, None)
            else:
                _active_alias_refs[alias] = remaining


def _unlink_sqlite_files(db_path: Path) -> bool:
    deleted_any = False
    for suffix in SQLITE_SIDECAR_SUFFIXES:
        candidate = db_path.parent / (db_path.name + suffix)
        if candidate.exists():
            candidate.unlink()
            if suffix == "":
                deleted_any = True
    return deleted_any


def delete_session_db(session_key: str) -> bool:
    """
    Safely close any connection, clear registered custom models, unregister the
    database alias, and delete the SQLite file (plus sidecar files) for
    `session_key`.
    """
    if not session_key:
        return False

    alias = get_session_alias(session_key)
    db_path = get_session_db_path(session_key)
    app_label = get_session_app_label(session_key)
    lock = _get_session_lock(alias)

    with lock:
        if not _remove_alias_if_idle(alias):
            return False
        clear_session_custom_models(app_label)
        deleted = _unlink_sqlite_files(db_path)

    with _registry_lock:
        if _active_alias_refs.get(alias, 0) == 0 and alias not in connections.databases:
            _session_locks.pop(alias, None)

    return deleted


def cleanup_expired_session_dbs(delete_expired_sessions: bool = False) -> dict:
    """
    Remove SQLite database files that do not belong to any active (unexpired)
    Django session. Connections are closed safely before file deletion, and
    databases currently in use by an in-flight request are never deleted.
    """
    db_dir = get_session_db_dir()
    result = {
        "deleted_files": [],
        "kept_files": [],
        "errors": [],
        "expired_sessions_deleted": 0,
    }

    from django.contrib.sessions.models import Session

    if not db_dir.exists():
        if delete_expired_sessions:
            deleted_count, _ = Session.objects.filter(expire_date__lte=timezone.now()).delete()
            result["expired_sessions_deleted"] = deleted_count
        return result

    now = timezone.now()
    active_keys = Session.objects.filter(expire_date__gt=now).values_list("session_key", flat=True)
    active_filenames = {get_session_db_filename(key) for key in active_keys}

    for db_file in sorted(db_dir.iterdir()):
        match = _SESSION_DB_FILENAME_RE.match(db_file.name)
        if not match:
            continue

        digest = match.group(1)
        alias = f"{SESSION_ALIAS_PREFIX}{digest}"
        app_label = f"{SESSION_APP_LABEL_PREFIX}{digest[:_APP_LABEL_DIGEST_LENGTH]}"

        if db_file.name in active_filenames:
            result["kept_files"].append(db_file.name)
            continue

        lock = _get_session_lock(alias)
        acquired = lock.acquire(blocking=False)
        if not acquired:
            result["kept_files"].append(db_file.name)
            continue

        try:
            if not _remove_alias_if_idle(alias):
                result["kept_files"].append(db_file.name)
                continue

            clear_session_custom_models(app_label)
            if _unlink_sqlite_files(db_file):
                result["deleted_files"].append(db_file.name)
        except Exception as exc:
            result["errors"].append({"file": db_file.name, "error": str(exc)})
        finally:
            lock.release()
            with _registry_lock:
                if _active_alias_refs.get(alias, 0) == 0 and alias not in connections.databases:
                    _session_locks.pop(alias, None)

    if delete_expired_sessions:
        deleted_count, _ = Session.objects.filter(expire_date__lte=now).delete()
        result["expired_sessions_deleted"] = deleted_count

    return result
