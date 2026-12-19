from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from hasset.assets import AssetCatalogue, MAX_SEQUENCE, parse_sequence
from hasset.catalogue import Catalogue, ValidationError
from hasset.database import SCHEMA_VERSION, DatabaseError, connect, initialize
from hasset.models import ModelCatalogue
from ingress_test_client import create_app
from legacy_fixture import drop_empty_observation_tables


class AssetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "asset.sqlite3"
        initialize(self.path)
        self.catalogue = Catalogue(self.path)
        self.models = ModelCatalogue(self.path)
        self.assets = AssetCatalogue(self.path)
        self.manufacturer = self.catalogue.save_register("manufacturers", {
            "code": "maker", "display_name": "Manufacturer",
            "model_number_min": "1", "model_number_max": "1000",
        })
        self.device_class = self.make_class("sensor")
        self.model = self.make_model(1)

    def sql(self, query, params=()):
        with connect(self.path) as db:
            return [tuple(row) for row in db.execute(query, params)]

    def make_class(self, code):
        owner = self.catalogue.save_register("device_classes", {"code": code, "display_name": code})
        self.models.save_mask(owner, [
            {"component_kind": kind}
            for kind in ("device_class_code", "manufacturer_code", "model_number")
        ])
        return owner

    def model_form(self, number, *, owner=None, revision=None):
        return {
            "manufacturer_id": self.manufacturer, "device_class_id": owner or self.device_class,
            "model_number": str(number), "display_name": f"Fixture {number}", "revision": revision,
        }

    def make_model(self, number, owner=None):
        return self.models.commit_preview(self.models.preview(self.model_form(number, owner=owner)))

    def set_format(self, width=3, separator="_", owner=None):
        owner = owner or self.device_class
        _, current = self.assets.format(owner)
        preview = self.assets.preview_format(owner, {
            "separator": separator, "minimum_width": width,
            "revision": current["revision"] if current else 0,
        })
        self.assets.commit_format(preview)

    def create_preview(self, sequence=1, model=None, **fields):
        return self.assets.preview({
            "event": "created", "model_id": model or self.model, "sequence": str(sequence), **fields,
        })

    def create(self, sequence=1, model=None, **fields):
        return self.assets.commit_preview(self.create_preview(sequence, model, **fields))

    def action_preview(self, asset_id, event, **fields):
        row = self.assets.get(asset_id)
        return self.assets.preview({"event": event, "revision": row["revision"], **fields}, asset_id)

    def apply(self, asset_id, action, **fields):
        row = self.assets.get(asset_id)
        self.assets.apply(asset_id, {"action": action, "revision": row["revision"], **fields})

    def test_exact_sequence_boundaries_and_manually_filled_gap(self):
        for value in ("+1", "-1", "0", "1.0", "1e1", "１", " 1", str(MAX_SEQUENCE + 1)):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                parse_sequence(value)
        self.assertEqual(parse_sequence("0" * 5000 + str(MAX_SEQUENCE)), MAX_SEQUENCE)
        with self.assertRaisesRegex(ValidationError, "Configure a sequence suffix"):
            self.create()
        for width in (0, 20):
            with self.assertRaises(ValidationError):
                self.set_format(width=width)
        self.set_format(width=19)
        number = 9_007_199_254_740_993
        asset = self.create(number, serial_number="  ", notes="Fixture")
        row = self.assets.get(asset)
        self.assertEqual(row["sequence"], number)
        self.assertEqual(row["generated_identifier"], "sensormaker1_0009007199254740993")
        self.assertIsNone(row["serial_number"])
        self.assertEqual(self.assets.suggestion(self.model), number + 1)
        maximum = self.create(MAX_SEQUENCE)
        self.assertTrue(self.assets.get(maximum)["generated_identifier"].endswith(str(MAX_SEQUENCE)))
        self.assertIsNone(self.assets.suggestion(self.model))
        self.create(2)
        self.assertIsNone(self.assets.suggestion(self.model))

    def test_concurrent_exact_claim_and_rollback(self):
        self.set_format()
        offers = [self.create_preview(7), self.create_preview(7)]

        def try_claim(offer):
            try:
                return self.assets.commit_preview(offer)
            except ValidationError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(try_claim, offers))
        self.assertEqual(sum(asset is not None for asset in result), 1)
        self.assertEqual(self.sql("SELECT sequence FROM physical_asset_sequence_allocations"), [(7,)])
        with patch("hasset.assets._event", side_effect=RuntimeError("fixture")):
            with self.assertRaises(RuntimeError):
                self.create(8)
        self.assertEqual(self.sql("SELECT sequence FROM physical_asset_sequence_allocations"), [(7,)])
        self.create(8)

    def test_ledger_survives_reassignment_amendment_and_deletion(self):
        self.set_format()
        record = self.create(notes="Synthetic catalogue note")
        self.apply(record, "retire")
        self.apply(record, "delete")
        self.assertIsNone(self.assets.get(record))
        self.assertEqual(self.sql(
            "SELECT event_kind FROM physical_asset_lifecycle_events WHERE asset_id=? ORDER BY event_revision",
            (record,),
        ), [("created",), ("retired",), ("deleted",)])
        with self.assertRaisesRegex(ValidationError, "permanently allocated"):
            self.create()
        row, _, _ = self.models.get(self.model)
        with self.assertRaises(ValidationError):
            self.models.delete(self.model, row["revision"])
        replacement = self.create(2)
        target = self.make_model(3)
        self.assets.commit_preview(self.action_preview(
            replacement, "model_reassigned", model_id=target, sequence="2",
        ))
        self.assets.commit_preview(self.action_preview(replacement, "sequence_amended", sequence="4"))
        with self.assertRaisesRegex(ValidationError, "permanently allocated"):
            self.create(2)
        with self.assertRaisesRegex(ValidationError, "permanently allocated"):
            self.action_preview(replacement, "sequence_amended", sequence="2")
        self.assertEqual(self.assets.get(replacement)["model_id"], target)
        with self.assertRaisesRegex(ValidationError, "identifier history"):
            self.apply(replacement, "delete")

    def test_database_rejects_ledger_replace_null_pairs_and_resurrection(self):
        self.set_format()
        record = self.create()
        self.apply(record, "delete")
        utc = "2026-12-05T08:00:00+00:00"
        for query, values in [
            ("UPDATE physical_asset_identities SET created_at=? WHERE id=?", (utc, record)),
            ("DELETE FROM physical_asset_sequence_allocations WHERE asset_id=?", (record,)),
            ("INSERT OR REPLACE INTO physical_asset_sequence_allocations VALUES (?,?,?,?)",
             (self.model, 1, record, utc)),
            ("INSERT INTO physical_asset_lifecycle_events VALUES (?,?,?,?,?,?,?,?)",
             (record, 10, "deleted", utc, self.model, None, None, None)),
            ("INSERT INTO physical_assets (id,model_id,sequence,generated_identifier,status) VALUES (?,?,?,?,?)",
             (record, self.model, 1, "other", "active")),
        ]:
            with self.subTest(query=query), self.assertRaises(sqlite3.IntegrityError):
                with connect(self.path, write=True) as db:
                    db.execute(query, values)

    def test_frozen_id_collides_with_active_and_unfreezes_only_on_reactivation(self):
        self.set_format(width=1, separator="")
        first = self.create(21)
        other = self.make_model(12)
        self.apply(first, "retire")
        with self.assertRaisesRegex(ValidationError, r"sensormaker121.*retired"):
            self.create(1, other)
        self.set_format(width=3)
        self.assertEqual(self.assets.get(first)["generated_identifier"], "sensormaker121")
        refreshed = self.action_preview(first, "reactivated")
        self.assertEqual(refreshed["asset_changes"][0]["new"], "sensormaker1_021")
        self.assets.commit_preview(refreshed)
        row = self.assets.get(first)
        self.assertEqual((row["status"], row["sequence"], row["revision"]), ("active", 21, 3))
        self.assertEqual(row["history"][0]["prior_identifier"], "sensormaker121")
        self.assertEqual(row["events"][0]["event_kind"], "reactivated")
        self.set_format(width=1, separator="")
        self.set_format(width=3)
        self.assertEqual(self.assets.get(first)["history"][0]["prior_identifier"], "sensormaker121")

    def test_reactivation_without_identifier_change_records_event(self):
        self.set_format()
        asset = self.create()
        stale = self.action_preview(asset, "sequence_amended", sequence="2")
        self.apply(asset, "retire")
        with self.assertRaises(ValidationError):
            self.assets.commit_preview(stale)
        self.assets.commit_preview(self.action_preview(asset, "reactivated"))
        row = self.assets.get(asset)
        self.assertEqual(row["history"], [])
        self.assertEqual([entry["event_kind"] for entry in row["events"]],
                         ["reactivated", "retired", "created"])

    def test_reassignment_preserves_an_unchanged_identifier_and_vacated_strings_are_reusable(self):
        self.set_format(width=1, separator="")
        other = self.make_model(12)
        record = self.create(23)
        offer = self.action_preview(record, "model_reassigned", model_id=other, sequence="3")
        self.assertEqual(offer["asset_changes"][0]["old"], offer["asset_changes"][0]["new"])
        self.assets.commit_preview(offer)
        row = self.assets.get(record)
        self.assertFalse(row["history"])
        self.assertEqual(row["events"][0]["event_kind"], "model_reassigned")
        unrelated = self.make_model(123)
        self.assertEqual(self.models.get(unrelated)[0]["generated_identifier"], row["generated_identifier"])
        self.assets.commit_preview(self.action_preview(record, "sequence_amended", sequence="4"))
        former = self.assets.get(record)["history"][0]["prior_identifier"]
        self.assertEqual(former, "sensormaker123")
        upstream_asset = self.create(21)
        model, _, _ = self.models.get(self.model)
        self.models.commit_preview(self.models.preview(self.model_form(3, revision=model["revision"]), self.model))
        previous_string = self.assets.get(upstream_asset)["history"][0]["prior_identifier"]
        reused = self.create(1, other)
        self.assertEqual(self.assets.get(reused)["generated_identifier"], previous_string)

    def test_class_reassignment_validates_format_and_preserves_retired_identifier(self):
        self.set_format()
        record = self.create(5)
        other = self.make_class("camera")
        with self.assertRaisesRegex(ValidationError, "Configure a sequence suffix"):
            self.models.preview(self.model_form(1, owner=other, revision=1), self.model)
        self.apply(record, "retire")
        self.models.commit_preview(self.models.preview(self.model_form(1, owner=other, revision=1), self.model))
        row = self.assets.get(record)
        self.assertEqual((row["generated_identifier"], row["device_class"]), ("sensormaker1_005", "camera"))
        with self.assertRaisesRegex(ValidationError, "Configure a sequence suffix"):
            self.action_preview(record, "reactivated")
        self.set_format(owner=other)
        self.assets.commit_preview(self.action_preview(record, "reactivated"))
        self.assertEqual(self.assets.get(record)["generated_identifier"], "cameramaker1_005")

    def test_asset_length_bound_from_existing_model_identifier(self):
        with connect(self.path, write=True) as db:
            db.execute("UPDATE models SET generated_identifier=? WHERE id=?", ("a" * 253, self.model))
        self.set_format(width=1)
        record = self.create(1)
        self.assertEqual(len(self.assets.get(record)["generated_identifier"]), 255)
        with self.assertRaisesRegex(ValidationError, "at most 255"):
            self.create(10)

    def test_upstream_preview_rekeys_both_namespaces_and_rolls_back(self):
        self.set_format()
        asset = self.create()
        model, _, _ = self.models.get(self.model)
        offer = self.models.preview(self.model_form(8, revision=model["revision"]), self.model)
        self.assertEqual(offer["asset_changes"][0]["new"], "sensormaker8_001")
        with patch("hasset.asset_impact.record_identifier", side_effect=RuntimeError("fixture")):
            with self.assertRaises(RuntimeError):
                self.models.commit_preview(offer)
        self.assertEqual(self.assets.get(asset)["generated_identifier"], "sensormaker1_001")
        self.assertEqual(self.models.get(self.model)[0]["generated_identifier"], "sensormaker1")
        self.assertEqual(self.assets.get(asset)["history"], [])
        self.models.commit_preview(offer)
        row = self.assets.get(asset)
        self.assertEqual(row["revision"], 2)
        self.assertEqual(row["history"][0]["prior_identifier"], "sensormaker1_001")
        self.create(2)
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])

    def test_suffix_preview_stale_after_membership_and_lifecycle_changes(self):
        self.set_format()
        offer = self.assets.preview_format(self.device_class, {
            "separator": "", "minimum_width": 2, "revision": 1,
        })
        asset = self.create()
        with self.assertRaisesRegex(ValidationError, "stale"):
            self.assets.commit_format(offer)
        new_offer = self.assets.preview_format(self.device_class, offer["command"])
        self.apply(asset, "retire")
        with self.assertRaisesRegex(ValidationError, "stale"):
            self.assets.commit_format(new_offer)
        with self.assertRaisesRegex(ValidationError, "retired assets"):
            self.assets.preview_format(self.device_class, {"revision": 1, "remove": "yes"})

    def test_filters_search_pagination_and_status(self):
        self.set_format()
        for sequence in range(1, 28):
            self.create(sequence, display_name="Example", location=f"Zone {sequence}")
        row = self.create(40, display_name="Cold Store")
        self.apply(row, "retire")
        assets, page, pages = self.assets.list_assets({"manufacturer_id": self.manufacturer})
        self.assertEqual((len(assets), page, pages), (25, 1, 2))
        assets, page, pages = self.assets.list_assets({
            "device_class_id": self.device_class, "page": "2", "direction": "desc",
        })
        self.assertEqual((len(assets), page, pages), (2, 2, 2))
        assets, _, _ = self.assets.list_assets({"status": "all", "q": "COLD", "model_id": self.model})
        self.assertEqual([asset["id"] for asset in assets], [row])

    def test_populated_schema_three_upgrade_rollback_restored_copy_and_restart(self):
        prior = self.path.with_name("prior.sqlite3")
        shutil.copyfile(self.path, prior)
        with closing(sqlite3.connect(prior)) as db, db:
            drop_empty_observation_tables(db)
            for name, kind in db.execute(
                """SELECT name, type FROM sqlite_schema
                   WHERE name NOT LIKE 'sqlite_%'
                   AND (name GLOB '*physical_asset*' OR name GLOB 'asset_format_*'
                        OR name='device_class_asset_sequence_formats'
                        OR name GLOB 'expected_entit*' OR name GLOB 'entity_definitions_*'
                        OR name GLOB 'domains*' OR name GLOB 'group_*'
                           AND name NOT GLOB 'group_classes*' OR name GLOB 'groups*')
                   ORDER BY CASE type WHEN 'trigger' THEN 0 WHEN 'index' THEN 1 ELSE 2 END"""
            ).fetchall():
                db.execute(f"DROP {kind} {name}")
            db.execute("PRAGMA user_version=3")
            marker = db.execute("SELECT value FROM app_metadata").fetchone()[0]
            model = db.execute("SELECT * FROM models").fetchall()
        pristine = prior.read_bytes()
        restored = self.path.with_name("restored.sqlite3")
        shutil.copyfile(prior, restored)
        real_connect = sqlite3.connect

        def guarded(*args, **kwargs):
            db = real_connect(*args, **kwargs)
            db.set_authorizer(lambda action, name, *_: (
                sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_CREATE_TABLE
                and name == "physical_assets" else sqlite3.SQLITE_OK
            ))
            return db

        with patch("hasset.database.sqlite3.connect", side_effect=guarded):
            with self.assertRaisesRegex(DatabaseError, "schema 4 creation"):
                initialize(restored)
        self.assertEqual(restored.read_bytes(), pristine)
        self.assertEqual(initialize(restored), SCHEMA_VERSION)
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute("SELECT * FROM models").fetchall(), model)
            self.assertEqual(db.execute("SELECT value FROM app_metadata").fetchone(), (marker,))
            self.assertEqual(db.execute("SELECT count(*) FROM physical_assets").fetchone(), (0,))
        self.assets = AssetCatalogue(restored)
        self.set_format()
        asset = self.create()
        self.assertEqual(initialize(restored), SCHEMA_VERSION)
        self.assertEqual(self.assets.get(asset)["sequence"], 1)

    def test_ingress_forms_preserve_session_origin_and_exact_sequence(self):
        self.set_format()
        app = create_app({}, database_path=self.path)
        prefix = "/api/hassio_ingress/fixture"
        headers = {"X-Remote-User-Id": "fixture-user", "X-Ingress-Path": prefix}
        base = "https://fixture.test"
        peer = {"REMOTE_ADDR": "172.30.32.2"}
        client = app.test_client()

        def get(path):
            return client.get(path, base_url=base, headers=headers, environ_overrides=peer)

        def post(path, data, origin=base, user="fixture-user"):
            return client.post(path, data=data, base_url=base, environ_overrides=peer,
                               headers={**headers, "Origin": origin, "X-Remote-User-Id": user})

        def field(document, name):
            return re.search(fr'name="{name}" value="([^"]+)"', document.get_data(as_text=True))[1]

        def early_policy(document):
            body = document.get_data(as_text=True)
            self.assertLess(body.index('<meta name="referrer" content="same-origin">'),
                            body.index("<script src="))

        page = get("/assets/new")
        early_policy(page)
        csrf = field(page, "_csrf")
        data = {"_csrf": csrf, "event": "created", "model_id": self.model, "sequence": "1e3"}
        invalid = post("/assets/preview", data)
        self.assertEqual(invalid.status_code, 400)
        early_policy(invalid)
        data["sequence"] = str(MAX_SEQUENCE)
        self.assertEqual(post("/assets/preview", data, origin="null").status_code, 403)
        preview = post("/assets/preview", data)
        self.assertEqual(preview.status_code, 200)
        early_policy(preview)
        token = field(preview, "preview")
        self.assertEqual(post("/assets/confirm", {"_csrf": csrf, "preview": token + "a"}).status_code, 409)
        self.assertEqual(post("/assets/confirm", {"_csrf": csrf, "preview": token}, user="other").status_code, 403)
        now = time.time()
        with patch("itsdangerous.timed.time.time", return_value=now + 601):
            expired = post("/assets/confirm", {"_csrf": csrf, "preview": token})
        self.assertEqual(expired.status_code, 409)
        self.assertIn(b"Review the recalculated change", expired.data)
        early_policy(expired)
        self.assertEqual(self.sql("SELECT count(*) FROM physical_assets"), [(0,)])
        restarted = create_app({}, database_path=self.path).test_client()
        restarted.get("/assets/new", base_url=base, headers=headers, environ_overrides=peer)
        rejected = restarted.post("/assets/confirm", data={"_csrf": csrf, "preview": token},
                                  base_url=base, headers=headers, environ_overrides=peer)
        self.assertEqual(rejected.status_code, 403)
        saved = post("/assets/confirm", {"_csrf": csrf, "preview": token})
        self.assertEqual(saved.status_code, 303)
        self.assertIn(str(MAX_SEQUENCE), get(saved.location.removeprefix(prefix)).get_data(as_text=True))
        self.assertEqual(post("/assets/confirm", {"_csrf": csrf, "preview": token}).status_code, 409)
