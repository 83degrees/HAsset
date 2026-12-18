
from contextlib import closing
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from ha_registry_fixture import TaggedRegistry
from hasset.database import connect, initialize
from hasset.excel_analysis import export_analysis
from hasset.excel_catalogue_export import export_catalogue
from hasset.excel_workbooks import read_catalogue
from hasset.ha_projection import collect_consistent
from hasset.ha_refresh import begin_refresh, publish_refresh
from ingress_test_client import create_app


def named_rows(workbook, sheet):
    headings, *rows = workbook[sheet].values
    return [dict(zip(headings, row, strict=True)) for row in rows if any(value is not None for value in row)]


class ExcelExportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "hasset.sqlite3"
        initialize(self.path)

    def test_catalogue_is_editable_snapshot_without_observations(self):
        with connect(self.path, write=True) as db:
            db.execute(
                "INSERT INTO manufacturers (id,code,display_name,description,model_number_min,model_number_max) "
                "VALUES (?,?,?,?,?,?)",
                ("e87f5d12-83e5-49bd-b324-64519dbbfaa2", "001", "=literal", "#CLEAR", -500, 500),
            )
        with export_catalogue(self.path) as stream:
            with closing(load_workbook(stream, read_only=True)) as wb:
                self.assertNotIn("Observed Integrations", wb.sheetnames)
                row, = named_rows(wb, "Manufacturers")
                self.assertEqual(row, {
                    "Operation": None, "UUID": "e87f5d12-83e5-49bd-b324-64519dbbfaa2", "Workbook Reference": None,
                    "Code": "001", "Display Name": "=literal", "Description": "##CLEAR",
                    "Model Number Min": "-500", "Model Number Max": "500",
                })
            self.assertEqual(read_catalogue(stream), ([], []))

    def test_analysis_reuses_current_projection_and_integration_keys(self):
        core = TaggedRegistry("2026.12.0")
        attempt = begin_refresh(self.path)
        self.assertTrue(publish_refresh(attempt, collect_consistent(core), core.version, self.path))
        with connect(self.path, write=True) as db:
            db.execute(
                "INSERT INTO manufacturers (id,code,display_name,description,model_number_min,model_number_max) "
                "VALUES (?,?,?,?,?,?)",
                ("e87f5d12-83e5-49bd-b324-64519dbbfaa2", "001", "=literal", "#CLEAR", -500, 500),
            )
        with patch("hasset.ha_client.CoreReads.read", side_effect=AssertionError("unexpected HA read")):
            with export_analysis(self.path, "0.9.0-beta.1") as stream:
                with closing(load_workbook(stream, read_only=True)) as wb:
                    integrations = {
                        (row["Epoch"], row["Integration Record ID"]): row for row in named_rows(wb, "Observed Integrations")
                    }
                    self.assertTrue(integrations)
                    for sheet in ("Observed Devices", "Observed Entities"):
                        rows = named_rows(wb, sheet)
                        self.assertTrue(rows)
                        for row in rows:
                            if row["Integration Record ID"]:
                                self.assertIn((row["Epoch"], row["Integration Record ID"]), integrations)
                            else:
                                self.assertNotEqual(row["Scope"], "In scope")
                    self.assertEqual(named_rows(wb, "Manufacturers")[0]["Description"], "#CLEAR")
                    self.assertNotIn("Operation", named_rows(wb, "Manufacturers")[0])

    def test_downloads_require_ingress_csrf_and_origin_and_are_private(self):
        identity = {"version": "0.9.0-beta.1", "architecture": "amd64", "input_digest": "a" * 64}
        app = create_app(identity, database_path=self.path)
        with app.test_client() as client:
            path = "/settings/excel"
            self.assertEqual(client.get(path).status_code, 403)
            headers = {"X-Remote-User-ID": "synthetic", "X-Ingress-Path": "/api/hassio_ingress/synthetic"}
            peer = {"REMOTE_ADDR": "172.30.32.2"}
            origin = "https://localhost"
            options = dict(headers=headers, environ_overrides=peer, base_url=origin)
            original = client.get(path, **options)
            token = re.search(rb'name="_csrf" value="([^"]+)"', original.data)[1].decode()
            endpoint = path + "/catalogue"
            self.assertEqual(client.post(endpoint, **options).status_code, 403)
            wrong_origin = {**options, "headers": {**headers, "Origin": "https://other.invalid"}}
            self.assertEqual(client.post(endpoint, data={"_csrf": token}, **wrong_origin).status_code, 403)
            valid_origin = {**options, "headers": {**headers, "Origin": origin}}
            with client.post(endpoint, data={"_csrf": token}, **valid_origin) as download:
                self.assertEqual(download.status_code, 200)
                self.assertIn("attachment", download.headers["Content-Disposition"])
                self.assertEqual(download.headers["Cache-Control"], "no-store")
                self.assertEqual(read_catalogue(BytesIO(download.data)), ([], []))
