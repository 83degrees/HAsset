from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import os
import stat
import sys
import re, sqlite3, tempfile, unittest
from unittest.mock import patch
from hasset.catalogue import Catalogue, ValidationError
from hasset.database import (
    SCHEMA_VERSION,
    DatabaseError,
    METADATA_SCHEMA,
    initialize,
    prepare_database_file,
)
from ingress_test_client import create_app


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "hasset.sqlite3"

    def sql(self, statement, parameters=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(statement, parameters).fetchall()

    def test_schema_one_migrates_empty_and_preserves_marker_exactly(self):
        marker = "2026-01-02T03:04:05.123456+00:00"
        self.sql(METADATA_SCHEMA)
        self.sql("INSERT INTO app_metadata VALUES ('initialized_at',?)", (marker,))
        self.sql("PRAGMA user_version=1")
        self.assertEqual(initialize(self.path), SCHEMA_VERSION)
        self.assertEqual(self.sql("SELECT value FROM app_metadata"), [(marker,)])
        self.assertEqual(self.sql("SELECT count(*) FROM manufacturers"), [(0,)])
        self.assertEqual(initialize(self.path), SCHEMA_VERSION)

    def test_migration_failure_rolls_back_to_exact_schema_one(self):
        marker = "2026-01-02T03:04:05+00:00"
        self.sql(METADATA_SCHEMA)
        self.sql("INSERT INTO app_metadata VALUES ('initialized_at',?)", (marker,))
        self.sql("PRAGMA user_version=1")
        before = self.path.read_bytes()
        real = sqlite3.connect

        def guarded(*args, **kwargs):
            db = real(*args, **kwargs)

            def deny(action, name, *rest):
                return (
                    sqlite3.SQLITE_DENY
                    if action == sqlite3.SQLITE_CREATE_TRIGGER
                    else sqlite3.SQLITE_OK
                )

            db.set_authorizer(deny)
            return db

        with patch(
            "hasset.database.sqlite3.connect", side_effect=guarded
        ), self.assertRaisesRegex(
            DatabaseError, r"^SQLite failure during schema 2 creation \(SQLITE_AUTH\)$"
        ):
            initialize(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.sql("PRAGMA user_version"), [(1,)])
        self.assertEqual(self.sql("SELECT value FROM app_metadata"), [(marker,)])
        self.assertEqual(
            self.sql("SELECT name FROM sqlite_schema WHERE type='table'"),
            [("app_metadata",)],
        )

    def test_open_failure_reports_stage_and_category_without_path(self):
        missing = self.path.parent / "synthetic-private-directory" / self.path.name
        with self.assertRaisesRegex(
            DatabaseError, r"^SQLite failure during database open \(SQLITE_CANTOPEN\)$"
        ):
            initialize(missing)
        self.assertFalse(missing.exists())


@unittest.skipUnless(sys.platform == "linux", "Linux App filesystem semantics")
class DatabaseFileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "hasset.sqlite3"
        self.path.write_bytes(b"synthetic fixture")
        self.path.chmod(0o400)

    def test_repairs_only_owner_mode_without_altering_bytes(self):
        before = self.path.read_bytes()
        prepare_database_file(self.path)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(self.path.read_bytes(), before)

    def test_rejects_foreign_owner_without_changing_mode(self):
        with (
            patch("hasset.database.os.geteuid", return_value=os.geteuid() + 1),
            self.assertRaisesRegex(DatabaseError, "not owned by the App user"),
        ):
            prepare_database_file(self.path)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o400)

    def test_rejects_links_without_changing_target(self):
        for link_type in ("symbolic", "hard"):
            with self.subTest(link_type=link_type):
                link = self.path.with_name(link_type)
                if link_type == "symbolic":
                    link.symlink_to(self.path)
                else:
                    os.link(self.path, link)
                with self.assertRaises(DatabaseError):
                    prepare_database_file(link)
                self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o400)
                link.unlink()


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "hasset.sqlite3"
        initialize(self.path)
        self.store = Catalogue(self.path)

    def register(self, table, code="sample", **extra):
        return self.store.save_register(
            table,
            {
                "code": code,
                "display_name": code.title(),
                "description": " Synthetic ",
                **extra,
            },
        )

    def test_all_registers_crud_search_sort_and_normalisation(self):
        for table in (
            "manufacturers",
            "device_classes",
            "controllers",
            "group_classes",
        ):
            values = (
                {"model_number_min": "10", "model_number_max": "19"}
                if table == "manufacturers"
                else {}
            )
            record = self.register(table, **values)
            row = self.store.get(table, record)
            self.assertEqual(row["description"], "Synthetic")
            self.assertEqual(self.store.list_register(table, "SYN")[0]["id"], record)
            self.store.save_register(
                table, {**dict(row), "display_name": "Changed"}, record
            )
            self.assertEqual(self.store.get(table, record)["revision"], 2)
            self.store.delete_register(table, record, 2)
            self.assertEqual(self.store.list_register(table), [])

    def test_validation_overlap_stale_and_concurrent_authority(self):
        first = self.register(
            "manufacturers", "one", model_number_min="10", model_number_max="20"
        )
        for low, high in ((20, 30), (15, 16)):
            with self.assertRaises(ValidationError):
                self.register(
                    "manufacturers",
                    f"x{low}",
                    model_number_min=str(low),
                    model_number_max=str(high),
                )
        row = dict(self.store.get("manufacturers", first))
        self.store.save_register("manufacturers", {**row, "display_name": "New"}, first)
        with self.assertRaises(ValidationError):
            self.store.save_register("manufacturers", row, first)

        def create(_):
            try:
                return self.register("controllers", "same")
            except ValidationError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, range(2)))
        self.assertEqual(sum(value is not None for value in results), 1)

    def test_attribute_choice_ownership_and_dependencies(self):
        owner = self.register("device_classes", "light")
        definition = self.store.save_definition(
            owner,
            {
                "code": "mode",
                "display_name": "Mode",
                "value_type": "choice",
                "classification": "identifying",
                "display_order": "0",
                "is_required": "1",
            },
        )
        choice = self.store.save_choice(
            definition, {"code": "warm", "display_label": "Warm", "display_order": "0"}
        )
        with self.assertRaises(ValidationError):
            self.store.delete_definition(owner, definition, 1)
        with self.assertRaises(ValidationError):
            self.store.delete_register("device_classes", owner, 1)
        values = dict(self.store.get_definition(definition))
        values["value_type"] = "text"
        with self.assertRaises(ValidationError):
            self.store.save_definition(owner, values, definition)
        self.store.delete_choice(definition, choice, 1)
        self.store.save_definition(owner, values, definition)
        self.store.delete_definition(owner, definition, 2)
        self.store.delete_register("device_classes", owner, 1)

    def test_database_rejects_immutable_ids_and_bad_domains(self):
        owner = self.register("device_classes", "sensor")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE device_classes SET id='changed' WHERE id=?", (owner,)
                )

    def test_concurrent_range_writes_and_restart_persistence(self):
        def create(index):
            try:
                return self.register(
                    "manufacturers",
                    f"test{index}",
                    model_number_min=index,
                    model_number_max=index + 1,
                )
            except ValidationError as error:
                self.assertEqual(error.field, "model_number_min")
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, range(2)))
        created = [record for record in results if record]
        self.assertEqual(len(created), 1)
        initialize(self.path)
        self.assertEqual(
            [row["id"] for row in self.store.list_register("manufacturers")], created
        )

    def test_field_filters_sort_and_invalid_values(self):
        self.store.save_register(
            "controllers", {"code": "alpha", "display_name": "Öne"}
        )
        self.store.save_register(
            "controllers", {"code": "beta", "display_name": "Two", "description": "Öne"}
        )
        self.assertEqual(
            [
                row["code"]
                for row in self.store.list_register(
                    "controllers", "öne", "code", "desc"
                )
            ],
            ["beta", "alpha"],
        )
        self.assertEqual(
            [
                row["code"]
                for row in self.store.list_register(
                    "controllers", "öne", field="description"
                )
            ],
            ["beta"],
        )
        with self.assertRaises(ValidationError):
            self.register(
                "manufacturers",
                model_number_min="100000000000000000000",
                model_number_max="10",
            )


