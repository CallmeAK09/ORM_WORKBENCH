import hashlib
import json
import logging

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.http import JsonResponse

from .model_service import get_tables_data
from .session_db import (
    SessionDatabaseError,
    clear_session_custom_models,
    delete_session_db,
    ensure_session_key,
    get_current_session_app_label,
    session_db_context,
)
from applications.compiler.sandbox.runner import run_in_sandbox
from applications.compiler.sandbox.validator import (
    format_validation_error,
    validate_code,
)

logger = logging.getLogger(__name__)

MAX_REQUEST_BODY_BYTES = 100_000


def _client_rate_key(request) -> str:
    ip = (request.META.get("REMOTE_ADDR") or "unknown").strip()
    digest = hashlib.sha256(ip.encode("utf-8")).hexdigest()[:24]
    return f"compiler_rl:{digest}"


def _check_and_increment_rate_limit(request) -> bool:
    """
    Per-IP rate limiting (independent of session key so creating new browser
    sessions cannot bypass execution quotas). Returns True if allowed.
    """
    max_requests = int(getattr(settings, "COMPILER_RATE_LIMIT_MAX", 60))
    window_seconds = int(getattr(settings, "COMPILER_RATE_LIMIT_WINDOW_SECONDS", 60))
    if max_requests <= 0 or window_seconds <= 0:
        return True

    key = _client_rate_key(request)
    if cache.add(key, 1, timeout=window_seconds):
        return True
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window_seconds)
        return True
    return count <= max_requests


def clear_custom_models(app_label=None):
    """
    Clear dynamic models scoped to the given (or active context's) session
    app_label without touching default models or any other session's models.
    """
    target_label = app_label or get_current_session_app_label()
    if target_label:
        clear_session_custom_models(target_label)


def _parse_json_code(request, field_name, empty_message):
    content_type = (request.content_type or "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return None, JsonResponse(
            {'status': 'error', 'output': 'Content-Type must be application/json.'},
            status=415,
        )

    if len(request.body) > MAX_REQUEST_BODY_BYTES:
        return None, JsonResponse(
            {'status': 'error', 'output': 'Request body exceeds maximum allowed size.'},
            status=413,
        )

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None, JsonResponse(
            {'status': 'error', 'output': 'Invalid JSON request body.'}, status=400
        )

    if not isinstance(data, dict):
        return None, JsonResponse(
            {'status': 'error', 'output': 'Request body must be a JSON object.'}, status=400
        )

    code = data.get(field_name, '')
    if not isinstance(code, str):
        return None, JsonResponse(
            {'status': 'error', 'output': f"'{field_name}' must be a string."}, status=400
        )

    if not code.strip():
        return None, JsonResponse({'status': 'error', 'output': empty_message})

    return code, None


def _format_user_error(exc):
    if isinstance(exc, ValidationError):
        return format_validation_error(exc)
    if isinstance(exc, SessionDatabaseError):
        return str(exc)
    logger.exception("Unexpected error in ORM compiler service")
    return "An unexpected error occurred while executing your code."


def save_model_service(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid method'}, status=405)

    if not _check_and_increment_rate_limit(request):
        return JsonResponse(
            {'status': 'error', 'output': 'Too many requests. Please wait a moment and try again.'},
            status=429,
        )

    raw_models_code, err_response = _parse_json_code(
        request, 'models_code', 'Model code cannot be empty.'
    )
    if err_response is not None:
        return err_response

    is_valid, msg = validate_code(raw_models_code)
    if not is_valid:
        return JsonResponse({'status': 'error', 'output': msg})

    try:
        session_key = ensure_session_key(request)

        with session_db_context(session_key) as sdb:
            old_code = request.session.get('temp_models_code', '')
            result = run_in_sandbox(
                mode='save_models',
                db_path=sdb.db_path,
                app_label=sdb.app_label,
                models_code=raw_models_code,
                old_models_code=old_code,
            )

            if result.get('status') == 'success':
                request.session['temp_models_code'] = raw_models_code
                if not request.session.get('db_initialized', False):
                    request.session['db_initialized'] = True
                request.session.modified = True

        return JsonResponse(result)

    except Exception as exc:
        return JsonResponse({'status': 'error', 'output': _format_user_error(exc)})


def execute_query_service(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid method'}, status=405)

    if not _check_and_increment_rate_limit(request):
        return JsonResponse(
            {'status': 'error', 'output': 'Too many requests. Please wait a moment and try again.'},
            status=429,
        )

    query_code, err_response = _parse_json_code(
        request, 'query', 'Query cannot be empty.'
    )
    if err_response is not None:
        return err_response

    is_valid, msg = validate_code(query_code)
    if not is_valid:
        return JsonResponse({'status': 'error', 'output': msg})

    try:
        session_key = ensure_session_key(request)

        with session_db_context(session_key) as sdb:
            temp_models_code = request.session.get('temp_models_code', '')
            result = run_in_sandbox(
                mode='execute_query',
                db_path=sdb.db_path,
                app_label=sdb.app_label,
                models_code=temp_models_code,
                query_code=query_code,
            )
            if not request.session.get('db_initialized', False):
                request.session['db_initialized'] = True

        return JsonResponse(result)

    except Exception as exc:
        return JsonResponse({'status': 'error', 'output': _format_user_error(exc)})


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

    try:
        with session_db_context(session_key) as sdb:
            if not request.session.get('db_initialized', False):
                request.session['db_initialized'] = True

            if temp_models_code:
                # Run saved custom model inspection inside the isolated worker
                # so user code never executes inside the main Django process.
                result = run_in_sandbox(
                    mode='inspect',
                    db_path=sdb.db_path,
                    app_label=sdb.app_label,
                    models_code=temp_models_code,
                )
                if result.get('status') == 'success' and 'tables_data' in result:
                    tables_data = result['tables_data']
                else:
                    tables_data = get_tables_data(None, conn=sdb.connection)
            else:
                tables_data = get_tables_data(None, conn=sdb.connection)
    except SessionDatabaseError as exc:
        logger.warning("Session database error while building context: %s", exc)
        return {
            'tables_data': [],
            'temp_models_code': temp_models_code,
            'session_db_error': str(exc),
        }

    return {
        'tables_data': tables_data,
        'temp_models_code': temp_models_code,
    }
