"""Synthetic Hue and ZHA responses and end-to-end reported membership checks."""

from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import sys
import unittest
from unittest.mock import Mock, patch

from hasset.database import DatabaseError, connect, initialize
from hasset.ha_client import CaptureError, CoreReads, GroupEvidence
from hasset.ha_projection import collect_consistent, collect_projection
from hasset.ha_refresh import begin_refresh, capture_status, fail_refresh, publish_refresh
from hasset.reconciliation import findings_view
from hasset.reconciliation_acceptances import action_preview, commit_action

from ha_registry_fixture import HUE_ROOM, HUE_ZONE, ZHA_GROUP, ReportedRegistry, _entity
import test_ha_discovery


VERSIONS = ("2026.11.0", "2026.11.3", "2026.12.0")


def reported_source_coverage(version):
    core = ReportedRegistry(version)
    assert all(set(source) == {"domain"} for source in core.rows["entity/source"].values())
    projection = collect_consistent(core).projection
    return {key for key, row in projection.groups.items() if row["coverage"] == "reported"}, core.gets


class ReportedProjectionTests(unittest.TestCase):
    def test_domain_only_loaded_sources_produce_eligible_reported_groups(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                groups, gets = reported_source_coverage(version)
                self.assertEqual(groups, {HUE_ROOM, HUE_ZONE, ZHA_GROUP, "switch.zha", "fan.zha"})
                self.assertCountEqual(gets, [
                    HUE_ROOM, HUE_ZONE, ZHA_GROUP, "switch.zha", "fan.zha",
                    "group.house", "group.expanded", "light.expanded",
                ] * 2)

    def test_conflicting_entry_from_detail_fails_before_any_group_get(self):
        core = ReportedRegistry()
        read = core.read

        def conflicting_detail(command, **parameters):
            result = read(command, **parameters)
            if command == "config/entity_registry/get_entries" and HUE_ROOM in result:
                result[HUE_ROOM]["config_entry_id"] = "hue-other"
            return result

        core.read = conflicting_detail
        with self.assertRaisesRegex(CaptureError, "unstable_projection"):
            collect_projection(core)
        self.assertEqual(core.gets, [])

    def test_duplicate_config_entry_fails_before_any_group_get(self):
        core = ReportedRegistry()
        entries = core.rows["config_entries/get"]
        entries.append(dict(next(row for row in entries if row["entry_id"] == "hue-entry")))
        with self.assertRaisesRegex(CaptureError, "duplicate_registry_key"):
            collect_projection(core)
        self.assertEqual(core.gets, [])

    def test_reported_get_uses_fixed_path_and_shared_pass_budget(self):
        reader = CoreReads()
        reader.begin_pass({HUE_ROOM: "hue", "light.member": "hue"})
        reader.permit_reported_groups({HUE_ROOM: ("hue", "room")})
        reader._token = "synthetic"
        response = Mock(status=404)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        connection = Mock()
        connection.getresponse.return_value = response
        with (
            patch("hasset.ha_client.socket.create_connection") as socket,
            patch("hasset.ha_client.http.client.HTTPConnection", return_value=connection),
            patch("hasset.ha_client._ATTEMPT_REQUESTS", 1),
        ):
            for identifier in ("light.member", "light.room/other"):
                with self.assertRaisesRegex(CaptureError, "unsupported_read"):
                    reader.group_members(identifier)
            with self.assertRaisesRegex(CaptureError, "unsupported_read"):
                reader.read("extract_from_target", target={"entity_id": HUE_ROOM},
                            expand_group=True, primary_entities_only=False)
            self.assertEqual(reader.group_members(HUE_ROOM), GroupEvidence(None, "state_not_found"))
            with self.assertRaisesRegex(CaptureError, "unsupported_read"):
                reader.group_members(HUE_ROOM)
            reader.begin_pass({HUE_ROOM: "hue"})
            with self.assertRaisesRegex(CaptureError, "unsupported_read"):
                reader.group_members(HUE_ROOM)
            reader.permit_reported_groups({HUE_ROOM: ("hue", "room")})
            with self.assertRaisesRegex(CaptureError, "request_limit"):
                reader.group_members(HUE_ROOM)

        socket.assert_called_once()
        self.assertEqual(socket.call_args.args[0], ("supervisor", 80))
        connection.request.assert_called_once_with(
            "GET", "/core/api/states/light.room", headers={"Authorization": "Bearer synthetic"},
        )

    def test_reported_state_has_the_existing_byte_and_time_limits(self):
        identifier = HUE_ROOM
        reader = CoreReads(time_limit=0)
        reader.permit_reported_groups({identifier: ("hue", "room")})
        with self.assertRaisesRegex(CaptureError, "timeout"):
            reader.group_members(identifier)

        for limit_name, length, body in (
            ("_GROUP_REPLY_BYTES", 17, b"x" * 17),
            ("_ATTEMPT_BYTES", None, b"x" * 17),
        ):
            with self.subTest(limit=limit_name):
                reader = CoreReads()
                reader.permit_reported_groups({identifier: ("hue", "room")})
                response = Mock(status=200, length=length)
                response.__enter__ = Mock(return_value=response)
                response.__exit__ = Mock(return_value=False)
                response.read.return_value = body
                with (
                    patch("hasset.ha_client.socket.create_connection"),
                    patch("hasset.ha_client.http.client.HTTPConnection") as http,
                    patch("hasset.ha_client." + limit_name, 16),
                ):
                    http.return_value.getresponse.return_value = response
                    with self.assertRaisesRegex(CaptureError, "response_limit"):
                        reader.group_members(identifier)
                if length is not None:
                    response.read.assert_not_called()

    def test_tagged_eligibility_and_registry_first(self):
        for version in VERSIONS:
            with self.subTest(version=version):
                core = ReportedRegistry(version)
                core.rows["config_entries/get"].append({
                    "entry_id": "hue-other", "domain": "hue", "title": "Other Hue entry",
                })
                core.registry(ZHA_GROUP)["name"] = "Assigned"
                core.registry(ZHA_GROUP)["original_name"] = "Original"
                core.registry("switch.zha")["original_name"] = "Original switch"
                group_candidates = {HUE_ROOM, HUE_ZONE, ZHA_GROUP, "switch.zha", "fan.zha"}
                for label, bad in {
                    "ordinary": {"translation_key": None},
                    "v1": {"translation_key": "hue_light"},
                    "foreign": {"platform": "template"},
                    "disabled": {"disabled_by": "user"},
                    "unloaded": {"source": None},
                    "wrong_source": {"source": "other"},
                    "wrong_entry": {"entity_entry": "hue-other"},
                    "missing_entry": {"entity_entry": None},
                    "unresolved_entry": {"entity_entry": "no-such-entry"},
                    "wrong_producer": {"entity_entry": "bridge", "device_entry": "bridge"},
                    "wrong_device_entry": {"device_entry": "hue-other"},
                    "missing_device_entry": {"device_entry": None},
                    "disabled_device": {"device_disabled": "user"},
                    "child_device": {"child": True},
                    "ambiguous_device": {"duplicate_device": True},
                    "wrong_model": {"model": "Entertainment"},
                    "missing_service": {"entry_type": None},
                    "wrong_namespace": {"identifiers": [["other", "synthetic"]]},
                }.items():
                    identifier = f"light.reject_{label}"
                    row = core.add_group(identifier, "hue", "Room", f"rejected-{label}")
                    core.translation[identifier] = bad.get("translation_key", "hue_grouped_light")
                    device = next(device for device in core.rows["config/device_registry/list"]
                                  if device["id"] == row["device_id"])
                    for field in ("platform", "disabled_by"):
                        if field in bad:
                            row[field] = bad[field]
                    for field in ("model", "entry_type", "identifiers"):
                        if field in bad:
                            device[field] = bad[field]
                    if "entity_entry" in bad:
                        row["config_entry_id"] = bad["entity_entry"]
                    if "device_entry" in bad:
                        device["config_entry_id"] = bad["device_entry"]
                    if "device_disabled" in bad:
                        device["disabled_by"] = bad["device_disabled"]
                    if bad.get("child"):
                        device.update(parent_device_id="synthetic-hue-hub", via_device_id=None,
                                      model=None, manufacturer=None, entry_type=None)
                    if bad.get("duplicate_device"):
                        core.rows["config/device_registry/list"].append(dict(device, id="ambiguous-device-holder"))
                    if "source" in bad:
                        if bad["source"] is None:
                            del core.rows["entity/source"][identifier]
                        else:
                            core.rows["entity/source"][identifier]["domain"] = bad["source"]
                for identifier, unique_id in (
                    ("sensor.wrong_domain", "sensor_zha_group_0x00ab"),
                    ("light.wrong_group", "light_zha_group_0x00ac"),
                    ("light.wrong_unique_id", "light_zha_group_ab"),
                ):
                    core.add_group(identifier, "zha", "Group", "zha-entry_group_0x00ab")["unique_id"] = unique_id
                core.rows["entity/source"]["light.source_only_hue"] = {"domain": "hue"}

                projection = collect_consistent(core).projection
                groups = projection.groups
                self.assertEqual({key for key, group in groups.items() if group.get("producer")}, group_candidates)
                self.assertCountEqual(core.gets, [
                    HUE_ROOM, HUE_ZONE, "fan.zha", "group.house", "group.expanded", "light.expanded",
                ] * 2)
                self.assertEqual(groups[ZHA_GROUP]["effective_name"], "Assigned")
                self.assertEqual(groups["switch.zha"]["name_source"], "registry_original_name")
                self.assertEqual(groups["fan.zha"]["name_source"], "state_friendly_name")
                self.assertEqual(groups[ZHA_GROUP]["members"], ())
                self.assertEqual(groups[ZHA_GROUP]["coverage"], "reported")
                self.assertEqual(groups[HUE_ROOM]["members"], ("light.example",))
                self.assertEqual(groups[HUE_ROOM]["effective_name"], groups[HUE_ZONE]["effective_name"])
                self.assertEqual(len(groups[HUE_ZONE]["members"]), 1)
                self.assertEqual(groups["lock.group_lock"]["coverage"], "direct")
                self.assertNotIn("unprojected-private-field", repr(projection))
                self.assertNotIn("operational-value", repr(projection))

    def test_validity_and_name_fallback_are_independent(self):
        for registry, state, expected in (
            (["light.example"], {"friendly_name": "Friendly"}, ("reported", "registry_group_entities")),
            (["light.example"], {"group_entities": [], "friendly_name": "Friendly"},
             ("unavailable", "state_registry_members_conflict")),
            ([], None, ("unavailable", "state_not_found")),
            ([], {"restored": True, "group_entities": []}, ("unavailable", "restored")),
            (["switch.other"], {"group_entities": []}, ("unavailable", "registry_members_invalid")),
            (None, {"group_entities": []}, ("reported", "state_group_entities")),
            (None, {"group_entities": ["light.zha"]}, ("unavailable", "state_members_unavailable")),
            (None, {"group_entities": "invalid"}, ("unavailable", "state_members_unavailable")),
        ):
            with self.subTest(registry=registry, state=state):
                core = ReportedRegistry()
                core.capabilities[ZHA_GROUP] = {} if registry is None else {"group_entities": registry}
                core.state[ZHA_GROUP] = None if state is None else core.reply(ZHA_GROUP, **state)
                group = collect_consistent(core).projection.groups[ZHA_GROUP]
                self.assertEqual((group["coverage"], group["provenance"]), expected)
                self.assertEqual(group["effective_name"], state.get("friendly_name") if state else None)

    def test_hue_requires_matching_state_markers_and_response_identity(self):
        for attrs in (
            {"is_hue_group": 1, "hue_type": "room"},
            {"is_hue_group": True, "hue_type": "zone"},
            {"is_hue_group": True, "hue_type": "room", "restored": True},
        ):
            core = ReportedRegistry()
            core.state[HUE_ROOM] = core.reply(HUE_ROOM, entity_id=[], friendly_name="Ignored", **attrs)
            group = collect_consistent(core).projection.groups[HUE_ROOM]
            self.assertEqual(group["coverage"], "unavailable")
            self.assertIsNone(group["effective_name"])
        core.state[HUE_ROOM]["entity_id"] = HUE_ZONE
        with self.assertRaisesRegex(CaptureError, "malformed_reply"):
            collect_consistent(core)

    def test_two_pass_consistency_compares_selected_facts_and_sources(self):
        for changed in ("state", "name", "members", "provenance", "eligibility"):
            core = ReportedRegistry()
            begin = core.begin_pass
            passes = 0

            def alternate(sources):
                nonlocal passes
                passes += 1
                begin(sources)
                attrs = core.state[HUE_ROOM]["attributes"]
                if changed == "state":
                    core.state[HUE_ROOM]["state"] = str(passes)
                elif changed == "name":
                    attrs["friendly_name"] = str(passes)
                elif changed == "members":
                    attrs["entity_id"] = [] if passes % 2 else ["light.example"]
                elif changed == "provenance":
                    core.capabilities[ZHA_GROUP] = {} if passes % 2 else {"group_entities": []}
                else:
                    core.translation[HUE_ROOM] = "hue_grouped_light" if passes % 2 else None

            core.begin_pass = alternate
            with self.subTest(changed=changed):
                if changed == "state":
                    self.assertEqual(collect_consistent(core).projection.groups[HUE_ROOM]["coverage"], "reported")
                else:
                    with self.assertRaisesRegex(CaptureError, "unstable_projection"):
                        collect_consistent(core)


class ReportedLifecycleTests(unittest.TestCase):
    setUp = test_ha_discovery.DiscoveryTests.setUp
    publish = test_ha_discovery.DiscoveryTests.publish
    row = test_ha_discovery.DiscoveryTests.row
    include = test_ha_discovery.DiscoveryTests.include
    reconciliation_entity = test_ha_discovery.DiscoveryTests.reconciliation_entity
    create_reconciliation_group = test_ha_discovery.DiscoveryTests.create_reconciliation_group
    link_reconciliation_entity = test_ha_discovery.DiscoveryTests.link_reconciliation_entity

    def accept(self, row):
        _, proof = action_preview("accept", row.acceptance_key, self.path)
        self.assertTrue(commit_action(proof, path=self.path))

    def test_hue_omitted_resource_and_duplicate_name_do_not_supply_member_identity(self):
        self.core = ReportedRegistry()
        hue_resources = [("Same label", "light.lookalike"), ("Same label", None)]
        # The second Hue resource has no HA mapping. Only resolved IDs appear in Core's attribute.
        self.core.state[HUE_ROOM]["attributes"]["entity_id"] = [
            mapped for _, mapped in hue_resources if mapped is not None
        ]
        lookalike = _entity("lookalike", "light.lookalike", "lights", entry="lighting")
        lookalike["original_name"] = "Same label"
        self.core.registry("light.example")["original_name"] = "Same label"
        self.core.rows["config/entity_registry/list"].append(lookalike)
        member, _ = self.reconciliation_entity()
        self.include("hue")
        groups, owner = self.create_reconciliation_group("light")
        self.link_reconciliation_entity(HUE_ROOM, "group", owner)
        groups.commit(groups.preview(dict(
            kind="membership", group_id=owner, revision=groups.get(owner)["revision"],
            members=[f"asset_entity:{member}"],
        )))
        filters = {"expected_id": owner, "category": "membership", "status": "all"}
        rows = findings_view(filters, self.path)
        self.assertEqual(rows["counts"]["affected"], 1)
        self.assertEqual({(row.kind, row.observed_identifier) for row in rows["rows"]}, {
            ("missing_reported_edge", "light.example"), ("unexpected_reported_edge", "light.lookalike"),
        })

    def test_reported_changes_acceptance_lifecycle_and_failed_refresh(self):
        self.core = ReportedRegistry()
        extra = _entity("extra", "light.extra", "lights", entry="lighting")
        self.core.rows["config/entity_registry/list"].append(extra)
        member, _ = self.reconciliation_entity()
        self.include("zha")
        groups, owner = self.create_reconciliation_group("light")
        self.link_reconciliation_entity(ZHA_GROUP, "group", owner)
        options = {"expected_id": owner, "category": "membership", "status": "all"}

        def rows():
            return findings_view(options, self.path)["rows"]

        self.assertEqual(rows()[0].status, "matched")
        groups.commit(groups.preview(dict(
            kind="membership", group_id=owner, revision=groups.get(owner)["revision"],
            members=[f"asset_entity:{member}"],
        )))
        self.core.capabilities[ZHA_GROUP]["group_entities"] = ["light.extra"]
        self.core.state[ZHA_GROUP]["attributes"]["group_entities"] = ["light.extra"]
        self.publish()
        self.assertEqual({row.kind for row in rows()}, {"missing_reported_edge", "unexpected_reported_edge"})
        for row in rows():
            self.assertEqual(row.operands[-2:], (("membership_scope", "ha_reported_entity"), ("producer", "zha")))
            self.accept(row)
        accepted = {row.acceptance_id: row.canonical for row in rows()}
        self.assertEqual(len(accepted), 2)
        names = findings_view({"expected_id": owner, "category": "entities"}, self.path)["rows"]
        advisory = next(row for row in names if row.kind == "entity_name")
        self.assertEqual((advisory.observed_value, advisory.evidence), ("Group service name", "State friendly name"))
        self.core.capabilities[ZHA_GROUP] = {}
        self.publish()
        self.assertEqual({row.acceptance_id: row.canonical for row in rows()}, accepted)
        self.core.state[ZHA_GROUP] = None
        self.publish()
        self.assertEqual({row.acceptance_id for row in rows() if row.pending_acceptance}, set(accepted))

        with connect(self.path) as db:
            before = capture_status(db)
            links = list(db.execute("SELECT * FROM ha_entity_associations ORDER BY id"))
        attempt = begin_refresh(self.path)
        self.assertTrue(fail_refresh(attempt, "timeout", self.core.version, self.path))
        with connect(self.path) as db:
            self.assertEqual(capture_status(db)["generation"]["id"], before["generation"]["id"])
            self.assertEqual(list(db.execute("SELECT * FROM ha_entity_associations ORDER BY id")), links)
        self.core.state[ZHA_GROUP] = self.core.reply(ZHA_GROUP, group_entities=["light.extra"])
        self.publish()
        self.assertEqual({row.acceptance_id: row.canonical for row in rows()}, accepted)

        # An eligible native producer can retain the registry identity but changes the comparison scope.
        self.core.registry(ZHA_GROUP).update(platform="group", device_id=None, config_entry_id=None)
        self.core.rows["entity/source"][ZHA_GROUP] = {"domain": "group"}
        self.core.rest[ZHA_GROUP] = GroupEvidence(("light.extra",), "state_entity_id")
        self.include("group")
        self.publish()
        self.assertEqual({row.kind for row in rows()}, {"missing_direct_edge", "unexpected_direct_edge"})
        self.assertFalse(any(row.acceptance_id for row in rows()))
        for row in rows():
            self.accept(row)
        self.core.registry(ZHA_GROUP).update(
            platform="zha", device_id="synthetic-zha-entry_group_0x00ab", config_entry_id="zha-entry",
        )
        self.core.rows["entity/source"][ZHA_GROUP] = {"domain": "zha"}
        self.publish()
        self.assertEqual({row.kind for row in rows()}, {"missing_reported_edge", "unexpected_reported_edge"})
        self.assertFalse(any(row.acceptance_id for row in rows()))
        for row in rows():
            self.accept(row)

        self.core.registry(ZHA_GROUP).update(
            platform="hue", device_id="synthetic-hue-room", config_entry_id="hue-entry",
        )
        self.core.rows["entity/source"][ZHA_GROUP] = {"domain": "hue"}
        self.core.translation[ZHA_GROUP] = "hue_grouped_light"
        self.core.state[ZHA_GROUP] = self.core.reply(
            ZHA_GROUP, entity_id=["light.extra"], is_hue_group=True, hue_type="room",
        )
        self.include("hue")
        self.publish()
        self.assertEqual({row.kind for row in rows()}, {"missing_reported_edge", "unexpected_reported_edge"})
        self.assertFalse(any(row.acceptance_id for row in rows()))
        self.assertTrue(all(row.operands[-1] == ("producer", "hue") for row in rows()))

    def test_schema_nine_version_write_failure_is_atomic_and_retryable(self):
        open_sqlite = sqlite3.connect

        def deny_version_ten(*args, **kwargs):
            db = open_sqlite(*args, **kwargs)
            db.set_authorizer(lambda action, first, second, *_: (
                sqlite3.SQLITE_DENY
                if (action, first, second) == (sqlite3.SQLITE_PRAGMA, "user_version", "10")
                else sqlite3.SQLITE_OK
            ))
            return db

        cold = self.path.with_name("schema-nine.sqlite3")
        with patch("hasset.database.sqlite3.connect", side_effect=deny_version_ten):
            with self.assertRaisesRegex(DatabaseError, "schema 10 verification"):
                initialize(cold)
        with closing(open_sqlite(cold)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 9)
            db.execute("INSERT INTO domains(id,code,display_name) VALUES (?,?,?)",
                       ("bf68914d-c59a-44f5-b346-c5745f5ac81c", "sensor", "Sensor"))
        before = cold.read_bytes()
        with patch("hasset.database.sqlite3.connect", side_effect=deny_version_ten):
            with self.assertRaisesRegex(DatabaseError, "schema 10 verification"):
                initialize(cold)
        self.assertEqual(cold.read_bytes(), before)
        self.assertEqual(initialize(cold), 10)
        self.assertEqual(initialize(cold), 10)


def seed_native_backup(path, *, domain_only=False):
    """Use the exact prior image's runtime to populate a synthetic App-only backup."""
    fixture = ReportedLifecycleTests()
    try:
        fixture.setUp()
        if domain_only:
            fixture.core = ReportedRegistry("2026.11.3")
        member, _ = fixture.reconciliation_entity()
        fixture.include("group")
        groups, owner = fixture.create_reconciliation_group()
        fixture.link_reconciliation_entity("e4", "group", owner)
        groups.commit(groups.preview(dict(
            kind="membership", group_id=owner, revision=groups.get(owner)["revision"],
            members=[f"asset_entity:{member}"],
        )))
        fixture.core.rest["group.house"] = GroupEvidence((), "state_entity_id")
        fixture.publish()
        options = {"expected_id": owner, "category": "membership"}
        rows = findings_view(options, fixture.path)["rows"]
        fixture.assertEqual([row.kind for row in rows], ["missing_direct_edge"])
        fixture.accept(rows[0])
        if domain_only:
            with connect(fixture.path) as db:
                coverage = capture_status(db)["coverage"]["group_membership"]
                fixture.assertEqual(coverage["reported"], 0)
        shutil.copyfile(fixture.path, path)
    finally:
        fixture.doCleanups()


def refresh_corrected_backup(path):
    def retained_rows(db):
        return tuple(
            tuple(db.execute(f"SELECT * FROM {table} ORDER BY id"))
            for table in ("ha_entity_associations", "reconciliation_acceptances")
        )

    with connect(path) as db:
        initial = capture_status(db)
        expected = retained_rows(db)
        assert initial["coverage"]["group_membership"]["reported"] == 0
        assert len(expected[0]) == 2 and len(expected[1]) == 1
    core = ReportedRegistry(initial["terminal"]["core_version"])
    core.rest["group.house"] = GroupEvidence((), "state_entity_id")
    assert publish_refresh(begin_refresh(path), collect_consistent(core), core.version, path)
    with connect(path) as db:
        after = capture_status(db)
        assert after["generation"]["id"] != initial["generation"]["id"]
        assert after["coverage"]["group_membership"]["reported"] == 5
        assert retained_rows(db) == expected
    print("Corrected beta.2 published five reported Groups on the failed beta.1 fixture and retained links and native acceptance bytes.")


if __name__ == "__main__":
    if sys.argv[1:2] == ["seed-native"]:
        seed_native_backup(sys.argv[2])
    elif sys.argv[1:2] == ["refresh-corrected"]:
        refresh_corrected_backup(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["seed-failed-beta"]:
        for version in VERSIONS:
            groups, gets = reported_source_coverage(version)
            assert not groups and gets, (version, groups, gets)
            assert set(gets) == {"group.house", "group.expanded", "light.expanded"}, (version, gets)
        print("Failed beta.1 reproduced zero reported Group coverage for all three tagged domain-only fixtures.")
        seed_native_backup(sys.argv[2], domain_only=True)
    else:
        unittest.main()
