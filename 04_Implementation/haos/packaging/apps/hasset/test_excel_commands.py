
import sqlite3
import unittest

from hasset.catalogue import ValidationError
from hasset.excel_allocations import AssetAllocation, plan_allocations
from hasset.excel_commands import Reference, parse_commands, parse_reference
from hasset.excel_format import CATALOGUE_HEADERS, CatalogueRow
from hasset.excel_identities import IdentityResolver


def row(sheet, number, **values):
    return CatalogueRow(sheet, number, dict.fromkeys(CATALOGUE_HEADERS[sheet]) | values)


class ExcelCommandTests(unittest.TestCase):
    def test_reference_types_and_nested_keys(self):
        ref = parse_reference("entity", "entity(@demoAsset,definition(model(code:example,-7),code:light,~))")
        asset, definition = ref.target
        self.assertEqual(asset, Reference("asset", "local", "demoAsset"))
        model, domain, suffix = definition.target
        self.assertEqual(model.target, (Reference("manufacturer", "code", "example"), -7))
        self.assertEqual(domain, Reference("domain", "code", "light"))
        self.assertEqual(suffix, "")
        for bad in (
            "entity(@demoAsset,definition(model(code:example,-7),code:light,~),extra)",
            "entity(@demoAsset, definition(@demoModel,code:light,~))",
            "entity(code:nope,@demoDefinition)", "entity(@bad,asset(@demoModel,1))",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                parse_reference("entity", bad)

    def test_patch_preserves_blank_and_decodes_nullable_clear_once(self):
        source = row("Physical Assets", 2, **{
            "Operation": "Update", "UUID": "e87f5d12-83e5-49bd-b324-64519dbbfaa2",
            "Display Name": "##CLEAR", "Serial Number": "#CLEAR", "Generated Identifier": "ignored",
        })
        commands, diagnostics = parse_commands([source])
        self.assertEqual(diagnostics, [])
        self.assertEqual(commands[0].fields, {"Display Name": "#CLEAR"})
        self.assertEqual(commands[0].clear, {"Serial Number"})

    def test_lifecycle_and_reference_validation_identify_physical_columns(self):
        invalid = row("Physical Assets", 4, **{
            "Operation": "Retire", "UUID": "foreign", "Sequence": "1",
        })
        commands, diagnostics = parse_commands([invalid])
        self.assertEqual(commands, [])
        self.assertEqual([(entry.row, entry.field) for entry in diagnostics], [(4, "UUID"), (4, "Sequence")])

    def test_existing_code_reference_keeps_baseline_identity_and_local_key_is_stable(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE manufacturers (id TEXT PRIMARY KEY, code TEXT, revision INTEGER)")
        identity = "e87f5d12-83e5-49bd-b324-64519dbbfaa2"
        db.execute("INSERT INTO manufacturers VALUES (?, 'prior', 2)", (identity,))
        commands, diagnostics = parse_commands([
            row("Manufacturers", 3, **{"Operation": "Update", "UUID": identity, "Code": "next"}),
            row("Manufacturers", 4, **{
                "Operation": "Create", "Code": "other", "Display Name": "Other",
                "Model Number Min": "100", "Model Number Max": "200", "Workbook Reference": "otherMaker",
            }),
        ])
        self.assertEqual(diagnostics, [])
        stage_id = "7b7aad3f-ea9e-443c-a26c-80f4620074a3"
        resolver = IdentityResolver(db, commands, stage_id)
        bound, diagnostics = resolver.bind(commands)
        self.assertEqual(diagnostics, [])
        self.assertEqual(resolver.resolve(parse_reference("manufacturer", "code:prior")), identity)
        self.assertEqual(resolver.resolve(parse_reference("manufacturer", "@otherMaker")), bound[1].identity)
        next_resolver = IdentityResolver(db, list(reversed(commands)), stage_id)
        self.assertEqual(next_resolver.resolve(parse_reference("manufacturer", "@otherMaker")), bound[1].identity)
        self.assertTrue(any(operand[-1] and operand[-1]["revision"] == 2 for operand in resolver.read_set()))

    def test_exact_claims_precede_stable_auto_order_without_consuming_sequences(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE physical_asset_sequence_allocations (model_id TEXT, sequence INTEGER, asset_id TEXT)")
        db.execute("INSERT INTO physical_asset_sequence_allocations VALUES ('model', 7, 'prior')")

        def claim(number, name, requested=None, key=None):
            source = row("Physical Assets", number, **{
                "Operation": "Create", "Model": "@demoModel", "Display Name": name,
                "Sequence": str(requested) if requested is not None else None, "Workbook Reference": key,
            })
            commands, diagnostics = parse_commands([source])
            self.assertEqual(diagnostics, [])
            return AssetAllocation(commands[0], "model", requested)

        claims = [claim(2, "Zulu"), claim(3, "Alpha"), claim(4, "Example", 12), claim(5, "Example", key="first")]
        first = plan_allocations(db, claims)
        self.assertEqual(first, plan_allocations(db, reversed(claims)))
        proposed, dependencies, errors = first
        self.assertEqual(proposed, {2: 15, 3: 14, 4: 12, 5: 13})
        self.assertEqual(dependencies, [("high_water", "model", 7), ("explicit", "model", 12, None)])
        self.assertEqual(errors, [])
        self.assertEqual(db.execute("SELECT sequence FROM physical_asset_sequence_allocations").fetchall(), [(7,)])

        _, _, errors = plan_allocations(db, [claim(2, "Same"), claim(3, " Same "), claim(4, "Prior", 7)])
        self.assertEqual([error.code for error in errors], ["sequence.tie", "sequence.tie", "sequence.reserved"])
