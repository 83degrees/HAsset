from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hasset.database import SCHEMA_VERSION, DatabaseError, connect, initialize, read_initialized_at


class ExcelReceiptSchemaTests(unittest.TestCase):
    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.path = Path(storage.name) / "hasset.sqlite3"

    def test_populated_schema_eight_survives_failed_migration_and_retry(self):
        open_connection = sqlite3.connect

        def deny_version_nine(*args, **kwargs):
            db = open_connection(*args, **kwargs)
            db.set_authorizer(lambda action, first, second, *_: (
                sqlite3.SQLITE_DENY
                if (action, first, second) == (sqlite3.SQLITE_PRAGMA, "user_version", "9")
                else sqlite3.SQLITE_OK
            ))
            return db

        with patch("hasset.database.sqlite3.connect", side_effect=deny_version_nine):
            with self.assertRaisesRegex(DatabaseError, "schema 9 verification"):
                initialize(self.path)
        marker = read_initialized_at(self.path)
        with closing(open_connection(self.path)) as db, db:
            db.execute(
                "INSERT INTO domains (id,code,display_name) VALUES (?,?,?)",
                ("bf68914d-c59a-44f5-b346-c5745f5ac81c", "sensor", "Sensor"),
            )

        before = self.path.read_bytes()
        with patch("hasset.database.sqlite3.connect", side_effect=deny_version_nine):
            with self.assertRaisesRegex(DatabaseError, "schema 9 verification"):
                initialize(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(initialize(self.path), SCHEMA_VERSION)
        self.assertEqual(initialize(self.path), SCHEMA_VERSION)
        self.assertEqual(read_initialized_at(self.path), marker)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT code FROM domains").fetchone()[0], "sensor")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM excel_imports").fetchone()[0], 0)

    def test_fresh_database_persists_only_bound_receipt_fields(self):
        self.assertEqual(initialize(self.path), SCHEMA_VERSION)
        receipt = (
            "7b7aad3f-ea9e-443c-a26c-80f4620074a3",
            "2026-12-07T13:00:00.999999+00:00",
            "catalogue.xlsx",
            1, 1, 0, 0, 0, 0, 0, 0,
        )
        insert = "INSERT INTO excel_imports VALUES (?,?,?,?,?,?,?,?,?,?,?)"
        with connect(self.path, write=True) as db:
            db.execute(insert, receipt)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, receipt)
            for filename in ("../private.xlsx", "private\\source.xlsx", "bad\nname.xlsx", "bad\0name.xlsx"):
                with self.subTest(filename=filename), self.assertRaises(sqlite3.IntegrityError):
                    db.execute(insert, ("7c7aad3f-ea9e-443c-a26c-80f4620074a3", receipt[1],
                                        filename, *receipt[3:]))
        self.assertEqual(initialize(self.path), SCHEMA_VERSION)
        with connect(self.path) as db:
            self.assertEqual([tuple(row) for row in db.execute("SELECT * FROM excel_imports")], [receipt])
