"""Synthetic integration cases for the isolated v2 comparison."""

from html import unescape
import re
import sqlite3
import unittest
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from ha_registry_fixture import ReportedRegistry, _entity
from hasset.catalogue import ValidationError
from hasset.database import connect
from hasset.ha_associations import commit_association, preview_association
from hasset.ha_client import GroupEvidence
from hasset.ha_refresh import begin_refresh, fail_refresh
from hasset.ha_registers import edit_scope
from hasset.observation_continuity import declare_break, preview_break
from hasset.reconciliation import findings_view
from hasset.reconciliation_acceptances import action_preview, commit_action
from hasset.staged_association import Workspace, confirm as confirm_links
from hasset.staged_catalogue import (
    Integration, ModelIntent, Selection, Survivor, confirm, create_preview_copy, preview,
)
from hasset.staged_inspection import Inspection
from hasset.staged_links import create_link_store
from hasset.staged_reconciliation import Reference, preview_reconciliation
from hasset.staged_reconciliation_results import Evidence, Projection, Result, ResultKey
from ingress_test_client import create_app
import test_ha_discovery


class StagedReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.source = test_ha_discovery.DiscoveryTests()
        self.addCleanup(self.source.doCleanups)
        self.source.setUp()
        self.fixture = self.source.fixture
        self.original = self.source.path
        self.path = self.original.with_name("reconciliation-preview.sqlite3")
        self.domain = self.fixture.domain("light")
        self.definition = self.fixture.definition(self.domain)
        self.asset = self.fixture.fixture.create()
        self.expectation = self.fixture.rows(asset_id=self.asset)[0]
        self.target = Reference("expected_entity", self.expectation["id"])
        self.owner = Reference("asset", self.asset)
        self.lights = Integration(str(uuid4()), "lighting", "Lighting", "lights")
        self.bridge = Integration(str(uuid4()), "bridge", "Bridge", "bridge")

    def stage(self, *, cells=None, selections=None, models=()):
        if not self.path.exists():
            create_preview_copy(self.original, self.path)
        self.source.path = self.path
        default_cells = ((self.definition["id"], self.lights.id), (self.definition["id"], self.bridge.id))
        confirm(self.path, preview(
            self.path, reason="Synthetic staged comparison", integrations=(self.lights, self.bridge),
            models=(ModelIntent(self.fixture.model, False, (self.lights.id, self.bridge.id),
                                default_cells if cells is None else cells), *models),
            selections=(Selection(self.asset, (self.lights.id,)),) if selections is None else selections,
        ))

    def capture(self):
        self.source.publish()
        for domain in ("lights", "bridge", "group"):
            current = self.source.row("integrations", domain)
            if not current["flag"]:
                self.source.include(domain)

    def entity_link(self, key="e1", expected=None):
        self.source.link_reconciliation_entity(key, "entity", expected or self.target.id)

    def device_link(self, key="child", asset=None):
        commit_association(preview_association(dict(
            kind="devices", action="create", observation_id=self.source.row("devices", key)["id"],
            target_kind="asset", target_id=asset or self.asset,
        ), self.source.path), self.source.path)

    def add_entity(self, key, full_id, *, platform="lights", device=None, entry=None):
        self.source.core.rows["config/entity_registry/list"].append(
            _entity(key, full_id, platform, device=device, entry=entry)
        )
        self.source.core.rows["entity/source"][full_id] = {"domain": platform}

    def remove_entity(self, key):
        rows = self.source.core.rows["config/entity_registry/list"]
        row = next(row for row in rows if row["id"] == key)
        rows.remove(row)
        self.source.core.rows["entity/source"].pop(row["entity_id"], None)

    def rows(self, kind, *, reference=None):
        return preview_reconciliation(self.path).findings(kinds=(kind,), reference=reference).rows

    def test_no_capture_held_mixed_and_explicit_empty_intent(self):
        with self.assertRaisesRegex(ValidationError, "isolated"):
            preview_reconciliation(self.original)
        self.fixture.definition(self.domain, suffix="held")
        empty_model = self.fixture.fixture.make_model(2)
        empty = self.fixture.fixture.create(model=empty_model)
        self.stage(models=(ModelIntent(empty_model, False, (), ()),),
                   selections=(Selection(self.asset, (self.lights.id,)), Selection(empty, ())))
        result = preview_reconciliation(self.path)
        self.assertEqual(result.evidence.freshness, "unavailable")
        self.assertEqual(result.integrations[0].state, "unavailable")
        self.assertEqual({row.state for row in result.expected}, {"active", "held"})
        self.assertEqual(len(self.rows("held_expectation", reference=self.owner)), 1)
        self.assertEqual(len(self.rows("unresolved_intent", reference=Reference("asset", empty))), 0)
        self.assertTrue(any(row.key.endpoints == (Reference("asset", empty),) for row in result.results))
        self.assertFalse(self.rows("missing_no_candidate"))

    def test_exact_free_then_occupied_and_unrelated_confirmed_pair(self):
        self.add_entity("exact", self.expectation["expected_entity_id"], entry="lighting")
        self.capture()
        self.stage()
        actual = Reference("ha_entity", self.source.row("entities", "exact")["id"])
        suggestion, = self.rows("suggested_match", reference=self.target)
        self.assertIn(actual, suggestion.key.endpoints)
        self.assertEqual(self.rows("suggested_match", reference=actual), (suggestion,))
        self.assertFalse(self.rows("unassociated", reference=actual))
        self.assertFalse(self.rows("missing_no_candidate", reference=self.target))
        self.entity_link()
        claim, = self.rows("association_claim", reference=self.target)
        self.assertIn(actual, claim.key.endpoints)
        self.assertTrue(self.rows("naming", reference=self.target))
        self.assertFalse(self.rows("suggested_match"))
        self.assertFalse(self.rows("unassociated", reference=actual))

    def test_occupied_actual_slot_keeps_holder_and_represented_coverage(self):
        other = self.fixture.fixture.create(sequence=2)
        other_target = self.fixture.rows(asset_id=other)[0]["id"]
        self.add_entity("exact", self.expectation["expected_entity_id"])
        self.capture()
        self.entity_link("exact", other_target)
        self.stage(selections=(Selection(self.asset, (self.lights.id,)), Selection(other, (self.lights.id,))))
        claim, = self.rows("association_claim", reference=self.target)
        self.assertIn(Reference("expected_entity", other_target), claim.related)
        self.assertTrue(self.rows("naming", reference=Reference("expected_entity", other_target)))
        self.assertFalse(self.rows("missing_no_candidate", reference=self.target))
        actual_row = self.source.row("entities", "exact")
        edit_scope("entities", [(actual_row["id"], actual_row["flag_revision"])], 1, self.path)
        self.assertFalse(self.rows("association_claim", reference=self.target))
        context, = self.rows("identifier_unresolved", reference=self.target)
        self.assertIn(Reference("expected_entity", other_target), context.related)
        self.assertFalse(self.rows("missing_no_candidate", reference=self.target))

    def test_missing_variants_failed_refresh_and_last_resolved_device_scope(self):
        self.capture()
        self.device_link()
        self.stage()
        self.assertEqual(len(self.rows("missing_no_candidate", reference=self.target)), 1)
        self.entity_link()
        first = preview_reconciliation(self.path)
        fail_refresh(begin_refresh(self.path), "timeout", None, self.path, summary="Synthetic timeout")
        stale = preview_reconciliation(self.path)
        self.assertEqual((stale.evidence.freshness, stale.evidence.generation, stale.evidence.reason),
                         ("stale", first.evidence.generation, "Synthetic timeout"))
        self.assertFalse(self.rows("missing_linked"))
        self.remove_entity("e1")
        self.source.core.rows["config/device_registry/list"].pop()
        self.capture()
        missing = self.rows("missing_linked", reference=self.owner)
        self.assertEqual({row.key.endpoints[-1].kind for row in missing}, {"ha_device", "ha_entity"})
        self.assertEqual(preview_reconciliation(self.path).findings(categories=("Missing",)).rows, missing)
        generation = preview_reconciliation(self.path).evidence.generation
        fail_refresh(begin_refresh(self.path), "timeout", None, self.path)
        self.assertEqual(self.rows("missing_linked", reference=self.owner), missing)
        self.assertEqual(preview_reconciliation(self.path).evidence.generation, generation)
        declare_break(preview_break(self.path), declared_by="synthetic", path=self.path)
        self.assertFalse(self.rows("missing_linked"))
        self.assertEqual(preview_reconciliation(self.path).evidence.freshness, "unavailable")

    def test_device_only_entity_only_independent_integration_and_extra_entity(self):
        registry = self.source.core.rows["config_entries/get"]
        registry.append({"entry_id": "lighting2", "domain": "lights", "title": "Other entry"})
        self.add_entity("extra", "light.extra", device="child", entry="lighting2")
        self.capture()
        self.device_link()
        self.stage(selections=(Selection(self.asset, (self.bridge.id,)),))
        coverage, = preview_reconciliation(self.path).integrations
        self.assertEqual(coverage.state, "represented")
        self.assertEqual(tuple(ref.kind for ref in coverage.endpoints), ("ha_device",))
        self.assertEqual(coverage.comparable, ())
        self.assertTrue(self.rows("missing_no_candidate", reference=self.target))
        self.entity_link()
        self.assertTrue(self.rows("naming", reference=self.target))
        self.assertTrue(self.rows("integration_discrepancy", reference=self.target))
        observed = {row.native_key: row for row in preview_reconciliation(self.path).observed}
        extra = observed["extra"]
        self.assertEqual((extra.domain, extra.entry_key, extra.device_asset), ("lights", "lighting2", self.owner))
        self.assertIsNone(extra.linked_target)
        extra_finding, = self.rows("unassociated", reference=extra.endpoint)
        self.assertIsNone(extra_finding.owner)
        self.stage()
        coverage, = preview_reconciliation(self.path).integrations
        self.assertEqual(coverage.state, "represented")
        self.assertEqual(tuple(ref.kind for ref in coverage.endpoints), ("ha_entity",))
        self.assertEqual(coverage.comparable, (self.target,))

    def test_cross_integration_device_exclusion_and_unresolved_scope(self):
        self.add_entity("unresolved", self.expectation["expected_entity_id"], entry="unknown", device="unknown")
        self.source.publish()
        self.source.include("lights")
        self.stage()
        self.assertFalse(self.rows("missing_no_candidate"))
        self.assertTrue(self.rows("identifier_unresolved", reference=self.target))
        self.entity_link()
        view = preview_reconciliation(self.path)
        by_key = {row.native_key: row for row in view.observed}
        self.assertEqual((by_key["child"].state, by_key["e1"].state, by_key["e2"].state),
                         ("excluded", "comparable", "comparable"))
        dev = self.source.row("devices", "child")
        edit_scope("devices", [(dev["id"], dev["flag_revision"])], 1, self.path)
        by_key = {row.native_key: row for row in preview_reconciliation(self.path).observed}
        self.assertEqual(by_key["e1"].state, "excluded")
        self.assertEqual(by_key["e2"].state, "comparable")
        self.assertIsNone(by_key["e2"].device)
        self.assertFalse(self.rows("naming"))

    def test_asset_inspection_nests_extra_entities_without_assigning_ownership(self):
        self.add_entity("extra", "light.extra", device="child", entry="bridge")
        self.capture()
        self.device_link()
        self.stage()
        projection = preview_reconciliation(self.path)
        by_key = {row.native_key: row for row in projection.observed}
        inspection = Inspection(projection)
        groups = list(inspection.for_asset(self.owner))
        rows = [endpoint for group in groups for entry in group.entries
                for endpoint in (*entry.entities, *(child for device in entry.devices for child in device.entities))]
        extra, = [row for row in rows if row.observation.endpoint == by_key["extra"].endpoint]
        self.assertTrue(extra.attachment_only)
        self.assertIsNone(extra.expected)
        self.assertIsNone(extra.observation.linked_target)
        self.assertEqual(list(inspection.expected_only(self.owner))[0].disposition, "Absent")
        self.assertEqual(len(rows), len({row.observation.endpoint for row in rows}))

    def test_confirm_entity_then_reenter_with_existing_only_device_support(self):
        self.remove_entity("e1")
        self.add_entity("e1", self.expectation["expected_entity_id"], device="child", entry="lighting")
        self.capture()
        self.stage()
        with connect(self.path) as db:
            workspace = Workspace(db)
            entity, = workspace.exact_proposals()
            selection = workspace.inspect([entity["pair"]])
            selected_only, = selection["devices"]
            self.assertEqual([row["source"] for row in selected_only["support"]], ["Selected exact Entity"])
            proof = workspace.review(selection)
        first = confirm_links(self.path, proof)
        self.assertEqual(confirm_links(self.path, proof), first)
        self.assertFalse(self.rows("suggested_match", reference=self.target))
        self.assertTrue(self.rows("device_consistency", reference=self.owner))
        with connect(self.path) as db:
            workspace = Workspace(db)
            existing_only, = workspace.inspect([])["devices"]
            self.assertEqual([row["source"] for row in existing_only["support"]], ["Confirmed Entity link"])
            proof = workspace.review(workspace.inspect([existing_only["pair"]]))
        confirm_links(self.path, proof)
        self.assertFalse(self.rows("device_consistency", reference=self.owner))
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM staged_association_creates").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM ha_association_identities").fetchone()[0], 0)
        with connect(self.original) as db:
            self.assertFalse(db.execute("SELECT 1 FROM staged_preview_copy").fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM ha_association_identities").fetchone()[0], 0)

    def test_exclusion_after_review_rejects_entire_staged_batch(self):
        self.remove_entity("e1")
        self.add_entity("e1", self.expectation["expected_entity_id"], device="child", entry="lighting")
        self.capture()
        self.stage()
        with connect(self.path) as db:
            workspace = Workspace(db)
            entity, = workspace.exact_proposals()
            device, = workspace.inspect([entity["pair"]])["devices"]
            proof = workspace.review(workspace.inspect([entity["pair"], device["pair"]]))
        observed = self.source.row("devices", "child")
        edit_scope("devices", [(observed["id"], observed["flag_revision"])], 1, self.path)
        with self.assertRaisesRegex(ValidationError, "evidence changed"):
            confirm_links(self.path, proof)
        with connect(self.path) as db:
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_schema WHERE name='staged_association_creates'").fetchone())

    def test_joint_confirmation_rolls_back_an_insert_and_retries_on_new_target_uuid(self):
        self.stage()
        model = ModelIntent(self.fixture.model, True, (self.lights.id, self.bridge.id),
                            ((self.definition["id"], self.lights.id), (self.definition["id"], self.bridge.id)))
        survivor = Survivor(self.asset, self.definition["id"], self.target.id, self.lights.id)
        plan = preview(self.path, reason="Synthetic concurrent representations", integrations=(self.lights, self.bridge),
                       models=(model,), selections=(Selection(self.asset, (self.lights.id, self.bridge.id)),),
                       survivors=(survivor,))
        confirm(self.path, plan)
        new = next(item.after for item in plan.impacts if item.after.integration == self.bridge.id)
        self.assertNotEqual(new.id, self.target.id)
        self.add_entity("second", new.identifier, platform="bridge", device="child", entry="bridge")
        self.capture()
        with connect(self.path, write=True) as db:
            workspace = Workspace(db)
            entity, = workspace.exact_proposals()
            device, = workspace.inspect([entity["pair"]])["devices"]
            proof = workspace.review(workspace.inspect([entity["pair"], device["pair"]]))
            create_link_store(db)
            db.execute("""CREATE TRIGGER fail_fixture_batch BEFORE INSERT ON staged_association_creates
                WHEN NEW.observed_kind='ha_entity' AND EXISTS(SELECT 1 FROM staged_association_creates)
                BEGIN SELECT RAISE(ABORT,'synthetic write failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic write failure"):
            confirm_links(self.path, proof)
        with connect(self.path, write=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM staged_association_creates").fetchone()[0], 0)
            db.execute("DROP TRIGGER fail_fixture_batch")
        _, committed = confirm_links(self.path, proof)
        self.assertEqual(len(committed), 2)
        self.assertFalse(self.rows("suggested_match", reference=Reference("expected_entity", new.id)))
        with connect(self.path) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM expected_entities WHERE id=?", (new.id,)).fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM ha_association_identities").fetchone()[0], 0)

    def test_six_outstanding_two_context_count_before_paging(self):
        owners = [self.owner, Reference("asset", str(uuid4())), None]
        rows = tuple(Result(ResultKey("unassociated" if i < 6 else "linked_unavailable", 1, "registry",
                                      (Reference("ha_entity", str(uuid4())),)), "incomplete",
                            "outstanding" if i < 6 else "context", "Synthetic evidence", owners[i % 3])
                     for i in range(8))
        projection = Projection(Evidence(1, None, None, "unavailable", None), rows, (), (), (), (), ())
        page = projection.findings(offset=2, limit=2)
        self.assertEqual(len(page.rows), 2)
        counts = page.filtered_counts
        self.assertEqual((counts.outstanding, counts.context, counts.total), (6, 2, 8))
        self.assertEqual((counts.affected_owners, counts.unattributed_outstanding), (2, 2))

    def test_review_projects_entity_conflict_with_existing_device_owner(self):
        other = self.fixture.fixture.create(sequence="10")
        target = self.fixture.rows(asset_id=other)[0]["id"]
        self.capture()
        self.device_link()
        self.stage(selections=(Selection(self.asset, (self.lights.id,)), Selection(other, (self.lights.id,))))
        actual = self.source.row("entities", "e1")["id"]
        child = self.source.row("devices", "child")["id"]
        with connect(self.path) as db:
            workspace = Workspace(db)
            proof, effects = workspace.review(workspace.inspect([("manual", "entity", target, actual)]), with_effects=True)
        conflicts = [after for before, after in effects["findings"]
                     if before is None and after.key.kind == "device_consistency"]
        conflict, = conflicts
        self.assertEqual(conflict.key.endpoints, (Reference("ha_device", child), Reference("asset", other)))
        self.assertIn(self.owner, conflict.related)
        self.assertFalse(self.rows("device_consistency"))
        confirm_links(self.path, proof)
        self.assertEqual(self.rows("device_consistency"), (conflict,))

    def test_review_projects_manual_device_conflict_with_confirmed_entity_owner(self):
        other = self.fixture.fixture.create(sequence="10")
        self.capture()
        self.entity_link()
        self.stage(selections=(Selection(self.asset, (self.lights.id,)), Selection(other, (self.lights.id,))))
        child = self.source.row("devices", "child")["id"]
        with connect(self.path) as db:
            workspace = Workspace(db)
            result = workspace.inspect([("manual", "asset", other, child)])
            support, = result["items"][0]["support"]
            self.assertEqual(support["owner"], self.asset)
            proof, effects = workspace.review(result, with_effects=True)
        before, after = next(pair for pair in effects["findings"] if pair[1] and pair[1].key.kind == "device_consistency")
        self.assertIn("no Asset link", before.reason)
        self.assertIn("different Asset", after.reason)
        self.assertIn(Reference("asset", other), after.related)
        self.device_link()
        with self.assertRaisesRegex(ValidationError, "evidence changed"):
            confirm_links(self.path, proof)

    def test_review_projects_acceptance_removal_when_member_gets_an_association(self):
        self.source.core.rest["group.house"] = GroupEvidence(("light.example",), "state_entity_id")
        self.capture()
        _, owner = self.source.create_reconciliation_group()
        self.source.link_reconciliation_entity("e4", "group", owner)
        legacy = findings_view({"expected_id": owner, "category": "membership", "status": "all"},
                               self.original)["rows"]
        unexpected = next(row for row in legacy if row.kind == "unexpected_direct_edge")
        _, acceptance = action_preview("accept", unexpected.acceptance_key, self.original)
        commit_action(acceptance, path=self.original)
        self.stage()
        actual = self.source.row("entities", "e1")["id"]
        with connect(self.path) as db:
            workspace = Workspace(db)
            result = workspace.inspect([("manual", "entity", self.target.id, actual)])
            proof, effects = workspace.review(result, with_effects=True)
        before, after = effects["acceptances"][0]
        self.assertEqual((before.disposition, after.disposition), ("retained", "removed"))
        self.assertEqual(preview_reconciliation(self.path).acceptance_counts, {"retained": 1})
        confirm_links(self.path, proof)
        self.assertEqual(preview_reconciliation(self.path).acceptance_counts, {"removed": 1})

    def test_fixture_ingress_views_and_explicit_joint_confirmation(self):
        self.remove_entity("e1")
        self.add_entity("e1", self.expectation["expected_entity_id"], device="child", entry="lighting")
        self.capture()
        self.stage()
        options = dict(headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"}, base_url="https://hasset.example")
        with self.assertRaisesRegex(ValidationError, "isolated"):
            create_app({}, database_path=self.original, staged_fixture=True)
        normal = create_app({}, database_path=self.path).test_client()
        self.assertEqual(normal.get("/staged/assets", **options).status_code, 404)
        client = create_app({}, database_path=self.path, staged_fixture=True).test_client()
        self.assertEqual(client.get("/staged/assets").status_code, 403)
        for url in ("/staged/assets", f"/staged/assets/{self.asset}", "/staged/integrations",
                    "/staged/integrations/lights", "/staged/reconciliation", "/staged/bulk"):
            with self.subTest(url=url):
                self.assertEqual(client.get(url, **options).status_code, 200)

        filtered = client.get("/staged/reconciliation", query_string={"disposition": "outstanding"}, **options)
        entry = re.search(r'href="([^"]+)">Review association for this finding', filtered.get_data(as_text=True))[1]
        query = urlsplit(unescape(entry)).query
        workspace = client.get("/staged/associations?" + query, **options)
        back = re.search(r'href="([^"]+)">Return to Reconciliation', workspace.get_data(as_text=True))[1]
        self.assertEqual(parse_qs(urlsplit(unescape(back)).query)["disposition"], ["outstanding"])

        def proof_from(response, *, review=False):
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            html = response.get_data(as_text=True)
            proof = re.findall(r'name="preview" value="([^"]+)"', html)[-1 if review else 0]
            csrf = re.search(r'name="_csrf" value="([^"]+)"', html)[1]
            return dict(preview=proof, _csrf=csrf)

        url = "/staged/associations"
        response = client.get(url, query_string=dict(origin="asset", value=self.asset), **options)
        draft = proof_from(response)
        selection = re.search(r'name="proposal" value="(exact,[^"]+)"', response.get_data(as_text=True))[1]
        response = client.post(url, data=draft | {"action": "apply_page", "proposal": selection}, **options)
        draft = proof_from(response)
        response = client.post(url, data=draft | {"action": "widen"}, **options)
        self.assertIn("1 selected", response.get_data(as_text=True))
        derived = re.search(r'name="proposal" value="(derived,[^"]+)"', response.get_data(as_text=True))[1]
        draft = proof_from(response)
        draft = proof_from(client.post(url, data=draft | {"action": "apply_page", "proposal": [selection, derived]}, **options))
        proof = proof_from(client.post(url, data=draft | {"action": "review"}, **options), review=True)
        self.assertTrue(self.rows("suggested_match", reference=self.target))
        tampered = proof | {"preview": proof["preview"] + "a"}
        self.assertEqual(client.post(url + "/confirm", data=tampered, **options).status_code, 409)
        response = client.post(url + "/confirm", data=proof, **options)
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.location.endswith(f"/staged/assets/{self.asset}"))
        self.assertFalse(self.rows("suggested_match", reference=self.target))
        self.assertFalse(self.rows("device_consistency", reference=self.owner))

    def test_retired_cell_inside_selected_integration(self):
        other = self.fixture.definition(self.domain, suffix="additional")
        self.capture()
        self.entity_link()
        self.stage(cells=((self.definition["id"], self.lights.id), (other["id"], self.lights.id)))
        self.stage(cells=((other["id"], self.lights.id),))
        unexpected, = self.rows("unexpected", reference=self.target)
        self.assertEqual(unexpected.owner, self.owner)
        self.assertTrue(self.rows("held_expectation", reference=self.target))
        self.assertFalse(self.rows("unassociated", reference=unexpected.key.endpoints[-1]))
        self.assertEqual(preview_reconciliation(self.path).integrations[0].state, "represented")

    def test_counts_filter_paging_and_coalesced_device_consistency(self):
        other = self.fixture.definition(self.domain, suffix="additional")
        other_target = next(row["id"] for row in self.fixture.rows(asset_id=self.asset) if row["definition_id"] == other["id"])
        self.add_entity("second", "light.second", device="child", entry="lighting")
        self.capture()
        self.entity_link()
        self.entity_link("second", other_target)
        self.stage(cells=((self.definition["id"], self.lights.id), (other["id"], self.lights.id)))
        child = Reference("ha_device", self.source.row("devices", "child")["id"])
        consistency, = self.rows("device_consistency", reference=child)
        self.assertIn(self.target, consistency.related)
        self.assertIn(Reference("expected_entity", other_target), consistency.related)
        self.assertFalse(self.rows("unassociated", reference=child))
        first = preview_reconciliation(self.path)
        whole = first.findings(reference=self.owner, limit=100)
        page = first.findings(reference=self.owner, offset=1, limit=1)
        self.assertEqual(page.rows, whole.rows[1:2])
        self.assertEqual(page.filtered_counts, whole.filtered_counts)
        self.assertEqual(page.filtered_counts.affected_owners, 1)
        counts = page.global_counts
        self.assertEqual(counts.total, counts.outstanding + counts.accepted + counts.context)
        self.assertGreater(counts.unattributed_outstanding, 0)
        for key in ("config_entries/get", "config/device_registry/list", "config/entity_registry/list"):
            self.source.core.rows[key].reverse()
        self.capture()
        self.assertEqual(first.results, preview_reconciliation(self.path).results)

    def test_acceptance_retained_suspended_material_change_and_no_writes(self):
        self.capture()
        self.entity_link()
        expected = self.target.id
        legacy = findings_view({"expected_id": expected, "status": "all"}, self.original)["rows"]
        name = next(row for row in legacy if row.kind == "entity_id")
        _, proof = action_preview("accept", name.acceptance_key, self.original)
        commit_action(proof, note="Synthetic intentional difference", path=self.original)
        self.stage()
        before = self.path.read_bytes()
        original = self.original.read_bytes()
        report = preview_reconciliation(self.path)
        self.assertEqual(report.acceptance_counts, {"retained": 1})
        self.assertEqual(self.rows("naming")[0].disposition, "accepted")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.original.read_bytes(), original)
        actual = self.source.row("entities", "e1")
        edit_scope("entities", [(actual["id"], actual["flag_revision"])], 1, self.path)
        self.assertEqual(preview_reconciliation(self.path).acceptance_counts, {"suspended": 1})
        self.stage(cells=((self.definition["id"], self.lights.id),))
        with connect(self.path, write=True, revalidate=False) as db:
            db.execute("UPDATE staged_expected_entities SET identifier='light.changed' WHERE id=?", (expected,))
        self.assertEqual(preview_reconciliation(self.path).acceptance_counts, {"removed": 1})
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT note FROM reconciliation_acceptances").fetchone()[0],
                             "Synthetic intentional difference")

    def test_native_and_reported_group_empty_scope_and_no_name_comparison(self):
        self.source.core = ReportedRegistry()
        self.capture()
        self.source.include("zha")
        _, owner = self.source.create_reconciliation_group("light")
        self.source.link_reconciliation_entity("light.zha", "group", owner)
        self.stage()
        group = Reference("group", owner)
        result = preview_reconciliation(self.path)
        membership = [row for row in result.results if row.key.scope == "reported_membership/zha"]
        self.assertEqual(len(membership), 1)
        self.assertEqual(membership[0].disposition, "coverage")
        self.assertTrue(membership[0].operands)
        self.assertEqual(len(self.rows("naming", reference=group)), 1)
        self.assertFalse(self.rows("group_membership", reference=group))

    def test_device_less_confirmed_exact_name_wrong_integration_and_coalesced_entries(self):
        extra = self.fixture.definition(self.domain, suffix="second")
        second = next(row for row in self.fixture.rows(asset_id=self.asset) if row["definition_id"] == extra["id"])
        registry = self.source.core.rows["config_entries/get"]
        registry.append({"entry_id": "lighting2", "domain": "lights", "title": "Other entry"})
        self.add_entity("exact", self.expectation["expected_entity_id"], entry="lighting")
        self.add_entity("second", second["expected_entity_id"], entry="lighting2")
        self.capture()
        self.entity_link("exact")
        self.entity_link("second", second["id"])
        cells = tuple((definition, integration) for definition in (self.definition["id"], extra["id"])
                      for integration in (self.lights.id, self.bridge.id))
        self.stage(cells=cells, selections=(Selection(self.asset, (self.bridge.id,)),))
        projection = preview_reconciliation(self.path)
        self.assertFalse(self.rows("naming", reference=self.owner))
        self.assertFalse(self.rows("device_consistency", reference=self.owner))
        self.assertEqual(len(self.rows("integration_discrepancy", reference=self.owner)), 2)
        self.assertFalse(self.rows("integration_gap", reference=self.owner))
        coverage, = projection.actual_integrations
        self.assertEqual(coverage.integration, Reference("integration", self.lights.id))
        self.assertEqual(len(coverage.endpoints), 2)
        self.assertEqual(projection.integrations[0].state, "unconfirmed")

    def test_presence_acceptance_and_obsolete_group_name(self):
        self.source.core = ReportedRegistry()
        self.capture()
        self.source.include("zha")
        _, owner = self.source.create_reconciliation_group("light")
        self.entity_link()
        self.source.link_reconciliation_entity("light.zha", "group", owner)
        self.device_link()
        self.remove_entity("e1")
        self.source.core.rows["config/device_registry/list"].pop(1)
        self.source.core.expansion["group.expanded"] = []
        self.capture()
        group = Reference("group", owner)
        asset_rows = findings_view({"expected_id": self.asset, "status": "all"}, self.original)["rows"]
        group_rows = findings_view({"expected_id": owner, "status": "all"}, self.original)["rows"]
        selected = [next(row for row in asset_rows if row.kind == "device_missing"),
                    next(row for row in group_rows if row.kind == "entity_name")]
        for row in selected:
            _, proof = action_preview("accept", row.acceptance_key, self.original)
            commit_action(proof, note="Synthetic difference", path=self.original)
        self.stage()
        self.assertEqual(preview_reconciliation(self.path).acceptance_counts, {"obsolete": 1, "retained": 1})
        self.assertTrue(self.rows("naming", reference=group))
        self.assertEqual(self.rows("missing_linked", reference=self.owner)[0].disposition, "accepted")

    def test_native_group_direct_extra_with_acceptance_uses_group_owner(self):
        core = self.source.core
        core.rest["group.house"] = GroupEvidence(("light.example",), "state_entity_id")
        self.capture()
        _, owner = self.source.create_reconciliation_group()
        self.source.link_reconciliation_entity("e4", "group", owner)
        group = Reference("group", owner)
        legacy = findings_view({"expected_id": owner, "category": "membership", "status": "all"},
                               self.original)["rows"]
        unexpected = next(row for row in legacy if row.kind == "unexpected_direct_edge")
        _, proof = action_preview("accept", unexpected.acceptance_key, self.original)
        commit_action(proof, path=self.original)
        self.stage()
        finding, = self.rows("group_membership", reference=group)
        self.assertEqual((finding.owner, finding.key.scope, finding.disposition),
                         (group, "direct_membership", "accepted"))
        core.rest["group.house"] = GroupEvidence(None, "state_not_found")
        self.capture()
        self.assertEqual(preview_reconciliation(self.path).acceptance_counts, {"suspended": 1})
        core.rest["group.house"] = GroupEvidence((), "state_entity_id")
        self.capture()
        self.assertFalse(self.rows("group_membership", reference=group))
