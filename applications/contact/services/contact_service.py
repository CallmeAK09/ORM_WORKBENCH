import hashlib
import json
import logging
from smtplib import SMTPException

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import BadHeaderError, EmailMessage
from django.core.validators import validate_email
from django.http import JsonResponse

logger = logging.getLogger(__name__)

CONTACT_CATEGORIES = (
    "Bug Report",
    "Feature Request",
    "Feedback",
    "General Inquiry",
    "Other",
)
_CATEGORY_SET = frozenset(CONTACT_CATEGORIES)

MAX_NAME_LENGTH = 100
MAX_EMAIL_LENGTH = 254
MAX_SUBJECT_LENGTH = 150
MAX_MESSAGE_LENGTH = 5000
MAX_CONTACT_REQUEST_BYTES = 16_384


def _contains_control_chars(value: str) -> bool:
    return any(ch in value for ch in ("\r", "\n", "\x00"))


def _get_client_identifier(request) -> str:
    ip = (request.META.get("REMOTE_ADDR") or "unknown").strip()
    digest = hashlib.sha256(ip.encode("utf-8")).hexdigest()[:24]
    return f"contact_rl:{digest}"


def _is_rate_limited(request) -> bool:
    max_requests = int(getattr(settings, "CONTACT_RATE_LIMIT_MAX", 5))
    window_seconds = int(getattr(settings, "CONTACT_RATE_LIMIT_WINDOW_SECONDS", 3600))
    if max_requests <= 0 or window_seconds <= 0:
        return False

    cache_key = _get_client_identifier(request)
    count = cache.get(cache_key, 0)
    return count >= max_requests


def _record_submission(request) -> None:
    window_seconds = int(getattr(settings, "CONTACT_RATE_LIMIT_WINDOW_SECONDS", 3600))
    if window_seconds <= 0:
        return

    cache_key = _get_client_identifier(request)
    added = cache.add(cache_key, 1, timeout=window_seconds)
    if not added:
        try:
            cache.incr(cache_key)
        except ValueError:
            cache.set(cache_key, 1, timeout=window_seconds)


def _validate_contact_payload(data: dict) -> tuple[dict | None, dict[str, str]]:
    errors: dict[str, str] = {}

    # Honeypot anti-spam trap (hidden from real users)
    honeypot = data.get("website", "")
    if honeypot not in ("", None):
        return None, {"form": "Invalid submission."}

    def _get_str(field_name: str) -> str:
        raw = data.get(field_name, "")
        if not isinstance(raw, str):
            errors[field_name] = f"{field_name.capitalize()} must be text."
            return ""
        return raw.strip()

    name = _get_str("name")
    email = _get_str("email")
    subject = _get_str("subject")
    category = _get_str("category")
    message = _get_str("message")

    if "name" not in errors:
        if not name:
            errors["name"] = "Name is required."
        elif len(name) > MAX_NAME_LENGTH:
            errors["name"] = f"Name must be {MAX_NAME_LENGTH} characters or fewer."
        elif _contains_control_chars(name):
            errors["name"] = "Name contains invalid characters."

    if "email" not in errors:
        if not email:
            errors["email"] = "Email address is required."
        elif len(email) > MAX_EMAIL_LENGTH or _contains_control_chars(email):
            errors["email"] = "Please enter a valid email address."
        else:
            try:
                validate_email(email)
            except ValidationError:
                errors["email"] = "Please enter a valid email address."

    if "subject" not in errors:
        if not subject:
            errors["subject"] = "Subject is required."
        elif len(subject) > MAX_SUBJECT_LENGTH:
            errors["subject"] = f"Subject must be {MAX_SUBJECT_LENGTH} characters or fewer."
        elif _contains_control_chars(subject):
            errors["subject"] = "Subject contains invalid characters."

    if "category" not in errors:
        if not category:
            errors["category"] = "Please select a category."
        elif category not in _CATEGORY_SET:
            errors["category"] = "Please select a valid category."

    if "message" not in errors:
        if not message:
            errors["message"] = "Message is required."
        elif "\x00" in message:
            errors["message"] = "Message contains invalid characters."
        elif len(message) > MAX_MESSAGE_LENGTH:
            errors["message"] = f"Message must be {MAX_MESSAGE_LENGTH} characters or fewer."

    if errors:
        return None, errors

    return {
        "name": name,
        "email": email,
        "subject": subject,
        "category": category,
        "message": message,
    }, {}


