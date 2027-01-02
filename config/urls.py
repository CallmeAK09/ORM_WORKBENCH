from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.urls import path, include

from config import views as site_views
from config.sitemaps import StaticViewSitemap

sitemaps = {
    "static": StaticViewSitemap,
}

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("applications.compiler.urls")),
    path("document/", include("applications.documentation.urls")),
    path("contact/", include("applications.contact.urls")),
    path("about/", site_views.about_view, name="about"),
    path("privacy-policy/", site_views.privacy_policy_view, name="privacy_policy"),
    path("terms/", site_views.terms_view, name="terms"),
    path("sitemap.xml", sitemap, {"sitemaps": sitemaps}, name="sitemap"),
    path("robots.txt", site_views.robots_txt_view, name="robots_txt"),
    path("health/", site_views.health_view, name="health"),
]