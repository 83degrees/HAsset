from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from hasset.database import SCHEMA_VERSION, DatabaseError, initialize
from ingress_test_client import create_app


class TestDatabase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "hasset.sqlite3"

    def run_sql(self, sql):
        with closing(sqlite3.connect(self.database)) as connection, connection:
            return connection.execute(sql).fetchall()

    def test_bootstrap_and_restart_preserve_marker(self):
        self.assertEqual(initialize(self.database), SCHEMA_VERSION)
        original = self.run_sql("SELECT key, value FROM app_metadata")
        self.assertEqual(len(original), 1)
        self.assertEqual(original[0][0], "initialized_at")
        self.assertEqual(initialize(self.database), SCHEMA_VERSION)
        self.assertEqual(self.run_sql("SELECT key, value FROM app_metadata"), original)
        self.assertEqual(self.run_sql("PRAGMA user_version"), [(SCHEMA_VERSION,)])
        self.assertEqual(self.run_sql("PRAGMA journal_mode"), [("delete",)])

    def test_concurrent_startup_initializes_once(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(initialize, [self.database] * 4)), [SCHEMA_VERSION] * 4)
        self.assertEqual(self.run_sql("SELECT count(*) FROM app_metadata"), [(1,)])

    def test_unknown_layout_is_preserved(self):
        for version in range(SCHEMA_VERSION + 1):
            with self.subTest(version=version):
                self.run_sql("CREATE TABLE IF NOT EXISTS unrelated (value TEXT)")
                self.run_sql(f"PRAGMA user_version = {version}")
                before = self.database.read_bytes()
                with self.assertRaises(DatabaseError):
                    initialize(self.database)
                self.assertEqual(self.database.read_bytes(), before)

    def test_corrupt_database_is_preserved(self):
        before = b"invalid SQLite data"
        self.database.write_bytes(before)
        with self.assertRaises(DatabaseError):
            initialize(self.database)
        self.assertEqual(self.database.read_bytes(), before)

    def test_invalid_marker_is_preserved_and_rejected(self):
        initialize(self.database)
        self.run_sql("UPDATE app_metadata SET value = 'invalid'")
        before = self.database.read_bytes()
        with self.assertRaises(DatabaseError):
            initialize(self.database)
        self.assertEqual(self.database.read_bytes(), before)

    def test_failed_version_update_rolls_back_schema_creation(self):
        connect = sqlite3.connect

        def deny_version_write(action, pragma, value, *_):
            if action == sqlite3.SQLITE_PRAGMA and pragma == "user_version" and value:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def guarded_connect(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connection.set_authorizer(deny_version_write)
            return connection

        with patch("hasset.database.sqlite3.connect", side_effect=guarded_connect):
            with self.assertRaises(DatabaseError):
                initialize(self.database)

        self.assertEqual(self.run_sql("SELECT name FROM sqlite_schema"), [])
        self.assertEqual(self.run_sql("PRAGMA user_version"), [(0,)])
        self.assertEqual(initialize(self.database), SCHEMA_VERSION)


class TestIngress(unittest.TestCase):
    prefix = "/api/hassio_ingress/foundation_test"
    build = {"version": "0.1.0-beta.1", "input_digest": "a" * 64, "architecture": "amd64"}

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "hasset.sqlite3"
        initialize(self.database)
        self.client = create_app(self.build, database_path=self.database).test_client()
        self.headers = {"X-Ingress-Path": self.prefix, "X-Remote-User-Id": "sample-user"}

    def visit(self, path, headers=None, peer="172.30.32.2"):
        return self.client.get(
            path,
            headers=self.headers if headers is None else headers,
            environ_overrides={"REMOTE_ADDR": peer},
        )

    def test_section_links_and_assets_use_ingress_prefix(self):
        paths = {
            "/": "Overview",
            "/models": "Models",
            "/assets": "Physical Assets",
            "/entities": "Expected Entities",
            "/groups": "Groups",
            "/home-assistant": "Home Assistant",
            "/settings": "Settings",
        }
        for route, title in paths.items():
            with self.subTest(route=route):
                response = self.visit(route)
                self.assertEqual(response.status_code, 200)
                page = response.get_data(as_text=True)
                self.assertIn(f"<h1>{title}</h1>", page)
                for link in paths:
                    self.assertIn(f'href="{self.prefix}{link}"', page)
                self.assertIn(f'href="{self.prefix}{route}" aria-current="page"', page)
                self.assertIn(f'href="{self.prefix}/static/shell.css"', page)
                self.assertIn(f'src="{self.prefix}/static/theme.js"', page)
        with self.visit("/static/shell.css") as response:
            self.assertEqual(response.status_code, 200)
        with self.visit("/static/theme.js") as response:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.visit("/reconciliation").status_code, 200)
        self.assertEqual(self.visit("/unknown").status_code, 404)

    def test_continuity_confirmation_is_bound_to_the_ingress_user_and_preview(self):
        path = "/home-assistant/continuity"
        peer = {"REMOTE_ADDR": "172.30.32.2"}
        self.assertEqual(self.visit(path, headers={}).status_code, 403)

        def form(response):
            return dict(re.findall(
                r'name="(_csrf|preview)" value="([^"]+)"', response.get_data(as_text=True)
            ))

        preview = self.visit(path)
        self.assertEqual(preview.status_code, 200)
        proof = form(preview)
        self.assertEqual(set(proof), {"_csrf", "preview"})
        denied = self.client.post(path, headers=self.headers, environ_overrides=peer)
        self.assertEqual(denied.status_code, 403)
        other = {**self.headers, "X-Remote-User-Id": "other-user"}
        wrong_user = self.client.post(
            path, data=proof, headers=other, environ_overrides=peer
        )
        self.assertEqual(wrong_user.status_code, 403)
        wrong_origin = self.client.post(
            path, data=proof, headers={**self.headers, "Origin": "https://other.example"},
            environ_overrides=peer,
        )
        self.assertEqual(wrong_origin.status_code, 403)
        confirmed = self.client.post(
            path, data=proof, headers=self.headers, environ_overrides=peer
        )
        self.assertEqual(confirmed.status_code, 303)
        self.assertEqual(self.client.post(
            path, data=proof, headers=self.headers, environ_overrides=peer
        ).status_code, 409)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute(
                "SELECT id,declared_by,previous_epoch FROM ha_identity_epochs"
            ).fetchall(), [(2, "sample-user", 1)])

    def test_requires_authenticated_ingress_for_all_routes(self):
        for path in ("/", "/settings", "/static/theme.js", "/diagnostics", "/missing"):
            with self.subTest(path=path):
                self.assertEqual(self.visit(path, headers={}).status_code, 403)
                self.assertEqual(
                    self.visit(path, headers={"X-Ingress-Path": self.prefix}).status_code, 403
                )
                self.assertEqual(
                    self.visit(
                        path, headers={**self.headers, "X-Forwarded-For": "172.30.32.2"},
                        peer="192.0.2.10",
                    ).status_code, 403
                )

    def test_rejects_malformed_ingress_prefixes(self):
        prefixes = (
            "//example.com/x", "https://example.com/x", "/api/hassio_ingress/",
            self.prefix + "/..", self.prefix + "/other", self.prefix + "?x=y",
            self.prefix + "#fragment", self.prefix + "%2f", self.prefix + "\\path",
        )
        for prefix in prefixes:
            with self.subTest(prefix=prefix):
                self.assertEqual(
                    self.visit("/", {**self.headers, "X-Ingress-Path": prefix}).status_code, 403
                )

    def test_diagnostics_exposes_persisted_initialization_marker(self):
        with closing(sqlite3.connect(self.database)) as connection:
            expected = connection.execute(
                "SELECT value FROM app_metadata WHERE key = ?", ("initialized_at",)
            ).fetchone()[0]
        response = self.visit("/diagnostics")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json, {**self.build, "schema_version": SCHEMA_VERSION, "initialized_at": expected}
        )
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_diagnostics_does_not_create_missing_database(self):
        self.database.unlink()
        response = self.visit("/diagnostics")
        self.assertEqual(response.status_code, 503)
        self.assertFalse(self.database.exists())
        self.assertNotIn(self.database.name, response.get_data(as_text=True))
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_diagnostics_rejects_invalid_marker(self):
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("UPDATE app_metadata SET value = ?", ("invalid-marker",))
        response = self.visit("/diagnostics")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("invalid-marker", response.get_data(as_text=True))
