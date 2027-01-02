import contextlib
import contextvars
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import threading
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

from django.apps import apps
from django.conf import settings
from django.db import DatabaseError, connections
from django.utils import timezone

logger = logging.getLogger(__name__)


class SessionDatabaseError(Exception):
    """Raised when a session SQLite database is corrupted, unsafe, or inaccessible."""


DEFAULT_APP_LABEL = "compiler"
SESSION_APP_LABEL_PREFIX = "compiler_s_"
SESSION_ALIAS_PREFIX = "session_"
SESSION_DB_FILENAME = "session.db"
DEFAULT_MODEL_NAMES = frozenset({"author", "book", "library"})
SQLITE_SIDECAR_SUFFIXES = ("", "-wal", "-shm", "-journal")
_DIGEST_LENGTH = 32
_APP_LABEL_DIGEST_LENGTH = 16
_SESSION_DIR_RE = re.compile(rf"^session_([0-9a-f]{{{_DIGEST_LENGTH}}})$")
_LEGACY_DB_FILENAME_RE = re.compile(rf"^session_([0-9a-f]{{{_DIGEST_LENGTH}}})\.db$")
_LOCKS_DIR_NAME = ".locks"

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


def _chmod_safe(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        logger.debug("Unable to set permissions %o on %s", mode, path, exc_info=True)


def _reject_symlink(path: Path, label: str = "path") -> None:
    if path.is_symlink():
        raise SessionDatabaseError(f"Unsafe symlink detected in session {label}.")


def ensure_session_db_dir() -> Path:
    db_dir = get_session_db_dir()
    _reject_symlink(db_dir, "root directory")
    db_dir.mkdir(parents=True, exist_ok=True)
    _chmod_safe(db_dir, 0o700)
    return db_dir


def get_session_digest(session_key: str) -> str:
    if not session_key or not isinstance(session_key, str):
        raise ValueError("A non-empty string session_key is required.")
    return hashlib.sha256(session_key.encode("utf-8")).hexdigest()[:_DIGEST_LENGTH]


def get_session_alias(session_key: str) -> str:
    return f"{SESSION_ALIAS_PREFIX}{get_session_digest(session_key)}"


def get_session_db_filename(session_key: str) -> str:
    """
    Return the per-session directory name holding `session.db` (and its SQLite
    journal/WAL sidecars). Never embeds the raw session key.
    """
    return get_session_alias(session_key)


def get_session_storage_dir(session_key: str) -> Path:
    db_dir = get_session_db_dir()
    session_dir = db_dir / get_session_alias(session_key)
    _reject_symlink(session_dir, "directory")
    resolved = session_dir.resolve()
    if resolved.parent != db_dir:
        raise SessionDatabaseError("Resolved session directory escapes session database root.")
    return resolved


def get_session_db_path(session_key: str) -> Path:
    session_dir = get_session_storage_dir(session_key)
    db_path = session_dir / SESSION_DB_FILENAME
    _reject_symlink(db_path, "database file")
    resolved = db_path.resolve()
    if resolved.parent != session_dir:
        raise SessionDatabaseError("Resolved session database path escapes session directory.")
    return resolved


def get_session_db_total_size(db_path: Path) -> int:
    total = 0
    for suffix in SQLITE_SIDECAR_SUFFIXES:
        candidate = db_path.parent / (db_path.name + suffix)
        if candidate.exists() and not candidate.is_symlink():
            try:
                total += candidate.stat().st_size
            except OSError:
                pass
    return total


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
    try:
        return get_session_db_path(session_key).exists()
    except SessionDatabaseError:
        return False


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


@contextlib.contextmanager
def _session_file_lock(alias: str, blocking: bool = True):
    """
    Cross-process POSIX advisory lock stored outside the session directory
    (`SESSION_DB_DIR/.locks/<alias>.lock`) so concurrent OS processes (e.g.,
    web workers and `manage.py cleanup_session_dbs`) never delete an actively
    used session database.
    Yields True if acquired, False if non-blocking acquisition was contended.
    """
    if fcntl is None:
        yield True
        return

    db_dir = ensure_session_db_dir()
    locks_dir = db_dir / _LOCKS_DIR_NAME
    _reject_symlink(locks_dir, "locks directory")
    locks_dir.mkdir(parents=True, exist_ok=True)
    _chmod_safe(locks_dir, 0o700)

    lock_path = locks_dir / f"{alias}.lock"
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    fd = os.open(str(lock_path), flags, 0o600)
    acquired = False
    try:
        op = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            fcntl.flock(fd, op)
            acquired = True
        except BlockingIOError:
            acquired = False
        yield acquired
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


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
    from applications.compiler.models import Author, Book, Library

    for default_model in (Author, Book, Library):
        for attr_name in list(default_model.__dict__.keys()):
            descriptor = default_model.__dict__.get(attr_name)
            rel = getattr(descriptor, "rel", None)
            related_model = getattr(rel, "related_model", None)
            if related_model in removed_set or (
                related_model is not None
                and getattr(getattr(related_model, "_meta", None), "app_label", None) == app_label
            ):
                try:
                    delattr(default_model, attr_name)
                except AttributeError:
                    pass

    apps.clear_cache()


@contextlib.contextmanager
def session_db_context(session_key: str, initialize: bool = True):
    """
    Bind the current thread/task to the isolated SQLite database for
    `session_key`, stored inside its own 0700 directory so Bubblewrap can bind
    ONLY that session's DB and journal files without exposing sibling sessions.
    """
    ensure_session_db_dir()
    alias = get_session_alias(session_key)
    session_dir = get_session_storage_dir(session_key)
    session_dir.mkdir(parents=True, exist_ok=True)
    _chmod_safe(session_dir, 0o700)
    db_path = get_session_db_path(session_key)
    app_label = get_session_app_label(session_key)

    lock = _get_session_lock(alias)

    with _registry_lock:
        _active_alias_refs[alias] = _active_alias_refs.get(alias, 0) + 1

    try:
        with lock, _session_file_lock(alias, blocking=True):
            # Re-verify symlink safety while holding both thread and file locks
            _reject_symlink(session_dir, "directory")
            _reject_symlink(db_path, "database file")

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

                    if db_path.exists():
                        _chmod_safe(db_path, 0o600)

                yield SessionDBInfo(
                    session_key=session_key,
                    alias=alias,
                    db_path=db_path,
                    app_label=app_label,
                    connection=conn,
                )
            finally:
                if db_path.exists() and not db_path.is_symlink():
                    _chmod_safe(db_path, 0o600)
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
        if candidate.is_symlink():
            raise SessionDatabaseError("Refusing to follow symlink during session cleanup.")
        if candidate.exists():
            candidate.unlink()
            if suffix == "":
                deleted_any = True
    return deleted_any


def _delete_session_dir(session_dir: Path) -> bool:
    if session_dir.is_symlink():
        raise SessionDatabaseError("Refusing to delete symlinked session directory.")
    if not session_dir.exists():
        return False
    shutil.rmtree(session_dir)
    return True


def delete_session_db(session_key: str) -> bool:
    """
    Safely close any connection, clear registered custom models, unregister the
    database alias, and delete the session directory (plus any legacy flat file)
    for `session_key`.
    """
    if not session_key:
        return False

    alias = get_session_alias(session_key)
    app_label = get_session_app_label(session_key)
    lock = _get_session_lock(alias)

    deleted = False
    with lock, _session_file_lock(alias, blocking=True):
        if not _remove_alias_if_idle(alias):
            return False
        clear_session_custom_models(app_label)
        session_dir = get_session_storage_dir(session_key)
        deleted = _delete_session_dir(session_dir)

        legacy_file = get_session_db_dir() / f"{alias}.db"
        if legacy_file.exists() and not legacy_file.is_symlink():
            deleted = _unlink_sqlite_files(legacy_file) or deleted

    with _registry_lock:
        if _active_alias_refs.get(alias, 0) == 0 and alias not in connections.databases:
            _session_locks.pop(alias, None)

    return deleted


def cleanup_expired_session_dbs(delete_expired_sessions: bool = False) -> dict:
    """
    Remove session database directories (and legacy flat `.db` files) that do
    not belong to any active (unexpired) Django session. Never deletes symlinks
    or databases currently in use by an in-flight request.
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
    grace_seconds = max(0, int(getattr(settings, "SESSION_CLEANUP_GRACE_SECONDS", 60)))
    cutoff = now - timedelta(seconds=grace_seconds)
    active_keys = Session.objects.filter(expire_date__gt=cutoff).values_list("session_key", flat=True)
    active_aliases = {get_session_alias(key) for key in active_keys}

    for entry in sorted(db_dir.iterdir()):
        if entry.name == _LOCKS_DIR_NAME:
            continue
        if entry.is_symlink():
            result["errors"].append({"file": entry.name, "error": "Skipped symlink."})
            continue

        dir_match = _SESSION_DIR_RE.match(entry.name) if entry.is_dir() else None
        legacy_match = _LEGACY_DB_FILENAME_RE.match(entry.name) if entry.is_file() else None
        match = dir_match or legacy_match
        if not match:
            continue

        digest = match.group(1)
        alias = f"{SESSION_ALIAS_PREFIX}{digest}"
        app_label = f"{SESSION_APP_LABEL_PREFIX}{digest[:_APP_LABEL_DIGEST_LENGTH]}"

        if alias in active_aliases:
            result["kept_files"].append(entry.name)
            continue

        lock = _get_session_lock(alias)
        if not lock.acquire(blocking=False):
            result["kept_files"].append(entry.name)
            continue

        try:
            with _session_file_lock(alias, blocking=False) as file_lock_acquired:
                if not file_lock_acquired:
                    result["kept_files"].append(entry.name)
                    continue

                if not _remove_alias_if_idle(alias):
                    result["kept_files"].append(entry.name)
                    continue

                clear_session_custom_models(app_label)
                if dir_match:
                    if _delete_session_dir(entry):
                        result["deleted_files"].append(entry.name)
                elif legacy_match:
                    if _unlink_sqlite_files(entry):
                        result["deleted_files"].append(entry.name)
        except Exception as exc:
            result["errors"].append({"file": entry.name, "error": str(exc)})
        finally:
            lock.release()
            with _registry_lock:
                if _active_alias_refs.get(alias, 0) == 0 and alias not in connections.databases:
                    _session_locks.pop(alias, None)

    if delete_expired_sessions:
        deleted_count, _ = Session.objects.filter(expire_date__lte=cutoff).delete()
        result["expired_sessions_deleted"] = deleted_count

    return result
