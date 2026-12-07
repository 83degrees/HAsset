
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hasset.database import connect, initialize
from hasset.excel_format import CATALOGUE_HEADERS, CatalogueRow
from hasset.excel_import import ImportDiagnostics, commit_stage, preview_import
from hasset.excel_staging import Stage
from hasset.excel_transaction import ImportPreviewChanged


_STAGE = "ba972edb-ee62-488d-9589-ec3c2d989b2e"


def command(sheet, number=2, operation="Create", **values):
    return CatalogueRow(sheet, number, dict.fromkeys(CATALOGUE_HEADERS[sheet]) | {"Operation": operation} | values)


def batch():
    return [
        command("Manufacturers", **{
            "Code": "test", "Display Name": "Test Manufacturer", "Model Number Min": "1", "Model Number Max": "50",
            "Workbook Reference": "maker",
        }),
        command("Device Classes", **{"Code": "switch", "Display Name": "Switch", "Workbook Reference": "class"}),
        command("Model Attributes", **{
            "Device Class": "@class", "Code": "colour", "Display Name": "Colour", "Value Type": "choice",
            "Required": "Yes", "Classification": "identifying", "Display Order": "0", "Workbook Reference": "colour",
        }),
        command("Model Attribute Choices", **{
            "Attribute": "@colour", "Code": "red", "Display Label": "Red", "Display Order": "0", "Workbook Reference": "red",
        }),
        *[
            command("Model Mask Components", position + 2, **{
                "Device Class": "@class", "Position": str(position), "Component Kind": kind,
                "Separator Before": "None" if position == 0 else "Underscore",
                **({"Attribute": "@colour"} if kind == "attribute" else {}),
            })
            for position, kind in enumerate(("device_class_code", "manufacturer_code", "model_number", "attribute"))
        ],
        command("Asset Sequence Formats", **{"Device Class": "@class", "Separator": "Underscore", "Minimum Width": "2"}),
        command("Models", **{
            "Manufacturer": "@maker", "Device Class": "@class", "Model Number": "13", "Display Name": "Test Model",
            "Workbook Reference": "model",
        }),
        command("Model Attribute Values", **{"Model": "@model", "Attribute": "@colour", "Value": "@red"}),
        command("Domains", **{"Code": "switch", "Display Name": "Switch", "Workbook Reference": "domain"}),
        command("Expected Entity Definitions", **{
            "Model": "@model", "Domain": "@domain", "Name": "Switch", "Workbook Reference": "definition",
        }),
        command("Physical Assets", **{"Model": "@model", "Display Name": "Auto asset", "Workbook Reference": "first"}),
        command("Physical Assets", 3, **{"Model": "@model", "Display Name": "Exact asset", "Sequence": "7"}),
        command("Group Classes", **{"Code": "room", "Display Name": "Room", "Workbook Reference": "kind"}),
        command("Group Controllers", **{"Code": "ha", "Display Name": "HA", "Workbook Reference": "controller"}),
        command("Groups", **{
            "Group Class": "@kind", "Controller": "@controller", "Domain": "@domain",
            "Technical ID": "lab", "Display Name": "Lab", "Workbook Reference": "group",
        }),
        command("Group Memberships", operation="Add", **{
            "Group": "@group", "Member Type": "Entity", "Member": "entity(@first,@definition)",
        }),
    ]


class ExcelImportTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "example.sqlite3"
        initialize(self.path)

    def stage(self, rows, stage_id=_STAGE):
        review, fingerprint = preview_import(self.path, stage_id, rows)
        return review, Stage(stage_id, "synthetic", 0, 900, {
            "rows": [asdict(row) for row in rows], "fingerprint": fingerprint, "filename": "catalogue.xlsx",
        })

    def test_all_worksheets_preview_and_confirm_atomically_in_any_order(self):
        rows = batch()
        review, stage = self.stage(rows)
        self.assertEqual(self.stage(list(reversed(rows)))[0], review)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM physical_asset_sequence_allocations").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM excel_imports").fetchone()[0], 0)
        receipt = commit_stage(self.path, stage, lambda: None)
        self.assertEqual(receipt["created_count"], 14)
        self.assertEqual(receipt["added_count"], 1)
        self.assertEqual(commit_stage(self.path, stage, lambda: None), receipt)
        with connect(self.path) as db:
            self.assertEqual([tuple(row) for row in db.execute(
                "SELECT sequence,generated_identifier FROM physical_assets ORDER BY sequence",
            )], [(7, "switch_test_13_red_07"), (8, "switch_test_13_red_08")])
            self.assertEqual(db.execute("SELECT count(*) FROM expected_entities").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM group_memberships").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM excel_imports").fetchone()[0], 1)

    def test_bulk_asset_batch_keeps_order_and_existing_permanent_allocations(self):
        _, stage = self.stage(batch())
        commit_stage(self.path, stage, lambda: None)
        rows = [
            command("Physical Assets", index + 2, **{
                "Model": "id:switch_test_13_red", "Workbook Reference": f"asset{index:04}",
                "Display Name": f"Fixture {index:04}",
            }) for index in range(1024)
        ]
        review, stage = self.stage(list(reversed(rows)), "0c972edb-ee62-488d-9589-ec3c2d989b2e")
        self.assertEqual(review["counts"]["created"], 1024)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM physical_asset_sequence_allocations").fetchone()[0], 2)
        commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            allocated = [tuple(row) for row in db.execute(
                "SELECT display_name,sequence FROM physical_assets WHERE display_name LIKE 'Fixture %' ORDER BY sequence",
            )]
            self.assertEqual(allocated, [(f"Fixture {index:04}", index + 9) for index in range(1024)])

    def test_group_and_generated_entity_exchange_shared_namespace_claims(self):
        rows = batch()
        for index, row in enumerate(rows):
            if row.worksheet == "Group Classes":
                rows[index] = command("Group Classes", **{"Code": "sw", "Display Name": "SW", "Workbook Reference": "kind"})
            if row.worksheet == "Group Controllers":
                rows[index] = command("Group Controllers", **{"Code": "itch", "Display Name": "Controller", "Workbook Reference": "controller"})
        rows.extend((
            command("Model Attribute Choices", 3, **{
                "Attribute": "@colour", "Code": "blue", "Display Label": "Blue", "Display Order": "1",
            }),
            command("Groups", 3, **{
                "Group Class": "@kind", "Controller": "@controller", "Domain": "@domain",
                "Technical ID": "test_13_blue_07", "Display Name": "Initial blue",
            }),
        ))
        _, stage = self.stage(rows)
        commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            model, = db.execute("SELECT id FROM models").fetchone()
            group, = db.execute("SELECT id FROM groups WHERE technical_id='test_13_blue_07'").fetchone()
        updates = [
            command("Groups", 2, "Update", **{"UUID": group, "Technical ID": "test_13_red_07"}),
            command("Model Attribute Values", 2, "Update", **{
                "Model UUID": model, "Model": "id:switch_test_13_red",
                "Attribute": "attribute(code:switch,colour)",
                "Value": "choice(attribute(code:switch,colour),blue)",
            }),
        ]
        _, stage = self.stage(updates, "8a772edb-ee62-488d-9589-ec3c2d989b2e")
        commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT expected_entity_id FROM groups WHERE id=?", (group,)).fetchone()[0],
                             "switch.switch_test_13_red_07")
            self.assertTrue(db.execute(
                "SELECT 1 FROM expected_entities WHERE expected_entity_id='switch.switch_test_13_blue_07'",
            ).fetchone())
            self.assertEqual(db.execute(
                "SELECT prior_expected_entity_id FROM group_identifier_history WHERE group_id=?", (group,),
            ).fetchone()[0], "switch.switch_test_13_blue_07")

    def test_group_identifier_swap_uses_one_final_namespace_plan(self):
        initial = batch()
        initial.insert(-1, command("Groups", 3, **{
            "Group Class": "@kind", "Controller": "@controller", "Domain": "@domain",
            "Technical ID": "store", "Display Name": "Store",
        }))
        _, stage = self.stage(initial)
        commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            ids = dict(db.execute("SELECT technical_id,id FROM groups"))
        updates = [
            command("Groups", 2, "Update", **{"UUID": ids["lab"], "Technical ID": "store"}),
            command("Groups", 3, "Update", **{"UUID": ids["store"], "Technical ID": "lab"}),
        ]
        review, stage = self.stage(updates, "8a972edb-ee62-488d-9589-ec3c2d989b2e")
        self.assertEqual(review["counts"]["updated"], 2)
        commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            self.assertEqual(dict(db.execute("SELECT technical_id,id FROM groups")),
                             {"lab": ids["store"], "store": ids["lab"]})
            self.assertEqual(db.execute("SELECT count(*) FROM group_identifier_history").fetchone()[0], 2)

    def test_required_attribute_and_mask_use_values_supplied_in_the_same_batch(self):
        _, stage = self.stage(batch())
        commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            model, = db.execute("SELECT id FROM models").fetchone()
            device_class, = db.execute("SELECT id FROM device_classes").fetchone()
            mask, = db.execute("SELECT id FROM device_class_model_masks").fetchone()
            colour, = db.execute("SELECT code FROM device_class_attribute_definitions").fetchone()
        rows = [
            command("Model Attributes", **{
                "Device Class": "code:switch", "Code": "size", "Display Name": "Size", "Value Type": "text",
                "Required": "Yes", "Classification": "identifying", "Display Order": "1", "Workbook Reference": "size",
            }),
            command("Model Attribute Values", **{
                "Model UUID": model, "Model": "id:switch_test_13_red", "Attribute": "@size", "Value": "large",
            }),
        ]
        for i, kind in enumerate(("device_class_code", "manufacturer_code", "model_number", "attribute", "attribute")):
            values = {"Device Class": "code:switch", "Position": str(i), "Component Kind": kind, "Mask UUID": mask,
                      "Separator Before": "None" if i == 0 else "Underscore"}
            if i == 3:
                values["Attribute"] = f"attribute(code:switch,{colour})"
            if i == 4:
                values["Attribute"] = "@size"
            rows.append(command("Model Mask Components", i + 2, "Update", **values))
        _, stage = self.stage(rows, "bb972edb-ee62-488d-9589-ec3c2d989b2e")
        commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT is_required FROM device_class_attribute_definitions WHERE code='size'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT generated_identifier FROM models").fetchone()[0], "switch_test_13_red_large")

    def test_explicit_asset_retirement_freezes_identifier_before_induced_rekey(self):
        _, stage = self.stage(batch())
        commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            asset = db.execute("SELECT id,generated_identifier FROM physical_assets WHERE sequence=7").fetchone()
            manufacturer, = db.execute("SELECT id FROM manufacturers").fetchone()
        review, stage = self.stage([
            command("Manufacturers", 2, "Update", **{"UUID": manufacturer, "Code": "changed"}),
            command("Physical Assets", 2, "Retire", **{"UUID": asset["id"]}),
        ], "9a972edb-ee62-488d-9589-ec3c2d989b2e")
        self.assertEqual(review["counts"]["retired"], 1)
        commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            frozen = db.execute("SELECT generated_identifier,status FROM physical_assets WHERE id=?", (asset["id"],)).fetchone()
            self.assertEqual(tuple(frozen), (asset["generated_identifier"], "retired"))
            active, = db.execute("SELECT generated_identifier FROM physical_assets WHERE status='active'").fetchone()
            self.assertIn("_changed_", active)

    def test_combined_reference_and_format_writes_only_original_identifiers_to_history(self):
        _, initial = self.stage(batch())
        commit_stage(self.path, initial, lambda: None)
        with connect(self.path) as db:
            manufacturer, = db.execute("SELECT id FROM manufacturers").fetchone()
            device_class, = db.execute("SELECT id FROM device_classes").fetchone()
            originals = dict(db.execute("SELECT id, generated_identifier FROM physical_assets"))
            originals_entities = dict(db.execute("SELECT id, expected_entity_id FROM expected_entities"))
        review, changed = self.stage([
            command("Manufacturers", 2, "Update", **{"UUID": manufacturer, "Code": "changed"}),
            command("Asset Sequence Formats", 2, "Update", **{
                "Device Class UUID": device_class, "Device Class": "code:switch", "Minimum Width": "3",
            }),
        ], "aa972edb-ee62-488d-9589-ec3c2d989b2e")
        self.assertEqual(review["counts"]["updated"], 2)
        self.assertEqual(review["counts"]["induced"], 5)
        commit_stage(self.path, changed, lambda: None)
        with connect(self.path) as db:
            history = [tuple(row) for row in db.execute("SELECT asset_id,prior_identifier FROM physical_asset_identifier_history")]
            self.assertEqual(sorted(history), sorted(originals.items()))
            entities = [tuple(row) for row in db.execute(
                "SELECT entity_id,prior_identifier FROM expected_entity_events WHERE event_kind='identifier_changed'",
            )]
            self.assertEqual(sorted(entities), sorted(originals_entities.items()))
            self.assertEqual(db.execute("SELECT count(*) FROM model_identifier_history").fetchone()[0], 1)

    def test_invalid_membership_rolls_back_all_preview_state(self):
        rows = batch()
        rows[-1] = command("Group Memberships", operation="Add", **{
            "Group": "@group", "Member Type": "Group", "Member": "@group",
        })
        with self.assertRaises(ImportDiagnostics):
            self.stage(rows)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM manufacturers").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM physical_asset_sequence_allocations").fetchone()[0], 0)

    def test_observation_claim_remains_advisory_and_visible_before_confirm(self):
        evidence = {"warnings": [{"identifier": "switch.switch_test_13_red_07", "kind": "Registry"}]}
        with patch("hasset.group_impact.observed_identifier_evidence", return_value=evidence):
            review, stage = self.stage(batch())
            self.assertEqual(review["observation_advisories"], [("switch.switch_test_13_red_07", "Registry")])
            self.assertEqual([warning["code"] for warning in review["warnings"]], ["observation.claim"])
            self.assertEqual(commit_stage(self.path, stage, lambda: None)["created_count"], 14)

    def test_contradictory_edit_after_review_rejects_confirm(self):
        _, stage = self.stage(batch())
        with connect(self.path, write=True) as db:
            db.execute(
                "INSERT INTO manufacturers (id,code,display_name,model_number_min,model_number_max) VALUES(?,?,?,?,?)",
                ("22dd927e-dd49-4eba-bcc8-2a3676e891e1", "test", "Concurrent Manufacturer", 1, 50),
            )
        with self.assertRaises(ImportPreviewChanged):
            commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM physical_assets").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM excel_imports").fetchone()[0], 0)
