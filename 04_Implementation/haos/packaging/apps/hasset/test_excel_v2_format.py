"""Literal Catalogue v2 workbook layout and admission tests."""

from contextlib import closing
from io import BytesIO
from unittest import TestCase

from openpyxl import Workbook, load_workbook

from hasset.catalogue import ValidationError
from hasset.excel_commands import parse_commands, parse_reference
from hasset.excel_format import CATALOGUE_V2_HEADERS, GENERATED_EXPECTED_ENTITIES, CatalogueRow, WorkbookError
from hasset.excel_workbooks import read_catalogue, write_catalogue


def workbook(version="2", purpose="Catalogue", sheets=None):
    book = Workbook()
    information = book.active
    information.title = "Workbook Information"
    information.append(["Key", "Value"])
    information.append(["Purpose", purpose])
    information.append(["Format Version", version])
    for name, rows in (sheets or {}).items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    stream = BytesIO()
    book.save(stream)
    stream.seek(0)
    return stream


class CatalogueV2FormatTests(TestCase):
    def test_all_sheets_and_read_only_rows_round_trip(self):
        with write_catalogue({
            GENERATED_EXPECTED_ENTITIES: [("Entity", None, None, None, None, "sensor.demo", "held", "Review")],
        }, version="2") as stream:
            with closing(load_workbook(stream, read_only=True)) as book:
                self.assertEqual(book.sheetnames, list(CATALOGUE_V2_HEADERS))
                self.assertEqual(tuple(cell.value for cell in book["Physical Assets"][1]),
                                 CATALOGUE_V2_HEADERS["Physical Assets"])
                self.assertEqual(book[GENERATED_EXPECTED_ENTITIES]["F2"].value, "sensor.demo")
            stream.seek(0)
            self.assertEqual(read_catalogue(stream, version="2"), ([], []))

    def test_metadata_refuses_unknown_versions_other_profiles_and_nontext(self):
        for version, purpose, code in (
            ("1", "Catalogue", "metadata.version"), ("3", "Catalogue", "metadata.version"),
            (2, "Catalogue", "metadata.entry"), ("2", "Analysis", "metadata.purpose"),
        ):
            with self.subTest(version=version, purpose=purpose):
                commands, diagnostics = read_catalogue(workbook(version, purpose), version="2")
                self.assertEqual(commands, [])
                self.assertIn(code, {item.code for item in diagnostics})
        self.assertEqual(read_catalogue(workbook(), version="2"), ([], []))
        self.assertIn("metadata.version", {item.code for item in read_catalogue(workbook())[1]})

    def test_reordered_headers_and_blank_operations(self):
        headers = tuple(reversed(CATALOGUE_V2_HEADERS["Model Integrations"]))
        source = workbook(sheets={"Model Integrations": [headers, ["@alpha", "@model", "Add"],
                                                         ["@beta", "@model", None]]})
        commands, diagnostics = read_catalogue(source, version="2")
        self.assertEqual(diagnostics, [])
        self.assertEqual([row.values for row in commands], [
            {"Operation": "Add", "Model": "@model", "Intended Integration": "@alpha"},
        ])
        source = workbook(sheets={"Model Integrations": [], "Identity Transitions": [
            CATALOGUE_V2_HEADERS["Identity Transitions"],
        ]})
        self.assertEqual(read_catalogue(source, version="2"), ([], []))

    def test_unknown_sheet_duplicate_header_and_read_only_formula_are_refused(self):
        source = workbook(sheets={"Locations": [], "Model Integrations": [
            ("Operation", "Operation", "Intended Integration"),
        ]})
        commands, diagnostics = read_catalogue(source, version="2")
        self.assertEqual(commands, [])
        self.assertEqual({item.code for item in diagnostics}, {"sheet.unknown", "sheet.headers"})
        source = workbook(sheets={GENERATED_EXPECTED_ENTITIES: [
            CATALOGUE_V2_HEADERS[GENERATED_EXPECTED_ENTITIES], ["=1+1"],
        ]})
        with self.assertRaises(WorkbookError) as failure:
            read_catalogue(source, version="2")
        self.assertEqual(failure.exception.diagnostic.code, "workbook.formula")

    def test_typed_target_refs_and_explicit_relation_and_survivor_commands(self):
        identity = "00000000-0000-0000-0000-000000000001"
        concurrent = "entity(@asset,@definition,@integration)"
        reference = parse_reference("entity", concurrent, version="2")
        self.assertEqual([operand.kind for operand in reference.target], ["asset", "definition", "integration"])
        self.assertEqual(parse_reference("integration", f"uuid:{identity}", version="2").target, identity)
        with self.assertRaises(ValidationError):
            parse_reference("entity", concurrent)
        rows = [
            CatalogueRow("Model Integrations", 2, {
                "Operation": "Remove", "Model": f"uuid:{identity}", "Intended Integration": "code:alpha",
            }),
            CatalogueRow("Identity Transitions", 2, {
                "Operation": "Retain", "Asset": "@asset", "Definition": "@definition",
                "Expected Entity UUID": identity, "Target Integration": "@integration", "Reason": "Confirmed survivor",
            }),
        ]
        commands, diagnostics = parse_commands(rows, version="2")
        self.assertEqual(diagnostics, [])
        self.assertEqual([item.operation for item in commands], ["Remove", "Retain"])
        self.assertEqual(commands[0].fields["Model"].kind, "model")
        self.assertEqual(commands[1].fields["Expected Entity UUID"], identity)
