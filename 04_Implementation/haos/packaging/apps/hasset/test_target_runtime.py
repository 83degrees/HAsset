"""Synthetic activated catalogue, Ingress and workbook transaction checks."""

from contextlib import closing
from dataclasses import asdict, replace
import re
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from openpyxl import load_workbook

from hasset.database import connect, read_snapshot
from hasset.excel_analysis_v2 import export_active_analysis
from hasset.excel_catalogue_export import export_active_catalogue
from hasset.excel_format import CATALOGUE_V2_HEADERS, CatalogueRow
from hasset.excel_import import ImportDiagnostics, commit_stage, preview_import
from hasset.excel_transaction import ImportPreviewChanged
from hasset.excel_workbooks import read_catalogue
from hasset.migration_activation import activate_catalogue, preview_activation
from hasset.migration_intent import preview_migration_intent, save_migration_intent
from hasset.migration_review import prepare_migration, review_migration
from hasset.staged_association import Workspace, confirm
from hasset.web import create_app
import test_ha_discovery


class TargetRuntimeTests(TestCase):
    def setUp(self):
        self.fixture = test_ha_discovery.DiscoveryTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.legacy_id, _ = self.fixture.reconciliation_entity()
        self.path = self.fixture.path
        source = review_migration(self.path)
        self.expected = source["expectations"][0]
        self.integration = str(uuid4())
        prepare_migration(self.path, command=str(uuid4()), source_digest=source["digest"], prepared_by="synthetic")
        intent = {
            "integrations": [{"id": self.integration, "code": "alpha", "name": "Alpha", "domain": "lights"}],
            "models": [{"id": self.expected["model_id"], "concurrent": False, "integrations": [self.integration],
                        "cells": [[self.expected["definition_id"], self.integration]]}],
            "selections": [{"asset": self.expected["asset_id"], "integrations": [self.integration]}],
        }
        command = str(uuid4())
        _, digest = preview_migration_intent(self.path, command=command, reason="Synthetic", intent=intent)
        save_migration_intent(self.path, command=command, reason="Synthetic", intent=intent, digest=digest,
                              reviewed_by="synthetic")

    def activate(self):
        review = preview_activation(self.path)
        activate_catalogue(self.path, command=review["command"], digest=review["digest"], actor="synthetic")

    @staticmethod
    def row(sheet, operation, **fields):
        values = dict.fromkeys(CATALOGUE_V2_HEADERS[sheet])
        values.update(fields, Operation=operation)
        return CatalogueRow(sheet, 2, values)

    def make_stage(self, rows, version="2"):
        rows = [replace(row, row=number) for number, row in enumerate(rows, 2)]
        identity = str(uuid4())
        review, digest = preview_import(self.path, identity, rows, version=version)
        return review, SimpleNamespace(identity=identity, data={
            "version": version, "fingerprint": digest, "filename": "Synthetic.xlsx", "rows": [asdict(row) for row in rows],
        })

    def test_explicit_authenticated_activation_and_mode_bound_preview(self):
        _, legacy = self.make_stage([], version="1")
        client = create_app(build={"version": "synthetic"}, database_path=self.path).test_client()
        base_url = "/settings/catalogue-migration"
        ingress = dict(headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        before = client.get("/catalogue/assets", **ingress)
        self.assertEqual(before.status_code, 404)
        review = client.get(base_url + "/activation-inventory?confirm=1", **ingress)
        self.assertEqual(review.status_code, 200)
        form = {name: re.search(fr'name="{name}" value="([^"]+)"', review.text).group(1)
                for name in ("preview", "_csrf")}
        form["confirm_activation"] = "yes"
        response = client.post(base_url + "/activate", data=form, **ingress)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(client.get("/catalogue/assets", **ingress).status_code, 200)
        self.assertEqual(client.get("/catalogue/assets/create", **ingress).status_code, 404)
        self.assertEqual(client.get("/reconciliation", **ingress).status_code, 303)
        with self.assertRaises(ImportPreviewChanged):
            commit_stage(self.path, legacy, lambda: None)

    def test_activated_workbook_roundtrip_and_mode(self):
        self.activate()
        with export_active_catalogue(self.path) as stream:
            rows, diagnostics = read_catalogue(stream, version="2")
        self.assertEqual(diagnostics, [])
        self.assertEqual(rows, [])
        review, stage = self.make_stage(rows)
        self.assertEqual(sum(review["counts"].values()), 0)
        receipt = commit_stage(self.path, stage, lambda: None)
        self.assertEqual(receipt["format_version"], 2)
        self.assertEqual(receipt, commit_stage(self.path, stage, lambda: None))
        with export_active_analysis(self.path, "synthetic") as stream, closing(load_workbook(stream, read_only=True)) as book:
            snapshot = dict(book["Snapshot"].iter_rows(min_row=2, max_col=2, values_only=True))
            self.assertEqual(snapshot["Catalogue Mode"], "activated")

    def test_atomic_exclusive_integration_replacement(self):
        self.activate()
        definition = self.expected["definition_id"]
        model, asset = (self.expected[key] for key in ("model_id", "asset_id"))
        rows = [self.row("Intended Integrations", "Create", **{
            "Workbook Reference": "beta", "Code": "beta", "Display Name": "Beta", "HA Integration Domain": "bridge",
        })]
        for sheet, primary, identity in (
            ("Model Integrations", "Model", model), ("Definition Integrations", "Definition", definition),
            ("Asset Integrations", "Asset", asset),
        ):
            rows.append(self.row(sheet, "Remove", **{primary: f"uuid:{identity}", "Intended Integration": f"uuid:{self.integration}"}))
            rows.append(self.row(sheet, "Add", **{primary: f"uuid:{identity}", "Intended Integration": "@beta"}))
        review, stage = self.make_stage(rows)
        self.assertEqual((review["counts"]["added"], review["counts"]["removed"]), (3, 3))
        before = self.path.read_bytes()
        with patch("hasset.excel_transaction.verify_impact", side_effect=RuntimeError("synthetic write failure")):
            with self.assertRaisesRegex(RuntimeError, "synthetic write failure"):
                commit_stage(self.path, stage, lambda: None)
        self.assertEqual(self.path.read_bytes(), before)
        receipt = commit_stage(self.path, stage, lambda: None)
        self.assertEqual(receipt["format_version"], 2)
        with read_snapshot(self.path) as db:
            self.assertEqual(db.execute("SELECT id,expected_entity_id FROM expected_entities").fetchone()[:],
                             (self.legacy_id, self.expected["identifier"]))
            self.assertEqual(db.execute("SELECT expected_entity_id FROM ha_entity_associations").fetchone()[0],
                             self.legacy_id)
            self.assertEqual(db.execute("""SELECT i.code FROM staged_expected_entities s
                JOIN staged_integrations i ON i.id=s.integration_id WHERE s.id=?""", (self.legacy_id,)).fetchone()[0], "beta")

    def test_unified_association_writes_canonical_audit_and_replays(self):
        self.activate()
        self.fixture.include("bridge")
        observed = self.fixture.row("devices", "child")["id"]
        asset = self.expected["asset_id"]
        with read_snapshot(self.path) as db:
            workspace = Workspace(db)
            result = workspace.inspect((("manual", "asset", asset, observed),))
            proof = workspace.review(result)
        receipt = confirm(self.path, proof)
        self.assertEqual(receipt, confirm(self.path, proof))
        with connect(self.path) as db:
            link, = receipt[1]
            self.assertEqual(db.execute("SELECT asset_id FROM ha_device_associations WHERE id=?", (link,)).fetchone()[0], asset)
            self.assertEqual(db.execute("SELECT method FROM catalogue_association_evidence WHERE link_id=?", (link,)).fetchone()[0],
                             "manual")
            self.assertIsNone(db.execute("SELECT name FROM sqlite_schema WHERE name='staged_association_creates'").fetchone())
