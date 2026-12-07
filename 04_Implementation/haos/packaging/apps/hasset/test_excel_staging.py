
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hasset.excel_staging import ExcelStageStore, StageCapacity, StageUnavailable, session_binding


class ExcelStageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.now = 1000.0
        self.root = Path(temporary.name) / "stages"
        self.store = ExcelStageStore(self.root, clock=lambda: self.now)

    def create(self, binding, deadline=2000):
        with self.store.reserve_parser(binding, deadline) as stage:
            self.store.save(stage, {"command": {"name": "synthetic"}})
        return stage.identity

    def test_app_session_and_parser_limits_before_admission(self):
        with self.store.reserve_parser("in-progress", 2000):
            with self.assertRaises(StageCapacity), self.store.reserve_parser("second", 2000):
                self.fail("A second parser was admitted")
        first = self.create("one")
        for binding in ("two", "three", "four"):
            self.create(binding)
        with self.assertRaises(StageCapacity):
            self.create("five")
        self.store.cancel(first, "one")
        with self.assertRaises(StageCapacity):
            self.create("two")
        self.create("five")

    def test_binding_expiry_receipt_and_restart_cleanup(self):
        first = session_binding(b"secret", "user", "first")
        second = session_binding(b"secret", "user", "second")
        identity = self.create(first, deadline=1020)
        with self.assertRaises(StageUnavailable), self.store.bound(identity, second):
            self.fail("Another session read the stage")
        with self.store.bound(identity, first) as stage:
            self.assertTrue(stage.data)
            self.store.retain_receipt(stage)
        self.assertNotIn(b"synthetic", (self.root / f"{identity}.json").read_bytes())
        with self.store.bound(identity, first) as stage:
            self.assertEqual(stage.receipt_id, identity)
        self.now = 1020
        with self.assertRaises(StageUnavailable), self.store.bound(identity, first):
            self.fail("An expired stage was readable")
        self.assertFalse(list(self.root.iterdir()))
        self.create(second)
        ExcelStageStore(self.root)
        self.assertFalse(list(self.root.iterdir()))

    def test_oversized_stage_is_not_left_on_disk(self):
        with patch("hasset.excel_staging._MAX_STAGE_BYTES", 80), self.assertRaises(StageCapacity):
            self.create("synthetic")
        self.assertFalse(list(self.root.iterdir()))
