"""Synthetic Analysis v2 snapshot and typed workbook join tests."""

from contextlib import closing
from unittest import TestCase
from uuid import uuid4

from openpyxl import load_workbook

from hasset.excel_analysis_v2 import export_staging_analysis
from hasset.excel_analysis_v2_layout import HEADERS
from hasset.ha_refresh import begin_refresh, fail_refresh
from hasset.migration_intent import preview_migration_intent, save_migration_intent
from hasset.migration_review import prepare_migration, review_migration
import test_ha_discovery


class AnalysisV2Tests(TestCase):
    def setUp(self):
        self.fixture = test_ha_discovery.DiscoveryTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.path = self.fixture.path

    def test_empty_report_keeps_every_heading_and_inventory_entry(self):
        before = self.path.read_bytes()
        with export_staging_analysis(self.path, "synthetic") as stream, closing(load_workbook(stream, read_only=True)) as book:
            self.assertEqual(book.sheetnames, list(HEADERS))
            for sheet, fields in HEADERS.items():
                self.assertEqual(tuple(cell.value for cell in book[sheet][1]), fields)
            snapshot = dict(book["Snapshot"].iter_rows(min_row=2, max_col=2, values_only=True))
            self.assertEqual(snapshot["Catalogue Mode"], "staged")
            self.assertEqual(snapshot["Freshness"], "unavailable")
            inventory = list(book["Sheet Inventory"].values)[1:]
            self.assertEqual({row[0] for row in inventory}, set(HEADERS) - {"Workbook Information", "Snapshot", "Sheet Inventory"})
        self.assertEqual(self.path.read_bytes(), before)

    def test_held_rows_and_stale_capture_remain_unsigned_context(self):
        expected_id, _ = self.fixture.reconciliation_entity()
        self.assertTrue(fail_refresh(begin_refresh(self.path), "timeout", None, self.path))
        with export_staging_analysis(self.path, "synthetic") as stream, closing(load_workbook(stream, read_only=True)) as book:
            snapshot = dict(book["Snapshot"].iter_rows(min_row=2, max_col=2, values_only=True))
            self.assertEqual(snapshot["Freshness"], "stale")
            expected = {row[1]: row for row in list(book["Expected Entities"].values)[1:]}
            self.assertEqual(expected[expected_id][9], "held")
            associations = list(book["Associations"].values)[1:]
            self.assertEqual(associations[0][3], expected_id)
            self.assertEqual(associations[0][4], "Observed Entity")

    def test_observed_subentries_preserve_entry_and_last_seen_device_evidence(self):
        devices = self.fixture.core.rows["config/device_registry/list"]
        for device in devices:
            device["config_subentry_id"] = "shared-key"
        devices.append(dict(devices[0], id="independent", config_entry_id="lighting",
                            identifiers=[["lights", "synthetic-independent"]]))
        self.fixture.publish()
        self.fixture.include("bridge")
        self.fixture.include("lights")
        with export_staging_analysis(self.path, "synthetic") as stream, closing(load_workbook(stream, read_only=True)) as book:
            snapshot = dict(book["Snapshot"].iter_rows(max_col=2, values_only=True))
            epoch, generation = snapshot["Registry Epoch"], snapshot["Observation Generation"]
            rows = list(book["Observed Subentries"].values)[1:]
        self.assertEqual(rows, [
            (epoch, generation, "bridge", "shared-key", "present", "In scope", "Device registry reference"),
            (epoch, generation, "lighting", "shared-key", "present", "In scope", "Device registry reference"),
        ])

        # A newer capture has the same entry but no Devices referring to its subentry.
        # The newer capture does not prove the subentry was removed.
        del devices[:2]
        self.fixture.publish()
        with export_staging_analysis(self.path, "synthetic") as stream, closing(load_workbook(stream, read_only=True)) as book:
            newer = dict(book["Snapshot"].iter_rows(max_col=2, values_only=True))["Observation Generation"]
            rows = list(book["Observed Subentries"].iter_rows(max_col=7, values_only=True))[1:]
        self.assertNotEqual(newer, generation)
        self.assertEqual(rows, [
            (epoch, generation, "bridge", "shared-key", None, "In scope", "Last-seen Device registry reference"),
            (epoch, newer, "lighting", "shared-key", "present", "In scope", "Device registry reference"),
        ])

    def test_finding_coverage_reports_projected_states_independent_of_classification(self):
        self.fixture.reconciliation_entity()
        with export_staging_analysis(self.path, "synthetic") as stream, closing(load_workbook(stream, read_only=True)) as book:
            findings = list(book["Current Findings"].values)[1:]
            coverage = {row[0]: f"{row[1]}: {row[11]}" for row in list(book["Coverage"].values)[1:]}
            references = list(book["Coverage References"].values)[1:]
        self.assertTrue(findings)
        self.assertTrue(any("Observed Endpoint: comparable" in row[9] for row in findings))
        for row in findings:
            self.assertNotEqual(row[9], row[4])
            states = {coverage[ref[0]] for ref in references if ref[1:4] == ("finding", "Finding", row[0])}
            self.assertEqual(row[9], " | ".join(sorted(states)) if states else row[12])

    def test_reviewed_projection_and_filtered_counts_keep_typed_uuids(self):
        expected_id, _ = self.fixture.reconciliation_entity()
        source = review_migration(self.path)
        anchor = source["expectations"][0]
        prepare_migration(self.path, command=str(uuid4()), source_digest=source["digest"], prepared_by="synthetic")
        integration = str(uuid4())
        spec = {
            "integrations": [{"id": integration, "code": "light", "name": "Lighting", "domain": "lights"}],
            "models": [{"id": anchor["model_id"], "concurrent": False, "integrations": [integration],
                        "cells": [[anchor["definition_id"], integration]]}],
            "selections": [{"asset": anchor["asset_id"], "integrations": [integration]}],
        }
        command, reason = str(uuid4()), "Synthetic review"
        _, digest = preview_migration_intent(self.path, command=command, reason=reason, intent=spec)
        save_migration_intent(self.path, command=command, reason=reason, intent=spec, digest=digest, reviewed_by="synthetic")
        before = self.path.read_bytes()
        with export_staging_analysis(self.path, "synthetic", {"kinds": ["naming"]}) as stream, closing(
            load_workbook(stream, read_only=True)
        ) as book:
            assets = {row[0]: row for row in list(book["Expected Assets"].values)[1:]}
            models = {row[0]: row for row in list(book["Models"].values)[1:]}
            self.assertIn(assets[anchor["asset_id"]][1], models)
            expected = {row[1]: row for row in list(book["Expected Entities"].values)[1:]}
            self.assertEqual(expected[expected_id][4], integration)
            self.assertEqual(expected[expected_id][9], "active")
            self.assertEqual({row[0] for row in list(book["Finding Counts"].values)[1:]}, {"Global", "Filtered"})
        self.assertEqual(self.path.read_bytes(), before)
