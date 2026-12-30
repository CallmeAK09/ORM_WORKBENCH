"""
Isolated subprocess worker for executing user-supplied Django ORM compiler code.

This script runs in a scrubbed environment with OS resource limits applied by
`runner.py`, configured with ONLY the current session's SQLite database file.
It communicates strictly via JSON over stdin/stdout and never loads config.settings,
.env, PostgreSQL, django.contrib.sessions, or any other session database.
"""

import ast
import json
import os
import sqlite3
import sys

# Ensure project root is importable (passed via PYTHONPATH by runner.py)
_REAL_STDOUT = sys.stdout
_REAL_STDERR = sys.stderr

_DENIED_SQLITE_ACTIONS = frozenset({
    sqlite3.SQLITE_ATTACH,
    sqlite3.SQLITE_DETACH,
    sqlite3.SQLITE_PRAGMA,
})

_EXPECTED_USER_ERRORS = (
    NameError,
    TypeError,
    ValueError,
    KeyError,
    IndexError,
    AttributeError,
    ZeroDivisionError,
    SyntaxError,
    MemoryError,
)


def _sqlite_authorizer(action_code, arg1, arg2, db_name, trigger_name):
    if action_code in _DENIED_SQLITE_ACTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _configure_minimal_django(db_path: str) -> None:
    from django.conf import settings

    if settings.configured:
        return

    settings.configure(
        SECRET_KEY="orm-workbench-sandbox-worker",
        DEBUG=False,
        INSTALLED_APPS=["applications.compiler.apps.CompilerConfig"],
        DATABASES={
            "default": {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": db_path,
                "OPTIONS": {"timeout": 20},
            }
        },
        USE_TZ=True,
        TIME_ZONE="UTC",
        DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
        LOGGING_CONFIG=None,
    )

    import django

    django.setup()


def _emit(payload: dict) -> None:
    _REAL_STDOUT.write(json.dumps(payload))
    _REAL_STDOUT.flush()


def _build_env(session_conn):
    from django.db import models
    from django.db.models import (
        Avg, Case, Count, Exists, ExpressionWrapper, F, Max, Min, OuterRef, Q,
        Subquery, Sum, Value, When,
    )

    from applications.compiler.models import Author, Book, Library
    from applications.compiler.sandbox.executor import (
        SAFE_BUILTINS,
        ReadOnlyConnectionView,
    )

    return {
        "__builtins__": dict(SAFE_BUILTINS),
        "models": models,
        "connection": ReadOnlyConnectionView(session_conn),
        "__name__": "applications.compiler.models",
        "Author": Author,
        "Book": Book,
        "Library": Library,
        "Avg": Avg,
        "Sum": Sum,
        "Min": Min,
        "Max": Max,
        "Count": Count,
        "F": F,
        "Q": Q,
        "Case": Case,
        "When": When,
        "Value": Value,
        "Subquery": Subquery,
        "OuterRef": OuterRef,
        "ExpressionWrapper": ExpressionWrapper,
        "Exists": Exists,
    }


def _format_error(exc: Exception) -> str:
    from django.core.exceptions import (
        FieldDoesNotExist,
        FieldError,
        ObjectDoesNotExist,
        ValidationError,
    )
    from django.db import DatabaseError

    from applications.compiler.sandbox.validator import (
        SecurityException,
        format_validation_error,
    )

    if isinstance(exc, ValidationError):
        return format_validation_error(exc)
    if isinstance(exc, MemoryError):
        return "Execution stopped: memory limit exceeded."
    if isinstance(
        exc,
        (
            *_EXPECTED_USER_ERRORS,
            FieldError,
            FieldDoesNotExist,
            ObjectDoesNotExist,
            DatabaseError,
            SecurityException,
        ),
    ):
        return f"{type(exc).__name__}: {exc}"
    return f"Execution error ({type(exc).__name__})."


def _set_authorizer(conn, enabled: bool) -> None:
    conn.ensure_connection()
    if conn.connection is not None and hasattr(conn.connection, "set_authorizer"):
        conn.connection.set_authorizer(_sqlite_authorizer if enabled else None)


