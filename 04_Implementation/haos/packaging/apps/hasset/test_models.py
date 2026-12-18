from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from hasset.assets import AssetCatalogue
from hasset.catalogue import Catalogue, ValidationError
from hasset.database import SCHEMA_VERSION, DatabaseError, METADATA_SCHEMA, SCHEMA_2, connect, initialize
from hasset.models import ModelCatalogue, canonical_decimal, render_number
from ingress_test_client import create_app
from hasset.entities import EntityCatalogue


class ModelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "hasset.sqlite3"
        self.assertEqual(initialize(self.path), SCHEMA_VERSION)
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

    def assets_for_rekey(self, model_ids):
        assets = AssetCatalogue(self.path)
        assets.commit_format(assets.preview_format(self.device_class, {
            "separator": "_", "minimum_width": 1, "revision": 0,
        }))
        ids = [
            assets.commit_preview(assets.preview({
                "event": "created", "model_id": model_id, "sequence": "1",
            }))
            for model_id in model_ids
        ]
        return assets, ids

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

    def add_entity_definitions(self, model_ids):
        entities = EntityCatalogue(self.path)
        domain = self.catalogue.save_register("domains", {
            "code": "binary_sensor", "display_name": "Permutation fixture",
        })
        for model_id in model_ids:
            entities.commit(entities.preview({
                "kind": "definition", "model_id": model_id, "definition_id": None,
                "action": "create", "domain_id": domain, "name": "Fixture",
            }))
        return entities

    def assert_entity_permutation(self, entities, asset_ids, old, new):
        with connect(self.path) as db:
            for asset_id, prior, final in zip(asset_ids, old, new, strict=True):
                entity_id, = db.execute("SELECT id FROM expected_entities WHERE asset_id=?", (asset_id,)).fetchone()
                row = entities.get(entity_id)
                self.assertEqual(row["revision"], 2)
                self.assertEqual(row["expected_entity_id"], "binary_sensor." + final + "_1")
                self.assertEqual(row["history"][0]["prior_identifier"], "binary_sensor." + prior + "_1")
                self.assertEqual(row["history"][0]["resulting_identifier"], row["expected_entity_id"])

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
        assets, asset_ids = self.assets_for_rekey([one, two])
        entities = self.add_entity_definitions([one, two])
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
        self.assertEqual([assets.get(asset)["generated_identifier"] for asset in asset_ids],
                         ["lightacme21_1", "lightacme12_1"])
        self.assert_entity_permutation(entities, asset_ids,
                                       ["lightacme12", "lightacme21"], ["lightacme21", "lightacme12"])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM models WHERE generated_identifier GLOB '__hasset_rekey__*'").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM model_identifier_history").fetchone(), (2,))

    def test_reference_preview_does_not_write_and_rekeys_on_confirmation(self):
        self.mask()
        model = self.models.commit_preview(self.models.preview(self.command()))
        assets, records = self.assets_for_rekey([model])
        command = {
            "kind": "manufacturers", "owner": "manufacturers", "id": self.manufacturer,
            "values": {"code": "other", "display_name": "Acme", "revision": "1",
                       "model_number_min": str(-(2**63)), "model_number_max": str(2**63 - 1)},
        }
        preview = self.models.preview_reference(command)
        self.assertEqual(self.catalogue.get("manufacturers", self.manufacturer)["code"], "acme")
        self.assertEqual(preview["changes"][0]["new"], "lightother0012")
        self.assertEqual(assets.get(records[0])["generated_identifier"], "lightacme0012_1")
        self.assertEqual(preview["asset_changes"][0]["new"], "lightother0012_1")
        self.assertEqual(self.models.commit_reference(preview), 1)
        self.assertEqual(self.models.get(model)[0]["generated_identifier"], "lightother0012")
        self.assertEqual(self.models.get(model)[2][0]["prior_identifier"], "lightacme0012")
        self.assertEqual(assets.get(records[0])["generated_identifier"], "lightother0012_1")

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
        assets, asset_ids = self.assets_for_rekey(ids)
        entities = self.add_entity_definitions(ids)
        preview = self.models.preview_mask(self.device_class, [
            *prefix, {"component_kind": "attribute", "attribute_definition_id": replacement}, number,
        ], 1)
        self.assertEqual(self.models.commit_mask_preview(preview), 3)
        records = [self.models.get(model_id) for model_id in ids]
        self.assertEqual([record[0]["generated_identifier"] for record in records], [before[2], *before[:2]])
        self.assertEqual([record[2][0]["prior_identifier"] for record in records], before)
        self.assertEqual([record[0]["revision"] for record in records], [2, 2, 2])
        asset_records = [assets.get(asset_id) for asset_id in asset_ids]
        self.assertEqual([row["generated_identifier"] for row in asset_records],
                         [identifier + "_1" for identifier in (before[2], *before[:2])])
        self.assertEqual([row["history"][0]["prior_identifier"] for row in asset_records],
                         [identifier + "_1" for identifier in before])
        self.assertEqual([row["revision"] for row in asset_records], [2, 2, 2])
        self.assert_entity_permutation(entities, asset_ids, before, [before[2], *before[:2]])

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

    def test_mask_confirmation_rejects_an_unaffected_model_created_after_preview(self):
        self.mask()
        source = self.models.commit_preview(self.models.preview(self.command(12)))
        reordered = [
            {"component_kind": kind}
            for kind in ("device_class_code", "model_number", "manufacturer_code")
        ]
        preview = self.models.preview_mask(self.device_class, reordered, 1)
        self.assertEqual(preview["changes"][0]["new"], "light12acme")
        other_class = self.catalogue.save_register(
            "device_classes", {"code": "light1", "display_name": "Unaffected class"},
        )
        self.models.save_mask(other_class, reordered)
        other = self.models.commit_preview(self.models.preview({
            **self.command(2, display_name="Unaffected model"), "device_class_id": other_class,
        }))

        with self.assertRaisesRegex(ValidationError, "light12acme.*Unaffected model"):
            self.models.commit_mask_preview(preview)
        with self.assertRaisesRegex(ValidationError, "light12acme.*Unaffected model"):
            self.models.preview_mask(self.device_class, reordered, 1)
        changed, _, history = self.models.get(source)
        self.assertEqual((changed["generated_identifier"], changed["revision"], history), ("lightacme0012", 1, []))
        unchanged, _, other_history = self.models.get(other)
        self.assertEqual((unchanged["generated_identifier"], unchanged["revision"], other_history), ("light12acme", 1, []))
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

    def test_model_confirmation_rechecks_reference_revisions_even_if_result_is_unchanged(self):
        definition = self.definition("colour", "choice", 0)
        choice = self.catalogue.save_choice(definition, {
            "code": "blue", "display_label": "Blue", "display_order": "0",
        })
        mask = self.mask(definition)
        model = self.models.commit_preview(self.models.preview(self.command(12, {definition: choice})))
        proposed = self.command(13, {definition: choice}, revision=1)
        dependencies = {
            "manufacturers": self.manufacturer,
            "device_classes": self.device_class,
            "device_class_model_masks": mask,
            "device_class_attribute_definitions": definition,
            "device_class_attribute_choices": choice,
        }
        for table, record_id in dependencies.items():
            with self.subTest(dependency=table):
                preview = self.models.preview(proposed, model)
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute(f"UPDATE {table} SET revision=revision+1 WHERE id=?", (record_id,))
                current_preview = self.models.preview(proposed, model)
                self.assertEqual(current_preview["changes"], preview["changes"])
                self.assertNotEqual(current_preview["digest"], preview["digest"])
                with self.assertRaisesRegex(ValidationError, "stale"):
                    self.models.commit_preview(preview)
                current, _, history = self.models.get(model)
                self.assertEqual((current["model_number"], current["revision"], history), (12, 1, []))

    def test_mask_confirmation_rechecks_dependency_population(self):
        self.mask()
        first = self.models.commit_preview(self.models.preview(self.command(1)))
        reordered = [
            {"component_kind": kind}
            for kind in ("manufacturer_code", "device_class_code", "model_number")
        ]
        preview = self.models.preview_mask(self.device_class, reordered, 1)
        self.models.commit_preview(self.models.preview(self.command(2)))
        with self.assertRaisesRegex(ValidationError, "stale"):
            self.models.commit_mask_preview(preview)
        model, _, history = self.models.get(first)
        self.assertEqual((model["generated_identifier"], model["revision"], history), ("lightacme0001", 1, []))
        self.assertEqual(self.models.mask(self.device_class)[0]["revision"], 1)

    def test_reference_confirmation_rolls_back_when_a_model_joins_the_affected_set(self):
        self.mask()
        first = self.models.commit_preview(self.models.preview(self.command(1)))
        command = {
            "kind": "manufacturers", "owner": "manufacturers", "id": self.manufacturer,
            "values": {"code": "next", "display_name": "Acme", "revision": "1",
                       "model_number_min": str(-(2**63)), "model_number_max": str(2**63 - 1)},
        }
        preview = self.models.preview_reference(command)
        second = self.models.commit_preview(self.models.preview(self.command(2)))
        with self.assertRaisesRegex(ValidationError, "stale"):
            self.models.commit_reference(preview)
        self.assertEqual(self.catalogue.get("manufacturers", self.manufacturer)["code"], "acme")
        for model_id, expected in ((first, "lightacme0001"), (second, "lightacme0002")):
            model, _, history = self.models.get(model_id)
            self.assertEqual((model["generated_identifier"], model["revision"], history), (expected, 1, []))

    def test_confirmation_rejects_a_command_with_a_mismatched_result_digest(self):
        self.mask()
        preview = self.models.preview(self.command(12))
        mismatched = {**preview, "command": {**preview["command"], "model_number": 13}}
        with self.assertRaisesRegex(ValidationError, "stale"):
            self.models.commit_preview(mismatched)
        self.assertEqual(self.models.list_models({}, 1)[1], 0)

    def test_class_replacement_is_atomic_and_rejects_foreign_choices(self):
        old_field = self.definition("finish", "choice", 0, is_required="1")
        old_choice = self.catalogue.save_choice(old_field, {
            "code": "matte", "display_label": "Matte", "display_order": "0",
        })
        self.mask(old_field)
        original = self.models.commit_preview(self.models.preview(self.command(12, {old_field: old_choice})))
        new_class = self.catalogue.save_register(
            "device_classes", {"code": "new", "display_name": "Replacement class"},
        )
        new_field = self.catalogue.save_definition(new_class, {
            "code": "finish", "display_name": "Finish", "display_order": "0",
            "value_type": "choice", "classification": "identifying", "is_required": "1",
        })
        new_choice = self.catalogue.save_choice(new_field, {
            "code": "gloss", "display_label": "Gloss", "display_order": "0",
        })
        self.models.save_mask(new_class, [
            *({"component_kind": kind} for kind in ("device_class_code", "manufacturer_code", "model_number")),
            {"component_kind": "attribute", "attribute_definition_id": new_field},
        ])
        replacement = {**self.command(12, revision=1), "device_class_id": new_class}
        for attributes in ({old_field: old_choice}, {new_field: old_choice}, {}):
            with self.subTest(attributes=attributes):
                with self.assertRaises(ValidationError):
                    self.models.preview({**replacement, "attributes": attributes}, original)
                record, values, history = self.models.get(original)
                self.assertEqual((record["device_class_id"], record["revision"], history), (self.device_class, 1, []))
                self.assertEqual(values[old_field]["choice_id"], old_choice)
        valid = self.models.preview({**replacement, "attributes": {new_field: new_choice}}, original)
        self.assertEqual(self.models.commit_preview(valid), original)
        record, values, history = self.models.get(original)
        self.assertEqual((record["device_class_id"], record["generated_identifier"], record["revision"]), (new_class, "newacme12gloss", 2))
        self.assertEqual(list(values), [new_field])
        self.assertEqual(values[new_field]["choice_id"], new_choice)
        self.assertEqual([row["prior_identifier"] for row in history], ["lightacme0012matte"])
        with self.assertRaises(ValidationError):
            self.catalogue.delete_choice(new_field, new_choice, 1)
        with self.assertRaises(ValidationError):
            self.models.delete(original, 2)

    def test_malformed_mask_components_leave_class_unconfigured(self):
        core = [{"component_kind": kind} for kind in
                ("device_class_code", "manufacturer_code", "model_number")]
        descriptive = self.definition("description", "text", 0, classification="descriptive")
        boolean = self.definition("switch", "boolean", 1)
        invalid = [
            core[:-1],
            [*core, core[-1]],
            [{**core[0], "separator_before": "_"}, *core[1:]],
            [*core[:-1], {**core[-1], "minimum_integer_width": "20"}],
            [*core, {"component_kind": "attribute", "attribute_definition_id": descriptive}],
            [*core, {"component_kind": "attribute", "attribute_definition_id": boolean,
                     "boolean_true_code": "same", "boolean_false_code": "same"}],
        ]
        for components in invalid:
            with self.subTest(components=components):
                with self.assertRaises(ValidationError):
                    self.models.save_mask(self.device_class, components)
                self.assertIsNone(self.models.mask(self.device_class)[0])

    def test_concurrent_distinct_class_and_number_commands_cannot_share_an_identifier(self):
        components = [{"component_kind": kind} for kind in
                      ("device_class_code", "model_number", "manufacturer_code")]
        other = self.catalogue.save_register(
            "device_classes", {"code": "light1", "display_name": "Other class"},
        )
        for device_class in (self.device_class, other):
            self.models.save_mask(device_class, components)
        previews = [
            self.models.preview({**self.command(number), "device_class_id": device_class})
            for device_class, number in ((self.device_class, 12), (other, 2))
        ]
        self.assertEqual([preview["changes"][0]["new"] for preview in previews], ["light12acme"] * 2)

        def confirm(preview):
            try:
                return self.models.commit_preview(preview)
            except ValidationError as error:
                self.assertIn("conflicts", str(error))
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(confirm, previews))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(self.models.list_models({}, 1)[1], 1)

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
        self.assertEqual(initialize(source), SCHEMA_VERSION)
        self.assertEqual(initialize(source), SCHEMA_VERSION)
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
        self.assertEqual(initialize(source), SCHEMA_VERSION)

    def test_rekey_failure_rolls_back_the_mask_and_identifier(self):
        self.mask()
        model = self.models.commit_preview(self.models.preview(self.command()))
        assets, records = self.assets_for_rekey([model])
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
        asset = assets.get(records[0])
        self.assertEqual((asset["generated_identifier"], asset["revision"], asset["history"]),
                         ("lightacme0012_1", 1, []))

    def test_concurrent_model_creation_enforces_manufacturer_local_number_uniqueness(self):
        self.mask()
        other = self.catalogue.save_register(
            "device_classes", {"code": "other", "display_name": "Another class"},
        )
        self.models.save_mask(other, [{"component_kind": kind} for kind in
                                    ("device_class_code", "manufacturer_code", "model_number")])
        previews = [
            self.models.preview(self.command()),
            self.models.preview({**self.command(), "device_class_id": other}),
        ]
        self.assertNotEqual(previews[0]["changes"][0]["new"], previews[1]["changes"][0]["new"])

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
        self.assertIn("connect-src 'self'", initial.headers["Content-Security-Policy"])
        self.assertEqual(request("GET", f"/models/editor-fields?device_class_id={device_class}").status_code, 200)
        denied = request("POST", "/models/editor-identifier", {**form, "_csrf": "invalid"})
        self.assertEqual(denied.status_code, 403)
        live = request("POST", "/models/editor-identifier", form)
        self.assertEqual(live.json, {"identifier": "classmf1"})
        self.assertEqual(models.list_models({}, 1)[1], 0)
        preview = request("POST", "/models/preview", form)
        self.assertEqual(preview.status_code, 200)
        protected(preview)
        artifact = {"_csrf": csrf, "preview": hidden(preview, "preview")}
        self.assertEqual(request("POST", "/models/confirm", artifact, "other-user").status_code, 403)
        signed_data, signature = artifact["preview"].rsplit(".", 1)
        changed_signature = ("B" if signature[0] == "A" else "A") + signature[1:]
        self.assertEqual(request("POST", "/models/confirm", {
            **artifact, "preview": f"{signed_data}.{changed_signature}",
        }).status_code, 409)
        original_client = self.client
        restarted_app = create_app({}, database_path=self.path)
        for other_app in (original_client.application, restarted_app):
            with self.subTest(restarted=other_app is restarted_app):
                self.client = other_app.test_client()
                try:
                    other_csrf = hidden(request("GET", "/models/new"), "_csrf")
                    self.assertEqual(request("POST", "/models/confirm", {
                        **artifact, "_csrf": other_csrf,
                    }).status_code, 409)
                finally:
                    self.client = original_client
        self.assertEqual(models.list_models({}, 1)[1], 0)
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
