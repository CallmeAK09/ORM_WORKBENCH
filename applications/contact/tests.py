import json
from smtplib import SMTPException
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.core.mail import BadHeaderError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from applications.contact.services.contact_service import (
    CONTACT_CATEGORIES,
    MAX_MESSAGE_LENGTH,
    MAX_NAME_LENGTH,
    MAX_SUBJECT_LENGTH,
)


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    CONTACT_EMAIL="contact.ormworkbench@gmail.com",
    DEFAULT_FROM_EMAIL="contact.ormworkbench@gmail.com",
    CONTACT_RATE_LIMIT_MAX=3,
    CONTACT_RATE_LIMIT_WINDOW_SECONDS=3600,
)
class ContactFormTests(TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.client = Client()
        self.submit_url = reverse("contact_submit")
        self.valid_payload = {
            "name": "Jane Developer",
            "email": "jane@example.com",
            "subject": "Filter query bug",
            "category": "Bug Report",
            "message": "Book.objects.filter(pages__gt=100) showed unexpected formatting.",
        }

    def _post(self, payload, client=None):
        target = client or self.client
        return target.post(
            self.submit_url,
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_contact_page_renders_with_required_content_and_csrf(self):
        resp = self.client.get(reverse("contact"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("Found an issue or have feedback? Contact us!", html)
        self.assertIn("contact.ormworkbench@gmail.com", html)
        self.assertIn("csrfmiddlewaretoken", html)
        for category in CONTACT_CATEGORIES:
            self.assertIn(category, html)

    def test_valid_submission_sends_email_with_reply_to_and_details(self):
        resp = self._post(self.valid_payload)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(len(mail.outbox), 1)

        sent = mail.outbox[0]
        self.assertEqual(sent.to, ["contact.ormworkbench@gmail.com"])
        self.assertEqual(sent.reply_to, ["jane@example.com"])
        self.assertEqual(sent.subject, "[ORM Workbench] Bug Report – Filter query bug")
        self.assertIn("Jane Developer", sent.body)
        self.assertIn("jane@example.com", sent.body)
        self.assertIn("Bug Report", sent.body)
        self.assertIn("Filter query bug", sent.body)
        self.assertIn(self.valid_payload["message"], sent.body)

    def test_missing_required_fields_rejected(self):
        for field in ("name", "email", "subject", "category", "message"):
            payload = dict(self.valid_payload)
            payload[field] = ""
            resp = self._post(payload)
            self.assertEqual(resp.status_code, 400, f"Missing {field} was accepted")
            data = resp.json()
            self.assertEqual(data["status"], "error")
            self.assertIn(field, data["errors"])
        self.assertEqual(len(mail.outbox), 0)

    def test_invalid_email_address_rejected(self):
        for bad_email in ("not-an-email", "missing@domain", "a@b", "user@example.com\nBcc:evil@x.com"):
            payload = dict(self.valid_payload, email=bad_email)
            resp = self._post(payload)
            self.assertEqual(resp.status_code, 400, f"Bad email accepted: {bad_email!r}")
            self.assertIn("email", resp.json()["errors"])
        self.assertEqual(len(mail.outbox), 0)

    def test_empty_or_whitespace_message_rejected(self):
        payload = dict(self.valid_payload, message="   \n\t  ")
        resp = self._post(payload)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("message", resp.json()["errors"])
        self.assertEqual(len(mail.outbox), 0)

    def test_invalid_category_rejected(self):
        payload = dict(self.valid_payload, category="Spam Category")
        resp = self._post(payload)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("category", resp.json()["errors"])
        self.assertEqual(len(mail.outbox), 0)

    def test_oversized_fields_rejected(self):
        cases = (
            ("name", "a" * (MAX_NAME_LENGTH + 1)),
            ("subject", "b" * (MAX_SUBJECT_LENGTH + 1)),
            ("message", "c" * (MAX_MESSAGE_LENGTH + 1)),
        )
        for field, value in cases:
            payload = dict(self.valid_payload, **{field: value})
            resp = self._post(payload)
            self.assertEqual(resp.status_code, 400, f"Oversized {field} accepted")
            self.assertIn(field, resp.json()["errors"])
        self.assertEqual(len(mail.outbox), 0)

    def test_header_injection_and_honeypot_blocked(self):
        resp_name = self._post(dict(self.valid_payload, name="Jane\r\nBcc:evil@example.com"))
        self.assertEqual(resp_name.status_code, 400)

        resp_subj = self._post(dict(self.valid_payload, subject="Hi\nInjected: header"))
        self.assertEqual(resp_subj.status_code, 400)

        resp_hp = self._post(dict(self.valid_payload, website="https://spam.example"))
        self.assertEqual(resp_hp.status_code, 400)
        self.assertEqual(len(mail.outbox), 0)

    def test_email_delivery_failure_handled_gracefully(self):
        with patch(
            "applications.contact.services.contact_service.EmailMessage.send",
            side_effect=SMTPException("secret-smtp-password-leak"),
        ):
            resp = self._post(self.valid_payload)
        self.assertEqual(resp.status_code, 502)
        data = resp.json()
        self.assertEqual(data["status"], "error")
        self.assertNotIn("secret-smtp-password-leak", data["message"])
        self.assertNotIn("Traceback", data["message"])

        with patch(
            "applications.contact.services.contact_service.EmailMessage.send",
            side_effect=BadHeaderError("Bad header"),
        ):
            resp_hdr = self._post(self.valid_payload)
        self.assertEqual(resp_hdr.status_code, 400)

    def test_rate_limiting_blocks_repeated_submissions(self):
        for i in range(3):
            resp = self._post(dict(self.valid_payload, subject=f"Message {i}"))
            self.assertEqual(resp.status_code, 200)

        blocked = self._post(dict(self.valid_payload, subject="Message 4"))
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()["status"], "error")
        self.assertEqual(len(mail.outbox), 3)

    def test_csrf_and_http_method_enforced(self):
        self.assertEqual(self.client.get(self.submit_url).status_code, 405)

        csrf_client = Client(enforce_csrf_checks=True)
        resp = self._post(self.valid_payload, client=csrf_client)
        self.assertEqual(resp.status_code, 403)

        bad_json = self.client.post(
            self.submit_url,
            data="{bad",
            content_type="application/json",
        )
        self.assertEqual(bad_json.status_code, 400)

        list_json = self.client.post(
            self.submit_url,
            data="[]",
            content_type="application/json",
        )
        self.assertEqual(list_json.status_code, 400)

        bad_ct = self.client.post(
            self.submit_url,
            data=json.dumps(self.valid_payload),
            content_type="text/plain",
        )
        self.assertEqual(bad_ct.status_code, 415)

        huge_body = self.client.post(
            self.submit_url,
            data=json.dumps(dict(self.valid_payload, message="x" * 20_000)),
            content_type="application/json",
        )
        self.assertEqual(huge_body.status_code, 413)

    def test_console_backend_supported_for_local_testing(self):
        with override_settings(
            EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend"
        ):
            with patch("sys.stdout") as mock_stdout:
                resp = self._post(self.valid_payload)
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(mock_stdout.write.called)