class WebTests(unittest.TestCase):
    prefix = "/api/hassio_ingress/catalogue_test"
    headers = {"X-Ingress-Path": prefix, "X-Remote-User-Id": "user"}

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "hasset.sqlite3"
        initialize(self.path)
        self.client = create_app(
            {
                "version": "0.2.0-beta.1",
                "input_digest": "a" * 64,
                "architecture": "amd64",
            },
            database_path=self.path,
        ).test_client()

    def request(self, method, path, **kwargs):
        return self.client.open(
            path,
            method=method,
            headers={**self.headers, **kwargs.pop("headers", {})},
            environ_overrides={"REMOTE_ADDR": "172.30.32.2"},
            **kwargs,
        )

    def token(self, path="/settings/manufacturers/new"):
        page = self.request("GET", path).get_data(as_text=True)
        return re.search(r'name="_csrf" value="([^"]+)"', page).group(1)

    def test_settings_accessibility_prefix_and_adaptive_markup(self):
        response = self.request("GET", "/settings/manufacturers")
        page = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            'role="alert"',
            self.request(
                "POST",
                "/settings/manufacturers/save",
                data={"_csrf": self.token(), "code": "BAD"},
            ).get_data(as_text=True),
        )
        editor = self.request("GET", "/settings/manufacturers/new").get_data(as_text=True)
        self.assertIn(f'action="{self.prefix}/settings/manufacturers/save"', editor)
        self.assertIn('data-sort-key="code"', page)
        self.assertIn(f'href="{self.prefix}/settings/manufacturers/new"', page)
        self.assertIn("form-action 'self'", response.headers["Content-Security-Policy"])

    def test_register_context_preserves_filters_and_rejects_an_unsigned_return(self):
        from html import unescape

        register = "/settings/manufacturers"
        listing = self.request("GET", register + "?q=synthetic&sort=code&direction=desc&page=2")
        source = listing.get_data(as_text=True)
        match = re.search(r'href="([^"]+/new\?return_context=[^"]+)"', source)
        self.assertIsNotNone(match)
        target = unescape(match[1]).removeprefix(self.prefix)
        editor = self.request("GET", target).get_data(as_text=True)
        self.assertIn(self.prefix + register + "?q=synthetic&amp;sort=code&amp;direction=desc&amp;page=2", editor)
        invalid = self.request("GET", register + "/new?return_context=https://external.invalid").get_data(as_text=True)
        self.assertNotIn("external.invalid", invalid)
        self.assertIn('href="' + self.prefix + register + '">Cancel</a>', invalid)

    def test_mutations_require_ingress_csrf_and_consistent_origin(self):
        data = {
            "code": "maker",
            "display_name": "Maker",
            "model_number_min": "1",
            "model_number_max": "9",
        }
        self.assertEqual(
            self.request("POST", "/settings/manufacturers/save", data=data).status_code,
            403,
        )
        data["_csrf"] = self.token()
        self.assertEqual(
            self.request(
                "POST",
                "/settings/manufacturers/save",
                data=data,
                headers={"Origin": "https://evil.example"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/settings/manufacturers/save", data=data).status_code, 403
        )
        result = self.request("POST", "/settings/manufacturers/save", data=data)
        self.assertEqual(result.status_code, 303)
        self.assertEqual(len(Catalogue(self.path).list_register("manufacturers")), 1)

    def test_get_never_mutates_and_cookie_is_hardened(self):
        response = self.request("GET", "/settings/controllers/new")
        self.assertEqual(Catalogue(self.path).list_register("controllers"), [])
        cookie = response.headers.get("Set-Cookie", "")
        self.assertIn("Secure", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)

    def test_document_policy_is_scoped_to_write_capable_pages(self):
        for path, expected in (("/settings/controllers", True), ("/overview", True), ("/settings/diagnostics", False)):
            with self.subTest(path=path):
                page = self.request("GET", path).get_data(as_text=True)
                self.assertEqual(
                    '<meta name="referrer" content="same-origin">' in page, expected
                )

    def test_browser_policy_does_not_relax_the_origin_guard(self):
        path = "/settings/controllers/save"
        record = {"code": "sample", "display_name": "Sample"}
        copied_token = self.token("/settings/controllers/new")
        valid_referrer = f"http://localhost{self.prefix}/settings/controllers"
        cases = [
            {"Origin": "null"},
            {"Origin": "http://[invalid"},
            {"Origin": "ftp://localhost"},
            {"Origin": "http://localhost:9000"},
            {"Origin": "http://localhost", "Referer": "http://localhost/"},
            {"Origin": "http://outside.invalid", "X-Forwarded-Host": "outside.invalid"},
            {
                "Origin": "https://outside.invalid",
                "X-Forwarded-Host": "localhost, outside.invalid",
                "X-Forwarded-Proto": "http, https",
            },
            {"Origin": "http://localhost, http://outside.invalid"},
            {"Origin": "http://localhost", "Referer": "http://outside.invalid/"},
        ]
        for headers in cases:
            with self.subTest(headers=headers):
                result = self.request(
                    "POST",
                    path,
                    headers=headers,
                    data={**record, "_csrf": copied_token},
                )
                self.assertEqual(result.status_code, 403)
                self.assertIn(
                    "The request origin is not allowed", result.get_data(as_text=True)
                )
                self.assertEqual(Catalogue(self.path).list_register("controllers"), [])
        self.assertEqual(
            self.request(
                "POST", path, headers={"Referer": valid_referrer}, data=record
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                path, headers=self.headers, data={**record, "_csrf": copied_token}
            ).status_code,
            403,
        )
        self.assertEqual(Catalogue(self.path).list_register("controllers"), [])

    def test_delete_confirmation_names_record_and_requires_second_command(self):
        store = Catalogue(self.path)
        record = store.save_register(
            "controllers", {"code": "demo", "display_name": "Demo controller"}
        )
        path = "/settings/controllers/delete"
        values = {
            "_csrf": self.token("/settings/controllers/new"),
            "id": record,
            "revision": 1,
        }
        confirmation = self.request("POST", path, data=values)
        self.assertIn("Demo controller", confirmation.get_data(as_text=True))
        self.assertEqual(confirmation.status_code, 200)
        self.assertIsNotNone(store.get("controllers", record))
        response = self.request("POST", path, data={**values, "confirm": "yes"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(
            response.headers["Location"], self.prefix + "/settings/controllers"
        )
        self.assertIsNone(store.get("controllers", record))

    def assert_stale_edit_requires_reload(self, path, record, field, fields, read):
        edit_path = f"{path}?edit={record}"
        save_path = f"{path}/save"

        def form_values(response):
            self.assertIn(response.status_code, (200, 400))
            html = response.get_data(as_text=True)
            editor = html.split('<form id="form"', 1)[1].split("</form>", 1)[0]
            return dict(re.findall(r'name="([^"]+)"[^>]* value="([^"]*)"', editor))

        original_form = form_values(self.request("GET", edit_path))
        second_form = form_values(self.request("GET", edit_path))
        self.assertEqual(original_form["revision"], "1")
        second_save = self.request(
            "POST", save_path, data={**fields, **second_form, field: "Intervening edit"}
        )
        self.assertEqual(second_save.status_code, 303)
        newer = dict(read())
        self.assertEqual((newer[field], newer["revision"]), ("Intervening edit", 2))

        draft = {**fields, **original_form, field: "Unsaved draft"}
        invalid = self.request("POST", save_path, data={**draft, "code": "INVALID"})
        self.assertEqual(invalid.status_code, 400)
        self.assertIn(
            "Use lowercase letters and numbers only.", invalid.get_data(as_text=True)
        )
        invalid_form = form_values(invalid)
        self.assertEqual(invalid_form["revision"], "1")
        self.assertEqual(invalid_form["code"], "INVALID")

        rejected = self.request(
            "POST", save_path, data={**fields, **invalid_form, "code": draft["code"]}
        )
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("Reload", rejected.get_data(as_text=True))
        retry_form = form_values(rejected)
        self.assertEqual(retry_form["revision"], "1")
        self.assertEqual(retry_form[field], "Unsaved draft")
        self.assertIn(
            f'href="{self.prefix}{edit_path}">Reload latest saved values',
            rejected.get_data(as_text=True),
        )
        retry = self.request("POST", save_path, data={**fields, **retry_form})
        self.assertEqual(retry.status_code, 400)
        self.assertEqual(form_values(retry)["revision"], "1")
        self.assertEqual(dict(read()), newer)

        fresh_form = form_values(self.request("GET", edit_path))
        self.assertEqual(fresh_form["revision"], "2")
        self.assertEqual(fresh_form[field], "Intervening edit")
        fresh_save = self.request(
            "POST", save_path, data={**fields, **fresh_form, field: "Reviewed edit"}
        )
        self.assertEqual(fresh_save.status_code, 303)
        updated = read()
        self.assertEqual((updated[field], updated["revision"]), ("Reviewed edit", 3))

    def test_register_stale_edit_requires_reload(self):
        store = Catalogue(self.path)
        fields = {"code": "fixture", "display_name": "Original"}
        record = store.save_register("controllers", fields)
        self.assert_stale_edit_requires_reload(
            "/settings/controllers",
            record,
            "display_name",
            fields,
            lambda: store.get("controllers", record),
        )

    def test_attribute_stale_edit_requires_reload(self):
        store = Catalogue(self.path)
        device = store.save_register(
            "device_classes", {"code": "fixture", "display_name": "Fixture"}
        )
        fields = {
            "code": "mode",
            "display_name": "Original",
            "value_type": "text",
            "classification": "descriptive",
            "display_order": "0",
        }
        record = store.save_definition(device, fields)
        self.assert_stale_edit_requires_reload(
            f"/settings/device_classes/{device}/attributes",
            record,
            "display_name",
            fields,
            lambda: store.get_definition(record),
        )

    def test_choice_stale_edit_requires_reload(self):
        store = Catalogue(self.path)
        device = store.save_register(
            "device_classes", {"code": "fixture", "display_name": "Fixture"}
        )
        definition = store.save_definition(
            device,
            {
                "code": "mode",
                "display_name": "Mode",
                "value_type": "choice",
                "classification": "descriptive",
                "display_order": "0",
            },
        )
        fields = {"code": "option", "display_label": "Original", "display_order": "0"}
        record = store.save_choice(definition, fields)
        self.assert_stale_edit_requires_reload(
            f"/settings/attributes/{definition}/choices",
            record,
            "display_label",
            fields,
            lambda: store.choices(definition)[0],
        )