def send_contact_email(payload: dict) -> None:
    backend = getattr(settings, "EMAIL_BACKEND", "")
    if backend == "django.core.mail.backends.smtp.EmailBackend":
        if not getattr(settings, "EMAIL_HOST_USER", "") or not getattr(settings, "EMAIL_HOST_PASSWORD", ""):
            raise SMTPException("SMTP credentials (EMAIL_HOST_USER / EMAIL_HOST_PASSWORD) are not configured.")

    recipient = getattr(settings, "CONTACT_EMAIL", "") or "contact.ormworkbench@gmail.com"
    from_email = (
        getattr(settings, "DEFAULT_FROM_EMAIL", "")
        or getattr(settings, "EMAIL_HOST_USER", "")
        or recipient
    )

    email_subject = f"[ORM Workbench] {payload['category']} – {payload['subject']}"
    email_body = (
        "New contact form submission from ORM Workbench:\n\n"
        f"Name: {payload['name']}\n"
        f"Email: {payload['email']}\n"
        f"Category: {payload['category']}\n"
        f"Subject: {payload['subject']}\n\n"
        "Message:\n"
        "----------------------------------------\n"
        f"{payload['message']}\n"
        "----------------------------------------\n"
    )

    email_message = EmailMessage(
        subject=email_subject,
        body=email_body,
        from_email=from_email,
        to=[recipient],
        reply_to=[payload["email"]],
    )
    sent_count = email_message.send(fail_silently=False)
    if sent_count < 1:
        raise SMTPException("Email backend reported zero messages sent.")


def submit_contact_service(request) -> JsonResponse:
    if request.method != "POST":
        return JsonResponse(
            {"status": "error", "message": "Method not allowed."},
            status=405,
        )

    content_type = (request.content_type or "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return JsonResponse(
            {"status": "error", "message": "Content-Type must be application/json."},
            status=415,
        )

    if len(request.body) > MAX_CONTACT_REQUEST_BYTES:
        return JsonResponse(
            {"status": "error", "message": "Request body exceeds maximum allowed size."},
            status=413,
        )

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse(
            {"status": "error", "message": "Invalid JSON request body."},
            status=400,
        )

    if not isinstance(data, dict):
        return JsonResponse(
            {"status": "error", "message": "Request body must be a JSON object."},
            status=400,
        )

    cleaned, errors = _validate_contact_payload(data)
    if errors:
        first_error = next(iter(errors.values()))
        return JsonResponse(
            {"status": "error", "message": first_error, "errors": errors},
            status=400,
        )

    if _is_rate_limited(request):
        return JsonResponse(
            {
                "status": "error",
                "message": "Too many submissions. Please wait a while before sending another message.",
            },
            status=429,
        )

    try:
        send_contact_email(cleaned)
    except BadHeaderError:
        return JsonResponse(
            {"status": "error", "message": "Invalid header detected in submission."},
            status=400,
        )
    except (SMTPException, OSError):
        logger.exception("Failed to send contact form email via SMTP backend.")
        return JsonResponse(
            {
                "status": "error",
                "message": "We could not send your message right now due to an email service issue. Please try again later or email contact.ormworkbench@gmail.com directly.",
            },
            status=502,
        )
    except Exception:
        logger.exception("Unexpected error while sending contact form email.")
        return JsonResponse(
            {
                "status": "error",
                "message": "An unexpected error occurred while sending your message. Please try again later.",
            },
            status=500,
        )

    _record_submission(request)
    return JsonResponse(
        {
            "status": "success",
            "message": "Thank you! Your message has been sent successfully. We'll get back to you soon.",
        }
    )


def build_contact_context() -> dict:
    return {
        "categories": CONTACT_CATEGORIES,
        "contact_email": getattr(settings, "CONTACT_EMAIL", "contact.ormworkbench@gmail.com"),
        "max_name_length": MAX_NAME_LENGTH,
        "max_email_length": MAX_EMAIL_LENGTH,
        "max_subject_length": MAX_SUBJECT_LENGTH,
        "max_message_length": MAX_MESSAGE_LENGTH,
    }

