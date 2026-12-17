"""Synthetic tests for isolated staging and the schema-10 upgrade boundary."""

from dataclasses import replace
import json
from shutil import copyfile
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from hasset.assets import AssetCatalogue
from hasset.catalogue import ValidationError
from hasset.database import DatabaseError, _catalogue_digest, _check_model_schema, connect, initialize
from hasset.staged_catalogue import (
    Integration, ModelIntent, Selection, Survivor, confirm, create_preview_copy, preview,
)
from legacy_fixture import drop_empty_staging_tables
from hasset.groups import GroupCatalogue
from hasset.migration_review import prepare_migration, review_migration
from hasset.reconciliation_acceptances import action_preview, commit_action
import test_entities
import test_ha_discovery


class StagedCatalogueTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_entities.EntityTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.domain = self.fixture.domain("switch")
        self.definition = self.fixture.definition(self.domain)["id"]
        self.asset = self.fixture.fixture.create()
        self.legacy_id = self.fixture.rows(asset_id=self.asset)[0]["id"]
        self.path = self.fixture.path.with_name("staged.sqlite3")
        self.a = Integration(str(uuid4()), "sonos", "Sonos", "sonos")
        self.b = Integration(str(uuid4()), "mqtt", "MQTT", "mqtt")
        self.model = ModelIntent(
            self.fixture.model, False, (self.a.id, self.b.id),
            ((self.definition, self.a.id), (self.definition, self.b.id)),
        )

    def copy(self):
        create_preview_copy(self.fixture.path, self.path)

    def preview(self, integrations, *, model=None, registry=None, survivors=()):
        return preview(
            self.path, reason="synthetic catalogue exercise",
            integrations=registry or (self.a, self.b), models=(model or self.model,),
            selections=(Selection(self.asset, tuple(item.id for item in integrations)),),
            survivors=survivors,
        )

    def apply(self, *args, **kwargs):
        plan = self.preview(*args, **kwargs)
        confirm(self.path, plan)
        return plan

    def test_unresolved_exclusive_switch_and_legacy_unchanged(self):
        with self.assertRaisesRegex(ValidationError, "isolated database"):
            preview(self.fixture.path, reason="test", integrations=(), models=(), selections=())
        self.copy()
        before = self.fixture.path.read_bytes()
        empty = self.apply(())
        self.assertEqual(empty.unresolved_assets, (self.asset,))
        self.assertEqual(empty.impacts, ())
        first, = self.apply((self.a,)).impacts
        second, = self.apply((self.b,)).impacts
        self.assertEqual(first.after.id, self.legacy_id)
        self.assertEqual(second.before, first.after)
        self.assertEqual(second.after.id, self.legacy_id)
        self.assertEqual(first.after.identifier, second.after.identifier)
        self.assertEqual(second.after.integration, self.b.id)
        self.assertEqual(self.fixture.path.read_bytes(), before)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT expected_entity_id FROM expected_entities").fetchone()[0],
                             first.after.identifier)
            self.assertEqual(db.execute("SELECT count(*) FROM physical_asset_sequence_allocations").fetchone()[0], 1)

    def test_unconfigured_model_holds_legacy_but_empty_asset_is_not_unresolved(self):
        no_expectations = self.fixture.fixture.make_model(2)
        empty_asset = self.fixture.fixture.create(model=no_expectations)
        self.copy()
        legacy_identifier = self.fixture.rows(asset_id=self.asset)[0]["expected_entity_id"]
        empty_model = ModelIntent(no_expectations, False, (self.a.id,), ())
        for models, selections in (
            ((), ()),
            ((empty_model,), (Selection(empty_asset, (self.a.id,)),)),
        ):
            with self.subTest(models=models):
                plan = preview(self.path, reason="check unconfigured legacy coverage", integrations=(self.a,),
                               models=models, selections=selections)
                self.assertEqual(plan.unresolved_assets, (self.asset,))
                self.assertEqual(plan.impacts, ())
                held, = plan.legacy_expectations
                self.assertEqual((held.id, held.asset, held.definition, held.identifier),
                                 (self.legacy_id, self.asset, self.definition, legacy_identifier))
                self.assertEqual((held.disposition, held.reason, held.target),
                                 ("held", "Model intent is unconfigured.", None))

    def test_matrix_and_selection_gaps_account_for_each_legacy_row(self):
        second_definition = self.fixture.definition(self.domain, suffix="extra")["id"]
        legacy = {row["definition_id"]: row["id"] for row in self.fixture.rows(asset_id=self.asset)}
        self.copy()
        with connect(self.path) as db:
            tables = [row[0] for row in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*' "
                "AND name NOT GLOB 'staged_*' ORDER BY name"
            )]
            before = _catalogue_digest(db, tables)
        for cells, selected, reasons in (
            ((), (self.a,), (
                "Definition has no Integration applicability.", "Definition has no Integration applicability.",
            )),
            (((self.definition, self.a.id),), (self.a,), (
                None, "Definition has no Integration applicability.",
            )),
            (((self.definition, self.a.id), (second_definition, self.b.id)), (self.a,), (
                None, "Definition has no applicable cell for the selected Integrations.",
            )),
            (((self.definition, self.a.id), (second_definition, self.a.id)), (self.b,), (
                "Definition has no applicable cell for the selected Integrations.",
                "Definition has no applicable cell for the selected Integrations.",
            )),
            (((self.definition, self.a.id), (second_definition, self.b.id)), (), (
                "Asset has no Integration selection.", "Asset has no Integration selection.",
            )),
        ):
            with self.subTest(cells=cells, selected=selected):
                plan = self.apply(selected, model=replace(self.model, cells=cells))
                self.assertEqual(plan.unresolved_assets, (self.asset,))
                self.assertEqual(len(plan.legacy_expectations), 2)
                review = {row.definition: row for row in plan.legacy_expectations}
                for definition, reason in zip((self.definition, second_definition), reasons, strict=True):
                    entry = review[definition]
                    self.assertEqual(entry.id, legacy[definition])
                    self.assertEqual(entry.reason, reason)
                    self.assertEqual(entry.disposition, "held" if reason else "mapped")
                    if reason:
                        self.assertIsNone(entry.target)
                    else:
                        self.assertEqual(entry.target.id, entry.id)
                        self.assertTrue(entry.target.active)
                with connect(self.path) as db:
                    self.assertEqual(_catalogue_digest(db, tables), before)
                    intent = db.execute("SELECT intent FROM staged_commands WHERE id=?", (plan.command,)).fetchone()[0]
                    self.assertEqual(len(json.loads(intent)["legacy_expectations"]), 2)

    def test_reviewed_legacy_retirement_is_distinct_from_incomplete_intent(self):
        retired_definition = self.fixture.definition(self.domain, suffix="retired")
        self.fixture.entities.commit(self.fixture.definition_preview(retired_definition, "retire"))
        self.copy()
        self.apply((self.a,))
        plan = self.apply((self.a,), model=replace(self.model, cells=()))
        by_definition = {row.definition: row for row in plan.legacy_expectations}
        self.assertEqual(by_definition[self.definition].disposition, "held")
        self.assertEqual(by_definition[retired_definition["id"]].disposition, "retired")
        self.assertEqual(plan.unresolved_assets, (self.asset,))
        self.assertFalse(plan.impacts[0].after.active)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM expected_entities WHERE id=?",
                                        (self.legacy_id,)).fetchone()[0], "active")

    def test_held_legacy_name_is_reserved_after_a_staged_rekey(self):
        self.copy()
        concurrent = replace(self.model, concurrent=True)
        keep = Survivor(self.asset, self.definition, self.legacy_id, self.a.id)
        split = self.apply((self.a, self.b), model=concurrent, survivors=(keep,))
        alternate = next(impact.after.id for impact in split.impacts if impact.after.integration == self.b.id)
        with self.assertRaisesRegex(ValidationError, rf"reserved by Asset \S+ \({self.legacy_id}\)"):
            self.preview((self.b,), survivors=(Survivor(self.asset, self.definition, alternate, self.b.id),))

    def test_split_join_repeat_expansion_and_retirement(self):
        self.copy()
        self.apply((self.a,))
        concurrent = replace(self.model, concurrent=True)
        with self.assertRaisesRegex(ValidationError, "retained identity"):
            self.preview((self.a, self.b), model=concurrent)
        keep_a = Survivor(self.asset, self.definition, self.legacy_id, self.a.id)
        split = self.apply((self.a, self.b), model=concurrent, survivors=(keep_a,))
        original = {impact.after.integration: impact.after for impact in split.impacts}
        self.assertEqual(original[self.a.id].id, self.legacy_id)
        self.assertTrue(original[self.a.id].identifier.endswith("_sonos"))
        self.assertTrue(original[self.b.id].identifier.endswith("_mqtt"))
        retired, = self.apply((self.a,), model=concurrent).impacts
        self.assertFalse(retired.after.active)
        self.assertEqual(retired.after.identifier, original[self.b.id].identifier)
        restored, = self.apply((self.a, self.b), model=concurrent).impacts
        self.assertEqual(restored.after, original[self.b.id])
        with self.assertRaisesRegex(ValidationError, "Confirm the surviving"):
            self.preview((self.a,))
        self.apply((self.a,), survivors=(keep_a,))
        expanded = self.apply((self.a, self.b), model=concurrent, survivors=(keep_a,))
        self.assertEqual({impact.after for impact in expanded.impacts}, set(original.values()))

    def test_code_edit_rekeys_active_and_keeps_retired_name(self):
        self.copy()
        self.apply((self.a,))
        concurrent = replace(self.model, concurrent=True)
        keep_a = Survivor(self.asset, self.definition, self.legacy_id, self.a.id)
        self.apply((self.a, self.b), model=concurrent, survivors=(keep_a,))
        self.apply((self.a,), model=concurrent)
        edited = self.apply(
            (self.a,), model=concurrent,
            registry=(replace(self.a, code="audio"), replace(self.b, code="bridge")),
        )
        by_integration = {impact.after.integration: impact for impact in edited.impacts}
        self.assertTrue(by_integration[self.a.id].after.identifier.endswith("_audio"))
        self.assertTrue(by_integration[self.b.id].after.identifier.endswith("_mqtt"))
        self.assertFalse(by_integration[self.b.id].after.active)

    def test_invalid_intent_and_database_cardinality(self):
        self.copy()
        for registry, model, selections in (
            ((self.a, replace(self.b, code=self.a.code)), self.model, (self.a,)),
            ((self.a, replace(self.b, domain=self.a.domain)), self.model, (self.a,)),
            ((self.a, replace(self.b, code="a"*65)), self.model, (self.a,)),
            ((self.a, replace(self.b, active=False)), self.model, (self.a,)),
            ((self.a, self.b), replace(self.model, integrations=(self.a.id,)), (self.a,)),
            ((self.a, self.b), self.model, (self.a, self.b)),
        ):
            with self.subTest(registry=registry, model=model, selections=selections), self.assertRaises(ValidationError):
                self.preview(selections, model=model, registry=registry)
        self.apply((self.a,))
        with connect(self.path, write=True) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO staged_asset_selections VALUES(?,?,?,0)",
                           (self.asset, self.model.id, self.b.id))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE staged_expected_entities SET integration_id=? WHERE id=?",
                           (self.b.id, self.legacy_id))

    def test_held_identifier_collision_and_stale_atomic_plan(self):
        self.fixture.definition(self.domain, suffix="sonos")
        self.copy()
        concurrent = replace(self.model, concurrent=True)
        keep = Survivor(self.asset, self.definition, self.legacy_id, self.a.id)
        with self.assertRaisesRegex(ValidationError, "is reserved by"):
            self.preview((self.a,), model=concurrent, survivors=(keep,))
        first = self.preview((self.a,))
        other = self.preview((self.b,))
        confirm(self.path, first)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValidationError, "stale"):
            confirm(self.path, other)
        self.assertEqual(self.path.read_bytes(), before)
        pending = self.preview((self.b,))
        with patch("hasset.staged_catalogue._save_entities", side_effect=sqlite3.IntegrityError):
            with self.assertRaisesRegex(ValidationError, "integrity"):
                confirm(self.path, pending)
        self.assertEqual(self.path.read_bytes(), before)
        confirm(self.path, pending)

    def test_group_and_full_length_collisions(self):
        generated = self.fixture.assets.get(self.asset)["generated_identifier"]
        prefix, _, tail = generated.partition("_")
        group_class = self.fixture.catalogue.save_register(
            "group_classes", {"code": prefix[0], "display_name": "Synthetic Group class"}
        )
        controller = self.fixture.catalogue.save_register(
            "controllers", {"code": prefix[1:], "display_name": "Synthetic controller"}
        )
        groups = GroupCatalogue(self.fixture.path)
        group = groups.commit(groups.preview(dict(
            kind="group", action="create", technical_id=f"{tail}_sonos", group_class_id=group_class,
            controller_id=controller, domain_id=self.domain, display_name="Reserved synthetic Group",
        )))
        groups.commit(groups.preview(dict(groups.get(group), kind="group", group_id=group, action="retire")))
        self.copy()
        concurrent = replace(self.model, concurrent=True)
        keep = Survivor(self.asset, self.definition, self.legacy_id, self.a.id)
        with self.assertRaisesRegex(ValidationError, group):
            self.preview((self.a,), model=concurrent, survivors=(keep,))

        suffix = "z" * (255 - len("switch.") - len(generated) - 1)
        definition = self.fixture.definition(self.domain, suffix=suffix)["id"]
        other_copy = self.path.with_name("length.sqlite3")
        create_preview_copy(self.fixture.path, other_copy)
        self.path = other_copy
        long_model = replace(concurrent, cells=((definition, self.a.id),))
        with self.assertRaisesRegex(ValidationError, "255 characters"):
            self.preview((self.a,), model=long_model)

    def test_asset_retirement_preserves_selections_in_history(self):
        self.copy()
        self.apply((self.a,))
        catalogue = AssetCatalogue(self.path)

        def lifecycle(event):
            asset = catalogue.get(self.asset)
            catalogue.commit_preview(catalogue.preview(
                {"event": event, "revision": asset["revision"]}, self.asset,
            ))

        lifecycle("retired")
        retired, = self.apply((self.a,)).impacts
        self.assertFalse(retired.after.active)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT integration_id FROM staged_retired_asset_selections").fetchone()[0],
                             self.a.id)
        with self.assertRaisesRegex(ValidationError, "last selections"):
            self.preview((self.b,))
        lifecycle("reactivated")
        restored, = self.apply((self.a,)).impacts
        self.assertEqual(restored.after.id, self.legacy_id)
        self.assertTrue(restored.after.active)

    def test_confirmed_same_domain_across_entries_retains_dependencies(self):
        discovery = test_ha_discovery.DiscoveryTests()
        self.addCleanup(discovery.doCleanups)
        discovery.setUp()
        core = discovery.core
        core.rows["config_entries/get"].append(
            {"entry_id": "lighting-two", "domain": "lights", "title": "Other lighting entry"}
        )
        core.rows["config/entity_registry/list"][1]["config_entry_id"] = "lighting-two"
        expected, acceptance_key = discovery.reconciliation_entity()
        _, acceptance = action_preview("accept", acceptance_key, discovery.path)
        self.assertTrue(commit_action(acceptance, note="Synthetic", path=discovery.path))
        other_asset = discovery.fixture.fixture.create(sequence=2)
        other = next(row for row in discovery.fixture.rows() if row["asset_id"] == other_asset)
        discovery.link_reconciliation_entity("e2", "entity", other["id"])
        group_catalogue, group = discovery.create_reconciliation_group()
        group_catalogue.commit(group_catalogue.preview(dict(
            kind="membership", group_id=group, revision=group_catalogue.get(group)["revision"],
            members=[f"asset_entity:{expected}"],
        )))
        create_preview_copy(discovery.path, self.path)
        actual = replace(self.a, domain="lights")
        first = next(row for row in discovery.fixture.rows() if row["id"] == expected)
        model = ModelIntent(discovery.fixture.model, True, (actual.id, self.b.id),
                            ((first["definition_id"], actual.id), (first["definition_id"], self.b.id)))
        plan = preview(
            self.path, reason="split with same-domain evidence from two config entries",
            integrations=(actual, self.b), models=(model,),
            selections=(Selection(first["asset_id"], (actual.id, self.b.id)), Selection(other_asset, (actual.id,))),
        )
        self.assertEqual({item.entity for item in plan.suggestions}, {expected, other["id"]})
        self.assertEqual({item.integration for item in plan.suggestions}, {actual.id})
        kept = next(impact for impact in plan.impacts if impact.after.id == expected)
        self.assertIsNotNone(kept.association)
        self.assertEqual(len(kept.memberships), 1)
        self.assertEqual(len(kept.acceptances), 1)
        new = next(impact for impact in plan.impacts if impact.after.integration == self.b.id)
        self.assertIsNone(new.association)
        self.assertEqual(new.memberships, ())
        confirm(self.path, plan)
        with connect(self.path) as db:
            dependencies = ("ha_entity_associations", "group_memberships", "reconciliation_acceptances")
            baseline = _catalogue_digest(db, dependencies)
        held = preview(
            self.path, reason="withhold target intent for linked legacy expectations",
            integrations=(actual, self.b), models=(), selections=(),
        )
        self.assertEqual({row.id for row in held.legacy_expectations if row.disposition == "held"},
                         {expected, other["id"]})
        confirm(self.path, held)
        with connect(self.path) as db:
            self.assertEqual(_catalogue_digest(db, dependencies), baseline)
            self.assertEqual(db.execute("SELECT count(*) FROM ha_entity_associations").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM group_memberships").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM reconciliation_acceptances").fetchone()[0], 1)

    def test_schema_ten_populated_failure_retry_and_matching_backup(self):
        original = self.fixture.path
        with connect(original, write=True) as db:
            drop_empty_staging_tables(db)
            db.execute("PRAGMA user_version=10")
        backup = original.with_name("schema10-backup.sqlite3")
        copyfile(original, backup)
        before = backup.read_bytes()
        self.assertEqual(initialize(original), 10)
        reviewed = dict(command=str(uuid4()), source_digest=review_migration(original)["digest"],
                        prepared_by="synthetic")

        real_connect = sqlite3.connect

        def fail_version_write(*args, **kwargs):
            db = real_connect(*args, **kwargs)
            db.set_authorizer(lambda action, first, second, *_: (
                sqlite3.SQLITE_DENY if (action, first, second) == (sqlite3.SQLITE_PRAGMA, "user_version", "11")
                else sqlite3.SQLITE_OK
            ))
            return db

        with patch("hasset.database.sqlite3.connect", side_effect=fail_version_write):
            with self.assertRaisesRegex(DatabaseError, "schema 11 verification"):
                prepare_migration(original, **reviewed)
        self.assertEqual(original.read_bytes(), before)
        prepare_migration(original, **reviewed)
        self.assertEqual(initialize(original), 12)
        self.assertEqual(initialize(original), 12)
        with connect(original) as newer, connect(backup) as previous:
            old = [row[0] for row in previous.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
            )]
            self.assertEqual(_catalogue_digest(newer, old), _catalogue_digest(previous, old))
            self.assertEqual(newer.execute("SELECT count(*) FROM staged_expected_entities").fetchone()[0], 0)
        with patch("hasset.database.SCHEMA_VERSION", 10), patch("hasset.database.PREPARED_SCHEMA_VERSION", 99):
            with self.assertRaisesRegex(DatabaseError, "Unsupported database schema"):
                initialize(original)
        with connect(backup) as restored:
            _check_model_schema(restored, 10)
            self.assertEqual(restored.execute("PRAGMA user_version").fetchone()[0], 10)
        self.assertEqual(backup.read_bytes(), before)
