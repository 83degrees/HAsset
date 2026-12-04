from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from hasset.catalogue import Catalogue, ValidationError
from hasset.database import DatabaseError, METADATA_SCHEMA, SCHEMA_2, initialize
from hasset.models import ModelCatalogue, canonical_decimal, render_number
from hasset.web import create_app


class ModelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "hasset.sqlite3"
        self.assertEqual(initialize(self.path), 3)
        self.catalogue = Catalogue(self.path)
        self.models = ModelCatalogue(self.path)
        self.manufacturer = self.catalogue.save_register(
            "manufacturers",
            {
                "code": "acme",
                "display_name": "Acme",
                "model_number_min": str(-(2**63)),
                "model_number_max": str(2**63 - 1),
            },
        )
        self.device_class = self.catalogue.save_register(
            "device_classes", {"code": "light", "display_name": "Light"}
        )

    def definition(self, code, value_type, order, **extra):
        return self.catalogue.save_definition(
            self.device_class,
            {
                "code": code,
                "display_name": code.title(),
                "value_type": value_type,
                "classification": extra.get("classification", "identifying"),
                "display_order": str(order),
                "is_required": extra.get("is_required", "0"),
                "numeric_min": extra.get("numeric_min", ""),
                "numeric_max": extra.get("numeric_max", ""),
            },
        )

    def mask(self, *attributes):
        components = [
            {"component_kind": "device_class_code"},
            {"component_kind": "manufacturer_code"},
            {"component_kind": "model_number", "minimum_integer_width": "4"},
        ]
        for attribute in attributes:
            component = {"component_kind": "attribute", "attribute_definition_id": attribute}
            if self.catalogue.get_definition(attribute)["value_type"] == "boolean":
                component.update(boolean_true_code="yes", boolean_false_code="no")
            components.append(component)
        return self.models.save_mask(self.device_class, components)

    def command(self, number=12, attributes=None, **extra):
        return {
            "manufacturer_id": self.manufacturer,
            "device_class_id": self.device_class,
            "model_number": str(number),
            "display_name": extra.get("display_name", "Synthetic model"),
            "description": extra.get("description", ""),
            "revision": extra.get("revision"),
            "attributes": attributes or {},
        }

    def test_decimal_and_signed_rendering_are_exact(self):
        self.assertEqual(canonical_decimal("+00012.5000"), "12.5")
        self.assertEqual(canonical_decimal("-0.000"), "0")
        self.assertEqual(render_number(-12, 4), "n0012")
        self.assertEqual(render_number(-(2**63), 19), "n9223372036854775808")
        with self.assertRaises(ValidationError):
            canonical_decimal("1e2")
        with self.assertRaises(ValidationError):
            canonical_decimal("1234567890123456789")
        with self.assertRaises(ValidationError):
            canonical_decimal("0.1234567")

    def test_schema_three_model_aggregate_preserves_false_zero_and_history(self):
        boolean = self.definition("enabled", "boolean", 0, is_required="1")
        number = self.definition("power", "number", 1, numeric_min="0", numeric_max="100")
        self.mask(boolean)
        preview = self.models.preview(self.command(attributes={boolean: "0", number: "0"}))
        self.assertEqual(preview["changes"][0]["new"], "lightacme0012no")
        model_id = self.models.commit_preview(preview)
        model, values, history = self.models.get(model_id)
        self.assertEqual(values[boolean]["boolean_value"], 0)
        self.assertEqual(values[number]["number_value"], "0")
        self.assertEqual(history, [])
        changed = self.command(number=-12, attributes={boolean: "1", number: "12.500"}, revision=str(model["revision"]))
        preview = self.models.preview(changed, model_id)
        self.assertEqual(preview["changes"][0]["new"], "lightacmen0012yes")
        self.models.commit_preview(preview)
        model, _, history = self.models.get(model_id)
        self.assertEqual(model["revision"], 2)
        self.assertEqual([row["prior_identifier"] for row in history], ["lightacme0012no"])

    def test_mask_preview_rekeys_identifier_swap_atomically(self):
        first = self.definition("first", "text", 0, is_required="1")
        self.models.save_mask(
            self.device_class,
            [
                {"component_kind": "device_class_code"},
                {"component_kind": "manufacturer_code"},
                {"component_kind": "model_number"},
                {"component_kind": "attribute", "attribute_definition_id": first},
            ],
        )
        one = self.models.commit_preview(self.models.preview(self.command(1, {first: "2"})))
        two = self.models.commit_preview(self.models.preview(self.command(2, {first: "1"})))
        header, _ = self.models.mask(self.device_class)
        proposed = [
            {"component_kind": "device_class_code"},
            {"component_kind": "manufacturer_code"},
            {"component_kind": "attribute", "attribute_definition_id": first},
            {"component_kind": "model_number"},
        ]
        preview = self.models.preview_mask(self.device_class, proposed, header["revision"])
        self.models.commit_mask_preview(preview)
        self.assertEqual(self.models.get(one)[0]["generated_identifier"], "lightacme21")
        self.assertEqual(self.models.get(two)[0]["generated_identifier"], "lightacme12")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM models WHERE generated_identifier GLOB '__hasset_rekey__*'").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM model_identifier_history").fetchone(), (2,))

    def test_reference_preview_does_not_write_and_rekeys_on_confirmation(self):
        self.mask()
        model = self.models.commit_preview(self.models.preview(self.command()))
        command = {
            "kind": "manufacturers", "owner": "manufacturers", "id": self.manufacturer,
            "values": {"code": "other", "display_name": "Acme", "revision": "1",
                       "model_number_min": str(-(2**63)), "model_number_max": str(2**63 - 1)},
        }
        preview = self.models.preview_reference(command)
        self.assertEqual(self.catalogue.get("manufacturers", self.manufacturer)["code"], "acme")
        self.assertEqual(preview["changes"][0]["new"], "lightother0012")
        self.assertEqual(self.models.commit_reference(preview), 1)
        self.assertEqual(self.models.get(model)[0]["generated_identifier"], "lightother0012")
        self.assertEqual(self.models.get(model)[2][0]["prior_identifier"], "lightacme0012")

    def test_mask_preview_can_apply_three_way_identifier_cycle(self):
        original = self.definition("original", "text", 0, is_required="1")
        replacement = self.definition("replacement", "text", 1, is_required="1")
        prefix = [{"component_kind": kind} for kind in ("device_class_code", "manufacturer_code")]
        number = {"component_kind": "model_number"}
        self.models.save_mask(self.device_class, [
            *prefix, number, {"component_kind": "attribute", "attribute_definition_id": original},
        ])
        ids = [
            self.models.commit_preview(self.models.preview(self.command(
                model_number, {original: old_suffix, replacement: new_prefix},
            )))
            for model_number, old_suffix, new_prefix in ((1, "2", "3"), (2, "3", "1"), (3, "1", "2"))
        ]
        before = [self.models.get(model_id)[0]["generated_identifier"] for model_id in ids]
        preview = self.models.preview_mask(self.device_class, [
            *prefix, {"component_kind": "attribute", "attribute_definition_id": replacement}, number,
        ], 1)
        self.assertEqual(self.models.commit_mask_preview(preview), 3)
        records = [self.models.get(model_id) for model_id in ids]
        self.assertEqual([record[0]["generated_identifier"] for record in records], [before[2], *before[:2]])
        self.assertEqual([record[2][0]["prior_identifier"] for record in records], before)
        self.assertEqual([record[0]["revision"] for record in records], [2, 2, 2])

    def test_mask_preview_names_collisions_with_unchanged_models(self):
        original = self.definition("original", "text", 0, is_required="1")
        proposed = self.definition("proposed", "text", 1, is_required="1")
        core = [{"component_kind": kind} for kind in ("device_class_code", "manufacturer_code", "model_number")]
        self.models.save_mask(self.device_class, [
            *core, {"component_kind": "attribute", "attribute_definition_id": original},
        ])
        for number, old, new, name in ((1, "11", "11", "Unchanged fixture"), (11, "0", "1", "Changed fixture")):
            self.models.commit_preview(self.models.preview(self.command(
                number, {original: old, proposed: new}, display_name=name,
            )))
        with self.assertRaisesRegex(ValidationError, "lightacme111.*Unchanged fixture.*Changed fixture|lightacme111.*Changed fixture.*Unchanged fixture"):
            self.models.preview_mask(self.device_class, [
                *core, {"component_kind": "attribute", "attribute_definition_id": proposed},
            ], 1)
        self.assertEqual(self.models.mask(self.device_class)[0]["revision"], 1)

    def test_stale_model_and_mask_previews_fail_without_partial_write(self):
        self.mask()
        preview = self.models.preview(self.command())
        self.catalogue.save_register(
            "manufacturers",
            {"code": "acme", "display_name": "Changed", "model_number_min": str(-(2**63)), "model_number_max": str(2**63 - 1), "revision": "1"},
            self.manufacturer,
        )
        with self.assertRaisesRegex(ValidationError, "stale"):
            self.models.commit_preview(preview)
        self.assertEqual(self.models.list_models({}, 1)[1], 0)

    def test_populated_schema_two_migration_preserves_marker_and_signed_limits(self):
        source = self.path.with_name("schema-two.sqlite3")
        marker = "2026-01-02T03:04:05.123456+00:00"
        with closing(sqlite3.connect(source)) as db, db:
            for statement in (METADATA_SCHEMA, *SCHEMA_2):
                db.execute(statement)
            db.execute("INSERT INTO app_metadata VALUES ('initialized_at',?)", (marker,))
            db.execute(
                """INSERT INTO manufacturers(id,code,display_name,model_number_min,model_number_max)
                   VALUES ('reference','test','Synthetic range',?,?)""", (-(2**63), 2**63 - 1),
            )
            db.execute("PRAGMA user_version=2")
        self.assertEqual(initialize(source), 3)
        self.assertEqual(initialize(source), 3)
        with closing(sqlite3.connect(source)) as db:
            self.assertEqual(db.execute("SELECT value FROM app_metadata").fetchone(), (marker,))
            self.assertEqual(db.execute("SELECT model_number_min,model_number_max FROM manufacturers").fetchone(), (-(2**63), 2**63 - 1))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_failed_schema_three_update_leaves_committed_schema_two_for_restart(self):
        source = self.path.with_name("schema-one.sqlite3")
        marker = "2026-01-02T03:04:05.654321+00:00"
        connect = sqlite3.connect
        with closing(connect(source)) as db, db:
            db.execute(METADATA_SCHEMA)
            db.execute("INSERT INTO app_metadata VALUES ('initialized_at',?)", (marker,))
            db.execute("PRAGMA user_version=1")

        def guarded(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_authorizer(lambda action, name, *_: (
                sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_CREATE_TABLE and name == "models"
                else sqlite3.SQLITE_OK
            ))
            return db

        with patch("hasset.database.sqlite3.connect", side_effect=guarded):
            with self.assertRaisesRegex(DatabaseError, "schema 3 creation"):
                initialize(source)
        with closing(connect(source)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (2,))
            self.assertEqual(db.execute("SELECT value FROM app_metadata").fetchone(), (marker,))
            self.assertNotIn("numeric_min", {row[1] for row in db.execute("PRAGMA table_info(device_class_attribute_definitions)")})
        self.assertEqual(initialize(source), 3)

    def test_rekey_failure_rolls_back_the_mask_and_identifier(self):
        self.mask()
        model = self.models.commit_preview(self.models.preview(self.command()))
        header, _ = self.models.mask(self.device_class)
        changed = [
            {"component_kind": "manufacturer_code"},
            {"component_kind": "device_class_code"},
            {"component_kind": "model_number"},
        ]
        preview = self.models.preview_mask(self.device_class, changed, header["revision"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""
                CREATE TRIGGER fixture_rekey_failure BEFORE INSERT ON model_identifier_history
                BEGIN SELECT RAISE(ABORT,'synthetic failure'); END
            """)
        with self.assertRaises(ValidationError):
            self.models.commit_mask_preview(preview)
        current, _, history = self.models.get(model)
        self.assertEqual(current["generated_identifier"], "lightacme0012")
        self.assertEqual(current["revision"], 1)
        self.assertEqual(self.models.mask(self.device_class)[0]["revision"], header["revision"])
        self.assertFalse(history)

    def test_concurrent_model_creation_uses_final_database_uniqueness(self):
        self.mask()
        previews = [self.models.preview(self.command()) for _ in range(2)]

        def commit(preview):
            try:
                return self.models.commit_preview(preview)
            except ValidationError:
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(commit, previews))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(self.models.list_models({}, 1)[1], 1)

    def test_filter_sort_and_pagination_are_stable(self):
        number = self.definition("power", "number", 0)
        flag = self.definition("enabled", "boolean", 1)
        self.mask()
        for index in range(30):
            self.models.commit_preview(self.models.preview(self.command(
                index, {number: str(index), flag: str(index % 2)}, display_name=f"Fixture {index:02d}",
            )))
        args = {"q": "fixture", "sort": "model_number", "direction": "desc"}
        first, total, _ = self.models.list_models(args)
        second, _, _ = self.models.list_models(args, 2)
        self.assertEqual(total, 30)
        self.assertEqual([row["model_number"] for row in [*first, *second]], list(reversed(range(30))))
        filtered, count, _ = self.models.list_models({
            "device_class_id": self.device_class, f"filter_{number}_min": "2",
            f"filter_{number}_max": "8", f"filter_{flag}_exact": "0", "sort": "model_number",
        })
        self.assertEqual(count, 4)
        self.assertEqual([row["model_number"] for row in filtered], [2, 4, 6, 8])


class ModelWebTests(unittest.TestCase):
    prefix = "/api/hassio_ingress/models_test"
    headers = {
        "REMOTE_ADDR": "172.30.32.2",
        "HTTP_X_REMOTE_USER_ID": "synthetic-user",
        "HTTP_X_INGRESS_PATH": prefix,
    }

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "hasset.sqlite3"
        initialize(self.path)
        app = create_app(
            {"version": "0.3.0-beta.1", "input_digest": "a" * 64, "architecture": "amd64"},
            database_path=self.path,
        )
        app.testing = True
        self.client = app.test_client()

    def get(self, path):
        return self.client.get(path, environ_overrides=self.headers)

    def test_models_documents_set_policy_before_assets_and_are_ingress_only(self):
        response = self.get("/models")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertLess(body.index('name="referrer"'), body.index("theme.js"))
        denied = self.client.get(self.prefix + "/models")
        self.assertEqual(denied.status_code, 403)

    def test_https_model_forms_redisplay_and_commit_identifier_change(self):
        catalogue = Catalogue(self.path)
        manufacturer = catalogue.save_register("manufacturers", {
            "code": "mf", "display_name": "Fixture maker",
            "model_number_min": "-20", "model_number_max": "20",
        })
        device_class = catalogue.save_register("device_classes", {"code": "class", "display_name": "Fixture class"})
        models = ModelCatalogue(self.path)
        models.save_mask(device_class, [{"component_kind": kind} for kind in ("device_class_code", "manufacturer_code", "model_number")])
        origin = "https://hasset.test"

        def request(method, path, values=None, user="synthetic-user"):
            return self.client.open(
                path, method=method, base_url=origin, data=values,
                headers={"Origin": origin},
                environ_overrides={**self.headers, "HTTP_X_REMOTE_USER_ID": user},
            )

        def hidden(reply, name):
            return re.search(fr'name="{name}" value="([^"]+)"', reply.get_data(as_text=True))[1]

        def protected(reply):
            body = reply.get_data(as_text=True)
            self.assertLess(body.index('name="referrer"'), body.index("theme.js"))

        initial = request("GET", "/models/new")
        protected(initial)
        mask = request("GET", f"/settings/device_classes/{device_class}/mask")
        self.assertEqual(mask.status_code, 200)
        protected(mask)
        csrf = hidden(initial, "_csrf")
        form = {"_csrf": csrf, "manufacturer_id": manufacturer, "device_class_id": device_class, "model_number": 21, "display_name": "Fixture model"}
        invalid = request("POST", "/models/preview", form)
        self.assertEqual(invalid.status_code, 400)
        protected(invalid)
        self.assertIn('value="21"', invalid.get_data(as_text=True))
        form["model_number"] = 1
        preview = request("POST", "/models/preview", form)
        self.assertEqual(preview.status_code, 200)
        protected(preview)
        artifact = {"_csrf": csrf, "preview": hidden(preview, "preview")}
        self.assertEqual(request("POST", "/models/confirm", artifact, "other-user").status_code, 409)
        with patch("itsdangerous.timed.time.time", return_value=time.time() + 601):
            expired = request("POST", "/models/confirm", artifact)
            self.assertEqual(expired.status_code, 409)
            protected(expired)
            self.assertNotEqual(hidden(expired, "preview"), artifact["preview"])
            self.assertEqual(models.list_models({}, 1)[1], 0)
        self.assertEqual(request("POST", "/models/confirm", artifact).status_code, 303)
        model = models.list_models({}, 1)[0][0]
        form.update(id=model["id"], revision=model["revision"], model_number=-1)
        preview = request("POST", "/models/preview", form)
        protected(preview)
        self.assertIn("classmfn1", preview.get_data(as_text=True))
        artifact["preview"] = hidden(preview, "preview")
        self.assertEqual(request("POST", "/models/confirm", artifact).status_code, 303)
        self.assertEqual(request("POST", "/models/confirm", artifact).status_code, 409)
        self.assertEqual(models.get(model["id"])[2][0]["prior_identifier"], "classmf1")


if __name__ == "__main__":
    unittest.main()
