"""Synthetic database and Ingress regression coverage for bulk association."""

from concurrent.futures import ThreadPoolExecutor
from html import unescape
from pathlib import Path
import re
import shutil
import sqlite3
import time
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from itsdangerous import URLSafeTimedSerializer
from werkzeug.datastructures import MultiDict

from bulk_page_fixture import seed_bulk_page_fixture

from ha_registry_fixture import _entity
from hasset.catalogue import ValidationError
from hasset.database import SCHEMA_VERSION, connect, initialize, read_snapshot
from hasset.ha_associations import AssociationPreviewChanged, commit_association, preview_association
from hasset.ha_bulk_associations import (
    MAX_PROOF, _exact, build_proof, canonical, commit_bulk, exact_page, inspect_selection,
)
from hasset.ha_refresh import begin_refresh, capture_status, fail_refresh
from hasset.ha_registers import edit_scope
from hasset.observation_continuity import declare_break, preview_break
from hasset.reconciliation import findings_view
from hasset.reconciliation_acceptances import action_preview, commit_action
from ingress_test_client import create_app
import test_ha_discovery

URL = "/home-assistant/bulk-association"
PREFIX = "/api/hassio_ingress/synthetic"


class BulkDraft:
    """Submit the rendered form, including the current page and selected pairs."""

    def __init__(self, path):
        self.client = create_app({}, database_path=path).test_client()
        self.ingress = dict(headers={"X-Ingress-Path": PREFIX, "X-Remote-User-ID": "synthetic"},
                            environ_overrides={"REMOTE_ADDR": "172.30.32.2"}, base_url="https://hasset.example")
        self.response = self.client.get(URL, **self.ingress)

    @property
    def html(self):
        return self.response.get_data(as_text=True)

    def form(self):
        return MultiDict((name, unescape(value)) for name, value in
                         re.findall(r'<input[^>]* name="([^"]+)" value="([^"]*)"', self.html))

    def post(self, action, **overrides):
        form = self.form()
        for name, value in overrides.items():
            form.setlist(name, value if isinstance(value, list) else [value])
        form["action"] = action
        self.response = self.client.post(URL, data=form, **self.ingress)
        return self.response.status_code

    def selected(self):
        return set(self.form().getlist("selected"))


