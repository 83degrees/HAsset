from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from hasset.database import SCHEMA_VERSION, DatabaseError, connect, initialize
from hasset.observation_continuity import ContinuityPreviewChanged, declare_break, preview_break


class ObservationSchemaTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "hasset.sqlite3"

    def test_populated_schema_six_survives_migration_and_failed_commit(self):
        with patch("hasset.database._migrate_six_to_seven", side_effect=DatabaseError("schema six fixture")):
            with self.assertRaisesRegex(DatabaseError, "schema six fixture"):
                initialize(self.database)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                """INSERT INTO manufacturers
                   (id,code,display_name,model_number_min,model_number_max)
                   VALUES (?,?,?,?,?)""",
                (str(uuid4()), "synthetic", "Synthetic manufacturer", 1, 9),
            )
            marker = db.execute("SELECT * FROM app_metadata").fetchall()
            manufacturer = db.execute("SELECT * FROM manufacturers").fetchall()

        original = sqlite3.connect
        failure_conditions = (
            (sqlite3.SQLITE_PRAGMA, "user_version", "7", "schema 7 verification"),
            (sqlite3.SQLITE_TRANSACTION, "COMMIT", None, "migration source verification"),
        )
        for operation, first, second, message in failure_conditions:
            def guarded_connect(*args, **kwargs):
                db = original(*args, **kwargs)
                db.set_authorizer(lambda action, a, b, *_: (
                    sqlite3.SQLITE_DENY if (action, a, b) == (operation, first, second)
                    else sqlite3.SQLITE_OK
                ))
                return db

            with self.subTest(message=message):
                before = self.database.read_bytes()
                with patch("hasset.database.sqlite3.connect", side_effect=guarded_connect):
                    with self.assertRaisesRegex(DatabaseError, message):
                        initialize(self.database)
                self.assertEqual(self.database.read_bytes(), before)
                with closing(original(self.database)) as db:
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (6,))

        self.assertEqual(initialize(self.database), SCHEMA_VERSION)
        self.assertEqual(initialize(self.database), SCHEMA_VERSION)
        with closing(original(self.database)) as db:
            self.assertEqual(db.execute("SELECT * FROM app_metadata").fetchall(), marker)
            self.assertEqual(db.execute("SELECT * FROM manufacturers").fetchall(), manufacturer)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            empty = db.execute(
                """SELECT name FROM sqlite_schema WHERE type='table' AND name GLOB 'ha_*'
                   AND name<>'ha_refresh_control'"""
            )
            for table, in empty:
                self.assertEqual(db.execute(f'SELECT count(*) FROM "{table}"').fetchone(), (0,))

    def test_schema_eight_retry_preserves_populated_schema_seven(self):
        original = sqlite3.connect

        def deny_version_eight(*args, **kwargs):
            db = original(*args, **kwargs)
            db.set_authorizer(lambda action, first, second, *_: (
                sqlite3.SQLITE_DENY if (action, first, second) == (sqlite3.SQLITE_PRAGMA, "user_version", "8")
                else sqlite3.SQLITE_OK
            ))
            return db

        with patch("hasset.database.sqlite3.connect", side_effect=deny_version_eight):
            with self.assertRaisesRegex(DatabaseError, "schema 8 verification"):
                initialize(self.database)

        with closing(original(self.database)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute(
                """INSERT INTO manufacturers
                   (id,code,display_name,model_number_min,model_number_max) VALUES (?,?,?,?,?)""",
                (str(uuid4()), "synthetic", "Synthetic manufacturer", 1, 9),
            )
            attempt = str(uuid4())
            db.execute(
                "INSERT INTO ha_refresh_attempts (id,epoch,fence,started_at) VALUES (?,1,?,?)",
                (attempt, str(uuid4()), "2026-12-06T12:00:00+00:00"),
            )
            fence = db.execute("SELECT fence FROM ha_refresh_attempts WHERE id=?", (attempt,)).fetchone()[0]
            db.execute("UPDATE ha_refresh_control SET in_flight_attempt_id=?,fence=?", (attempt, fence))
            tables = [row[0] for row in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
            )]
            expected = {table: db.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall() for table in tables}

        before = self.database.read_bytes()
        with patch("hasset.database.sqlite3.connect", side_effect=deny_version_eight):
            with self.assertRaisesRegex(DatabaseError, "schema 8 verification"):
                initialize(self.database)
        self.assertEqual(self.database.read_bytes(), before)

        self.assertEqual(initialize(self.database), SCHEMA_VERSION)
        self.assertEqual(initialize(self.database), SCHEMA_VERSION)
        with closing(original(self.database)) as db:
            for table, rows in expected.items():
                with self.subTest(table=table):
                    self.assertEqual(db.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall(), rows)
            self.assertEqual(db.execute("SELECT * FROM reconciliation_acceptances").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_declaration_fences_attempt_and_reused_key_gets_new_identity(self):
        initialize(self.database)
        timestamp = "2026-12-06T12:00:00+00:00"
        old_observation, new_observation, in_flight, fence = (str(uuid4()) for _ in range(4))

        def publish_integration(db, epoch, observation):
            attempt, generation = str(uuid4()), str(uuid4())
            db.execute(
                """INSERT INTO ha_refresh_attempts
                   (id,epoch,fence,started_at,finished_at,core_version,result)
                   VALUES (?,?,?,?,?,?,'success')""",
                (attempt, epoch, str(uuid4()), timestamp, timestamp, "2026.12.0"),
            )
            db.execute(
                """INSERT INTO ha_generations VALUES (?,?,?,?,?,'{}','{}')""",
                (generation, epoch, attempt, timestamp, timestamp),
            )
            db.execute(
                """INSERT INTO ha_integrations VALUES (?,?,?,?,?,'Synthetic test',1)""",
                (observation, epoch, "synthetic", generation, generation),
            )
            db.execute(
                """UPDATE ha_refresh_control
                   SET current_generation_id=?,last_terminal_attempt_id=?,
                       observation_revision=observation_revision+1,continuity='current'""",
                (generation, attempt),
            )
            return generation

        with connect(self.database, write=True) as db:
            old_generation = publish_integration(db, 1, old_observation)
        old_preview = preview_break(self.database)
        with connect(self.database, write=True) as db:
            db.execute(
                """INSERT INTO ha_refresh_attempts (id,epoch,fence,started_at)
                   VALUES (?,1,?,?)""",
                (in_flight, fence, timestamp),
            )
            db.execute(
                "UPDATE ha_refresh_control SET in_flight_attempt_id=?,fence=?",
                (in_flight, fence),
            )
        with self.assertRaises(ContinuityPreviewChanged):
            declare_break(old_preview, declared_by="synthetic-user", path=self.database)
        self.assertEqual(declare_break(
            preview_break(self.database), declared_by="synthetic-user", path=self.database
        ), 2)

        self.assertEqual(initialize(self.database), SCHEMA_VERSION)
        with connect(self.database, write=True) as db:
            control = db.execute(
                "SELECT epoch,current_generation_id,in_flight_attempt_id,fence,continuity "
                "FROM ha_refresh_control"
            ).fetchone()
            self.assertEqual(tuple(control), (2, None, None, None, "break_declared"))
            terminal = db.execute(
                "SELECT result,failure_code FROM ha_refresh_attempts WHERE id=?",
                (in_flight,),
            ).fetchone()
            self.assertEqual(tuple(terminal), ("abandoned", "continuity_break"))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE ha_refresh_control SET current_generation_id=?", (old_generation,))
            new_generation = publish_integration(db, 2, new_observation)
            observations = db.execute(
                "SELECT epoch,id,last_generation_id FROM ha_integrations ORDER BY epoch"
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in observations],
                [(1, old_observation, old_generation), (2, new_observation, new_generation)],
            )
            self.assertEqual(db.execute("SELECT declared_by FROM ha_identity_epochs").fetchone()[0],
                             "synthetic-user")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE ha_identity_epochs SET declared_at='changed'")
