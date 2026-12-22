"""Synthetic activated catalogue, Ingress and workbook transaction checks."""

from contextlib import closing
from dataclasses import asdict, replace
from io import BytesIO
import re
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from openpyxl import load_workbook

from hasset.active_acceptance import acceptance_preview, confirm_acceptance, result_identity
from hasset.assets import AssetCatalogue
from hasset.catalogue import ValidationError
from hasset.models import ModelCatalogue
from hasset.catalogue_tree import build_tree, selected_branch
from hasset.ha_associations import commit_association, preview_association
from hasset.ha_refresh import begin_refresh, fail_refresh
from hasset.ha_registers import edit_scope
from hasset.database import connect, read_snapshot
from hasset.excel_analysis_v2 import export_active_analysis
from hasset.excel_catalogue_export import export_active_catalogue
from hasset.excel_conversion import conversion_candidate, review_conversion
from hasset.excel_format import CATALOGUE_V2_HEADERS, CatalogueRow
from hasset.excel_import import ImportDiagnostics, commit_stage, preview_import
from hasset.excel_transaction import ImportPreviewChanged
from hasset.excel_workbooks import read_catalogue, write_catalogue
from hasset.groups import GroupCatalogue
from hasset.migration_activation import activate_catalogue, preview_activation
from hasset.migration_intent import preview_migration_intent, save_migration_intent
from hasset.migration_review import prepare_migration, review_migration
from hasset.staged_association import Workspace, confirm
from hasset.staged_reconciliation import _Comparison
from ha_registry_fixture import _entity
from ingress_test_client import create_app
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

    def test_active_migration_urls_redirect_without_changing_retained_history(self):
        self.activate()
        prefix = "/api/hassio_ingress/synthetic"
        ingress = dict(headers={"X-Ingress-Path": prefix, "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        base = "/settings/catalogue-migration"
        with read_snapshot(self.path) as db:
            before = tuple(db.iterdump())
            self.assertEqual(db.execute("SELECT id, review_revision FROM catalogue_activation").fetchall()[0][:], (1, 1))
        client = create_app({"version": "synthetic"}, database_path=self.path).test_client()
        settings = client.get("/settings", **ingress)
        self.assertNotIn("Catalogue migration preflight", settings.text)
        for route in ("?prepare=1", "/intent", "/activation-inventory?confirm=1"):
            reply = client.get(base + route, **ingress)
            self.assertEqual(reply.status_code, 303)
            self.assertEqual(reply.location, prefix + "/catalogue/assets")
        excel = client.get("/settings/excel", **ingress)
        self.assertIn("<summary>Workbook compatibility</summary>", excel.text)
        csrf = re.search(r'name="_csrf" value="([^"]+)"', excel.text)[1]
        self.assertEqual(client.post("/settings/excel/staging-analysis", data={"_csrf": csrf}, **ingress).status_code, 422)
        for route in ("/prepare", "/intent", "/intent/confirm", "/activate"):
            reply = client.post(base + route, data={"_csrf": csrf}, **ingress)
            self.assertEqual((reply.status_code, reply.location), (303, prefix + "/catalogue/assets"))
        for route in ("/catalogue/assets", "/catalogue/intent", "/catalogue/reconciliation",
                      "/catalogue/associations", "/settings/excel"):
            reply = client.get(route, **ingress)
            self.assertEqual(reply.status_code, 200)
            self.assertNotIn("Historical migration preparation", reply.text)
        download = client.post("/settings/excel/analysis", data={"_csrf": csrf}, **ingress)
        self.assertEqual(download.status_code, 200)
        with closing(load_workbook(BytesIO(download.data), read_only=True)) as book:
            snapshot = dict(book["Snapshot"].iter_rows(max_col=2, values_only=True))
            self.assertEqual(snapshot["Catalogue Mode"], "activated")
        with read_snapshot(self.path) as db:
            self.assertEqual(tuple(db.iterdump()), before)

    def test_catalogue_tree_preserves_endpoint_identity_and_coverage(self):
        self.activate()
        client = create_app({"version": "synthetic"}, database_path=self.path)
        asset = self.expected["asset_id"]
        device = self.fixture.row("devices", "child")["id"]
        entity = self.fixture.row("entities", "e1")["id"]
        ingress = dict(headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        http = client.test_client()
        scope = f"/catalogue/associations?origin=asset&value={asset}&expected_entity={self.legacy_id}"
        self.assertEqual(http.get(scope, **ingress).status_code, 409)
        self.fixture.include("bridge")
        commit_association(preview_association({
            "kind": "devices", "observation_id": device, "action": "create",
            "target_kind": "asset", "target_id": asset,
        }, self.path), self.path)
        with client.test_request_context(), read_snapshot(self.path) as db:
            tree = build_tree(Workspace(db))
            device_path = selected_branch(tree, "ha_device-" + device)
            entity_path = selected_branch(tree, "ha_entity-" + entity)
            self.assertEqual([node.kind for node in device_path], ["Device Class", "Manufacturer", "Model", "Physical Asset", "Integration", "Device"])
            self.assertEqual([node.kind for node in entity_path], ["Device Class", "Manufacturer", "Model", "Physical Asset", "Integration", "Entity"])
            self.assertFalse(any(row.key == entity_path[-1].key for row in device_path[-1].children))
            self.assertIn(("Attached Device", device_path[-1].name), entity_path[-1].details)
            self.assertEqual(entity_path[3].key, "asset-" + asset)
            self.assertTrue(dict(entity_path[-1].details)["Expected name"])
        commit_association(preview_association({
            "kind": "entities", "observation_id": entity, "action": "remove",
            "target_kind": None, "target_id": None,
        }, self.path), self.path)
        with client.test_request_context(), read_snapshot(self.path) as db:
            tree = build_tree(Workspace(db))
            branch = selected_branch(tree, "expected-" + self.legacy_id)
            self.assertEqual([node.kind for node in branch], ["Device Class", "Manufacturer", "Model", "Physical Asset", "Expected coverage", "Expected Entity"])
            self.assertTrue(all(node.discrepancy for node in branch))
            self.assertEqual(branch[4].key, "expected-coverage-" + asset)
            self.assertNotEqual(branch[-1].name, branch[-1].identifier)
            self.assertEqual(branch[-1].actions, [("Review association", scope)])
        response = http.get(scope, **ingress)
        self.assertEqual(response.status_code, 200)
        self.assertIn(f'value="target:{self.legacy_id}" aria-pressed="true"', response.text)
        self.assertNotIn('value="widen"', response.text)
        self.assertEqual(http.get(scope.replace(asset, str(uuid4())), **ingress).status_code, 409)
        inputs = dict(re.findall(r'name="(_csrf|preview)" value="([^"]+)"', response.text))
        other = str(uuid4())
        rejected = http.post("/catalogue/associations", data={**inputs, "action": f"target:{other}"}, **ingress)
        self.assertIn("This review is scoped to the selected Expected Entity.", rejected.text)
        self.assertIn(f'value="target:{self.legacy_id}" aria-pressed="true"', rejected.text)
        with client.test_request_context(), read_snapshot(self.path) as db:
            workspace = Workspace(db)
            with patch.object(workspace, "observed_candidates", return_value=iter(())):
                branch = selected_branch(build_tree(workspace), "expected-" + self.legacy_id)
            self.assertEqual(branch[-1].actions, [])
            self.assertIn(("Association", "No eligible observed Entity in the same domain."), branch[-1].details)
        self.fixture.core.rows["config/entity_registry/list"].append(
            dict(_entity("catalogue-direct", "light.synthetic_direct", "lights", entry="lighting"), original_name=None)
        )
        self.fixture.publish()
        direct = self.fixture.row("entities", "catalogue-direct")["id"]
        commit_association(preview_association({
            "kind": "entities", "observation_id": direct, "action": "create",
            "target_kind": "entity", "target_id": self.legacy_id,
        }, self.path), self.path)
        with client.test_request_context(), read_snapshot(self.path) as db:
            branch = selected_branch(build_tree(Workspace(db)), "ha_entity-" + direct)
            self.assertEqual([node.kind for node in branch], ["Device Class", "Manufacturer", "Model", "Physical Asset", "Integration", "Entity"])
            self.assertFalse(any(label == "Attached Device" for label, value in branch[-1].details))
            self.assertEqual(branch[-1].name, "light.synthetic_direct")

    def test_tree_labels_and_markers_use_comparable_observation_evidence(self):
        self.activate()
        self.fixture.include("bridge")
        asset = self.expected["asset_id"]
        device = self.fixture.row("devices", "child")["id"]
        commit_association(preview_association({
            "kind": "devices", "observation_id": device, "action": "create",
            "target_kind": "asset", "target_id": asset,
        }, self.path), self.path)
        registry = self.fixture.core.rows["config/entity_registry/list"]
        registry.extend([
            dict(_entity("main", "light.main_fixture", "bridge", device="child", entry="bridge"),
                 original_name=None),
            dict(_entity("explicit", "light.explicit_fixture", "bridge", device="child", entry="bridge"),
                 original_name="Explicit fixture name"),
            _entity("disabled", "light.disabled_fixture", "bridge", device="child", entry="bridge", disabled="user"),
        ])
        self.fixture.publish()
        excluded = self.fixture.row("entities", "disabled")
        edit_scope("entities", [(excluded["id"], excluded["flag_revision"])], 1, self.path)
        app = create_app({"version": "synthetic"}, database_path=self.path)
        with app.test_request_context(), read_snapshot(self.path) as db:
            workspace = Workspace(db)
            tree = build_tree(workspace)
            def node(native):
                identity = next(row.endpoint.id for row in workspace.observed.values()
                                if row.endpoint.kind == "ha_entity" and row.native_key == native)
                return selected_branch(tree, f"ha_entity-{identity}")

            main = node("main")
            self.assertEqual(main[-1].name, "Child")
            self.assertIn(("Name source", "Observed Device"), main[-1].details)
            self.assertIn("Entity has no confirmed association", main[-1].discrepancy_reason)
            self.assertTrue(all(item.discrepancy for item in main))
            self.assertEqual(node("explicit")[-1].name, "Explicit fixture name")
            self.assertFalse(node("disabled")[-1].discrepancy)
            self.assertTrue(node("e1")[-1].discrepancy)
            self.assertNotEqual(node("e1")[-1].discrepancy_reason, main[-1].discrepancy_reason)
            expected_identifier = dict(node("e1")[-1].details)["Expected ID"]
            stale = replace(workspace.projection.evidence, freshness="stale")
            workspace.projection = replace(workspace.projection, evidence=stale)
            self.assertFalse(selected_branch(build_tree(workspace), main[-1].key)[-1].discrepancy)

        matched = next(row for row in registry if row["id"] == "e1")
        matched["entity_id"] = expected_identifier
        self.fixture.publish()
        with app.test_request_context(), read_snapshot(self.path) as db:
            identity = self.fixture.row("entities", "e1")["id"]
            branch = selected_branch(build_tree(Workspace(db)), f"ha_entity-{identity}")
            self.assertFalse(branch[-1].discrepancy)

    def test_asset_entity_lines_and_reviewed_replacement(self):
        self.activate()
        asset = self.expected["asset_id"]
        registry = self.fixture.core.rows["config/entity_registry/list"]
        registry.append(_entity("replacement", "light.synthetic_replacement", "lights", entry="lighting"))
        self.fixture.publish()
        replacement = self.fixture.row("entities", "replacement")["id"]
        app = create_app({"version": "synthetic"}, database_path=self.path)
        client = app.test_client()
        ingress = dict(headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        base = f"/catalogue/assets/{asset}/entities/expected-{self.legacy_id}"
        with read_snapshot(self.path) as db:
            original = db.execute("SELECT id FROM ha_entity_associations WHERE expected_entity_id=?",
                                  (self.legacy_id,)).fetchone()[0]
        detail = client.get(f"/assets/{asset}?tab=entities", **ingress)
        self.assertEqual(detail.status_code, 200)
        self.assertIn('data-record-default="Entities"', detail.text)
        self.assertIn("entity-match-difference", detail.text)
        self.assertNotIn(f"<code>{original}</code>", detail.text)
        association = client.get(base + "/association", **ingress)
        self.assertIn(original, association.text)
        self.assertEqual(client.get(base.replace(asset, str(uuid4())) + "/association", **ingress).status_code, 404)

        with read_snapshot(self.path) as db:
            naming = next(row for row in Workspace(db).projection.results if row.key.kind == "naming")
        _, accepted = acceptance_preview(self.path, result_identity(naming.key), "accept")
        confirm_acceptance(self.path, accepted, note="Synthetic accepted ID", actor="synthetic")
        self.assertIn("Accepted difference.", client.get(f"/assets/{asset}?tab=entities", **ingress).text)
        fail_refresh(begin_refresh(self.path), "timeout", None, self.path)
        stale = client.get(f"/assets/{asset}?tab=entities", **ingress)
        self.assertIn("Acceptance suspended.", stale.text)
        self.assertNotIn("Change association</a>", stale.text)
        source = next(row for row in registry if row["id"] == "e1")
        source["entity_id"] = self.expected["identifier"]
        self.fixture.publish()
        detail = client.get(f"/assets/{asset}?tab=entities", **ingress)
        self.assertIn("entity-match-match", detail.text)
        self.assertIn(original, client.get(base + "/association", **ingress).text)

        def fields(response):
            return dict(re.findall(r'name="(_csrf|preview)" value="([^"]+)"', response.text))

        change = base + "/change"
        choosing = client.get(change, **ingress)
        self.assertEqual(choosing.status_code, 200)
        self.assertEqual(client.post(change, data={**fields(choosing), "replacement": f"actual:{uuid4()}"},
                                     **ingress).status_code, 400)
        review = client.post(change, data={**fields(choosing), "replacement": f"actual:{replacement}"}, **ingress)
        self.assertIn("Confirm change", review.text)
        self.assertIn(original, client.get(base + "/association", **ingress).text)
        committed = client.post(change, data=fields(review), **ingress)
        self.assertEqual(committed.status_code, 303)
        self.assertTrue(committed.location.endswith(f"/assets/{asset}?tab=entities"))
        with read_snapshot(self.path) as db:
            link, observed = db.execute("SELECT id,entity_id FROM ha_entity_associations WHERE expected_entity_id=?",
                                        (self.legacy_id,)).fetchone()
            self.assertEqual(observed, replacement)
            self.assertNotEqual(link, original)
        remove = f"/catalogue/associations/remove?kind=entities&id={replacement}&asset={asset}&expected_tab=1&link="
        self.assertEqual(client.get(remove + original, **ingress).status_code, 409)
        confirmed = client.get(remove + link, **ingress)
        self.assertIn("Remove association", confirmed.text)
        removed = client.post("/catalogue/associations/remove", data=fields(confirmed), **ingress)
        self.assertEqual(removed.status_code, 303)
        self.assertTrue(removed.location.endswith(f"/assets/{asset}?tab=entities"))
        detail = client.get(f"/assets/{asset}?tab=entities", **ingress)
        self.assertIn("Suggested exact Entity ID", detail.text)
        self.assertIn("Create association", detail.text)
        self.assertNotIn("View association details", detail.text)

    def test_actual_only_create_keeps_the_asset_and_observed_endpoint_pinned(self):
        self.activate()
        asset = self.expected["asset_id"]
        observed = self.fixture.row("entities", "e1")["id"]
        commit_association(preview_association({
            "kind": "entities", "observation_id": observed, "action": "remove",
            "target_kind": None, "target_id": None,
        }, self.path), self.path)
        _, stage = self.make_stage([
            self.row("Physical Assets", "Create", **{
                "Model": f"uuid:{self.expected['model_id']}", "Workbook Reference": "other",
                "Display Name": "Other Asset",
            }),
            self.row("Asset Integrations", "Add", **{
                "Asset": "@other", "Intended Integration": f"uuid:{self.integration}",
            }),
        ])
        commit_stage(self.path, stage, lambda: None)
        with read_snapshot(self.path) as db:
            other = next(row for row in Workspace(db).expected.values() if row.owner.id != asset)
        self.fixture.include("bridge")
        device = self.fixture.row("devices", "child")["id"]
        commit_association(preview_association({
            "kind": "devices", "observation_id": device, "action": "create",
            "target_kind": "asset", "target_id": asset,
        }, self.path), self.path)
        registry = self.fixture.core.rows["config/entity_registry/list"]
        registry[0]["entity_id"] = self.expected["identifier"]
        registry.extend([
            _entity("pinned", "light.synthetic_pinned", "bridge", device="child", entry="bridge"),
            _entity("other", other.identifier, "lights", entry="lighting"),
        ])
        self.fixture.publish()
        pinned = self.fixture.row("entities", "pinned")["id"]
        other_actual = self.fixture.row("entities", "other")["id"]
        own_exact = f"exact,entity,{self.legacy_id},{observed}"
        other_exact = f"exact,entity,{other.endpoint.id},{other_actual}"
        app = create_app({"version": "synthetic"}, database_path=self.path)
        client = app.test_client()
        prefix = "/api/hassio_ingress/synthetic"
        ingress = dict(headers={"X-Ingress-Path": prefix, "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        workspace = "/catalogue/associations"
        asset_tab = f"/assets/{asset}?tab=entities"
        scope = f"{workspace}?origin=asset&value={asset}&expected_tab=1"
        actual_scope = (f"{workspace}?observed=ha_entity-{pinned}&origin=asset"
                        f"&value={asset}&expected_tab=1")
        detail = client.get(asset_tab, **ingress)
        self.assertIn(prefix + actual_scope.replace("&", "&amp;"), detail.text)

        def fields(response):
            return dict(re.findall(r'name="(_csrf|preview)" value="([^"]+)"', response.text))

        def select(response, action, **values):
            return client.post(workspace, data={**fields(response), "action": action, **values}, **ingress)

        for url in (workspace, f"{workspace}?origin=bulk"):
            bulk = client.get(url, **ingress)
            self.assertIn(own_exact, bulk.text)
            self.assertIn(other_exact, bulk.text)
            self.assertIn('value="asset"', bulk.text)
            selected = select(bulk, "select_page")
            self.assertIn("Confirm all selected", select(selected, "review").text)

        expected_only = client.get(f"{scope}&expected_entity={self.legacy_id}", **ingress)
        self.assertIn(own_exact, expected_only.text)
        self.assertNotIn(other_exact, expected_only.text)
        self.assertIn(f'value="actual:{pinned}"', expected_only.text)
        suggested = client.get(f"{scope}&expected_entity={self.legacy_id}&observed=ha_entity-{observed}", **ingress)
        self.assertIn(own_exact, suggested.text)
        self.assertNotIn(f'value="actual:{pinned}"', suggested.text)
        self.assertIn("Confirm all selected", select(select(suggested, "select_page"), "review").text)

        scoped = client.get(actual_scope, **ingress)
        self.assertEqual(scoped.status_code, 200)
        self.assertIn("No eligible proposals in this scope.", scoped.text)
        self.assertNotIn('value="asset"', scoped.text)
        self.assertNotIn('value="group"', scoped.text)
        self.assertIn(f'value="actual:{pinned}" aria-pressed="true"', scoped.text)
        self.assertIn(f'value="target:{self.legacy_id}"', scoped.text)
        self.assertNotIn(f'value="actual:{observed}"', scoped.text)
        self.assertNotIn(f'value="target:{other.endpoint.id}"', scoped.text)
        for pair in (own_exact, other_exact):
            refused = select(scoped, "apply_page", proposal=pair)
            self.assertIn("The displayed proposals changed", refused.text)
            self.assertNotIn("Confirm all selected", select(refused, "review").text)
        for action in (f"actual:{observed}", f"target:{other.endpoint.id}"):
            refused = select(scoped, action)
            self.assertIn("Choose an eligible endpoint for the selected Asset match line.", refused.text)
            self.assertNotIn("Confirm all selected", select(select(refused, "manual"), "review").text)

        # A review issued under the previous proposal scope still needs validation at commit.
        with patch("hasset.staged_routes.Context.proposal", return_value=True):
            old_selection = select(scoped, "apply_page", proposal=own_exact)
            old_review = select(old_selection, "review")
        self.assertIn("Confirm all selected", old_review.text)
        refused = client.post(f"{workspace}/confirm", data=fields(old_review), **ingress)
        self.assertEqual(refused.status_code, 409)
        self.assertIn("Review only Entity pairs for the selected Asset match line.", refused.text)

        chosen = select(scoped, f"target:{self.legacy_id}")
        review = select(select(chosen, "manual"), "review")
        self.assertIn("Confirm all selected", review.text)
        completed = client.post(f"{workspace}/confirm", data=fields(review), **ingress)
        self.assertEqual(completed.status_code, 303)
        self.assertEqual(completed.location, prefix + asset_tab)
        with read_snapshot(self.path) as db:
            links = db.execute("SELECT expected_entity_id, entity_id FROM ha_entity_associations").fetchall()
            self.assertEqual([tuple(row) for row in links], [(self.legacy_id, pinned)])

    def test_contextual_tree_counts_and_unified_creation(self):
        self.activate()
        models = ModelCatalogue(self.path)
        catalogue = self.fixture.fixture.catalogue
        with read_snapshot(self.path) as db:
            original = db.execute("SELECT * FROM models WHERE id=?", (self.expected["model_id"],)).fetchone()
        shared = original["manufacturer_id"]
        second_class = catalogue.save_register("device_classes", {"code": "other", "display_name": "Other class"})
        empty = catalogue.save_register("device_classes", {"code": "empty", "display_name": "Empty class"})
        models.save_mask(second_class, [{"component_kind": field} for field in
                                         ("device_class_code", "manufacturer_code", "model_number")])
        model = models.commit_preview(models.preview({"manufacturer_id": shared, "device_class_id": second_class,
                                                      "model_number": 2, "display_name": "Zero Assets"}))
        app = create_app({"version": "synthetic"}, database_path=self.path)
        with app.test_request_context(), read_snapshot(self.path) as db:
            roots = build_tree(Workspace(db))
            self.assertEqual(len(roots), 3)
            first = selected_branch(roots, "model-" + original["id"])
            second = selected_branch(roots, "model-" + model)
            self.assertEqual((first[1].name, first[1].child_count), (second[1].name, 1))
            self.assertNotEqual(first[1].key, second[1].key)
            self.assertEqual(second[-1].child_count, 0)
            self.assertEqual(selected_branch(roots, "device_class-" + empty)[0].child_count, 0)
            self.assertEqual(first[-1].child_count, 1)
            self.assertTrue(first[0].discrepancy)
            self.assertFalse(second[0].discrepancy)
        client = app.test_client()
        ingress = dict(headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        page = client.get(f"/models/{model}", **ingress)
        self.assertEqual(page.status_code, 200)
        self.assertIn('aria-label="Add catalogue record"', page.text)
        self.assertIn('class="catalogue-count">(0)', page.text)
        self.assertNotIn('class="catalogue-discrepancy"', page.text)

        def row(key):
            return re.search(fr'<li data-node="{key}"[^>]*>(.*?)</a>', page.text, re.S).group(1)

        affected = row(f"device_class-{original['device_class_id']}")
        self.assertIn('aria-expanded="false"', affected)
        self.assertIn('catalogue-icon-device-class catalogue-icon-discrepant', affected)
        self.assertIn('role="img" aria-label="Outstanding discrepancy"', affected)
        healthy = row(f"model-{model}")
        self.assertIn('aria-current="page"', healthy)
        self.assertRegex(healthy, r'class="catalogue-icon catalogue-icon-model"\s+aria-hidden="true"')
        self.assertIn('class="catalogue-count">(0)</span>', healthy)
        detail = client.get(f"/models/new?device_class_id={second_class}&manufacturer_id={shared}", **ingress)
        for identity in (second_class, shared):
            self.assertIn(f'value="{identity}" selected', detail.text)

        for register, values in (
            ("device_classes", {"code": "newclass", "display_name": "New class"}),
            ("manufacturers", {"code": "newmaker", "display_name": "New manufacturer",
                               "model_number_min": "10001", "model_number_max": "10010"}),
        ):
            form = client.get(f"/settings/{register}/new?catalogue=1", **ingress)
            self.assertIn("data-catalogue-detail", form.text)
            csrf = re.search(r'name="_csrf" value="([^"]+)"', form.text).group(1)
            result = client.post(f"/settings/{register}/save?catalogue=1", data={**values, "_csrf": csrf}, **ingress)
            self.assertEqual(result.status_code, 303, re.findall(r'role="alert".*?</div>', result.text, re.S))
            self.assertIn("/" + register + "/", result.location)
            record = client.get(result.location.removeprefix("/api/hassio_ingress/synthetic"), **ingress)
            self.assertIn(values["display_name"], record.text)
            if register == "manufacturers":
                self.assertNotIn(f'data-search="{values["display_name"]}', record.text)

        first_class = original["device_class_id"]
        base = "/api/hassio_ingress/synthetic"

        def crumb(response):
            return re.search(r'<nav class="catalogue-breadcrumb".*?</nav>', response.text, re.S).group()

        for owner in (first_class, second_class):
            node = f"manufacturer-{shared}-{owner}"
            url = f"/settings/manufacturers/{shared}?catalogue=1&node={node}"
            reference = client.get(url, **ingress)
            self.assertIn(f"/settings/device_classes/{owner}", crumb(reference))
            self.assertRegex(crumb(reference), r'<small>Device Class</small>\s*<a [^>]+>[^<]+</a>')
            self.assertRegex(crumb(reference), r'<small>Manufacturer</small>\s*<span aria-current="page">Manufacturer</span>')
            self.assertNotRegex(crumb(reference), r'<a [^>]+><small>')
            self.assertIn(f'data-node="{node}"', reference.text)
            other_owner = second_class if owner == first_class else first_class
            other_link = f"/settings/device_classes/{other_owner}"
            self.assertNotIn(other_link, crumb(reference))
            edit = client.get(url.replace("?catalogue=", "/edit?catalogue="), **ingress)
            self.assertIn(f'/settings/manufacturers/{shared}?catalogue=1&amp;node={node}', edit.text)

        class_reference = client.get(f"/settings/device_classes/{second_class}?catalogue=1", **ingress)
        self.assertRegex(crumb(class_reference), r'<small>Device Class</small>\s*<span aria-current="page">Other class</span>')

        no_origin = client.get(f"/settings/manufacturers/{shared}?catalogue=1", **ingress)
        self.assertEqual(crumb(no_origin).count("<li>"), 1)
        self.assertNotRegex(no_origin.text, r'class="catalogue-record"[^>]+aria-current')

        origin = f"model-{model}"
        returned = client.get(f"/settings/manufacturers/new?catalogue=1&return_node={origin}", **ingress)
        csrf = re.search(r'name="_csrf" value="([^"]+)"', returned.text).group(1)
        result = client.post(f"/settings/manufacturers/save?catalogue=1&return_node={origin}", data={
            "_csrf": csrf, "code": "owncontext", "display_name": "Standalone manufacturer",
            "model_number_min": "10011", "model_number_max": "10020",
        }, **ingress)
        self.assertEqual(result.status_code, 303)
        reference = client.get(result.location.removeprefix(base), **ingress)
        new_id = result.location.split("?")[0].rsplit("/", 1)[1]
        self.assertIn("Standalone manufacturer</span>", crumb(reference))
        self.assertEqual(crumb(reference).count("<li>"), 1)
        self.assertNotRegex(reference.text, r'class="catalogue-record"[^>]+aria-current')
        self.assertIn(f'href="{base}/models/{model}" data-catalogue-back', reference.text)

        add_model = f"/models/new?node=manufacturer-{new_id}&manufacturer_id={new_id}&return_node={origin}"
        self.assertIn(add_model.replace("&", "&amp;"), reference.text)
        model_form = client.get(add_model, **ingress)
        self.assertIn(f'value="{new_id}" selected', model_form.text)
        self.assertNotIn(f'value="{shared}" selected', model_form.text)
        self.assertNotIn(f'value="{second_class}" selected', model_form.text)
        self.assertIn(f'/settings/manufacturers/{new_id}?catalogue=1&amp;return_node={origin}', model_form.text)
        mismatched = client.get(f"/settings/manufacturers/{new_id}?catalogue=1&node=manufacturer-{shared}-{second_class}", **ingress)
        self.assertEqual(crumb(mismatched).count("<li>"), 1)
        self.assertIn("Standalone manufacturer</span>", crumb(mismatched))

        selected = f"manufacturer-{shared}-{second_class}"
        form = client.get(f"/settings/manufacturers/{shared}/edit?catalogue=1&node={selected}", **ingress)
        fields = dict(re.findall(r'name="(_csrf|revision|code|model_number_min|model_number_max)"[^>]*? value="([^"]+)"',
                                 form.text))
        saved = client.post(f"/settings/manufacturers/save?catalogue=1&node={selected}",
                            data={**fields, "id": shared, "display_name": "Updated manufacturer"}, **ingress)
        self.assertEqual(saved.status_code, 303)
        updated = client.get(saved.location.removeprefix(base), **ingress)
        self.assertIn(f"/settings/device_classes/{second_class}", crumb(updated))
        self.assertIn("Updated manufacturer</span>", crumb(updated))

    def test_record_integration_edits_review_identity_and_reject_old_drafts(self):
        self.activate()
        model, asset, definition = (self.expected[key] for key in ("model_id", "asset_id", "definition_id"))
        app = create_app({"version": "synthetic"}, database_path=self.path)
        client = app.test_client()
        ingress = dict(headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        model_url = f"/catalogue/model/{model}/integrations"
        asset_url = f"/catalogue/asset/{asset}/integrations"

        def fields(response):
            return dict(re.findall(r'name="(_csrf|draft|preview)" value="([^"]+)"', response.text))

        asset_edit = client.get(asset_url, **ingress)
        self.assertEqual(asset_edit.status_code, 200)
        self.assertIn(f'type="radio" name="selected" value="{self.integration}" checked', asset_edit.text)
        refused = client.post(asset_url, data={**fields(asset_edit), "action": "save", "selected": str(uuid4())}, **ingress)
        self.assertEqual(refused.status_code, 422)
        unchanged = client.post(asset_url, data={**fields(asset_edit), "action": "save",
                                                  "selected": self.integration}, **ingress)
        self.assertEqual(unchanged.status_code, 303)
        self.assertTrue(unchanged.location.endswith(f"/assets/{asset}?tab=integrations"))

        edit = client.get(model_url, **ingress)
        self.assertEqual(edit.status_code, 200)
        self.assertIn("Definition applicability matrix", edit.text)
        self.assertNotIn("Apply to draft", edit.text)
        choose = client.post(model_url, data={**fields(edit), "action": "save", "concurrent": "yes",
                                             "applicable": self.integration,
                                             "cell": f"{definition}:{self.integration}"}, **ingress)
        self.assertIn("Keep existing Entity identities", choose.text)
        key = f"{asset}:{definition}"
        review = client.post(model_url, data={**fields(choose), "action": "choose_survivors",
                                             f"survivor:{key}": f"{self.legacy_id}:{self.integration}",
                                             f"reason:{key}": "Keep the existing synthetic identity"}, **ingress)
        self.assertIn("Review Integration changes", review.text)
        stale = client.get(asset_url, **ingress)
        confirmed = client.post(model_url, data={**fields(review), "action": "confirm"}, **ingress)
        self.assertEqual(confirmed.status_code, 303)
        self.assertTrue(confirmed.location.endswith(f"/models/{model}?tab=integrations"))
        expired = client.post(asset_url, data={**fields(stale), "action": "save",
                                                "selected": self.integration}, **ingress)
        self.assertEqual(expired.status_code, 409)
        asset_edit = client.get(asset_url, **ingress)
        self.assertIn(f'type="checkbox" name="selected" value="{self.integration}" checked', asset_edit.text)
        with read_snapshot(self.path) as db:
            self.assertEqual(db.execute("SELECT expected_entity_id FROM ha_entity_associations").fetchone()[0],
                             self.legacy_id)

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

    def test_retired_asset_exports_its_retained_selection_and_resolved_intent(self):
        self.activate()
        assets = AssetCatalogue(self.path)
        asset = self.expected["asset_id"]
        preview = assets.preview({"event": "retired", "revision": assets.get(asset)["revision"]}, asset_id=asset)
        assets.commit_preview(preview)
        for export, sheet, selection in (
            (export_active_catalogue(self.path), "Physical Assets", (None, f"uuid:{asset}", f"uuid:{self.integration}")),
            (export_active_analysis(self.path, "synthetic"), "Expected Assets", (asset, self.integration)),
        ):
            with self.subTest(sheet=sheet), closing(export), closing(load_workbook(export, read_only=True)) as book:
                headers, row = list(book[sheet].values)
                fields = dict(zip(headers, row))
                self.assertEqual((fields["Status"], fields["Intent Status"]), ("retired", "resolved"))
                self.assertEqual(list(book["Asset Integrations"].values)[1:], [selection])

    def test_activated_conversion_validates_entity_membership_before_candidate(self):
        self.activate()
        groups, group = self.fixture.create_reconciliation_group()
        groups.commit(groups.preview(dict(kind="membership", group_id=group, revision=groups.get(group)["revision"],
                                          members=[f"asset_entity:{self.legacy_id}"])))
        with connect(self.path) as db:
            edge = db.execute("SELECT id FROM group_memberships WHERE owner_group_id=?", (group,)).fetchone()[0]
        owner = f"id:{groups.get(group)['group_identifier']}"
        member = f"id:{self.expected['identifier']}"
        for operation, identity in (("Add", None), ("Remove", edge)):
            with self.subTest(operation=operation), write_catalogue(
                {"Group Memberships": [(operation, identity, owner, "Entity", member)]}
            ) as source:
                before = self.path.read_bytes()
                review = review_conversion(self.path, str(uuid4()), source)
                self.assertEqual(self.path.read_bytes(), before)
                if operation == "Add":
                    self.assertIsNone(review["candidate"])
                    finding, = review["diagnostics"]
                    self.assertEqual((finding["code"], finding["worksheet"], finding["row"], finding["field"]),
                                     ("command.value", "Group Memberships", 2, "Member"))
                    self.assertEqual([entry[3] for entry in review["conversion"]], ["refused"])
                else:
                    self.assertEqual(review["diagnostics"], [])
                    with conversion_candidate(review) as candidate:
                        commands, findings = read_catalogue(candidate, version="2")
                    self.assertEqual(findings, [])
                    command, = commands
                    self.assertEqual(command.values["Member"], f"uuid:{self.legacy_id}")
                    fresh, _ = self.make_stage(commands)
                    self.assertEqual(fresh["counts"]["removed"], 1)

    def test_asset_deletion_keeps_the_ledger_and_refuses_catalogue_dependencies(self):
        self.activate()
        catalogue = AssetCatalogue(self.path)
        asset = self.expected["asset_id"]
        with self.assertRaisesRegex(ValidationError, "catalogue dependencies"):
            catalogue.apply(asset, {"action": "delete", "revision": catalogue.get(asset)["revision"]})
        empty = self.fixture.fixture.fixture.create(sequence=2)
        catalogue.apply(empty, {"action": "delete", "revision": catalogue.get(empty)["revision"]})
        with read_snapshot(self.path) as db:
            self.assertIsNone(db.execute("SELECT id FROM physical_assets WHERE id=?", (empty,)).fetchone())
            self.assertEqual(db.execute("SELECT sequence FROM physical_asset_sequence_allocations WHERE asset_id=?",
                                        (empty,)).fetchone()[0], 2)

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

    def test_new_concurrent_catalogue_and_typed_membership_in_one_workbook(self):
        group_catalogue, group = self.fixture.create_reconciliation_group()
        self.activate_after_group_edit()
        fixture = self.fixture.fixture.fixture
        with read_snapshot(self.path) as db:
            domain = db.execute("SELECT domain_id FROM expected_entity_definitions WHERE id=?",
                                (self.expected["definition_id"],)).fetchone()[0]
        rows = [
            self.row("Group Memberships", "Add", **{
                "Group": f"uuid:{group}", "Member Type": "Entity", "Member": "entity(@asset,@power,@beta)",
            }),
            self.row("Physical Assets", "Create", **{"Model": "@model", "Workbook Reference": "asset", "Display Name": "Room"}),
            self.row("Models", "Create", **{
                "Workbook Reference": "model", "Manufacturer": f"uuid:{fixture.manufacturer}",
                "Device Class": f"uuid:{fixture.device_class}", "Model Number": "2",
                "Display Name": "Concurrent model", "Concurrent Integrations": "Yes",
            }),
            self.row("Intended Integrations", "Create", **{
                "Workbook Reference": "beta", "Code": "beta", "Display Name": "Beta", "HA Integration Domain": "bridge",
            }),
            self.row("Expected Entity Definitions", "Create", **{
                "Workbook Reference": "power", "Model": "@model", "Domain": f"uuid:{domain}",
                "Suffix": "power", "Name": "Power",
            }),
            self.row("Model Integrations", "Add", **{"Model": "@model", "Intended Integration": "@beta"}),
            self.row("Definition Integrations", "Add", **{"Definition": "@power", "Intended Integration": "@beta"}),
            self.row("Asset Integrations", "Add", **{"Asset": "@asset", "Intended Integration": "@beta"}),
        ]
        review, stage = self.make_stage(rows)
        self.assertEqual(review["counts"]["created"], 4)
        self.assertEqual(review["counts"]["added"], 4)
        commit_stage(self.path, stage, lambda: None)
        with connect(self.path) as db:
            row = db.execute("""SELECT e.expected_entity_id,e.status FROM group_memberships m
                JOIN expected_entities e ON e.id=m.asset_entity_id WHERE m.owner_group_id=?""", (group,)).fetchone()
            self.assertTrue(row[0].endswith("_beta_power"))
            self.assertEqual(row[1], "active")
        self.assertTrue(group_catalogue.get(group))

    def activate_after_group_edit(self):
        from hasset.migration_intent import latest_migration_intent

        intent = latest_migration_intent(self.path)
        command = str(uuid4())
        _, digest = preview_migration_intent(self.path, command=command, reason="Review Group", intent=intent)
        save_migration_intent(self.path, command=command, reason="Review Group", intent=intent, digest=digest,
                              reviewed_by="synthetic")
        self.activate()

    def test_current_acceptance_is_explicit_and_withdrawable(self):
        self.activate()
        with read_snapshot(self.path) as db:
            projection = _Comparison(db).project(db)
            row = next(row for row in projection.results if row.key.kind == "naming")
        identity = result_identity(row.key)
        _, proof = acceptance_preview(self.path, identity, "accept")
        confirm_acceptance(self.path, proof, note="Synthetic comparison", actor="synthetic")
        confirm_acceptance(self.path, proof, note="Synthetic comparison", actor="synthetic")
        with export_active_analysis(self.path, "synthetic") as stream, closing(load_workbook(stream, read_only=True)) as book:
            accepted = list(book["Acceptance Dispositions"].values)[1:]
            self.assertEqual((accepted[0][4], accepted[0][6]), ("current", "Synthetic comparison"))
        _, proof = acceptance_preview(self.path, identity, "withdraw")
        confirm_acceptance(self.path, proof, note=None, actor="synthetic")
        with read_snapshot(self.path) as db:
            projected = _Comparison(db).project(db)
            self.assertEqual(next(item.disposition for item in projected.results if item.key == row.key), "outstanding")

    def test_target_and_group_rekeys_validate_the_final_shared_namespace(self):
        from hasset.migration_intent import latest_migration_intent

        group_catalogue = GroupCatalogue(self.path)
        with read_snapshot(self.path) as db:
            domain = db.execute("SELECT domain_id FROM expected_entity_definitions WHERE id=?",
                                (self.expected["definition_id"],)).fetchone()[0]
        prefix, sequence = self.expected["asset_identifier"].split("_", 1)
        catalogue = self.fixture.fixture.catalogue
        group_class = catalogue.save_register("group_classes", {"code": prefix[:-1], "display_name": "Fixture Group Class"})
        controller = catalogue.save_register("controllers", {"code": prefix[-1], "display_name": "Fixture Controller"})
        group = group_catalogue.commit(group_catalogue.preview({
            "kind": "group", "action": "create", "group_class_id": group_class,
            "controller_id": controller, "domain_id": domain,
            "technical_id": f"{sequence}_beta", "display_name": "Group namespace holder",
        }))
        intent = latest_migration_intent(self.path)
        intent["models"][0]["concurrent"] = True
        intent["survivors"] = [{"asset": self.expected["asset_id"], "definition": self.expected["definition_id"],
                                "entity": self.legacy_id, "integration": self.integration}]
        command = str(uuid4())
        _, digest = preview_migration_intent(self.path, command=command, reason="Synthetic concurrent review", intent=intent)
        save_migration_intent(self.path, command=command, reason="Synthetic concurrent review", intent=intent, digest=digest,
                             reviewed_by="synthetic")
        self.activate()
        integration = self.row("Intended Integrations", "Update", UUID=self.integration, Code="beta")
        with self.assertRaises(ImportDiagnostics):
            self.make_stage([integration])
        _, stage = self.make_stage([integration, self.row("Groups", "Update", UUID=group, **{"Technical ID": "spare"})])
        commit_stage(self.path, stage, lambda: None)
        with read_snapshot(self.path) as db:
            entity = db.execute("SELECT expected_entity_id FROM expected_entities WHERE id=?", (self.legacy_id,)).fetchone()[0]
            self.assertEqual(entity, self.expected["identifier"] + "_beta")
            self.assertTrue(group_catalogue.get(group)["expected_entity_id"].endswith("_spare"))
