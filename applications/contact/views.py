from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from applications.contact.services.contact_service import (
    build_contact_context,
    submit_contact_service,
)


@ensure_csrf_cookie
def contact_view(request):
    return render(request, "contact.html", build_contact_context())


@require_POST
def submit_contact(request):
    return submit_contact_service(request)

