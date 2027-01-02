import json
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from pathlib import Path

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.db import connections
from django.db.backends.base.base import BaseDatabaseWrapper
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applications.compiler.models import Author, Book, Library
from applications.compiler.services.compiler_service import terminate_session_service
from applications.compiler.services.model_service import inject_app_label
from applications.compiler.services.session_db import (
    cleanup_expired_session_dbs,
    delete_session_db,
    get_session_alias,
    get_session_app_label,
    get_session_db_filename,
    get_session_db_path,
    session_db_context,
    session_db_exists,
)


class SessionDatabaseIsolationMixin:
    databases = "__all__"

    @classmethod
    def ensure_connection_patch_method(cls):
        """
        Allow dynamically registered `session_*` aliases created during tests,
        matching Django's intended allowance for dynamic connections while
        keeping `default` test isolation intact.
        """
        real_ensure_connection = BaseDatabaseWrapper.ensure_connection
        parent_patched = super().ensure_connection_patch_method()

        def patched_ensure_connection(self, *args, **kwargs):
            if self.alias.startswith("session_"):
                return real_ensure_connection(self, *args, **kwargs)
            return parent_patched(self, *args, **kwargs)

        return patched_ensure_connection

    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.clear()
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._override = override_settings(SESSION_DB_DIR=Path(self._tmp_dir.name))
        self._override.enable()

    def tearDown(self):
        self._override.disable()
        self._tmp_dir.cleanup()
        super().tearDown()

    def _new_client(self):
        client = Client()
        resp = client.get(reverse("compiler"))
        self.assertEqual(resp.status_code, 200)
        self.assertIsNotNone(client.session.session_key)
        return client

    def _save_models(self, client, code):
        resp = client.post(
            reverse("save_models"),
            data=json.dumps({"models_code": code}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:500])
        return resp.json()

    def _execute(self, client, query):
        resp = client.post(
            reverse("execute_query"),
            data=json.dumps({"query": query}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:500])
        return resp.json()

    def _get_table(self, tables_data, name):
        for table in tables_data:
            if table["name"] == name:
                return table
        return None


