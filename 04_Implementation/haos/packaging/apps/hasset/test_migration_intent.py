"""Migration decisions remain staged and use stable source and review identities."""

from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from hasset.catalogue import ValidationError
from hasset.database import DatabaseError, connect, initialize, table_is_activated
from hasset.migration_activation import activate_catalogue, preview_activation
from hasset.migration_intent import latest_migration_intent, preview_migration_intent, save_migration_intent
from hasset.migration_review import prepare_migration, review_migration
import test_ha_discovery


class MigrationIntentTests(TestCase):
    def setUp(self):
        self.fixture = test_ha_discovery.DiscoveryTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.expectation, _ = self.fixture.reconciliation_entity()
        self.path = self.fixture.path
        source = review_migration(self.path)
        prepare_migration(self.path, command=str(uuid4()), source_digest=source["digest"], prepared_by="synthetic")
        row = source["expectations"][0]
        self.integration = str(uuid4())
        self.decision = {
            "integrations": [{"id": self.integration, "code": "alpha", "name": "Alpha", "domain": "lights"}],
            "models": [{"id": row["model_id"], "concurrent": False, "integrations": [self.integration],
                        "cells": [[row["definition_id"], self.integration]]}],
            "selections": [{"asset": row["asset_id"], "integrations": [self.integration]}],
        }
        self.row = row

    def preview(self, intent):
        command = str(uuid4())
        reason = "Synthetic migration decisions"
        result, digest = preview_migration_intent(self.path, command=command, reason=reason, intent=intent)
        return result, dict(command=command, reason=reason, intent=intent, digest=digest, reviewed_by="synthetic")

    def test_preserved_source_and_idempotent_review(self):
        before = review_migration(self.path)["tables"]
        result, proof = self.preview(self.decision)
        effects = result["effects"]
        self.assertEqual(effects["outstanding"], [])
        self.assertEqual(effects["inventory"][0]["disposition"], "mapped")
        self.assertEqual(effects["impacts"][0]["after"]["id"], self.expectation)
        self.assertIsNotNone(effects["impacts"][0]["association"])
        self.assertEqual(save_migration_intent(self.path, **proof), 1)
        self.assertEqual(save_migration_intent(self.path, **proof), 1)
        self.assertEqual(latest_migration_intent(self.path), self.decision)
        after = review_migration(self.path)["tables"]
        self.assertEqual({name: row for name, row in after.items() if name != "catalogue_migration_reviews"},
                         {name: row for name, row in before.items() if name != "catalogue_migration_reviews"})

    def test_retirement_is_explicit_and_unmapped_source_remains_visible(self):
        review, _ = self.preview({})
        self.assertEqual(review["effects"]["outstanding"], [self.expectation])
        review, proof = self.preview({"retirements": {self.expectation: "Synthetic retirement"}})
        self.assertEqual(review["effects"]["outstanding"], [])
        self.assertEqual(review["effects"]["inventory"][0]["retirement_reason"], "Synthetic retirement")
        self.assertEqual(save_migration_intent(self.path, **proof), 1)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM expected_entities WHERE id=?", (self.expectation,)).fetchone()[0],
                             "active")

    def test_stale_review_and_explicit_split_selection(self):
        _, stale = self.preview(self.decision)
        _, current = self.preview(self.decision)
        self.assertEqual(save_migration_intent(self.path, **current), 1)
        with self.assertRaisesRegex(ValidationError, "review changed"):
            save_migration_intent(self.path, **stale)
        self.decision["models"][0]["concurrent"] = True
        with self.assertRaisesRegex(ValidationError, "Select a valid representation"):
            self.preview(self.decision)
        self.decision["survivors"] = [{
            "asset": self.row["asset_id"], "definition": self.row["definition_id"],
            "entity": self.expectation, "integration": self.integration,
        }]
        review, proof = self.preview(self.decision)
        self.assertEqual(review["effects"]["impacts"][0]["after"]["id"], self.expectation)
        self.assertTrue(review["effects"]["impacts"][0]["after"]["concurrent"])
        self.assertEqual(save_migration_intent(self.path, **proof), 2)

    def test_concurrent_activation_failure_retry_and_relationship_continuity(self):
        secondary = str(uuid4())
        self.decision["integrations"].append({
            "id": secondary, "code": "beta", "name": "Beta", "domain": "bridge",
        })
        model = self.decision["models"][0]
        model["concurrent"] = True
        model["integrations"].append(secondary)
        model["cells"].append([self.row["definition_id"], secondary])
        self.decision["selections"][0]["integrations"].append(secondary)
        self.decision["survivors"] = [{
            "asset": self.row["asset_id"], "definition": self.row["definition_id"],
            "entity": self.expectation, "integration": self.integration,
        }]
        _, proof = self.preview(self.decision)
        save_migration_intent(self.path, **proof)
        reviewed = preview_activation(self.path)
        command = dict(command=reviewed["command"], digest=reviewed["digest"], actor="synthetic")
        before_bytes = self.path.read_bytes()
        with patch("hasset.migration_activation._verify_target", side_effect=DatabaseError("failed after namespace writes")):
            with self.assertRaisesRegex(DatabaseError, "failed after namespace writes"):
                activate_catalogue(self.path, **command)
        self.assertEqual(self.path.read_bytes(), before_bytes)
        with connect(self.path) as db:
            self.assertFalse(table_is_activated(db))
        receipt = activate_catalogue(self.path, **command)
        self.assertEqual(receipt, activate_catalogue(self.path, **command))
        self.assertEqual(initialize(self.path), 12)
        with connect(self.path) as db:
            self.assertTrue(table_is_activated(db))
            rows = db.execute("SELECT id,expected_entity_id FROM expected_entities ORDER BY expected_entity_id").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0][0], self.expectation)
            self.assertIn("_alpha", rows[0][1])
            self.assertIn("_beta", rows[1][1])
            self.assertEqual(db.execute("SELECT expected_entity_id FROM ha_entity_associations").fetchone()[0],
                             self.expectation)

    def test_activation_refuses_unresolved_inventory(self):
        _, proof = self.preview({})
        save_migration_intent(self.path, **proof)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValidationError, "Every held legacy"):
            preview_activation(self.path)
        self.assertEqual(self.path.read_bytes(), before)