class BulkTests(unittest.TestCase):
    def setUp(self):
        fixture = test_ha_discovery.DiscoveryTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture, self.path = fixture.fixture, fixture.path
        self.publish, self.row, self.include = fixture.publish, fixture.row, fixture.include
        self.group = fixture.create_reconciliation_group
        self.core = fixture.core
        self.domain = self.fixture.domain("light")
        self.fixture.definition(self.domain)
        self.asset = self.fixture.fixture.create()

    def matching(self, expected, native, device="child"):
        self.core.rows["config/entity_registry/list"].append(
            _entity(native, expected, "lights", device=device, entry="lighting")
        )

    def collect(self):
        self.publish()
        self.include("lights")
        self.include("bridge")

    def expected(self, asset=None):
        return self.fixture.rows(asset_id=asset or self.asset)[0]

    def pair(self, expected, native, basis="exact", target="entity"):
        return basis, target, expected, self.row("entities" if target != "asset" else "devices", native)["id"]

    def review(self, pairs, *, proof=False):
        with read_snapshot(self.path) as db:
            capture = capture_status(db)
            result = inspect_selection(db, pairs, capture)
            return build_proof(result, capture) if proof else result

    def basic(self):
        expected = self.expected()
        self.matching(expected["expected_entity_id"], "exact")
        self.collect()
        entity = self.pair(expected["id"], "exact")
        return entity, self.pair(self.asset, "child", "derived", "asset")

    def counts(self, path=None):
        with connect(path or self.path) as db:
            return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                         for table in ("ha_device_associations", "ha_entity_associations",
                                       "ha_association_identities", "ha_association_events"))

    def test_exact_typed_endpoints_and_manual_non_exact(self):
        item = self.expected()
        _, group = self.group()
        with connect(self.path) as db:
            group_id = db.execute("SELECT expected_entity_id FROM groups WHERE id=?", (group,)).fetchone()[0]
        self.matching(group_id, "group-exact", device=None)
        self.matching(item["expected_entity_id"] + "_suffix", "partial")
        self.collect()
        with read_snapshot(self.path) as db:
            result, more = exact_page(db, capture_status(db), "", 1)
        self.assertFalse(more)
        self.assertEqual([row["pair"][1] for row in result if not row["reason"]], ["group"])
        self.assertTrue(self.review([self.pair(item["id"], "partial")])["errors"])
        manual = self.pair(item["id"], "partial", "manual")
        manual_result = self.review([manual])
        self.assertFalse(manual_result["errors"])
        self.assertEqual(manual_result["proposals"], [])
        group_pair = self.pair(group, "group-exact", target="group")
        self.assertFalse(self.review([group_pair])["proposals"])
        self.assertTrue(self.review([self.pair(group, "partial", "manual", "group")])["errors"])
        self.assertEqual(commit_bulk(self.review([manual, group_pair], proof=True), self.path), (2, 0))
        with read_snapshot(self.path) as db:
            rows, _ = exact_page(db, capture_status(db), "", 1)
        self.assertEqual(rows[0]["reason"], "Already associated")

    def test_exact_claim_comparison_preserves_case_and_whitespace(self):
        entity, _ = self.basic()
        actual = self.row("entities", "exact")
        identifier = self.expected()["expected_entity_id"]
        self.assertEqual(entity[3], actual["id"])
        with read_snapshot(self.path) as db:
            generation = capture_status(db)["generation"]
            self.assertTrue(_exact(db, generation, identifier, actual))
            for changed in (identifier.upper(), " " + identifier, identifier + " "):
                self.assertFalse(_exact(db, generation, changed, actual))

    def test_device_evidence_conflicts_and_loss(self):
        expected = self.expected()
        other = self.fixture.fixture.create(sequence=2)
        competing = self.expected(other)
        extra_definition = self.fixture.definition(self.domain, suffix="aux")
        additional = next(row for row in self.fixture.rows(asset_id=self.asset)
                          if row["definition_id"] == extra_definition["id"])
        self.matching(expected["expected_entity_id"], "exact")
        self.matching(additional["expected_entity_id"], "additional")
        self.matching(competing["expected_entity_id"], "competing")
        self.collect()
        a, b, c = (self.pair(item["id"], native) for item, native in
                   ((expected, "exact"), (additional, "additional"), (competing, "competing")))
        device = self.pair(self.asset, "child", "derived", "asset")
        result = self.review([a, a, b, device])
        self.assertEqual(len(result["proposals"]), 1)
        self.assertEqual(len(result["proposals"][0]["evidence"]), 2)
        self.assertIn(device, self.review([b, device])["pairs"])
        self.assertNotIn(device, self.review([device])["pairs"])
        self.assertNotIn(device, self.review([a, c, device])["pairs"])
        manual = self.pair(self.asset, "child", "manual", "asset")
        review = self.review([a, c, manual])
        self.assertFalse(review["errors"])
        self.assertTrue(all(row["reason"] for row in review["proposals"]))
        override = self.pair(other, "child", "manual", "asset")
        overridden = self.review([a, device, override])
        self.assertIn(override, [row["pair"] for row in overridden["items"]])
        self.assertNotIn(device, overridden["pairs"])
        non_exact = self.pair(competing["id"], "e1", "manual")
        self.assertNotIn(device, self.review([a, non_exact, device])["pairs"])
        command = dict(action="create", kind="entities", target_kind="entity",
                       target_id=non_exact[2], observation_id=non_exact[3])
        commit_association(preview_association(command, self.path), self.path)
        existing = self.review([a, device])
        self.assertNotIn(device, existing["pairs"])
        self.assertIn("Existing link", [row["source"] for row in existing["proposals"][0]["evidence"]])

    def test_multiple_devices_same_asset_and_actual_attachment(self):
        self.fixture.definition(self.domain, suffix="aux")
        rows = self.fixture.rows(asset_id=self.asset)
        for item, native, device in zip(rows, ["primary", "secondary"], ["child", "parent"], strict=True):
            self.matching(item["expected_entity_id"], native, device)
        self.collect()
        first = self.pair(rows[0]["id"], "primary")
        second = self.pair(rows[1]["id"], "secondary")
        first_result = self.review([first])
        self.assertEqual([row["pair"][3] for row in first_result["proposals"]], [self.row("devices", "child")["id"]])
        device_rows = [row["pair"] for row in self.review([first, second])["proposals"]]
        self.assertEqual(len(device_rows), 2)
        self.assertEqual(commit_bulk(self.review([first, second, *device_rows], proof=True), self.path), (2, 2))

    def test_new_generation_staleness_and_material_changes(self):
        entity, device = self.basic()
        proof = self.review([entity, device], proof=True)
        self.publish()
        self.assertTrue(fail_refresh(begin_refresh(self.path), "transport", self.core.version, self.path))
        with self.assertRaisesRegex(AssociationPreviewChanged, "now stale"):
            commit_bulk(proof, self.path)
        stale_proof = self.review([entity, device], proof=True)
        rows = self.core.rows["config/entity_registry/list"]
        rows[-1]["device_id"] = "parent"
        self.publish()
        with self.assertRaisesRegex(AssociationPreviewChanged, "evidence changed"):
            commit_bulk(stale_proof, self.path)
        updated = self.review([entity], proof=True)
        self.publish()
        with connect(self.path) as db:
            generation = capture_status(db)["generation"]["id"]
        self.assertEqual(commit_bulk(updated, self.path), (1, 0))
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT generation_id,freshness FROM ha_association_events").fetchone()[:],
                             (generation, "current"))

    def test_scope_epoch_and_recreated_identity(self):
        entity, device = self.basic()
        proof = self.review([entity, device], proof=True)
        actual = self.row("entities", "exact")
        edit_scope("entities", [(actual["id"], actual["flag_revision"])], 1, self.path)
        with self.assertRaises(AssociationPreviewChanged):
            commit_bulk(proof, self.path)
        declare_break(preview_break(self.path), declared_by="synthetic", path=self.path)
        self.collect()
        self.assertNotEqual(self.row("entities", "exact")["id"], actual["id"])
        with self.assertRaisesRegex(AssociationPreviewChanged, "epoch changed"):
            commit_bulk(proof, self.path)
        self.assertEqual(self.counts(), (0, 0, 0, 0))

    def test_final_reconciliation_preserves_existing_acceptance_and_shows_device_conflict(self):
        old = self.expected()
        other = self.fixture.fixture.create(sequence=2)
        new = self.expected(other)
        self.matching(new["expected_entity_id"], "exact")
        self.collect()
        command = dict(kind="entities", action="create", target_kind="entity", target_id=old["id"],
                       observation_id=self.row("entities", "e1")["id"])
        identity = commit_association(preview_association(command, self.path), self.path)
        _, acceptance = action_preview("accept", ("entity_id", None, identity, None, None, None, None), self.path)
        self.assertTrue(commit_action(acceptance, note="Synthetic accepted identifier", path=self.path))

        entity = self.pair(new["id"], "exact")
        manual = self.pair(other, "child", "manual", "asset")
        selected = self.review([entity, manual])
        conflict = next(item for item in selected["items"] if item["pair"] == manual)
        self.assertIn("Existing link", [row["source"] for row in conflict["evidence"]])
        self.assertEqual(commit_bulk(self.review([entity, manual], proof=True), self.path), (1, 1))
        result = findings_view({"expected_id": old["id"], "status": "all"}, self.path)
        self.assertTrue(any(row.acceptance_note == "Synthetic accepted identifier" for row in result["rows"]))
        self.assertTrue(any(row.kind == "entity_device_consistency" for row in result["rows"]))
        new_result = findings_view({"expected_id": new["id"], "status": "all"}, self.path)
        self.assertFalse(any(row.kind == "entity_device_consistency" for row in new_result["rows"]))

    def test_transaction_rollback_after_insert_audit_and_final_revalidation(self):
        from hasset import ha_associations
        entity, device = self.basic()
        proof = self.review([entity, device], proof=True)
        original = ha_associations._record
        for moment in ("before audit", "after audit", "final acceptance"):
            def injected(*args, **kwargs):
                if moment == "before audit":
                    raise sqlite3.OperationalError(moment)
                original(*args, **kwargs)
                raise sqlite3.OperationalError(moment)
            target = ("hasset.reconciliation_revalidation.revalidate_acceptances"
                      if moment == "final acceptance" else "hasset.ha_associations._record")
            mock = patch(target, side_effect=sqlite3.OperationalError(moment) if moment == "final acceptance" else injected)
            with self.subTest(moment=moment), mock, self.assertRaisesRegex(sqlite3.OperationalError, moment):
                commit_bulk(proof, self.path)
            self.assertEqual(self.counts(), (0, 0, 0, 0))
        self.assertEqual(commit_bulk(proof, self.path), (1, 1))

    def test_concurrent_and_consumed_after_removal_restart_and_recovery(self):
        entity, device = self.basic()
        proof = self.review([entity, device], proof=True)

        def commit():
            try:
                return commit_bulk(proof, self.path)
            except AssociationPreviewChanged:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(lambda _: commit(), range(2)))
        self.assertCountEqual(outcomes, [(1, 1), None])
        backup = self.path.with_name("synthetic-cold.sqlite3")
        shutil.copyfile(self.path, backup)
        initialize(backup)
        with connect(backup) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        self.assertEqual(self.counts(backup), (1, 1, 2, 2))
        self.assertIsInstance(findings_view({}, backup)["rows"], list)
        for kind, pair in (("entities", entity), ("devices", device)):
            command = dict(kind=kind, action="remove", observation_id=pair[3], target_kind=None, target_id=None)
            commit_association(preview_association(command, self.path), self.path)
        with self.assertRaisesRegex(AssociationPreviewChanged, "already saved"):
            commit_bulk(proof, self.path)
        self.assertEqual(self.counts(), (0, 0, 2, 4))

    def test_source_only_missing_retired_and_in_progress(self):
        expected = self.expected()
        identifier = expected["expected_entity_id"]
        with read_snapshot(self.path) as db:
            self.assertEqual(exact_page(db, capture_status(db), "", 1), ([], False))
        self.core.rows["entity/source"][identifier] = {"domain": "lights"}
        self.collect()
        with read_snapshot(self.path) as db:
            rows, _ = exact_page(db, capture_status(db), "", 1)
        self.assertEqual(rows[0]["reason"], "Source-only claim")
        self.matching(identifier, "exact", device=None)
        self.publish()
        entity = self.pair(expected["id"], "exact")
        attempt = begin_refresh(self.path)
        self.assertFalse(self.review([entity])["errors"])
        self.assertFalse(self.review([entity])["proposals"])
        self.assertTrue(fail_refresh(attempt, "transport", self.core.version, self.path))
        self.fixture.action(self.asset, "retired")
        self.assertTrue(self.review([entity])["errors"])
        self.core.rows["config/entity_registry/list"].pop()
        self.publish()
        self.assertEqual(self.row("entities", "exact")["presence"], "Missing")

    def test_exact_pages_do_not_hide_competing_owners(self):
        for sequence in range(2, 52):
            self.fixture.fixture.create(sequence=sequence)
        with connect(self.path) as db:
            identifiers = [row[0] for row in db.execute("SELECT expected_entity_id FROM expected_entities ORDER BY id")]
        for n, identifier in enumerate(identifiers):
            self.matching(identifier, f"exact-{n}")
        self.collect()
        with read_snapshot(self.path) as db:
            capture = capture_status(db)
            first, more = exact_page(db, capture, "", 1)
            self.assertEqual(len(first), 50)
            self.assertTrue(more)
            second, more = exact_page(db, capture, "", 2)
            self.assertEqual(len(second), 1)
            self.assertFalse(more)
        one, two = first[0]["pair"], second[0]["pair"]
        suggested = self.review([one])["proposals"][0]["pair"]
        conflict = self.review([one, two, suggested])
        self.assertNotIn(suggested, conflict["pairs"])
        self.assertTrue(all(row["reason"] == "Competing Asset ownership" for row in conflict["proposals"]))

    def test_bounded_canonical_selection(self):
        entity, _ = self.basic()
        self.assertEqual(canonical([entity, ("manual", *entity[1:]), entity]), [entity])
        with self.assertRaises(ValidationError):
            canonical([entity] * 201)
        with self.assertRaises(ValidationError):
            canonical([("manual", "entity", str(uuid4()), str(uuid4())) for _ in range(101)])

    def test_page_selection_preserves_identical_manual_pair_and_rejects_conflict_or_stale_page(self):
        entity, _ = self.basic()
        draft = BulkDraft(self.path)
        self.assertEqual(draft.post("suggest"), 200)
        identical_manual = ":".join(("manual", *entity[1:]))
        self.assertEqual(draft.post("select-page", selected=identical_manual), 200)
        self.assertEqual(draft.selected(), {identical_manual})
        self.assertEqual(draft.post("deselect-page"), 200)
        self.assertEqual(draft.selected(), {identical_manual})

        conflicting = ":".join(self.pair(entity[2], "e1", "manual"))
        self.assertEqual(draft.post("select-page", selected=conflicting), 409)
        self.assertIn("Page selection would conflict with the batch", draft.html)
        self.assertEqual(draft.selected(), {conflicting})
        row = self.row("entities", "exact")
        edit_scope("entities", [(row["id"], row["flag_revision"])], 1, self.path)
        self.assertEqual(draft.post("select-page"), 409)
        self.assertIn("This suggestion page changed", draft.html)
        self.assertIn("Entity excluded", draft.html)
        self.assertEqual(draft.selected(), {conflicting})
        self.assertEqual(self.counts(), (0, 0, 0, 0))

    def test_suggestion_page_controls_across_pages_with_limits_and_device_dependency_loss(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pages.sqlite3"
            initialize(path)
            seed_bulk_page_fixture(path)
            draft = BulkDraft(path)
            self.assertEqual(draft.post("suggest"), 200)
            with read_snapshot(path) as db:
                capture = capture_status(db)
                first, _ = exact_page(db, capture, "", 1)
                second, _ = exact_page(db, capture, "", 2)
                expected = db.execute(
                    "SELECT id FROM expected_entities WHERE expected_entity_id='light.sensormaker1_104'"
                ).fetchone()[0]
                observed = db.execute("SELECT id FROM ha_entities WHERE native_key='bulk-manual'").fetchone()[0]
            manual = ":".join(("manual", "entity", expected, observed))
            first_page = {":".join(row["pair"]) for row in first if not row["reason"]}
            second_page = {":".join(row["pair"]) for row in second if not row["reason"]}
            self.assertEqual(len(first_page), 49)
            self.assertEqual(draft.post("select-page", selected=manual), 200)
            self.assertEqual(draft.selected(), first_page | {manual})
            self.assertEqual(draft.post("next"), 200)
            self.assertEqual(draft.post("select-page"), 200)
            expected_selection = first_page | second_page | {manual}
            self.assertEqual(len(expected_selection), 100)
            self.assertEqual(draft.selected(), expected_selection)
            self.assertEqual(draft.post("next"), 200)
            self.assertEqual(draft.post("select-page"), 409)
            self.assertIn("Review at most 100 new associations", draft.html)
            self.assertEqual(draft.selected(), expected_selection)
            self.assertEqual(draft.post("previous"), 200)
            self.assertEqual(draft.post("deselect-page"), 200)
            self.assertEqual(draft.selected(), first_page | {manual})
            self.assertEqual(draft.post("devices"), 200)
            self.assertEqual(draft.post("select-page"), 200)
            devices = draft.selected() - first_page - {manual}
            self.assertEqual(len(devices), 2)
            self.assertEqual(draft.post("deselect-page"), 200)
            self.assertEqual(draft.selected(), first_page | {manual})
            self.assertEqual(draft.post("select-page"), 200)
            self.assertEqual(draft.post("exact"), 200)
            self.assertEqual(draft.post("search", q="light.sensormaker1_001"), 200)
            self.assertEqual(draft.post("deselect-page", q="unsubmitted"), 409)
            self.assertIn("Device selection cleared", draft.html)
            self.assertEqual(draft.form()["q"], "light.sensormaker1_001")
            lost = ":".join(first[0]["pair"])
            self.assertEqual(draft.selected() & first_page, first_page - {lost})
            self.assertEqual(len(draft.selected() & devices), 1)
            self.assertIn(manual, draft.selected())
            self.assertEqual(self.counts(path), (0, 0, 0, 0))

    def test_ingress_review_and_proof_security(self):
        entity, _ = self.basic()
        app = create_app({}, database_path=self.path)
        client = app.test_client()
        headers = {"X-Ingress-Path": PREFIX, "X-Remote-User-ID": "synthetic"}
        ingress = dict(headers=headers, environ_overrides={"REMOTE_ADDR": "172.30.32.2"},
                       base_url="https://hasset.example")
        with patch("hasset.web.start_manual_refresh") as refresh:
            self.assertEqual(client.get(URL).status_code, 403)
            page = client.get(URL, **ingress)
            html = page.get_data(as_text=True)
            csrf = re.search(r'name="_csrf" value="([^"]+)"', html)[1]
            generation = re.search(r'name="generation" value="([^"]+)"', html)[1]
            data = dict(_csrf=csrf, generation=generation, action="review", selected=":".join(entity))
            preview = client.post(URL, data=data, **ingress)
            self.assertEqual(preview.status_code, 200, preview.get_data(as_text=True))
            self.assertIn("Confirm 1 new associations", preview.get_data(as_text=True))
            proof = re.search(r'name="preview" value="([^"]+)"', preview.get_data(as_text=True))[1]
            self.assertEqual(self.counts(), (0, 0, 0, 0))
            for illegitimate in (proof + "!", "x" * (MAX_PROOF + 1)):
                self.assertEqual(client.post(URL + "/confirm", data=dict(_csrf=csrf, preview=illegitimate),
                                             **ingress).status_code, 400)
            wrong_origin = ingress | {"headers": headers | {"Origin": "https://unrelated.example"}}
            confirm = dict(_csrf=csrf, preview=proof)
            self.assertEqual(client.post(URL + "/confirm", data=confirm, **wrong_origin).status_code, 403)
            self.assertEqual(client.post(URL + "/confirm", data=confirm | {"_csrf": "wrong"}, **ingress).status_code, 403)
            wrong_user = ingress | {"headers": headers | {"X-Remote-User-ID": "other"}}
            self.assertEqual(client.post(URL + "/confirm", data=confirm, **wrong_user).status_code, 403)
            other = app.test_client()
            other_page = other.get(URL, **ingress).text
            other_csrf = re.search(r'name="_csrf" value="([^"]+)"', other_page)[1]
            self.assertEqual(other.post(URL + "/confirm", data=confirm | {"_csrf": other_csrf},
                                        **ingress).status_code, 400)
            signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-bulk-association-v1")
            wrong_operation = signer.dumps(dict(user="synthetic", csrf=csrf, preview={"operation": "scope"}))
            self.assertEqual(client.post(URL + "/confirm", data=confirm | {"preview": wrong_operation},
                                         **ingress).status_code, 400)
            payload = signer.loads(proof)
            with patch("itsdangerous.timed.TimestampSigner.get_timestamp", return_value=int(time.time()) - 601):
                expired = signer.dumps(payload)
            response = client.post(URL + "/confirm", data=confirm | {"preview": expired}, **ingress)
            self.assertEqual(response.status_code, 409)
            self.assertIn("confirmation expired", response.get_data(as_text=True))
            self.assertEqual(self.counts(), (0, 0, 0, 0))
            success = client.post(URL + "/confirm", data=confirm, **ingress)
            self.assertEqual(success.status_code, 303)
            self.assertEqual(success.headers["Location"], PREFIX + URL)
            self.assertIn("Saved 1 Entity associations", client.get(URL, **ingress).get_data(as_text=True))
            refresh.assert_not_called()