class SessionDatabaseIsolationTests(SessionDatabaseIsolationMixin, TestCase):
    def test_two_sessions_get_distinct_safe_db_files(self):
        client_a = self._new_client()
        client_b = self._new_client()

        key_a = client_a.session.session_key
        key_b = client_b.session.session_key
        self.assertNotEqual(key_a, key_b)

        path_a = get_session_db_path(key_a)
        path_b = get_session_db_path(key_b)

        self.assertNotEqual(path_a, path_b)
        self.assertTrue(path_a.exists())
        self.assertTrue(path_b.exists())
        # Raw session key must never appear in the directory or file path
        self.assertNotIn(key_a, str(path_a))
        self.assertNotIn(key_b, str(path_b))
        self.assertEqual(path_a.parent.parent, Path(self._tmp_dir.name).resolve())
        self.assertEqual(path_a.name, "session.db")
        # Restrictive POSIX permissions on session dir (0700) and DB file (0600)
        self.assertEqual(path_a.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(path_a.stat().st_mode & 0o777, 0o600)

        # Default database config must remain untouched
        self.assertNotIn(get_session_alias(key_a), settings.DATABASES)
        self.assertNotIn(get_session_alias(key_b), settings.DATABASES)

    def test_default_tables_and_sample_data_initialized_per_session(self):
        client_a = self._new_client()
        client_b = self._new_client()

        for client in (client_a, client_b):
            res_a = self._execute(client, "Author.objects.count()")
            res_b = self._execute(client, "Book.objects.count()")
            res_l = self._execute(client, "Library.objects.count()")
            self.assertEqual(res_a["status"], "success")
            self.assertTrue(res_a["output"].startswith("5"))
            self.assertTrue(res_b["output"].startswith("5"))
            self.assertTrue(res_l["output"].startswith("5"))
            self.assertIn("--- Generated SQL ---", res_a["output"])

        # Main default database must not be modified by session DB initialization
        self.assertEqual(Author.objects.using("default").count(), 0)
        self.assertEqual(Book.objects.using("default").count(), 0)
        self.assertEqual(Library.objects.using("default").count(), 0)

    def test_database_reuse_preserves_data_and_custom_tables(self):
        client = self._new_client()
        key = client.session.session_key
        db_path = get_session_db_path(key)
        inode_before = db_path.stat().st_ino

        res = self._execute(
            client,
            "Author.objects.create(name='Session Author', email='sa@example.com', bio='Bio')",
        )
        self.assertEqual(res["status"], "success")

        save_res = self._save_models(
            client,
            "class Note(models.Model):\n    text = models.CharField(max_length=100)\n",
        )
        self.assertEqual(save_res["status"], "success")

        exec_res = self._execute(client, "Note.objects.create(text='Keep me')")
        self.assertEqual(exec_res["status"], "success")

        # Reload page multiple times and verify data + file identity remain intact
        for _ in range(3):
            page = client.get(reverse("compiler"))
            self.assertEqual(page.status_code, 200)

        self.assertEqual(db_path.stat().st_ino, inode_before)
        check_author = self._execute(client, "Author.objects.filter(email='sa@example.com').count()")
        check_note = self._execute(client, "Note.objects.filter(text='Keep me').count()")
        self.assertTrue(check_author["output"].startswith("1"))
        self.assertTrue(check_note["output"].startswith("1"))

    def test_independent_inserts_updates_and_deletes_on_default_tables(self):
        client_a = self._new_client()
        client_b = self._new_client()

        # Insert in A
        ins = self._execute(
            client_a,
            "Author.objects.create(name='Alice', email='alice@example.com', bio='Writer')",
        )
        self.assertEqual(ins["status"], "success")

        # Update in A
        upd = self._execute(
            client_a,
            "Author.objects.filter(email='jk@example.com').update(name='Joanne Rowling')",
        )
        self.assertEqual(upd["status"], "success")

        # Delete in A
        dele = self._execute(
            client_a,
            "Author.objects.filter(email='agatha@example.com').delete()",
        )
        self.assertEqual(dele["status"], "success")

        # Verify A sees its changes
        self.assertTrue(self._execute(client_a, "Author.objects.filter(email='alice@example.com').count()")["output"].startswith("1"))
        self.assertTrue(self._execute(client_a, "Author.objects.filter(name='Joanne Rowling').count()")["output"].startswith("1"))
        self.assertTrue(self._execute(client_a, "Author.objects.filter(email='agatha@example.com').count()")["output"].startswith("0"))

        # Verify B is completely unaffected
        self.assertTrue(self._execute(client_b, "Author.objects.count()")["output"].startswith("5"))
        self.assertTrue(self._execute(client_b, "Author.objects.filter(email='alice@example.com').count()")["output"].startswith("0"))
        self.assertTrue(self._execute(client_b, "Author.objects.filter(name='J.K. Rowling').count()")["output"].startswith("1"))
        self.assertTrue(self._execute(client_b, "Author.objects.filter(email='agatha@example.com').count()")["output"].startswith("1"))

    def test_custom_model_isolation(self):
        client_a = self._new_client()
        client_b = self._new_client()

        student_code = (
            "class Student(models.Model):\n"
            "    name = models.CharField(max_length=100)\n"
        )
        save_a = self._save_models(client_a, student_code)
        self.assertEqual(save_a["status"], "success")
        self.assertIsNotNone(self._get_table(save_a["tables_data"], "Student(Custom)"))

        ins_a = self._execute(client_a, "Student.objects.create(name='Bob')")
        self.assertEqual(ins_a["status"], "success")

        # Session B must not see Student table or class
        page_b = client_b.get(reverse("compiler"))
        self.assertNotIn("Student(Custom)", [t["name"] for t in page_b.context["tables_data"]])
        res_b = self._execute(client_b, "Student.objects.all()")
        self.assertEqual(res_b["status"], "error")
        self.assertIn("NameError", res_b["output"])

        # Direct SQLite check: Session B's DB file has no student table
        conn_b = sqlite3.connect(get_session_db_path(client_b.session.session_key))
        try:
            tables_b = {r[0] for r in conn_b.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn_b.close()
        self.assertFalse(any("student" in t.lower() for t in tables_b))

    def test_same_name_custom_models_across_sessions(self):
        client_a = self._new_client()
        client_b = self._new_client()

        code_a = (
            "class Student(models.Model):\n"
            "    name = models.CharField(max_length=100)\n"
        )
        code_b = (
            "class Student(models.Model):\n"
            "    full_name = models.CharField(max_length=150)\n"
            "    grade = models.IntegerField()\n"
        )

        res_save_a = self._save_models(client_a, code_a)
        res_save_b = self._save_models(client_b, code_b)
        self.assertEqual(res_save_a["status"], "success")
        self.assertEqual(res_save_b["status"], "success")

        self.assertEqual(
            self._execute(client_a, "Student.objects.create(name='SessionA Student')")["status"],
            "success",
        )
        self.assertEqual(
            self._execute(client_b, "Student.objects.create(full_name='SessionB Student', grade=10)")["status"],
            "success",
        )

        # Verify distinct schemas and records persist across alternating requests
        check_a = self._execute(client_a, "list(Student.objects.values_list('name', flat=True))")
        check_b = self._execute(client_b, "list(Student.objects.values_list('full_name', 'grade'))")
        self.assertEqual(check_a["status"], "success")
        self.assertEqual(check_b["status"], "success")
        self.assertIn("SessionA Student", check_a["output"])
        self.assertNotIn("SessionB Student", check_a["output"])
        self.assertIn("SessionB Student", check_b["output"])
        self.assertIn("10", check_b["output"])

        # Fields must not leak between schemas
        self.assertEqual(self._get_table(check_a["tables_data"], "Student(Custom)")["fields"], ["id", "name"])
        self.assertEqual(
            self._get_table(check_b["tables_data"], "Student(Custom)")["fields"],
            ["id", "full_name", "grade"],
        )

    def test_reset_session_a_does_not_affect_session_b(self):
        client_a = self._new_client()
        client_b = self._new_client()
        old_key_a = client_a.session.session_key
        old_path_a = get_session_db_path(old_key_a)

        model_code = "class Widget(models.Model):\n    label = models.CharField(max_length=50)\n"
        self.assertEqual(self._save_models(client_a, model_code)["status"], "success")
        self.assertEqual(self._save_models(client_b, model_code)["status"], "success")
        self.assertEqual(self._execute(client_a, "Widget.objects.create(label='A1')")["status"], "success")
        self.assertEqual(self._execute(client_b, "Widget.objects.create(label='B1')")["status"], "success")
        self.assertEqual(
            self._execute(client_a, "Author.objects.create(name='Extra A', email='ea@example.com')")["status"],
            "success",
        )
        self.assertEqual(
            self._execute(client_b, "Author.objects.create(name='Extra B', email='eb@example.com')")["status"],
            "success",
        )

        # Reset Session A via POST
        resp = client_a.post(reverse("reset"))
        self.assertEqual(resp.status_code, 302)

        # Old DB file for A must be removed
        self.assertFalse(old_path_a.exists())

        # New Session A must have fresh defaults and no custom model
        self.assertTrue(self._execute(client_a, "Author.objects.count()")["output"].startswith("5"))
        self.assertTrue(self._execute(client_a, "Author.objects.filter(email='ea@example.com').count()")["output"].startswith("0"))
        self.assertEqual(self._execute(client_a, "Widget.objects.all()")["status"], "error")

        # Session B must be completely preserved
        self.assertTrue(self._execute(client_b, "Author.objects.count()")["output"].startswith("6"))
        self.assertTrue(self._execute(client_b, "Author.objects.filter(email='eb@example.com').count()")["output"].startswith("1"))
        check_b_widget = self._execute(client_b, "list(Widget.objects.values_list('label', flat=True))")
        self.assertEqual(check_b_widget["status"], "success")
        self.assertIn("B1", check_b_widget["output"])

    def test_expired_session_cleanup_and_command(self):
        client_a = self._new_client()
        client_b = self._new_client()
        key_a = client_a.session.session_key
        key_b = client_b.session.session_key

        path_a = get_session_db_path(key_a)
        path_b = get_session_db_path(key_b)
        self.assertTrue(path_a.exists())
        self.assertTrue(path_b.exists())

        # Expire Session A in Django's session store
        Session.objects.filter(session_key=key_a).update(
            expire_date=timezone.now() - timedelta(minutes=5)
        )

        out = StringIO()
        call_command("cleanup_session_dbs", "--delete-expired-sessions", stdout=out)

        self.assertFalse(path_a.exists())
        self.assertTrue(path_b.exists())
        self.assertFalse(Session.objects.filter(session_key=key_a).exists())
        self.assertTrue(Session.objects.filter(session_key=key_b).exists())
        self.assertIn("1 deleted", out.getvalue())

        # Active session B continues working cleanly
        res_b = self._execute(client_b, "Author.objects.count()")
        self.assertEqual(res_b["status"], "success")
        self.assertTrue(res_b["output"].startswith("5"))

    def test_explicit_session_termination_deletes_db(self):
        client = self._new_client()
        key = client.session.session_key
        self.assertTrue(session_db_exists(key))

        # Trigger termination directly via session service
        class _DummyRequest:
            session = client.session

        deleted = terminate_session_service(_DummyRequest())
        self.assertTrue(deleted)
        self.assertFalse(session_db_exists(key))

    def test_cleanup_does_not_delete_in_flight_session(self):
        client = self._new_client()
        key = client.session.session_key
        path = get_session_db_path(key)

        Session.objects.filter(session_key=key).update(
            expire_date=timezone.now() - timedelta(minutes=5)
        )

        with session_db_context(key):
            result = cleanup_expired_session_dbs()
            self.assertIn(get_session_db_filename(key), result["kept_files"])
            self.assertTrue(path.exists())

        # Once the context exits and connection closes, cleanup removes the file
        result_after = cleanup_expired_session_dbs()
        self.assertIn(get_session_db_filename(key), result_after["deleted_files"])
        self.assertFalse(path.exists())

    def test_existing_compiler_features_validation_and_meta(self):
        client = self._new_client()

        # Custom Meta without app_label must be preserved while injecting session app_label
        meta_code = (
            "class Article(models.Model):\n"
            "    title = models.CharField(max_length=100)\n"
            "    class Meta:\n"
            "        ordering = ['title']\n"
            "        app_label = 'other_app'\n"
        )
        save_res = self._save_models(client, meta_code)
        self.assertEqual(save_res["status"], "success")
        # Editor keeps original user code without ugly injected session app_label
        self.assertEqual(client.session["temp_models_code"], meta_code)

        # Validation enforcement via full_clean (missing required email)
        val_res = self._execute(client, "Author.objects.create(name='NoEmail')")
        self.assertEqual(val_res["status"], "error")
        self.assertIn("Validation Error", val_res["output"])

        # AST security validation blocks .using(...) and django.db.connections
        sec_using = self._execute(client, "Author.objects.using('default').all()")
        self.assertEqual(sec_using["status"], "error")
        self.assertIn("Security error", sec_using["output"])

        sec_conn = self._execute(client, "from django.db import connections\nprint(connections.databases)")
        self.assertEqual(sec_conn["status"], "error")
        self.assertIn("Security error", sec_conn["output"])

        # ForeignKey / ManyToMany serialization & querying works
        rel_res = self._execute(
            client,
            "[(b.title, b.author.name) for b in Book.objects.select_related('author').order_by('id')[:2]]",
        )
        self.assertEqual(rel_res["status"], "success")
        self.assertIn("Harry Potter", rel_res["output"])
        self.assertIn("J.K. Rowling", rel_res["output"])

        # Inline model definition inside execute_query works
        inline_res = self._execute(
            client,
            "class Tag(models.Model):\n    name = models.CharField(max_length=30)\nTag.objects.create(name='orm')\nprint(Tag.objects.count())",
        )
        self.assertEqual(inline_res["status"], "success")
        self.assertIn("1", inline_res["output"])

        # inject_app_label overrides app_label cleanly via AST
        app_label = get_session_app_label(client.session.session_key)
        transformed = inject_app_label(meta_code, app_label=app_label)
        self.assertIn(f"app_label = '{app_label}'", transformed)
        self.assertIn("ordering = ['title']", transformed)
        self.assertNotIn("other_app", transformed)

    def test_api_endpoint_creates_session_when_visited_directly(self):
        client = Client()
        res = self._execute(client, "Author.objects.count()")
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["output"].startswith("5"))
        self.assertTrue(session_db_exists(client.session.session_key))

    def test_delete_session_db_is_safe_when_missing(self):
        self.assertFalse(delete_session_db("nonexistent_session_key_123"))

    def test_security_blocks_dangerous_imports_and_sandbox_escapes(self):
        client = self._new_client()
        blocked_snippets = [
            "import os",
            "from django.core.management import call_command",
            "from django.db import connection",
            "from django.db import connections",
            "from applications.compiler.views import compiler_view",
            "from django.db.models import *",
            "from . import models",
            "open('/etc/passwd')",
            "delattr(Author, 'name')",
            "vars(Author)",
            "type('Evil', (), {})",
            "Author.objects.raw('SELECT 1')",
            "Author.objects.extra(select={'x': '1'})",
            "connection.cursor().execute(\"ATTACH DATABASE '/tmp/x.db' AS other\")",
            "connection.settings_dict",
        ]
        for snippet in blocked_snippets:
            res = self._execute(client, snippet)
            self.assertEqual(res["status"], "error", f"Snippet was not blocked: {snippet}")
            self.assertIn("Security error", res["output"], f"Missing security error for: {snippet}")

        # Allowed safe ORM imports continue to work
        ok_res = self._execute(
            client,
            "from django.db.models import Count\nprint(Author.objects.aggregate(total=Count('id'))['total'])",
        )
        self.assertEqual(ok_res["status"], "success")
        self.assertIn("5", ok_res["output"])

        # Read-only connection metadata remains safe
        ro_res = self._execute(client, "connection.vendor")
        self.assertEqual(ro_res["status"], "success")
        self.assertIn("sqlite", ro_res["output"])

    def test_security_blocks_reserved_db_table_names(self):
        client = self._new_client()
        for reserved in ("compiler_author", "compiler_book", "sqlite_master"):
            code = (
                "class Hijack(models.Model):\n"
                "    name = models.CharField(max_length=50)\n"
                "    class Meta:\n"
                f"        db_table = '{reserved}'\n"
            )
            res = self._save_models(client, code)
            self.assertEqual(res["status"], "error")
            self.assertIn("Reserved table name", res["output"])

    def test_error_handling_malformed_empty_oversized_and_no_tracebacks(self):
        client = self._new_client()

        # Malformed JSON
        bad_json = client.post(
            reverse("execute_query"),
            data="{not json",
            content_type="application/json",
        )
        self.assertEqual(bad_json.status_code, 400)
        self.assertIn("Invalid JSON", bad_json.json()["output"])

        # Non-object JSON
        list_json = client.post(
            reverse("save_models"),
            data="[]",
            content_type="application/json",
        )
        self.assertEqual(list_json.status_code, 400)
        self.assertIn("JSON object", list_json.json()["output"])

        # Non-string field value
        int_code = client.post(
            reverse("execute_query"),
            data=json.dumps({"query": 123}),
            content_type="application/json",
        )
        self.assertEqual(int_code.status_code, 400)
        self.assertIn("must be a string", int_code.json()["output"])

        # Empty inputs
        self.assertEqual(self._execute(client, "   ")["status"], "error")
        self.assertEqual(self._save_models(client, "")["status"], "error")

        # Oversized input
        big_res = self._execute(client, "x = '" + ("a" * 50_001) + "'")
        self.assertEqual(big_res["status"], "error")
        self.assertIn("maximum allowed length", big_res["output"])

        # Runtime errors should be concise and not leak server stack tracebacks
        err_res = self._execute(client, "Author.objects.get(id=99999)")
        self.assertEqual(err_res["status"], "error")
        self.assertIn("DoesNotExist", err_res["output"])
        self.assertNotIn("Traceback (most recent call last)", err_res["output"])

        # Non-POST requests return 405
        self.assertEqual(client.get(reverse("save_models")).status_code, 405)
        self.assertEqual(client.get(reverse("execute_query")).status_code, 405)

    def test_empty_table_does_not_reseed_on_reload(self):
        client = self._new_client()
        self.assertEqual(self._execute(client, "Author.objects.all().delete()")["status"], "success")
        page = client.get(reverse("compiler"))
        self.assertEqual(page.status_code, 200)
        author_table = self._get_table(page.context["tables_data"], "Author")
        self.assertEqual(author_table["records"], [])
        self.assertTrue(self._execute(client, "Author.objects.count()")["output"].startswith("0"))

    def test_invalid_model_save_preserves_previous_model_and_data(self):
        client = self._new_client()
        valid_code = "class Course(models.Model):\n    title = models.CharField(max_length=80)\n"
        self.assertEqual(self._save_models(client, valid_code)["status"], "success")
        self.assertEqual(self._execute(client, "Course.objects.create(title='Django 101')")["status"], "success")

        bad_code = "class Course(models.Model):\n    title = models.CharField(\n"
        bad_res = self._save_models(client, bad_code)
        self.assertEqual(bad_res["status"], "error")
        self.assertIn("Syntax error", bad_res["output"])

        # Previous model definition and data remain intact
        self.assertEqual(client.session["temp_models_code"], valid_code)
        chk = self._execute(client, "list(Course.objects.values_list('title', flat=True))")
        self.assertEqual(chk["status"], "success")
        self.assertIn("Django 101", chk["output"])

    def test_corrupted_session_database_handled_gracefully(self):
        client = self._new_client()
        db_path = get_session_db_path(client.session.session_key)
        db_path.write_bytes(b"this is definitely not a valid sqlite database")

        res = self._execute(client, "Author.objects.count()")
        self.assertEqual(res["status"], "error")
        self.assertIn("corrupted", res["output"].lower())

        page = client.get(reverse("compiler"))
        self.assertEqual(page.status_code, 200)
        self.assertIn("session_db_error", page.context)
        html = page.content.decode("utf-8")
        self.assertIn("session-db-error", html)
        self.assertIn("corrupted", html.lower())
        # Must not leak filesystem paths or DB filenames
        self.assertNotIn(str(db_path), html)
        self.assertNotIn(db_path.name, html)

    def test_seed_data_books_match_expected_authors(self):
        client = self._new_client()
        res = self._execute(
            client,
            "dict(Book.objects.select_related('author').values_list('title', 'author__name'))",
        )
        self.assertEqual(res["status"], "success")
        expected = {
            "Harry Potter": "J.K. Rowling",
            "Game of Thrones": "George R.R. Martin",
            "The Hobbit": "J.R.R. Tolkien",
            "The Shining": "Stephen King",
            "And Then There Were None": "Agatha Christie",
        }
        for title, author in expected.items():
            self.assertIn(f"'{title}': '{author}'", res["output"])

    def test_reset_requires_post_and_csrf(self):
        client = self._new_client()
        self.assertEqual(
            self._execute(client, "Author.objects.create(name='Keep', email='keep@example.com')")["status"],
            "success",
        )

        # GET must be rejected and must not reset session data
        get_resp = client.get(reverse("reset"))
        self.assertEqual(get_resp.status_code, 405)
        self.assertTrue(
            self._execute(client, "Author.objects.filter(email='keep@example.com').count()")["output"].startswith("1")
        )

        # POST without CSRF token must be rejected
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.cookies = client.cookies
        post_no_csrf = csrf_client.post(reverse("reset"))
        self.assertEqual(post_no_csrf.status_code, 403)
        self.assertTrue(
            self._execute(client, "Author.objects.filter(email='keep@example.com').count()")["output"].startswith("1")
        )

    def test_reverse_relation_isolation_with_identical_related_name(self):
        client_a = self._new_client()
        client_b = self._new_client()

        review_model = (
            "class Review(models.Model):\n"
            "    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name='reviews')\n"
            "    note = models.CharField(max_length=100)\n"
        )
        self.assertEqual(self._save_models(client_a, review_model)["status"], "success")
        self.assertEqual(self._save_models(client_b, review_model)["status"], "success")

        self.assertEqual(
            self._execute(
                client_a,
                "b = Book.objects.get(isbn='9780747532699')\nReview.objects.create(book=b, note='SessionA Review')",
            )["status"],
            "success",
        )
        self.assertEqual(
            self._execute(
                client_b,
                "b = Book.objects.get(isbn='9780747532699')\nReview.objects.create(book=b, note='SessionB Review')",
            )["status"],
            "success",
        )

        chk_a = self._execute(
            client_a,
            "list(Book.objects.get(isbn='9780747532699').reviews.values_list('note', flat=True))",
        )
        chk_b = self._execute(
            client_b,
            "list(Book.objects.get(isbn='9780747532699').reviews.values_list('note', flat=True))",
        )
        self.assertEqual(chk_a["status"], "success")
        self.assertEqual(chk_b["status"], "success")
        self.assertIn("SessionA Review", chk_a["output"])
        self.assertNotIn("SessionB Review", chk_a["output"])
        self.assertIn("SessionB Review", chk_b["output"])
        self.assertNotIn("SessionA Review", chk_b["output"])

    def test_sandbox_blocks_format_attribute_traversal(self):
        client = self._new_client()
        for snippet in (
            "'{0.__class__}'.format(Author)",
            "'{a.__class__}'.format_map({'a': Author})",
        ):
            res = self._execute(client, snippet)
            self.assertEqual(res["status"], "error", f"Format bypass not blocked: {snippet}")
            self.assertIn("Security error", res["output"])

    def test_sandbox_enforces_timeout_memory_and_output_limits(self):
        client = self._new_client()

        with override_settings(SANDBOX_TIMEOUT_SECONDS=1.5, SANDBOX_CPU_LIMIT_SECONDS=2):
            loop_res = self._execute(client, "while True:\n    pass")
        self.assertEqual(loop_res["status"], "error")
        self.assertTrue(
            "timed out" in loop_res["output"].lower() or "cpu time limit" in loop_res["output"].lower(),
            loop_res["output"],
        )

        mem_res = self._execute(client, "x = 'a' * (400 * 1024 * 1024)")
        self.assertEqual(mem_res["status"], "error")
        self.assertTrue(
            "memory" in mem_res["output"].lower() or "resource limit" in mem_res["output"].lower(),
            mem_res["output"],
        )

        out_res = self._execute(client, "print('x' * 200000)")
        self.assertEqual(out_res["status"], "success")
        self.assertIn("truncated", out_res["output"].lower())

        # Subsequent normal queries continue working cleanly after terminated runs
        ok = self._execute(client, "Author.objects.count()")
        self.assertEqual(ok["status"], "success")
        self.assertTrue(ok["output"].startswith("5"))

    def test_many_to_many_and_sql_logging_work_in_subprocess(self):
        client = self._new_client()
        res = self._execute(
            client,
            "[(l.name, l.books.count()) for l in Library.objects.order_by('name')[:2]]",
        )
        self.assertEqual(res["status"], "success")
        self.assertIn("Central Library", res["output"])
        self.assertIn("--- Generated SQL ---", res["output"])

    def test_security_blocks_introspection_and_db_compiler_escapes(self):
        client = self._new_client()
        snippets = (
            "Author.objects.all().query.get_compiler('default')",
            "Author.mro()",
            "((x for x in range(1))).gi_frame",
            "Author.objects.create.f_globals",
        )
        for snippet in snippets:
            res = self._execute(client, snippet)
            self.assertEqual(res["status"], "error", f"Not blocked: {snippet}")
            self.assertIn("Security error", res["output"])

    def test_api_enforces_content_type_body_limit_and_rate_limit(self):
        from django.core.cache import cache

        client = self._new_client()
        # Wrong Content-Type rejected with 415
        bad_ct = client.post(
            reverse("execute_query"),
            data='{"query": "Author.objects.count()"}',
            content_type="text/plain",
        )
        self.assertEqual(bad_ct.status_code, 415)

        # Oversized body rejected with 413 before JSON parsing
        huge = client.post(
            reverse("execute_query"),
            data=json.dumps({"query": "x = '" + ("a" * 105_000) + "'"}),
            content_type="application/json",
        )
        self.assertEqual(huge.status_code, 413)

        # Per-IP rate limit blocks flooding even across NEW browser sessions
        cache.clear()
        with override_settings(COMPILER_RATE_LIMIT_MAX=2, COMPILER_RATE_LIMIT_WINDOW_SECONDS=60):
            c1 = self._new_client()
            c2 = self._new_client()
            c3 = self._new_client()
            self.assertEqual(
                c1.post(reverse("execute_query"), data=json.dumps({"query": "1+1"}), content_type="application/json").status_code,
                200,
            )
            self.assertEqual(
                c2.post(reverse("execute_query"), data=json.dumps({"query": "1+1"}), content_type="application/json").status_code,
                200,
            )
            blocked = c3.post(
                reverse("execute_query"),
                data=json.dumps({"query": "1+1"}),
                content_type="application/json",
            )
            self.assertEqual(blocked.status_code, 429)
        cache.clear()

    def test_symlink_attack_rejected_and_legacy_file_cleaned(self):
        from applications.compiler.services.session_db import SessionDatabaseError

        fake_key = "symlink_test_session_key"
        alias = get_session_alias(fake_key)
        outside = Path(self._tmp_dir.name) / "outside_target.db"
        outside.write_bytes(b"do-not-touch")
        symlink_dir = Path(self._tmp_dir.name) / alias
        symlink_dir.symlink_to(outside)

        with self.assertRaises(SessionDatabaseError):
            with session_db_context(fake_key):
                pass

        # Target outside symlink must never be deleted by cleanup
        result = cleanup_expired_session_dbs()
        self.assertTrue(outside.exists())
        self.assertTrue(any(e["file"] == alias for e in result["errors"]))

        # Legacy flat session_<digest>.db file is still cleaned safely
        legacy_key = "legacy_flat_session_key"
        legacy_file = Path(self._tmp_dir.name) / f"{get_session_alias(legacy_key)}.db"
        legacy_file.write_bytes(b"old-flat-db")
        res_legacy = cleanup_expired_session_dbs()
        self.assertFalse(legacy_file.exists())
        self.assertIn(legacy_file.name, res_legacy["deleted_files"])

    def test_db_size_quota_and_result_row_truncation(self):
        client = self._new_client()
        with override_settings(SANDBOX_MAX_DB_SIZE_BYTES=1024):
            res = self._execute(client, "Author.objects.count()")
            self.assertEqual(res["status"], "error")
            self.assertIn("storage limit", res["output"].lower())

        # Truncate large QuerySet results cleanly
        with override_settings(SANDBOX_MAX_RESULT_ROWS=2):
            res = self._execute(client, "Author.objects.order_by('id')")
            self.assertEqual(res["status"], "success")
            self.assertIn("truncated to 2 rows", res["output"].lower())

    def test_bwrap_namespace_isolation_hides_host_and_other_sessions(self):
        from applications.compiler.sandbox.runner import get_sandbox_backend, is_bwrap_available

        if not is_bwrap_available():
            self.skipTest("Bubblewrap not available on this host")

        self.assertEqual(get_sandbox_backend(), "bwrap")
        client = self._new_client()
        # Verify legitimate ORM works under Bubblewrap
        res = self._execute(client, "Author.objects.count()")
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["output"].startswith("5"))

        # Verify inside actual bwrap worker: no .env, no /etc/passwd, no config/, no sibling DBs, no network
        import json as _json
        import subprocess as _sp
        import sys as _sys
        from applications.compiler.sandbox.runner import _build_bwrap_command

        client_other = self._new_client()
        db_a = get_session_db_path(client.session.session_key)
        db_b = get_session_db_path(client_other.session.session_key)

        cmd = _build_bwrap_command(db_a)
        # Replace worker script args with a safe read-only isolation probe
        cmd = cmd[:-2] + [
            "-c",
            (
                "import json, os, socket; "
                "env_path = " + repr(str(Path(settings.BASE_DIR) / ".env")) + "; "
                "cfg_path = " + repr(str(Path(settings.BASE_DIR) / "config" / "settings.py")) + "; "
                "other_db = " + repr(str(db_b)) + "; "
                "net_blocked = False\n"
                "try:\n"
                "    s = socket.create_connection(('1.1.1.1', 53), timeout=1)\n"
                "    s.close()\n"
                "except OSError:\n"
                "    net_blocked = True\n"
                "root_w = False\n"
                "try:\n"
                "    open('/root_probe', 'w').write('x')\n"
                "    root_w = True\n"
                "except OSError:\n"
                "    pass\n"
                "tmp_overflow = False\n"
                "print(json.dumps({"
                "'env_exists': os.path.exists(env_path), "
                "'cfg_exists': os.path.exists(cfg_path), "
                "'etc_passwd_exists': os.path.exists('/etc/passwd'), "
                "'home_exists': os.path.exists('/home'), "
                "'opt_venv_exists': os.path.exists('/opt/venv/bin/python'), "
                "'root_writable': root_w, "
                "'other_db_exists': os.path.exists(other_db), "
                "'own_db_mounted': os.path.exists('/sandbox_db/session.db'), "
                "'secret_in_env': 'SECRET_KEY' in os.environ, "
                "'db_url_in_env': 'DATABASE_URL' in os.environ, "
                "'net_blocked': net_blocked"
                "}))"
            ),
        ]
        probe = _sp.run(cmd, capture_output=True, text=True, timeout=5)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        data = _json.loads(probe.stdout)
        self.assertFalse(data["env_exists"])
        self.assertFalse(data["cfg_exists"])
        self.assertFalse(data["etc_passwd_exists"])
        self.assertFalse(data["home_exists"])
        self.assertTrue(data["opt_venv_exists"])
        self.assertFalse(data["root_writable"])
        self.assertFalse(data["other_db_exists"])
        self.assertTrue(data["own_db_mounted"])
        self.assertFalse(data["secret_in_env"])
        self.assertFalse(data["db_url_in_env"])
        self.assertTrue(data["net_blocked"])

        # Verify /tmp is bounded via --size
        tmp_cmd = _build_bwrap_command(db_a, tmpfs_size_bytes=1024 * 1024)
        tmp_cmd = tmp_cmd[:-2] + [
            "-c",
            (
                "try:\n"
                "    with open('/tmp/big', 'wb') as f:\n"
                "        f.write(b'x' * (2 * 1024 * 1024))\n"
                "    print('WROTE_TOO_MUCH')\n"
                "except OSError:\n"
                "    print('BOUNDED_OK')\n"
            ),
        ]
        tmp_probe = _sp.run(tmp_cmd, capture_output=True, text=True, timeout=5)
        self.assertEqual(tmp_probe.returncode, 0, tmp_probe.stderr)
        self.assertIn("BOUNDED_OK", tmp_probe.stdout)

    def test_sqlite_max_page_count_blocks_single_shot_quota_bypass(self):
        from applications.compiler.services.session_db import get_session_db_total_size

        client = self._new_client()
        db_path = get_session_db_path(client.session.session_key)
        quota = 128 * 1024  # 128 KB (larger than ~49 KB fresh seeded DB)
        self.assertLess(get_session_db_total_size(db_path), quota)

        with override_settings(SANDBOX_MAX_DB_SIZE_BYTES=quota):
            res = self._execute(
                client,
                "Author.objects.bulk_create([Author(name='X', email=f'q{i}@example.com', bio='B'*2000) for i in range(250)])",
            )
            self.assertEqual(res["status"], "error")
            self.assertIn("storage limit", res["output"].lower())

        # Database must remain within quota after failed transaction rollback
        self.assertLessEqual(get_session_db_total_size(db_path), quota + 4096)
        self.assertTrue(self._execute(client, "Author.objects.count()")["output"].startswith("5"))

    def test_queryset_row_limit_enforced_across_all_evaluation_paths(self):
        client = self._new_client()
        setup = self._execute(
            client,
            "Author.objects.bulk_create([Author(name=f'A{i}', email=f'a{i}@example.com') for i in range(20)])",
        )
        self.assertEqual(setup["status"], "success")

        with override_settings(SANDBOX_MAX_RESULT_ROWS=5):
            # Normal queries within the limit continue to work
            ok_slice = self._execute(client, "len(list(Author.objects.all()[:5]))")
            self.assertEqual(ok_slice["status"], "success")
            self.assertTrue(ok_slice["output"].startswith("5"))

            # count() / aggregate() continue to work on full table
            ok_count = self._execute(client, "Author.objects.count()")
            self.assertEqual(ok_count["status"], "success")
            self.assertTrue(ok_count["output"].startswith("25"))

            # Direct bare QuerySet preview truncates cleanly
            direct = self._execute(client, "Author.objects.order_by('id')")
            self.assertEqual(direct["status"], "success")
            self.assertIn("truncated to 5 rows", direct["output"].lower())

            # All other evaluation paths must be blocked by SANDBOX_MAX_RESULT_ROWS
            bypass_snippets = (
                "list(Author.objects.all())",
                "tuple(Author.objects.all())",
                "[a.name for a in Author.objects.all()]",
                "list(Author.objects.values('id', 'name'))",
                "list(Author.objects.values_list('name', flat=True))",
                "list(Author.objects.iterator())",
                "for a in Author.objects.all():\n    pass",
            )
            for snippet in bypass_snippets:
                res = self._execute(client, snippet)
                self.assertEqual(res["status"], "error", f"Row limit bypassed by: {snippet}")
                self.assertIn("result limit exceeded", res["output"].lower(), res["output"])

    def test_cross_process_flock_protects_active_session_from_cleanup(self):
        import os as _os
        import subprocess as _sp
        import sys as _sys

        key = "cross_proc_lock_key"
        with session_db_context(key) as sdb:
            self.assertTrue(sdb.db_path.exists())
            # Run a separate OS process attempting cleanup while this process holds flock
            script = (
                "import json, os, pathlib, sys\n"
                f"sys.path.insert(0, {str(settings.BASE_DIR)!r})\n"
                "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')\n"
                "import django\n"
                "django.setup()\n"
                "from django.test import override_settings\n"
                "from applications.compiler.services.session_db import cleanup_expired_session_dbs\n"
                f"with override_settings(SESSION_DB_DIR=pathlib.Path({str(self._tmp_dir.name)!r}), SESSION_CLEANUP_GRACE_SECONDS=0):\n"
                "    print(json.dumps(cleanup_expired_session_dbs()))\n"
            )
            env = dict(_os.environ)
            env["DATABASE_URL"] = "sqlite:///:memory:"
            # Use a fresh sqlite temp file for Django Session query inside child
            with tempfile.NamedTemporaryFile(suffix=".sqlite3") as tmp_main:
                env["DATABASE_URL"] = f"sqlite:///{tmp_main.name}"
                # Migrate tiny temp main DB before running cleanup
                prep = _sp.run(
                    [_sys.executable, "manage.py", "migrate", "sessions", "--noinput"],
                    env=env, capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(prep.returncode, 0, prep.stderr)
                child = _sp.run(
                    [_sys.executable, "-c", script],
                    env=env, capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(child.returncode, 0, child.stderr)
                import json as _json
                res = _json.loads(child.stdout.strip().splitlines()[-1])
                self.assertIn(get_session_db_filename(key), res["kept_files"])
                self.assertNotIn(get_session_db_filename(key), res["deleted_files"])
                self.assertTrue(sdb.db_path.exists())

        # Once flock is released, cleanup removes the session directory
        with override_settings(SESSION_CLEANUP_GRACE_SECONDS=0):
            after = cleanup_expired_session_dbs()
        self.assertIn(get_session_db_filename(key), after["deleted_files"])
        self.assertFalse(get_session_db_path(key).exists())


class SessionDatabaseConcurrencyTests(SessionDatabaseIsolationMixin, TransactionTestCase):
    def test_concurrent_requests_remain_isolated(self):
        # Use file-backed sessions during multi-threaded test execution so
        # Django's shared in-memory SQLite test DB doesn't raise table-lock
        # errors on concurrent writes to django_session.
        session_dir = Path(self._tmp_dir.name) / "sessions"
        session_dir.mkdir(parents=True, exist_ok=True)

        with override_settings(
            SESSION_ENGINE="django.contrib.sessions.backends.file",
            SESSION_FILE_PATH=str(session_dir),
        ):
            num_sessions = 6
            clients = [self._new_client() for _ in range(num_sessions)]
            keys = [c.session.session_key for c in clients]

            # Define same-name model `Item` with different values concurrently
            def setup_and_query(idx):
                client = clients[idx]
                marker = f"session_{idx}_marker"
                model_code = (
                    "class Item(models.Model):\n"
                    "    name = models.CharField(max_length=100)\n"
                    "    session_idx = models.IntegerField()\n"
                )
                save_res = self._save_models(client, model_code)
                if save_res["status"] != "success":
                    return idx, False, save_res

                ins_res = self._execute(
                    client,
                    f"Author.objects.create(name='{marker}', email='{marker}@example.com')\n"
                    f"Item.objects.create(name='{marker}', session_idx={idx})",
                )
                if ins_res["status"] != "success":
                    return idx, False, ins_res

                chk_res = self._execute(
                    client,
                    "print('AUTHORS=' + str(Author.objects.count()) + '|EMAILS=' + "
                    "','.join(Author.objects.values_list('email', flat=True)) + '|ITEMS=' + "
                    "','.join(Item.objects.values_list('name', flat=True)))",
                )
                return idx, chk_res["status"] == "success", chk_res["output"]

            with ThreadPoolExecutor(max_workers=num_sessions) as pool:
                results = list(pool.map(setup_and_query, range(num_sessions)))

            for idx, ok, output in results:
                self.assertTrue(ok, f"Session {idx} failed: {output}")
                marker = f"session_{idx}_marker"
                self.assertIn("AUTHORS=6", output)
                self.assertIn(f"{marker}@example.com", output)
                self.assertIn(marker, output)
                for other_idx in range(num_sessions):
                    if other_idx != idx:
                        other_marker = f"session_{other_idx}_marker"
                        self.assertNotIn(other_marker, output)

            # Ensure every session DB file is distinct and intact
            self.assertEqual(len({get_session_db_path(k) for k in keys}), num_sessions)
            for idx, key in enumerate(keys):
                conn = sqlite3.connect(get_session_db_path(key))
                try:
                    emails = {r[0] for r in conn.execute("SELECT email FROM compiler_author")}
                finally:
                    conn.close()
                self.assertIn(f"session_{idx}_marker@example.com", emails)
                self.assertEqual(len(emails), 6)
