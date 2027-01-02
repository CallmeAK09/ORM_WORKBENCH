import tempfile
from pathlib import Path

from django.db.backends.base.base import BaseDatabaseWrapper
from django.test import Client, TestCase, override_settings
from django.urls import reverse


@override_settings(ADSENSE_ENABLED=False, ADSENSE_PUBLISHER_ID="")
class WebsitePagesSeoAndAdsenseTests(TestCase):
    databases = "__all__"

    @classmethod
    def ensure_connection_patch_method(cls):
        real_ensure_connection = BaseDatabaseWrapper.ensure_connection
        parent_patched = super().ensure_connection_patch_method()

        def patched_ensure_connection(self, *args, **kwargs):
            if self.alias.startswith("session_"):
                return real_ensure_connection(self, *args, **kwargs)
            return parent_patched(self, *args, **kwargs)

        return patched_ensure_connection
    def setUp(self):
        super().setUp()
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._override = override_settings(SESSION_DB_DIR=Path(self._tmp_dir.name))
        self._override.enable()
        self.client = Client()

    def tearDown(self):
        self._override.disable()
        self._tmp_dir.cleanup()
        super().tearDown()

    def test_public_pages_render_with_seo_footer_and_no_ads(self):
        pages = (
            ("compiler", "ORM Workbench — Interactive Django ORM Console"),
            ("documentation", "ORM Documentation — ORM Workbench"),
            ("about", "About — ORM Workbench"),
            ("contact", "Contact — ORM Workbench"),
            ("privacy_policy", "Privacy Policy — ORM Workbench"),
            ("terms", "Terms and Conditions — ORM Workbench"),
        )
        seen_titles = set()
        for url_name, expected_title in pages:
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200, f"{url_name} returned {resp.status_code}")
            html = resp.content.decode("utf-8")

            # Unique titles, meta description, canonical URL
            self.assertIn(f"<title>{expected_title}</title>", html)
            self.assertNotIn(expected_title, seen_titles)
            seen_titles.add(expected_title)
            self.assertIn('<meta name="description"', html)
            self.assertIn('<link rel="canonical"', html)

            # Footer links present on every page
            for link_name in ("about", "contact", "privacy_policy", "terms"):
                self.assertIn(f'href="{reverse(link_name)}"', html)

            # No Google ad scripts, no fake ad placeholders, no blank ad containers
            self.assertNotIn("googlesyndication.com", html)
            self.assertNotIn("adsbygoogle", html)
            self.assertNotIn("Advertisement space", html)
            self.assertNotIn('class="orm-ad-slot', html)
            self.assertNotIn('id="adTop"', html)
            self.assertNotIn('id="adBottom"', html)

    def test_privacy_policy_and_terms_include_required_disclosures(self):
        privacy = self.client.get(reverse("privacy_policy")).content.decode("utf-8")
        self.assertIn("Google AdSense is not currently active", privacy)
        self.assertIn("contact.ormworkbench@gmail.com", privacy)
        self.assertIn("Future Google AdSense Considerations", privacy)

        terms = self.client.get(reverse("terms")).content.decode("utf-8")
        self.assertIn("Acceptance of Terms", terms)
        self.assertIn("Code Execution Limitations", terms)
        self.assertIn("Limitation of Liability", terms)
        self.assertIn("contact.ormworkbench@gmail.com", terms)

        about = self.client.get(reverse("about")).content.decode("utf-8")
        self.assertIn("Per-Session SQLite Databases", about)
        self.assertIn("Dynamic Model Creation", about)

    def test_sitemap_includes_only_public_pages(self):
        resp = self.client.get(reverse("sitemap"))
        self.assertEqual(resp.status_code, 200)
        xml = resp.content.decode("utf-8")
        for public in ("/", "/document/", "/about/", "/contact/", "/privacy-policy/", "/terms/"):
            self.assertIn(f"{public}</loc>", xml)
        for private in ("/api/", "/reset/", "/admin/", "/contact/api/"):
            self.assertNotIn(private, xml)

    def test_robots_txt_disallows_private_routes_and_links_sitemap(self):
        resp = self.client.get(reverse("robots_txt"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/plain", resp["Content-Type"])
        body = resp.content.decode("utf-8")
        self.assertIn("User-agent: *", body)
        self.assertIn("Disallow: /admin/", body)
        self.assertIn("Disallow: /reset/", body)
        self.assertIn("Disallow: /api/", body)
        self.assertIn("Disallow: /contact/api/", body)
        self.assertIn("Sitemap:", body)
        self.assertIn("/sitemap.xml", body)

    def test_adsense_stays_disabled_without_publisher_id(self):
        with override_settings(ADSENSE_ENABLED=True, ADSENSE_PUBLISHER_ID=""):
            resp = self.client.get(reverse("about"))
            html = resp.content.decode("utf-8")
            self.assertNotIn("googlesyndication.com", html)
            self.assertNotIn('class="orm-ad-slot', html)

    def test_adsense_slot_renders_only_when_explicitly_enabled_with_ids(self):
        with override_settings(
            ADSENSE_ENABLED=True,
            ADSENSE_PUBLISHER_ID="ca-pub-test-placeholder",
            ADSENSE_SLOT_ARTICLE="1234567890",
        ):
            resp = self.client.get(reverse("about"))
            html = resp.content.decode("utf-8")
            self.assertIn("googlesyndication.com", html)
            self.assertIn("ca-pub-test-placeholder", html)
            self.assertIn('data-ad-slot="1234567890"', html)

            # Compiler editor/results must remain ad-free even if enabled later
            comp_html = self.client.get(reverse("compiler")).content.decode("utf-8")
            self.assertNotIn('class="orm-ad-slot', comp_html)

    def test_health_endpoint_and_security_headers(self):
        resp = self.client.get(reverse("health"))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["database"], "ok")
        self.assertEqual(data["session_storage"], "ok")
        self.assertIn(data["sandbox_backend"], ("bwrap", "subprocess"))

        # Must not leak paths or secrets
        raw = resp.content.decode("utf-8")
        self.assertNotIn("/", raw)
        self.assertNotIn("SECRET_KEY", raw)

        # Security headers set on normal responses
        page = self.client.get(reverse("about"))
        self.assertIn("Content-Security-Policy", page)
        self.assertIn("object-src 'none'", page["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", page["Content-Security-Policy"])
        self.assertEqual(page["X-Content-Type-Options"], "nosniff")
        self.assertEqual(page["X-Frame-Options"], "DENY")
        self.assertIn("Permissions-Policy", page)
        self.assertIn("Referrer-Policy", page)
        # AdSense hosts must NOT appear in CSP while disabled
        self.assertNotIn("googlesyndication.com", page["Content-Security-Policy"])

        with override_settings(ADSENSE_ENABLED=True, ADSENSE_PUBLISHER_ID="ca-pub-test"):
            ads_page = self.client.get(reverse("about"))
            self.assertIn("googlesyndication.com", ads_page["Content-Security-Policy"])