def _handle_request(payload: dict) -> dict:
    from django.apps import apps
    from django.db import connection

    from applications.compiler.sandbox.executor import (
        LimitedStringIO,
        capture_stdout,
        enforce_validation,
    )
    from applications.compiler.sandbox.validator import validate_code
    from applications.compiler.services.database import drop_temp_tables
    from applications.compiler.services.model_service import (
        get_tables_data,
        inject_app_label,
    )

    mode = payload.get("mode")
    app_label = payload.get("app_label", "compiler")
    raw_models_code = payload.get("models_code") or ""
    old_models_code = payload.get("old_models_code") or ""
    query_code = payload.get("query_code") or ""
    max_output_bytes = int(payload.get("max_output_bytes") or 100_000)

    env = _build_env(connection)

    if mode == "inspect":
        if raw_models_code:
            is_valid, _ = validate_code(raw_models_code)
            if is_valid:
                try:
                    scoped = inject_app_label(raw_models_code, app_label=app_label)
                    _set_authorizer(connection, True)
                    try:
                        with capture_stdout(LimitedStringIO(max_output_bytes)):
                            exec(scoped, env)
                    finally:
                        _set_authorizer(connection, False)
                except Exception:
                    env = None
            else:
                env = None
        else:
            env = None

        tables_data = get_tables_data(env, conn=connection)
        return {"status": "success", "tables_data": tables_data}

    if mode == "save_models":
        is_valid, msg = validate_code(raw_models_code)
        if not is_valid:
            return {"status": "error", "output": msg}

        scoped_models_code = inject_app_label(raw_models_code, app_label=app_label)
        output_buffer = LimitedStringIO(max_output_bytes)

        _set_authorizer(connection, True)
        try:
            with enforce_validation(), capture_stdout(output_buffer):
                exec(scoped_models_code, env)
        finally:
            _set_authorizer(connection, False)

        if raw_models_code != old_models_code:
            drop_temp_tables(conn=connection, app_label=app_label, is_session_db=True)

        tables_data = get_tables_data(env, conn=connection)
        return {
            "status": "success",
            "message": "Models saved successfully.",
            "tables_data": tables_data,
        }

    if mode == "execute_query":
        is_valid, msg = validate_code(query_code)
        if not is_valid:
            return {"status": "error", "output": msg}

        if raw_models_code:
            saved_valid, _ = validate_code(raw_models_code)
            if saved_valid:
                scoped_models_code = inject_app_label(raw_models_code, app_label=app_label)
                _set_authorizer(connection, True)
                try:
                    with capture_stdout(LimitedStringIO(max_output_bytes)):
                        exec(scoped_models_code, env)
                finally:
                    _set_authorizer(connection, False)
                get_tables_data(env, conn=connection)

        # Pre-compile any custom models defined directly in the query so their tables exist
        try:
            tree = ast.parse(query_code)
            class_nodes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
            if class_nodes:
                class_source = ast.unparse(ast.Module(body=class_nodes, type_ignores=[]))
                scoped_class_source = inject_app_label(class_source, app_label=app_label)
                _set_authorizer(connection, True)
                try:
                    exec(compile(scoped_class_source, filename="<string>", mode="exec"), env)
                finally:
                    _set_authorizer(connection, False)
                get_tables_data(env, conn=connection)
                app_models = apps.all_models.get(app_label, {})
                for node in class_nodes:
                    app_models.pop(node.name.lower(), None)
        except Exception:
            pass

        scoped_query_code = inject_app_label(query_code, app_label=app_label)

        connection.force_debug_cursor = True
        connection.queries_log.clear()

        output_buffer = LimitedStringIO(max_output_bytes)
        _set_authorizer(connection, True)
        try:
            with enforce_validation(), capture_stdout(output_buffer):
                try:
                    result = eval(scoped_query_code, env)
                    if result is not None:
                        if hasattr(result, "_fetch_all"):
                            list(result)
                        print(result)
                except SyntaxError:
                    exec(scoped_query_code, env)
        finally:
            _set_authorizer(connection, False)
            sql_queries = [q.get("sql") for q in connection.queries if q.get("sql")]
            connection.force_debug_cursor = False

        output = output_buffer.getvalue()
        if sql_queries:
            output += "\n\n--- Generated SQL ---"
            for idx, sql in enumerate(sql_queries, 1):
                output += f"\nQuery {idx}:\n{sql}\n"

        tables_data = get_tables_data(env, conn=connection)
        return {
            "status": "success",
            "output": output,
            "tables_data": tables_data,
        }

    return {"status": "error", "output": "Unsupported sandbox operation."}


def main() -> int:
    try:
        raw_input = sys.stdin.read()
        payload = json.loads(raw_input)
        base_dir = payload.get("base_dir")
        if base_dir and isinstance(base_dir, str) and base_dir not in sys.path:
            sys.path.insert(0, base_dir)
        db_path = payload.get("db_path")
        if not db_path or not isinstance(db_path, str):
            _emit({"status": "error", "output": "Missing session database path."})
            return 0

        _configure_minimal_django(db_path)

        from django.db import connection

        try:
            response = _handle_request(payload)
        except Exception as exc:
            response = {"status": "error", "output": _format_error(exc)}
        finally:
            try:
                _set_authorizer(connection, False)
            except Exception:
                pass
            try:
                connection.close()
            except Exception:
                pass

        _emit(response)
        return 0
    except Exception as exc:
        _emit({"status": "error", "output": f"Execution error ({type(exc).__name__})."})
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
