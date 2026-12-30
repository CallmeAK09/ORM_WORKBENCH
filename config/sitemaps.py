from django.contrib.sitemaps import Sitemap
from django.urls import reverse


class StaticViewSitemap(Sitemap):
    """
    Sitemap exposing only publicly accessible informational pages.
    Excludes private API endpoints, session reset actions, and admin routes.
    """

    protocol = None

    _ITEMS = (
        ("compiler", 1.0, "weekly"),
        ("documentation", 0.9, "weekly"),
        ("about", 0.7, "monthly"),
        ("contact", 0.6, "monthly"),
        ("privacy_policy", 0.4, "yearly"),
        ("terms", 0.4, "yearly"),
    )

    def items(self):
        return [name for name, _, _ in self._ITEMS]

    def location(self, item):
        return reverse(item)

    def priority(self, item):
        for name, prio, _ in self._ITEMS:
            if name == item:
                return prio
        return 0.5

    def changefreq(self, item):
        for name, _, freq in self._ITEMS:
            if name == item:
                return freq
        return "monthly"

