import ast
import io
import json
import traceback

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import (
    Avg, Sum, Min, Max, Count, F, Q, Case, When, Value,
    Subquery, OuterRef, ExpressionWrapper, Exists,
)
from django.http import JsonResponse

from .database import drop_temp_tables
from .model_service import get_tables_data, inject_app_label
from .session_db import (
    clear_session_custom_models,
    delete_session_db,
    ensure_session_key,
    get_current_session_app_label,
    session_db_context,
)
from applications.compiler.models import Author, Book, Library
from applications.compiler.sandbox.executor import capture_stdout, enforce_validation
from applications.compiler.sandbox.validator import validate_code, format_validation_error


def clear_custom_models(app_label=None):
    """
    Clear dynamic models scoped to the given (or active context's) session
    app_label without touching default models or any other session's models.
    """
    target_label = app_label or get_current_session_app_label()
    if target_label:
        clear_session_custom_models(target_label)


def _build_env(session_conn):
    return {
        'models': models,
        'connection': session_conn,
        '__name__': 'applications.compiler.models',
        'Author': Author,
        'Book': Book,
        'Library': Library,
        'Avg': Avg,
        'Sum': Sum,
        'Min': Min,
        'Max': Max,
        'Count': Count,
        'F': F,
        'Q': Q,
        'Case': Case,
        'When': When,
        'Value': Value,
        'Subquery': Subquery,
        'OuterRef': OuterRef,
        'ExpressionWrapper': ExpressionWrapper,
        'Exists': Exists,
    }


def save_model_service(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid method'}, status=405)

    try:
        data = json.loads(request.body)
        raw_models_code = data.get('models_code', '')

        is_valid, msg = validate_code(raw_models_code)
        if not is_valid:
            return JsonResponse({'status': 'error', 'output': msg})

        session_key = ensure_session_key(request)

        with session_db_context(session_key) as sdb:
            models_code = inject_app_label(raw_models_code, app_label=sdb.app_label)
            old_code = request.session.get('temp_models_code', '')

            env = _build_env(sdb.connection)
            clear_custom_models(sdb.app_label)

            # Compile and validate model code before dropping existing custom tables
            with enforce_validation():
                exec(models_code, env)

            if raw_models_code != old_code:
                drop_temp_tables(conn=sdb.connection, app_label=sdb.app_label)

            request.session['temp_models_code'] = raw_models_code
            if not request.session.get('db_initialized', False):
                request.session['db_initialized'] = True
            request.session.modified = True

            tables_data = get_tables_data(env, conn=sdb.connection)

        return JsonResponse({
            'status': 'success',
            'message': 'Models saved successfully.',
            'tables_data': tables_data,
        })

    except ValidationError as e:
        return JsonResponse({'status': 'error', 'output': format_validation_error(e)})
    except Exception:
        return JsonResponse({'status': 'error', 'output': traceback.format_exc()})


def execute_query_service(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid method'}, status=405)

    try:
        data = json.loads(request.body)
        query_code = data.get('query', '')

        is_valid, msg = validate_code(query_code)
        if not is_valid:
            return JsonResponse({'status': 'error', 'output': msg})

        session_key = ensure_session_key(request)

        with session_db_context(session_key) as sdb:
            session_conn = sdb.connection
            env = _build_env(session_conn)

            clear_custom_models(sdb.app_label)

            temp_models_code = request.session.get('temp_models_code', '')
            if temp_models_code:
                scoped_models_code = inject_app_label(temp_models_code, app_label=sdb.app_label)
                exec(scoped_models_code, env)
                get_tables_data(env, conn=session_conn)

            # Pre-compile any custom models defined directly in the query to ensure their tables exist
            try:
                tree = ast.parse(query_code)
                class_nodes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
                if class_nodes:
                    class_source = ast.unparse(ast.Module(body=class_nodes, type_ignores=[]))
                    scoped_class_source = inject_app_label(class_source, app_label=sdb.app_label)
                    exec(compile(scoped_class_source, filename='<string>', mode='exec'), env)
                    get_tables_data(env, conn=session_conn)
                    # Remove pre-compiled classes from this session's app registry so
                    # executing the query body doesn't trigger a duplicate registration warning.
                    from django.apps import apps
                    app_models = apps.all_models.get(sdb.app_label, {})
                    for node in class_nodes:
                        app_models.pop(node.name.lower(), None)
            except Exception:
                pass

            # Scope inline model classes inside the query itself to this session's app_label
            scoped_query_code = inject_app_label(query_code, app_label=sdb.app_label)

            # Capture SQL queries executed against this session's connection only
            session_conn.force_debug_cursor = True
            session_conn.queries_log.clear()

            with enforce_validation():
                output_buffer = io.StringIO()
                with capture_stdout(output_buffer):
                    try:
                        result = eval(scoped_query_code, env)
                        if result is not None:
                            # Evaluate QuerySet or raw query generators to ensure queries run and print result
                            if hasattr(result, '_fetch_all'):
                                list(result)
                            print(result)
                    except SyntaxError:
                        exec(scoped_query_code, env)

            output = output_buffer.getvalue()

            sql_queries = [q.get('sql') for q in session_conn.queries if q.get('sql')]
            if sql_queries:
                output += "\n\n--- Generated SQL ---"
                for idx, sql in enumerate(sql_queries, 1):
                    output += f"\nQuery {idx}:\n{sql}\n"

            if not request.session.get('db_initialized', False):
                request.session['db_initialized'] = True
            tables_data = get_tables_data(env, conn=session_conn)

        return JsonResponse({'status': 'success', 'output': output, 'tables_data': tables_data})

    except ValidationError as e:
        return JsonResponse({'status': 'error', 'output': format_validation_error(e)})
    except Exception:
        return JsonResponse({'status': 'error', 'output': traceback.format_exc()})


def reset_session_service(request):
    old_session_key = request.session.session_key

    request.session.flush()
    request.session.create()
    new_session_key = request.session.session_key
    request.session['db_initialized'] = True

    if old_session_key:
        delete_session_db(old_session_key)

    # Initialize a clean isolated database for the newly created session
    with session_db_context(new_session_key):
        pass


def terminate_session_service(request):
    """
    Explicitly terminate the current Django session and safely delete its
    associated SQLite database file.
    """
    old_session_key = request.session.session_key
    request.session.flush()
    if old_session_key:
        return delete_session_db(old_session_key)
    return False


def build_context_service(request):
    session_key = ensure_session_key(request)
    temp_models_code = request.session.get('temp_models_code', '')

    with session_db_context(session_key) as sdb:
        if not request.session.get('db_initialized', False):
            request.session['db_initialized'] = True

        env = None
        if temp_models_code:
            scoped_models_code = inject_app_label(temp_models_code, app_label=sdb.app_label)
            clear_custom_models(sdb.app_label)
            env = _build_env(sdb.connection)
            try:
                exec(scoped_models_code, env)
            except Exception:
                pass

        tables_data = get_tables_data(env, conn=sdb.connection)

    return {
        'tables_data': tables_data,
        'temp_models_code': temp_models_code,
    }
