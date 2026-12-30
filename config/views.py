from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse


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
        "",
        f"Sitemap: {sitemap_url}",
    ]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")

