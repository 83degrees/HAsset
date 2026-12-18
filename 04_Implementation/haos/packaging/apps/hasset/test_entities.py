"""Regression checks for inherited Expected Entities and schema 5."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import re
import shutil
import sqlite3
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from hasset.assets import AssetCatalogue
from hasset.catalogue import ValidationError
from hasset.database import SCHEMA_VERSION, DatabaseError, connect, initialize
from hasset.entities import EntityCatalogue
from hasset.entity_impact import finish_entities, stage_entities
from hasset.entity_schema import SCHEMA_5
from ingress_test_client import create_app
from legacy_fixture import drop_empty_observation_tables
import test_assets


_TABLES = (
    "domains", "expected_entity_definitions", "expected_entity_definition_events",
    "expected_entity_identities", "expected_entities", "expected_entity_events",
)
_GROUP_TABLES = (
    "group_membership_events", "group_memberships", "group_membership_identities",
    "expected_entity_identifiers", "group_events", "group_identifier_history",
    "groups", "group_identities",
)


class EntityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_assets.AssetTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.set_format()
        self.path = self.fixture.path
        self.assets = self.fixture.assets
        self.catalogue = self.fixture.catalogue
        self.entities = EntityCatalogue(self.path)
        self.model = self.fixture.model

    def sql(self, query, params=()):
        return self.fixture.sql(query, params)

    def domain(self, code="binary_sensor"):
        return self.catalogue.save_register("domains", dict(code=code, display_name="Fixture domain"))

    def definition(self, domain_id, *, model=None, suffix="", name="Fixture entity"):
        owner = model or self.model
        self.entities.commit(self.entities.preview(dict(
            kind="definition", model_id=owner, definition_id=None, action="create",
            domain_id=domain_id, suffix=suffix, name=name,
        )))
        return next(dict(row) for row in self.entities.definitions(owner)
                    if row["domain_id"] == domain_id and row["suffix"] == suffix)

    def definition_preview(self, definition, action, **fields):
        return self.entities.preview(dict(definition, kind="definition", definition_id=definition["id"],
                                          action=action, **fields))

    def action(self, asset_id, event, **fields):
        return self.assets.commit_preview(self.fixture.action_preview(asset_id, event, **fields))

    def rows(self, **filters):
        return [dict(row) for row in self.entities.list_entities({"status": "all", **filters})[0]]

    def test_domain_suffix_and_full_length(self):
        for code in ("_sensor", "sensor_", "binary__sensor", "Sensor", " a ", "a" * 65):
            with self.subTest(code=code), self.assertRaises(ValidationError):
                self.domain(code)
        domain = self.domain("a" * 64)
        for suffix in ("trail_", "_", "__", ".", "A", " space"):
            with self.subTest(suffix=suffix), self.assertRaises(ValidationError):
                self.definition(domain, suffix=suffix)
        definition = self.definition(domain, suffix="_internal__units")
        blank = self.definition(domain, suffix="")
        with self.assertRaisesRegex(ValidationError, "reserves"):
            self.definition(domain, suffix="   ")
        self.entities.commit(self.definition_preview(blank, "retire"))
        with self.assertRaisesRegex(ValidationError, "reserves"):
            self.definition(domain, suffix="")
        with self.assertRaisesRegex(ValidationError, "dependencies"):
            self.catalogue.delete_register("domains", domain, 1)
        asset = self.fixture.create()
        self.assertEqual(self.rows(asset_id=asset)[0]["definition_id"], definition["id"])
        self.assertIn("__internal__units", self.rows(asset_id=asset)[0]["expected_entity_id"])
        long_suffix = "u" * (255 - 64 - len(self.assets.get(asset)["generated_identifier"]) - 2)
        self.definition(domain, suffix=long_suffix)
        self.assertIn(255, {len(row["expected_entity_id"]) for row in self.rows(asset_id=asset)})
        with self.assertRaisesRegex(ValidationError, "255 characters"):
            self.definition(domain, suffix=long_suffix + "u")
        other = self.fixture.make_model(2)
        self.definition(domain, model=other, suffix="u" * 255)
        with self.assertRaisesRegex(ValidationError, "255 characters"):
            self.fixture.create(model=other)
        self.assertEqual(self.sql("SELECT count(*) FROM physical_asset_sequence_allocations WHERE model_id=?", (other,)), [(0,)])

    def test_lifecycle_add_while_retired_restore_and_delete_audit(self):
        domain = self.domain()
        asset = self.fixture.create()
        one = self.definition(domain)
        inherited = self.rows(asset_id=asset)[0]
        self.action(asset, "retired")
        self.assertEqual(self.rows(asset_id=asset)[0]["expected_entity_id"], inherited["expected_entity_id"])
        self.assertEqual(self.rows(asset_id=asset, status="active"), [])
        two = self.definition(domain, suffix="temperature")
        self.assertEqual(len(self.rows(asset_id=asset)), 1)
        self.action(asset, "reactivated")
        self.assertEqual({row["definition_id"] for row in self.rows(asset_id=asset)}, {one["id"], two["id"]})
        self.assertEqual(self.entities.get(inherited["id"])["history"][0]["event_kind"], "reactivated")
        self.entities.commit(self.definition_preview(one, "retire"))
        one = next(dict(row) for row in self.entities.definitions(self.model) if row["id"] == one["id"])
        self.entities.commit(self.definition_preview(one, "restore"))
        restored = self.entities.get(inherited["id"])
        self.assertEqual((restored["status"], restored["revision"]), ("active", 5))
        self.assertEqual(restored["history"][0]["prior_identifier"], restored["history"][0]["resulting_identifier"])
        self.action(asset, "deleted")
        self.assertEqual(self.rows(asset_id=asset), [])
        self.assertEqual(self.sql(
            "SELECT event_kind,prior_identifier,resulting_identifier FROM expected_entity_events "
            "WHERE entity_id=? ORDER BY event_revision DESC LIMIT 1", (inherited["id"],),
        ), [("deleted", inherited["expected_entity_id"], None)])
        self.assertEqual(self.sql("SELECT asset_id FROM expected_entity_identities WHERE id=?", (inherited["id"],)), [(asset,)])
        self.assertEqual(self.sql("SELECT count(*) FROM physical_asset_sequence_allocations WHERE asset_id=?", (asset,)), [(1,)])

    def test_reassignment_uses_destination_pairs_and_historical_owner_filters(self):
        domain = self.domain()
        source = self.definition(domain)
        asset = self.fixture.create()
        inherited = self.rows(asset_id=asset)[0]
        dest = self.fixture.make_model(2)
        target = self.definition(domain, model=dest)
        self.action(asset, "model_reassigned", model_id=dest, sequence="2")
        self.assertEqual(self.rows(model_id=self.model, asset_id=asset)[0]["status"], "retired")
        self.assertEqual(self.rows(model_id=dest, asset_id=asset)[0]["definition_id"], target["id"])
        self.action(asset, "model_reassigned", model_id=self.model, sequence="3")
        result = self.rows(asset_id=asset, status="active")[0]
        self.assertEqual((result["id"], result["definition_id"]), (inherited["id"], source["id"]))
        self.assertNotEqual(result["expected_entity_id"], inherited["expected_entity_id"])
        self.assertEqual(self.sql("SELECT sequence FROM physical_asset_sequence_allocations WHERE asset_id=? ORDER BY sequence", (asset,)), [(1,), (2,), (3,)])
        with self.assertRaisesRegex(ValidationError, "identifier history"):
            self.action(asset, "deleted")

    def test_domain_rename_freezes_retired_ids_and_rechecks_membership(self):
        domain = self.domain()
        a = self.fixture.create(1)
        b = self.fixture.create(2)
        self.definition(domain)
        self.action(a, "retired")
        record = self.catalogue.get("domains", domain)
        values = dict(record, code="other_domain")
        with self.assertRaisesRegex(ValidationError, "identifier impact"):
            self.catalogue.save_register("domains", values, domain)
        command = dict(kind="domain", domain_id=domain, values=values)
        stale = self.entities.preview(command)
        self.fixture.create(3)
        with self.assertRaisesRegex(ValidationError, "stale"):
            self.entities.commit(stale)
        self.entities.commit(self.entities.preview(command))
        self.assertEqual([row["asset_id"] for row in self.rows(domain="binary_sensor")], [a])
        self.assertTrue(self.rows(asset_id=b)[0]["expected_entity_id"].startswith("other_domain."))
        self.action(a, "reactivated")
        self.assertEqual(self.rows(domain="binary_sensor"), [])

    def test_true_collision_and_vacated_identifier_reuse(self):
        domain = self.domain()
        self.fixture.set_format(width=1, separator="_")
        a = self.fixture.create(1)
        first = self.definition(domain, suffix="one")
        second = self.definition(domain, suffix="two")
        with self.assertRaisesRegex(ValidationError, "reserves"):
            self.entities.preview(dict(first, kind="definition", definition_id=first["id"],
                                       action="edit") | {"suffix": "two"})
        preview = self.entities.preview(dict(second, kind="definition", definition_id=second["id"],
                                             action="edit") | {"suffix": "three"})
        self.entities.commit(preview)
        self.definition(domain, suffix="two")
        self.assertTrue(any(row["expected_entity_id"].endswith("_two") for row in self.rows(asset_id=a)))
        # Different asset/suffix pairs can still yield the same full entity ID.
        short = self.fixture.make_model(2)
        self.fixture.create(1, short)
        asset_name = self.assets.get(a)["generated_identifier"]
        with connect(self.path, write=True) as db:
            db.execute("UPDATE physical_assets SET generated_identifier=? WHERE model_id=?",
                       (asset_name + "_deep", short))
        self.definition(domain, model=short, suffix="")
        with self.assertRaisesRegex(ValidationError, "is claimed by"):
            self.definition(domain, suffix="deep")

    def test_just_retired_holder_blocks_reassignment_even_when_asset_id_stays_equal(self):
        self.fixture.set_format(width=1, separator="")
        domain = self.domain()
        source = self.definition(domain)
        destination = self.fixture.make_model(12)
        self.definition(domain, model=destination)
        asset = self.fixture.create(23)
        current = self.rows(asset_id=asset)[0]
        with self.assertRaisesRegex(ValidationError, "is claimed by"):
            self.action(asset, "model_reassigned", model_id=destination, sequence="3")
        self.assertEqual(self.assets.get(asset)["model_id"], self.model)
        self.assertEqual(self.entities.get(current["id"])["definition_id"], source["id"])
        self.assertEqual(self.sql("SELECT count(*) FROM physical_asset_sequence_allocations"), [(1,)])

    def test_entity_stage_and_child_delete_failure_roll_back_complete_transaction(self):
        domain = self.domain()
        self.definition(domain)
        asset = self.fixture.create(1)
        tables = ("physical_assets", "physical_asset_sequence_allocations",
                  "physical_asset_identifier_history", "physical_asset_lifecycle_events", *_TABLES)
        before = [self.sql(f"SELECT * FROM {table} ORDER BY rowid") for table in tables]
        preview = self.fixture.action_preview(asset, "sequence_amended", sequence="2")

        def fail_after_stage(db, plan):
            stage_entities(db, plan)
            raise RuntimeError("entity staging")

        with patch("hasset.asset_impact.stage_entities", side_effect=fail_after_stage):
            with self.assertRaisesRegex(RuntimeError, "entity staging"):
                self.assets.commit_preview(preview)
        self.assertEqual([self.sql(f"SELECT * FROM {table} ORDER BY rowid") for table in tables], before)

        def fail_after_removal(db, plan, **kwargs):
            finish_entities(db, plan, **kwargs)
            raise RuntimeError("child removal")

        preview = self.fixture.action_preview(asset, "deleted")
        with patch("hasset.assets.finish_entities", side_effect=fail_after_removal):
            with self.assertRaisesRegex(RuntimeError, "child removal"):
                self.assets.commit_preview(preview)
        self.assertEqual([self.sql(f"SELECT * FROM {table} ORDER BY rowid") for table in tables], before)
        with connect(self.path, write=True) as db:
            db.execute("CREATE TABLE dependent(id TEXT REFERENCES expected_entities(id) ON DELETE RESTRICT)")
            db.execute("INSERT INTO dependent VALUES (?)", (self.rows(asset_id=asset)[0]["id"],))
        with self.assertRaisesRegex(ValidationError, "dependencies"):
            self.assets.commit_preview(preview)

    def test_populated_schema_four_rollback_retry_and_exact_preservation(self):
        self.fixture.create(19)
        prior = self.path.with_name("prior.sqlite3")
        shutil.copyfile(self.path, prior)
        with closing(sqlite3.connect(prior)) as db:
            drop_empty_observation_tables(db)
            for table in (*_GROUP_TABLES, *reversed(_TABLES)):
                db.execute(f"DROP TABLE {table}")
            db.execute("PRAGMA user_version=4")
            previous_tables = [row[0] for row in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"
            )]
            expected = [db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in previous_tables]
        pristine = prior.read_bytes()
        real_connect = sqlite3.connect

        def guarded(*args, **kwargs):
            db = real_connect(*args, **kwargs)
            db.set_authorizer(lambda action, name, *_: sqlite3.SQLITE_DENY
                              if action == sqlite3.SQLITE_CREATE_TABLE and name == "expected_entity_events"
                              else sqlite3.SQLITE_OK)
            return db

        with patch("hasset.database.sqlite3.connect", side_effect=guarded):
            with self.assertRaisesRegex(DatabaseError, "schema 5 creation"):
                initialize(prior)
        self.assertEqual(prior.read_bytes(), pristine)
        self.assertEqual(initialize(prior), SCHEMA_VERSION)
        self.assertEqual(initialize(prior), SCHEMA_VERSION)
        with connect(prior) as db:
            self.assertEqual([db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                              for table in _TABLES], [[]] * 6)
            self.assertEqual([list(map(tuple, db.execute(f"SELECT * FROM {table} ORDER BY rowid")))
                              for table in previous_tables], expected)

    def test_schema_five_upgrade_preserves_active_and_retired_reservations(self):
        domain = self.domain()
        self.definition(domain)
        active = self.fixture.create(1)
        retired = self.fixture.create(2)
        self.action(retired, "retired")
        entities = self.rows()
        self.assertEqual(
            {(item["asset_id"], item["status"]) for item in entities},
            {(active, "active"), (retired, "retired")},
        )
        prior = self.path.with_name("schema-five.sqlite3")
        shutil.copyfile(self.path, prior)
        with closing(sqlite3.connect(prior)) as db, db:
            drop_empty_observation_tables(db)
            for table in _GROUP_TABLES:
                db.execute(f"DROP TABLE {table}")
            db.execute("CREATE TEMP TABLE retained_entities AS SELECT * FROM expected_entities")
            db.execute("DROP TABLE expected_entities")
            for sql in SCHEMA_5:
                if sql.startswith("CREATE TABLE expected_entities ("):
                    db.execute(sql)
                    db.execute("INSERT INTO expected_entities SELECT * FROM retained_entities")
                elif re.search(r" ON expected_entities(?:\(|\s|$)", sql):
                    db.execute(sql)
            db.execute("PRAGMA user_version=5")
            tables = [row[0] for row in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"
            )]
            before = {
                name: db.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall()
                for name in tables
            }

        pristine = prior.read_bytes()
        real_connect = sqlite3.connect

        failures = (
            ("schema 6 rebuild and backfill", sqlite3.SQLITE_ALTER_TABLE, "main", "expected_entities"),
            ("schema 6 rebuild and backfill", sqlite3.SQLITE_INSERT, "expected_entity_identifiers", None),
            ("schema 6 verification", sqlite3.SQLITE_PRAGMA, "user_version", "6"),
        )
        for message, operation, target, value in failures:
            def block_stage(*args, **kwargs):
                db = real_connect(*args, **kwargs)
                db.set_authorizer(lambda action, first, second, *_: (
                    sqlite3.SQLITE_DENY if (action, first, second) == (operation, target, value)
                    else sqlite3.SQLITE_OK
                ))
                return db

            with self.subTest(operation=operation), patch("hasset.database.sqlite3.connect", side_effect=block_stage):
                with self.assertRaisesRegex(DatabaseError, message):
                    initialize(prior)
                self.assertEqual(prior.read_bytes(), pristine)
        with patch("hasset.database.verify_group_state",
                   side_effect=sqlite3.IntegrityError("injected verification failure")):
            with self.assertRaisesRegex(DatabaseError, "schema 6 verification"):
                initialize(prior)
        self.assertEqual(prior.read_bytes(), pristine)
        self.assertEqual(initialize(prior), SCHEMA_VERSION)
        self.assertEqual(initialize(prior), SCHEMA_VERSION)
        with closing(sqlite3.connect(prior)) as db:
            for name, rows in before.items():
                self.assertEqual(db.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall(), rows)
            self.assertCountEqual(
                db.execute("SELECT * FROM expected_entity_identifiers").fetchall(),
                [(item["expected_entity_id"], item["id"], None) for item in entities],
            )
            for name in set(_GROUP_TABLES) - {"expected_entity_identifiers"}:
                self.assertEqual(db.execute(f"SELECT * FROM {name}").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_reciprocal_registry_defers_mismatches_but_rejects_them_at_commit(self):
        domain = self.domain()
        self.definition(domain)
        self.fixture.create(1)
        entity = self.rows()[0]
        identifier = entity["expected_entity_id"]
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE expected_entities SET expected_entity_id='sensor.new' WHERE id=?",
                       (entity["id"],))
            with self.assertRaises(sqlite3.IntegrityError):
                db.commit()
            db.execute("UPDATE expected_entity_identifiers SET expected_entity_id='sensor.new' "
                       "WHERE asset_entity_id=?", (entity["id"],))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            db.rollback()

            db.execute("BEGIN IMMEDIATE")
            for owner in (None, entity["id"]):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(
                        "INSERT INTO expected_entity_identifiers (expected_entity_id,asset_entity_id) VALUES (?,?)",
                        ("sensor.duplicate", owner),
                    )
            db.execute("DELETE FROM expected_entity_identifiers WHERE asset_entity_id=?", (entity["id"],))
            with self.assertRaises(sqlite3.IntegrityError):
                db.commit()
            db.rollback()
        temporary = f"__hasset_rekey__identifier_{uuid4().hex}_{entity['id']}"
        with self.assertRaisesRegex(sqlite3.IntegrityError, "Reserved rekey"):
            with connect(self.path, write=True) as db:
                db.execute("UPDATE expected_entities SET expected_entity_id=? WHERE id=?",
                           (temporary, entity["id"]))
                db.execute("UPDATE expected_entity_identifiers SET expected_entity_id=? WHERE asset_entity_id=?",
                           (temporary, entity["id"]))
        self.assertEqual(self.rows()[0]["expected_entity_id"], identifier)

    def test_concurrent_definition_or_registration_claim(self):
        domain = self.domain()
        assignment = self.fixture.create_preview()
        command = dict(kind="definition", model_id=self.model, definition_id=None, action="create",
                       domain_id=domain, suffix="", name="Fixture")
        definition = self.entities.preview(command)

        def attempt(operation, preview):
            try:
                operation(preview)
                return True
            except ValidationError:
                return False

        with ThreadPoolExecutor(max_workers=2) as workers:
            a = workers.submit(attempt, self.assets.commit_preview, assignment)
            b = workers.submit(attempt, self.entities.commit, definition)
        self.assertEqual(sorted((a.result(), b.result())), [False, True])
        self.assertEqual(self.sql("SELECT count(*) FROM expected_entities"), [(0,)])

    def test_stable_pagination_direction_and_asset_search(self):
        domain = self.domain()
        self.definition(domain)
        for sequence in range(1, 28):
            self.fixture.create(sequence, display_name="Fixture shelf" if sequence == 8 else None)
        filters = dict(status="active", model_id=self.model,
                       device_class_id=self.fixture.device_class, domain="binary_sensor")
        first, page, pages = self.entities.list_entities(filters)
        second, last, _ = self.entities.list_entities(dict(filters, page="2"))
        self.assertEqual((len(first), len(second), page, last, pages), (25, 2, 1, 2, 2))
        self.assertEqual(len({row["id"] for row in [*first, *second]}), 27)
        descending, _, _ = self.entities.list_entities(dict(filters, direction="desc"))
        self.assertEqual(descending[0]["id"], second[-1]["id"])
        self.assertEqual(len(self.rows(q="FIXTURE SHELF", **filters)), 1)

    def test_ingress_definition_confirmation_and_read_only_register(self):
        domain = self.domain()
        asset = self.fixture.create()
        app = create_app({}, database_path=self.path)
        client = app.test_client()
        base = "https://fixture.test"
        peer = {"REMOTE_ADDR": "172.30.32.2"}
        headers = {"X-Remote-User-Id": "fixture-user", "X-Ingress-Path": "/api/hassio_ingress/fixture"}

        def get(route):
            return client.get(route, base_url=base, headers=headers, environ_overrides=peer)

        def post(route, data, *, identity="fixture-user", origin=base, session=client):
            return session.post(route, data=data, base_url=base, environ_overrides=peer,
                                headers={**headers, "Origin": origin, "X-Remote-User-Id": identity})

        def field(response, name):
            return re.search(fr'name="{name}" value="([^"]+)"', response.get_data(as_text=True))[1]

        def early(response):
            body = response.get_data(as_text=True)
            self.assertLess(body.index('<meta name="referrer" content="same-origin">'), body.index("<script src="))

        form = f"/models/{self.model}/entity-definitions/new"
        initial = get(form)
        early(initial)
        csrf = field(initial, "_csrf")
        data = {"_csrf": csrf, "domain_id": domain, "name": "Fixture", "suffix": "a_"}
        result = post(form, data)
        self.assertEqual(result.status_code, 409)
        early(result)
        self.assertIn(b'href="#suffix"', result.data)
        data["suffix"] = "_ok"
        self.assertEqual(post(form, data, origin="null").status_code, 403)
        review = post(form, data)
        self.assertEqual(review.status_code, 200)
        early(review)
        token = field(review, "preview")
        confirm = dict(_csrf=csrf, preview=token)
        confirm_route = "/entity-impact/confirm"
        self.assertEqual(post(confirm_route, dict(confirm, preview=token + "a")).status_code, 409)
        self.assertEqual(post(confirm_route, confirm, identity="other").status_code, 409)
        self.assertEqual(post(confirm_route, confirm, session=app.test_client()).status_code, 403)
        restarted = create_app({}, database_path=self.path).test_client()
        self.assertEqual(post(confirm_route, confirm, session=restarted).status_code, 403)
        with patch("itsdangerous.timed.time.time", return_value=time.time() + 601):
            expired = post(confirm_route, confirm)
        self.assertEqual(expired.status_code, 409)
        early(expired)
        self.assertEqual(post(confirm_route, confirm).status_code, 303)
        row = self.rows(asset_id=asset)[0]
        self.assertIn(row["expected_entity_id"].encode(), get("/entities").data)
        detail = get(f"/entities/{row['id']}")
        self.assertIn(b"Identifier and lifecycle history", detail.data)
        self.assertIn(b"Definition-owning Model", detail.data)
        self.assertEqual(post(f"/entities/{row['id']}", {"_csrf": csrf}).status_code, 405)
        self.assertEqual(self.rows(q="FIXTURE", manufacturer_id=self.fixture.manufacturer)[0]["id"], row["id"])
