"""Name evidence for native Groups across observation and reconciliation."""

import unittest

from hasset.database import connect
from hasset.ha_client import CaptureError, CoreReads, GroupEvidence, _group_metadata
from hasset.ha_projection import collect_consistent
from hasset.reconciliation import findings_view, group_name
from hasset.reconciliation_acceptances import action_preview, commit_action
from ingress_test_client import create_app

from ha_registry_fixture import TaggedRegistry
import test_reported_groups


OWNER = "group.house"
LOCK = "lock.group_lock"


class NativeRegistry(TaggedRegistry):
    def __init__(self):
        super().__init__()
        self.names_only = []
        self.states = {}

    def group_members(self, identifier, *, name_only=False):
        if name_only:
            self.names_only.append(identifier)
        if identifier not in self.states:
            return super().group_members(identifier)
        self.gets.append(identifier)
        if (state := self.states[identifier]) is None:
            return GroupEvidence(None, "state_not_found")
        return _group_metadata(identifier, state, name_only=name_only)

    def registry(self, identifier):
        return next(row for row in self.rows["config/entity_registry/list"] if row["entity_id"] == identifier)

    def state(self, identifier, **fields):
        self.states[identifier] = {
            "entity_id": identifier, "state": "ignored", "attributes": fields,
        }


class NativeNameProjectionTests(unittest.TestCase):
    def test_shared_precedence_and_independent_membership_coverage(self):
        for assigned, original, members, coverage, name, source in (
            ("Assigned", "Original", [], "direct", "Assigned", "registry_name"),
            ("   ", "Original", [], "direct", "Original", "registry_original_name"),
            (None, None, [], "direct", "Friendly", "state_friendly_name"),
            (None, " ", None, "expanded", "Friendly", "state_friendly_name"),
            ("	", None, None, "unavailable", "Friendly", "state_friendly_name"),
        ):
            with self.subTest(assigned=assigned, original=original, coverage=coverage):
                core = NativeRegistry()
                core.registry(OWNER).update(name=assigned, original_name=original)
                state = {"friendly_name": "Friendly", "ignore": "sensitive fixture"}
                if members is not None:
                    state["entity_id"] = members
                if coverage == "expanded":
                    core.expansion[OWNER] = ["light.example"]
                core.state(OWNER, **state)
                projection = collect_consistent(core).projection
                owner = projection.groups[OWNER]
                self.assertEqual((owner["coverage"], owner["effective_name"], owner["name_source"]),
                                 (coverage, name, source))
                self.assertEqual(core.gets.count(OWNER), 2)
                self.assertNotIn("sensitive fixture", repr(projection))
                self.assertEqual(core.names_only, [])

    def test_native_lock_capability_only_reads_state_when_the_name_needs_it(self):
        core = NativeRegistry()
        core.state(LOCK, friendly_name="Lock service", group_entities=["invalid duplicate evidence"])
        group = collect_consistent(core).projection.groups[LOCK]
        self.assertEqual(group["name_source"], "registry_original_name")
        self.assertNotIn(LOCK, core.gets)
        core.registry(LOCK).update(name=" ", original_name=None)
        group = collect_consistent(core).projection.groups[LOCK]
        self.assertEqual((group["effective_name"], group["name_source"]), ("Lock service", "state_friendly_name"))
        self.assertEqual((group["coverage"], group["provenance"], group["members"]),
                         ("direct", "registry_group_entities", ()))
        self.assertEqual(core.names_only, [LOCK, LOCK])
        for state in (None, {"entity_id": LOCK, "attributes": {"restored": True, "friendly_name": "Ignore"}}):
            core.states[LOCK] = state
            group = collect_consistent(core).projection.groups[LOCK]
            self.assertEqual((group["effective_name"], group["name_source"]), (None, "unavailable"))
            self.assertEqual(group["coverage"], "direct")

        reader = CoreReads()
        reader.begin_pass({OWNER: "group", LOCK: "other"})
        for identifier in (OWNER, LOCK):
            with self.assertRaisesRegex(CaptureError, "unsupported_read"):
                reader.group_members(identifier, name_only=True)

    def test_unusable_state_cannot_supply_a_name(self):
        core = NativeRegistry()
        core.registry(OWNER).update(name=None, original_name=None)
        for attributes in (
            {"friendly_name": "  "},
            {"friendly_name": "x" * 8193},
            {"friendly_name": ["not text"]},
            {"friendly_name": "ignore", "restored": True},
        ):
            with self.subTest(attributes=attributes.keys()):
                core.state(OWNER, **attributes)
                group = collect_consistent(core).projection.groups[OWNER]
                self.assertEqual((group["effective_name"], group["name_source"]), (None, "unavailable"))
        core.states[OWNER] = None
        self.assertEqual(collect_consistent(core).projection.groups[OWNER]["name_source"], "unavailable")
        core.states[OWNER] = {"entity_id": "group.other", "attributes": {"friendly_name": "Ignore"}}
        with self.assertRaisesRegex(CaptureError, "malformed_reply"):
            collect_consistent(core)
        del core.rows["entity/source"][OWNER]
        core.gets.clear()
        core.registry(OWNER)["original_name"] = "Registry still available"
        group = collect_consistent(core).projection.groups[OWNER]
        self.assertEqual((group["effective_name"], group["coverage"]), ("Registry still available", "unavailable"))
        self.assertNotIn(OWNER, core.gets)

    def test_two_pass_agreement_includes_the_selected_name_and_its_source(self):
        for change_value in (True, False):
            core = NativeRegistry()
            core.registry(OWNER).update(name=None, original_name=None)
            core.state(OWNER, friendly_name="Stable", entity_id=[])
            read = core.read
            calls = 0

            def alternate(command, **params):
                nonlocal calls
                if command == "config/entity_registry/list":
                    calls += 1
                    if change_value:
                        core.state(OWNER, friendly_name=f"Name {calls}", entity_id=[])
                    else:
                        core.registry(OWNER)["name"] = "Stable" if calls % 2 else None
                return read(command, **params)

            core.read = alternate
            with self.subTest(change_value=change_value), self.assertRaisesRegex(CaptureError, "unstable_projection"):
                collect_consistent(core)


