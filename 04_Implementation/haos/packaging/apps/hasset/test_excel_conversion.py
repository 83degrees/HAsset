"""Synthetic v1 conversion and isolation checks."""

from contextlib import closing
from unittest import TestCase
from uuid import uuid4

from openpyxl import load_workbook

from hasset.excel_conversion import conversion_candidate, conversion_report, review_conversion
from hasset.excel_format import CATALOGUE_HEADERS
from hasset.excel_workbooks import read_catalogue
from test_excel_v2_format import workbook
import test_ha_discovery


class LegacyConversionTests(TestCase):
    def setUp(self):
        self.fixture = test_ha_discovery.DiscoveryTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.reconciliation_entity()
        self.asset = self.fixture.fixture.rows()[0]["asset_id"]
        self.path = self.fixture.path

    def convert(self, source):
        before = self.path.read_bytes()
        result = review_conversion(self.path, str(uuid4()), source)
        self.assertEqual(self.path.read_bytes(), before)
        return result

    def asset_workbook(self, fields):
        headers = CATALOGUE_HEADERS["Physical Assets"]
        return workbook("1", sheets={"Physical Assets": [headers, [fields.get(field) for field in headers]]})

    def test_inactive_export_preserves_identity_and_reports_removed_location(self):
        result = self.convert(self.asset_workbook({"UUID": self.asset, "Location": "Synthetic storage"}))
        self.assertEqual(result["diagnostics"], [])
        self.assertTrue(result["acknowledge"])
        self.assertEqual(result["conversion"][0][3:6], ("location_removed", "asset", self.asset))
        with conversion_report(result) as report, closing(load_workbook(report, read_only=True)) as book:
            self.assertEqual(book.sheetnames, ["Workbook Information", "Diagnostics", "Conversion Review"])
            self.assertEqual(book["Workbook Information"]["B2"].value, "2")
        with conversion_candidate(result) as candidate:
            self.assertEqual(read_catalogue(candidate, version="2"), ([], []))

    def test_notes_survives_but_location_only_update_becomes_inactive(self):
        base = {"UUID": self.asset, "Operation": "Update", "Location": "#CLEAR"}
        result = self.convert(self.asset_workbook(dict(base, Notes="Synthetic notes")))
        self.assertEqual(result["diagnostics"], [])
        with conversion_candidate(result) as candidate:
            rows, diagnostics = read_catalogue(candidate, version="2")
            self.assertEqual(diagnostics, [])
            self.assertEqual(rows[0].values["Notes"], "Synthetic notes")
            self.assertNotIn("Location", rows[0].values)
        result = self.convert(self.asset_workbook(base))
        with conversion_candidate(result) as candidate:
            self.assertEqual(read_catalogue(candidate, version="2"), ([], []))

    def test_foreign_or_wrong_format_cannot_supply_a_candidate(self):
        result = self.convert(self.asset_workbook({"UUID": str(uuid4()), "Location": "Synthetic storage"}))
        self.assertIsNone(result["candidate"])
        self.assertIn("conversion.uuid", {item["code"] for item in result["diagnostics"]})
        result = self.convert(workbook("2", purpose="Analysis"))
        self.assertIsNone(result["candidate"])
        self.assertIn("metadata.purpose", {item["code"] for item in result["diagnostics"]})
