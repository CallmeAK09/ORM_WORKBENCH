import logging

from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse

from applications.compiler.sandbox.runner import get_sandbox_backend
from applications.compiler.services.session_db import ensure_session_db_dir

logger = logging.getLogger(__name__)


def about_view(request):
    return render(request, "about.html")


def privacy_policy_view(request):
    return render(request, "privacy_policy.html")


def terms_view(request):
    return render(request, "terms.html")


def robots_txt_view(request):
    sitemap_url = request.build_absolute_uri(reverse("sitemap"))
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin/",
        "Disallow: /reset/",
        "Disallow: /api/",
        "Disallow: /contact/api/",
        "Disallow: /health/",
        "",
        f"Sitemap: {sitemap_url}",
    ]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")


def health_view(request):
    """
    Lightweight readiness check exposing only non-sensitive component status.
    Never leaks filesystem paths, database URLs, or secrets.
    """
    if request.method != "GET":
        return JsonResponse({"status": "error", "message": "Method not allowed."}, status=405)

    db_ok = False
    storage_ok = False
    sandbox_backend = "unavailable"

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        db_ok = True
    except Exception:
        logger.exception("Health check database probe failed")

    try:
        ensure_session_db_dir()
        storage_ok = True
    except Exception:
        logger.exception("Health check session storage probe failed")

    try:
        sandbox_backend = get_sandbox_backend()
    except Exception:
        logger.exception("Health check sandbox probe failed")

    overall_ok = db_ok and storage_ok and sandbox_backend != "unavailable"
    return JsonResponse(
        {
            "status": "ok" if overall_ok else "degraded",
            "database": "ok" if db_ok else "error",
            "session_storage": "ok" if storage_ok else "error",
            "sandbox_backend": sandbox_backend,
        },
        status=200 if overall_ok else 503,
    )