class NativeNameReconciliationTests(unittest.TestCase):
    setUp = test_reported_groups.ReportedLifecycleTests.setUp
    publish = test_reported_groups.ReportedLifecycleTests.publish
    row = test_reported_groups.ReportedLifecycleTests.row
    include = test_reported_groups.ReportedLifecycleTests.include
    create_reconciliation_group = test_reported_groups.ReportedLifecycleTests.create_reconciliation_group
    link_reconciliation_entity = test_reported_groups.ReportedLifecycleTests.link_reconciliation_entity

    def test_historic_registry_names_and_native_name_acceptance_lifecycle(self):
        self.core = NativeRegistry()
        self.core.registry(OWNER).update(name=None, original_name="Legacy registry name")
        self.core.state(OWNER, friendly_name="Verified", entity_id=[])
        self.publish()
        self.include("group")
        _, owner = self.create_reconciliation_group()
        self.link_reconciliation_entity("e4", "group", owner)
        observed = self.row("entities", "e4")
        with connect(self.path, write=True) as db:
            db.execute("UPDATE ha_group_observations SET effective_name=NULL, name_source=NULL WHERE observation_id=?",
                       (observed["id"],))
        historic = self.row("entities", "e4")
        self.assertIsNone(historic["group_name_source"])
        self.assertEqual(group_name(historic), "Legacy registry name")

        criteria = {"expected_id": owner, "category": "entities", "status": "all"}

        def name_rows():
            return [row for row in findings_view(criteria, self.path)["rows"] if row.comparison == "Name"]

        self.assertEqual((name_rows()[0].observed_value, name_rows()[0].evidence), ("Legacy registry name", None))
        self.core.registry(OWNER)["original_name"] = " "
        self.publish()
        advisory = name_rows()[0]
        self.assertEqual((advisory.observed_value, advisory.evidence, advisory.kind),
                         ("Verified", "State friendly name", "entity_name"))
        _, proof = action_preview("accept", advisory.acceptance_key, self.path)
        self.assertTrue(commit_action(proof, path=self.path))
        accepted = name_rows()[0].acceptance_id

        self.core.registry(OWNER)["name"] = "Verified"
        self.publish()
        self.assertEqual((name_rows()[0].acceptance_id, name_rows()[0].evidence), (accepted, "Registry name"))
        self.core.registry(OWNER)["name"] = None
        self.core.state(OWNER, restored=True, friendly_name="Ignored")
        self.publish()
        self.assertTrue(any(row.acceptance_id == accepted and row.pending_acceptance for row in name_rows()))
        self.assertEqual(self.row("entities", "e4")["group_name_source"], "unavailable")

        self.core.state(OWNER, friendly_name="Verified", entity_id=[])
        self.publish()
        self.assertEqual(name_rows()[0].acceptance_id, accepted)
        self.core.state(OWNER, friendly_name="Changed", entity_id=[])
        self.publish()
        self.assertFalse(any(row.acceptance_id for row in name_rows()))
        self.core.state(OWNER, friendly_name="Verified", entity_id=[])
        self.publish()
        self.assertFalse(any(row.acceptance_id for row in name_rows()))

        app = create_app({}, database_path=self.path)
        with app.test_client() as client:
            response = client.get(
                f"/home-assistant/entities/{observed['id']}",
                headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
                environ_overrides={"REMOTE_ADDR": "172.30.32.2"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Effective Group name</dt><dd>Verified · state friendly name", response.get_data(as_text=True))
        self.assertIn("Direct · state entity id", response.get_data(as_text=True))
