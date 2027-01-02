from django.conf import settings


class SecurityHeadersMiddleware:
    """
    Attach conservative HTTP security headers across all responses, including
    a Content-Security-Policy compatible with the existing inline templates,
    Google Fonts, and future Google AdSense when explicitly enabled.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def _build_csp(self) -> str:
        adsense_enabled = bool(getattr(settings, "ADSENSE_ENABLED", False)) and bool(
            getattr(settings, "ADSENSE_PUBLISHER_ID", "").strip()
        )

        script_sources = ["'self'", "'unsafe-inline'"]
        frame_sources = ["'self'"]
        connect_sources = ["'self'"]
        img_sources = ["'self'", "data:"]

        if adsense_enabled:
            script_sources.extend([
                "https://pagead2.googlesyndication.com",
                "https://tpc.googlesyndication.com",
                "https://*.google.com",
            ])
            frame_sources.extend([
                "https://googleads.g.doubleclick.net",
                "https://tpc.googlesyndication.com",
                "https://*.google.com",
            ])
            connect_sources.extend([
                "https://pagead2.googlesyndication.com",
                "https://googleads.g.doubleclick.net",
            ])
            img_sources.append("https:")

        directives = [
            "default-src 'self'",
            f"script-src {' '.join(script_sources)}",
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
            "font-src 'self' https://fonts.gstatic.com data:",
            f"img-src {' '.join(img_sources)}",
            f"connect-src {' '.join(connect_sources)}",
            f"frame-src {' '.join(frame_sources)}",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
        return "; ".join(directives)

    def __call__(self, request):
        response = self.get_response(request)
        if "Content-Security-Policy" not in response:
            response["Content-Security-Policy"] = self._build_csp()
        if "Permissions-Policy" not in response:
            response["Permissions-Policy"] = (
                "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
            )
        if "Referrer-Policy" not in response:
            response["Referrer-Policy"] = getattr(
                settings,
                "SECURE_REFERRER_POLICY",
                "strict-origin-when-cross-origin",
            )
        if "X-Content-Type-Options" not in response:
            response["X-Content-Type-Options"] = "nosniff"
        return response

