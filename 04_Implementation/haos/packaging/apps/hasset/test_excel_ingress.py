
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from hasset.database import connect, initialize
from hasset.excel_format import CATALOGUE_HEADERS
from hasset.excel_workbooks import read_catalogue, write_catalogue
from ingress_test_client import create_app

from test_excel_import import batch


_HEADERS = {"X-Remote-User-ID": "synthetic", "X-Ingress-Path": "/api/hassio_ingress/synthetic", "Origin": "https://localhost"}
_OPTIONS = {
    "base_url": "https://localhost", "headers": _HEADERS,
    "environ_overrides": {"REMOTE_ADDR": "172.30.32.2"},
}
_PAGE = "/settings/excel"


class ExcelIngressTests(unittest.TestCase):
    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.path = Path(storage.name) / "test.sqlite3"
        initialize(self.path)
        self.app = create_app(
            {"architecture": "amd64", "version": "0.9.0-beta.1", "input_digest": "a" * 64},
            database_path=self.path,
        )

    def token(self, client):
        response = client.get(_PAGE, **_OPTIONS)
        return re.search(rb'name="_csrf" value="([^"]+)"', response.data)[1].decode()

    @staticmethod
    def stage(response):
        return re.search(rb'name="stage" value="([^"]+)"', response.data)[1].decode()

    @staticmethod
    def file():
        sheets = {}
        for item in batch():
            sheets.setdefault(item.worksheet, []).append(tuple(item.values[key] for key in CATALOGUE_HEADERS[item.worksheet]))
        with write_catalogue(sheets) as stream:
            return stream.read()

    def upload(self, client, token, *, content=None, **options):
        if content is None:
            content = self.file()
        response = client.post(
            _PAGE + "/upload", data={"_csrf": token, "workbook": (BytesIO(content), "Fixture.xlsx")},
            **(_OPTIONS | options),
        )
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        return response

    def test_upload_review_confirm_and_idempotent_receipt_require_bound_session(self):
        original = self.app.test_client()
        token = self.token(original)
        uploaded = self.upload(original, token)
        self.assertEqual(uploaded.status_code, 303, uploaded.data)
        review = original.get(_PAGE, **_OPTIONS)
        self.assertIn(b"switch_test_13_red_08", review.data)
        stage_id = self.stage(review)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM models").fetchone()[0], 0)
        other = self.app.test_client()
        other_token = self.token(other)
        stolen = other.post(_PAGE + "/confirm", data={"stage": stage_id, "_csrf": other_token}, **_OPTIONS)
        self.assertEqual(stolen.status_code, 409)
        for _ in range(2):
            confirmed = original.post(_PAGE + "/confirm", data={"stage": stage_id, "_csrf": token}, **_OPTIONS)
            self.assertEqual(confirmed.status_code, 303, confirmed.data)
        summary = original.get(_PAGE, **_OPTIONS)
        self.assertIn(b"Import committed", summary.data)
        self.assertIn(b"Fixture.xlsx", summary.data)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM excel_imports").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM group_memberships").fetchone()[0], 1)

    def test_invalid_upload_diagnostics_cancel_and_origin_rejection(self):
        client = self.app.test_client()
        token = self.token(client)
        wrong_origin = _HEADERS | {"Origin": "https://outside.invalid"}
        self.assertEqual(self.upload(client, token, headers=wrong_origin).status_code, 403)
        self.assertEqual(self.upload(client, "wrong").status_code, 403)
        self.assertEqual(self.upload(client, token, content=b"not a workbook").status_code, 303)
        review = client.get(_PAGE, **_OPTIONS)
        stage = self.stage(review)
        self.assertIn(b"supported literal Excel workbook", review.data)
        fields = {"stage": stage, "_csrf": token}
        with client.post(_PAGE + "/diagnostics", data=fields, **_OPTIONS) as report:
            self.assertEqual(report.status_code, 200)
            self.assertIn("attachment", report.headers["Content-Disposition"])
            self.assertIn("metadata.purpose", [entry.code for entry in read_catalogue(BytesIO(report.data))[1]])
        self.assertEqual(client.post(_PAGE + "/confirm", data=fields, **_OPTIONS).status_code, 422)
        self.assertEqual(client.post(_PAGE + "/cancel", data=fields, **_OPTIONS).status_code, 303)
        self.assertEqual(client.post(_PAGE + "/confirm", data=fields, **_OPTIONS).status_code, 409)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM excel_imports").fetchone()[0], 0)
