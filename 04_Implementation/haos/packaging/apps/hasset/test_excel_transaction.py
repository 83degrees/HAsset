
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from hasset.database import connect, initialize
from hasset.excel_transaction import ImportCounts, ImportPreviewChanged, confirm_import, fingerprint


class ExcelTransactionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "hasset.sqlite3"
        initialize(self.path)
        self.arguments = {
            "stage_id": "e87f5d12-83e5-49bd-b324-64519dbbfaa2",
            "filename": "..\\private/cata\0logue.xlsx",
            "reviewed_fingerprint": fingerprint({"code": "sensor"}, (), (), ()),
            "ensure_available": Mock(),
        }
        self.staged = (("code", "sensor"),)
        self.replan = Mock(return_value=(self.staged, self.arguments["reviewed_fingerprint"]))

    def apply(self, db, plan):
        self.assertIs(plan, self.staged)
        self.assertTrue(db.in_transaction)
        db.execute(
            "INSERT INTO domains (id,code,display_name) VALUES (?,?,?)",
            ("16710d49-40ba-4ecf-903b-dee73710b3fb", "sensor", "Sensor"),
        )
        return ImportCounts(created=1)

    def test_concurrent_bound_confirmation_returns_one_receipt(self):
        def confirm():
            return confirm_import(self.path, **self.arguments, replan=self.replan, apply=self.apply)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(lambda _: confirm(), range(2)))
        self.assertEqual(first, second)
        self.assertEqual(first["filename"], "catalogue.xlsx")
        self.assertEqual(first["created_count"], 1)
        self.assertEqual(self.replan.call_count, 1)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM domains").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM excel_imports").fetchone()[0], 1)

    def test_stale_material_read_set_returns_no_writes(self):
        replanned = fingerprint({"code": "sensor"}, (), (("domain", "sensor", "occupied"),), ())
        self.replan.return_value = self.staged, replanned
        with self.assertRaises(ImportPreviewChanged):
            confirm_import(self.path, **self.arguments, replan=self.replan, apply=self.apply)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM domains").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM excel_imports").fetchone()[0], 0)

    def test_failure_after_domain_write_rolls_back_receipt_and_catalogue(self):
        with patch("hasset.excel_transaction.revalidate_acceptances", side_effect=RuntimeError("injected")):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                confirm_import(self.path, **self.arguments, replan=self.replan, apply=self.apply)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM domains").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM excel_imports").fetchone()[0], 0)
