from django.conf import settings


def site_settings(request):
    """
    Expose safe, non-secret site metadata and future AdSense configuration
    to templates. Advertising remains strictly disabled unless ADSENSE_ENABLED
    is True and a non-empty ADSENSE_PUBLISHER_ID is configured.
    """
    publisher_id = getattr(settings, "ADSENSE_PUBLISHER_ID", "").strip()
    adsense_enabled = bool(getattr(settings, "ADSENSE_ENABLED", False)) and bool(publisher_id)

    canonical_url = request.build_absolute_uri(request.path) if request is not None else ""

    return {
        "adsense_enabled": adsense_enabled,
        "adsense_publisher_id": publisher_id if adsense_enabled else "",
        "adsense_slots": {
            "homepage": getattr(settings, "ADSENSE_SLOT_HOMEPAGE", "").strip(),
            "documentation": getattr(settings, "ADSENSE_SLOT_DOCUMENTATION", "").strip(),
            "article": getattr(settings, "ADSENSE_SLOT_ARTICLE", "").strip(),
            "sidebar": getattr(settings, "ADSENSE_SLOT_SIDEBAR", "").strip(),
        },
        "contact_email": getattr(settings, "CONTACT_EMAIL", "contact.ormworkbench@gmail.com"),
        "canonical_url": canonical_url,
    }

