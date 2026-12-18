"""Synthetic tagged-contract fixtures for discovery and association."""

from concurrent.futures import ThreadPoolExecutor
import json
import re
import shutil
import sqlite3
import unittest
from unittest.mock import Mock, patch
import socket
from threading import Thread
from uuid import uuid4

from hasset.catalogue import ValidationError
from hasset.database import SCHEMA_VERSION, connect, initialize
from hasset.ha_associations import AssociationPreviewChanged, commit_association, preview_association
from hasset.ha_catalogue_impact import observed_identifier_evidence
from hasset.ha_client import CaptureError, CoreReads, GroupEvidence, _group_metadata
from hasset.ha_projection import ProjectionDiagnostic, ProjectionError, collect_consistent, collect_projection
from hasset.ha_refresh import (
    _collect, _expire_lease, begin_refresh, capture_status, fail_refresh, publish_refresh, recover_on_startup,
)
from hasset.ha_registers import edit_scope, list_observed, observed
from hasset.ha_registration import commit_registration, pair_preview
from hasset.groups import GroupCatalogue
from hasset.observation_continuity import ContinuityPreviewChanged, declare_break, preview_break
from hasset.overview import overview
from hasset.reconciliation import findings_view
from hasset.reconciliation_acceptances import FindingChanged, action_preview, commit_action
from ingress_test_client import create_app
import test_entities


from ha_registry_fixture import TaggedRegistry, _entity, homekit_registry


class CoreReadTests(unittest.TestCase):
    def test_negative_boundaries_and_state_metadata(self):
        reader = CoreReads()
        reader._socket = Mock()
        for command in (
            "call_service", "render_template", "subscribe_events", "subscribe_trigger",
            "config/entity_registry/update", "config/device_registry/remove_config_entry",
            "get_states", "get_config", "config_entries/get_single", "manifest/get",
        ):
            with self.subTest(command=command), self.assertRaisesRegex(CaptureError, "unsupported_read"):
                reader.read(command)
        for command, parameters in (
            ("config_entries/get", {"domain": "switch"}),
            ("manifest/list", {"url": "http://outside.invalid"}),
            ("config/entity_registry/get_entries", {"entity_ids": ["../bad"]}),
            ("extract_from_target", {"target": {"entity_id": "group.test"},
                                     "expand_group": True, "primary_entities_only": False}),
        ):
            with self.subTest(parameters=parameters), self.assertRaisesRegex(CaptureError, "unsupported_read"):
                reader.read(command, **parameters)
        reader._socket.send.assert_not_called()
        reader.begin_pass({"group.test": "group", "light.outside": "lights"})
        for identifier in ("light.outside", "group.other", "group.test/../../states"):
            with self.subTest(identifier=identifier), self.assertRaisesRegex(CaptureError, "unsupported_read"):
                reader.group_members(identifier)
        state = {"entity_id": "group.test", "state": "ignore", "context": {"private": "ignore"},
                 "attributes": {"entity_id": ["light.example"], "private": "ignore"}}
        self.assertEqual(_group_metadata("group.test", state), GroupEvidence(("light.example",), "state_entity_id"))
        state["attributes"]["restored"] = True
        self.assertEqual(_group_metadata("group.test", state), GroupEvidence(None, "restored"))

    def test_fixed_destinations_request_correlation_and_redirect_rejection(self):
        reader = CoreReads()
        socket = Mock()
        transport = Mock()
        raw_response = Mock(status=302)
        raw_response.__enter__ = Mock(return_value=raw_response)
        raw_response.__exit__ = Mock(return_value=False)
        transport.getresponse.return_value = raw_response
        reader.begin_pass({"group.test": "group"})
        reader._token = "synthetic"
        with patch("hasset.ha_client.socket.create_connection") as connection, patch(
            "hasset.ha_client.http.client.HTTPConnection", return_value=transport
        ) as http:
            connection.return_value.__enter__.return_value = socket
            with self.assertRaisesRegex(CaptureError, "group_read_failed"):
                reader.group_members("group.test")
        self.assertEqual(connection.call_args.args[0], ("supervisor", 80))
        self.assertEqual(http.call_args.args[:2], ("supervisor", 80))
        transport.request.assert_called_once_with(
            "GET", "/core/api/states/group.test", headers={"Authorization": "Bearer synthetic"}
        )
        reader._socket = Mock()
        reader._socket.recv.return_value = json.dumps({"type": "result", "id": False, "success": True, "result": []})
        with self.assertRaisesRegex(CaptureError, "malformed_reply"):
            reader.read("config_entries/get")

    def test_websocket_cannot_follow_a_redirect_or_expose_its_location(self):
        reader = CoreReads()
        client, server = socket.socketpair()
        observed_request = []

        def redirect():
            with server:
                observed_request.append(server.recv(8192))
                server.sendall(
                    b"HTTP/1.1 302 Found\r\nLocation: ws://outside.invalid/private\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )

        responder = Thread(target=redirect)
        responder.start()
        try:
            with patch.dict("os.environ", {"SUPERVISOR_TOKEN": "synthetic-token"}), patch(
                "hasset.ha_client.socket.create_connection", return_value=client
            ) as connection:
                with self.assertRaisesRegex(CaptureError, "^transport$"):
                    with reader.session():
                        self.fail("Redirect incorrectly authenticated")
                connection.assert_called_once()
        finally:
            client.close()
            responder.join(5)
        self.assertIn(b"GET /core/websocket HTTP/1.1", observed_request[0])
        self.assertNotIn(b"synthetic-token", observed_request[0])

    def test_tagged_registry_shapes_and_unstable_pair(self):
        for version in ("2026.11.0", "2026.12.0"):
            with self.subTest(version=version):
                core = TaggedRegistry(version)
                capture = collect_consistent(core).projection
                self.assertEqual(capture.groups["lock.group_lock"]["members"], ())
                self.assertEqual(capture.groups["lock.group_lock"]["coverage"], "direct")
                self.assertEqual(capture.groups["group.expanded"]["coverage"], "expanded")
                self.assertEqual(capture.groups["light.expanded"]["coverage"], "expanded")
                self.assertEqual(capture.groups["light.expanded"]["members"], ("light.example", "light.unresolved"))
                self.assertEqual(capture.groups["group.unknown"]["coverage"], "unavailable")
                self.assertEqual(capture.claims["light.source_only"], (None, "lights"))
                self.assertEqual(capture.devices["child"]["parent_device_key"], "parent")
                self.assertEqual(capture.integrations["other"]["name_available"], 0)
                self.assertNotIn("discard", repr(capture))
                self.assertNotIn("lock.group_lock", core.gets)
        core = TaggedRegistry()
        original = core.read

        def unstable(command, **params):
            if command == "config/area_registry/list":
                core.rows[command][0]["name"] += "!"
            return original(command, **params)

        core.read = unstable
        with self.assertRaisesRegex(CaptureError, "unstable_projection"):
            collect_consistent(core)
        core = TaggedRegistry()
        device = core.rows["config/device_registry/list"][0]
        device["config_entries"] = [device.pop("config_entry_id"), "lighting"]
        with self.assertRaisesRegex(CaptureError, "invalid_projection"):
            collect_projection(core)

    def test_numeric_unique_id_in_tagged_list_and_details(self):
        for version in ("2026.11.3", "2026.12.0"):
            core = TaggedRegistry(version)
            for value in (0, 1234, -(2**100), "1234"):
                with self.subTest(version=version, value=value):
                    core.rows["config/entity_registry/list"][0]["unique_id"] = value
                    self.assertEqual(collect_consistent(core).projection.entities["e1"]["unique_id"], value)
                    self.assertIs(type(collect_projection(core).entities["e1"]["unique_id"]), type(value))

    def test_numeric_and_string_unique_ids_are_unstable_when_reads_disagree(self):
        core = TaggedRegistry()
        core.rows["config/entity_registry/list"][0]["unique_id"] = 1234
        original = core.read
        detail_command = "config/entity_registry/get_entries"

        def mismatched_detail(command, **params):
            reply = original(command, **params)
            if command == detail_command:
                reply["light.example"]["unique_id"] = "1234"
            return reply

        core.read = mismatched_detail
        with self.assertRaisesRegex(CaptureError, "^unstable_projection$"):
            collect_consistent(core)
        row = core.rows["config/entity_registry/list"][0]

        def changing_capture(command, **params):
            if command == "config_entries/get":
                row["unique_id"] = "1234" if type(row["unique_id"]) is int else 1234
            return original(command, **params)

        core.read = changing_capture
        with self.assertRaisesRegex(CaptureError, "^unstable_projection$"):
            collect_consistent(core)

    def test_projection_diagnostic_uses_static_schema_labels(self):
        command = "config/entity_registry/list"
        for value, reason, shape in (
            (True, "wrong_type", "boolean"), (12.5, "wrong_type", "number"),
            (["private-id"], "wrong_type", "array"), ({"private-key": "secret"}, "wrong_type", "object"),
            (None, "null", "null"), ("", "invalid_format", "string"),
            ("\x00private-id", "invalid_format", "string"), ("x" * 8193, "out_of_bounds", "string"),
        ):
            with self.subTest(reason=reason, shape=shape):
                core = TaggedRegistry()
                core.rows[command][0]["unique_id"] = value
                with self.assertRaisesRegex(ProjectionError, "^invalid_projection$") as failure:
                    collect_projection(core)
                self.assertEqual(failure.exception.diagnostic, ProjectionDiagnostic(command, "unique_id", reason, shape))
        core = TaggedRegistry()
        del core.rows[command][0]["unique_id"]
        with self.assertRaises(ProjectionError) as failure:
            collect_projection(core)
        self.assertEqual(failure.exception.diagnostic, ProjectionDiagnostic(command, "unique_id", "missing", "absent"))

        core = TaggedRegistry()
        core.rows["entity/source"]["private-key"] = {"domain": "private-value"}
        with self.assertRaises(ProjectionError) as failure:
            collect_projection(core)
        self.assertEqual(
            failure.exception.diagnostic, ProjectionDiagnostic("entity/source", "result.key", "invalid_format", "string")
        )

    def test_tagged_homekit_identifier_keeps_all_ordered_components(self):
        expected = (
            ("bridge", "synthetic-pair"),
            ("homekit", "synthetic-homekit-entry", "synthetic-bridge-serial"),
        )
        for version in ("2026.11.3", "2026.12.0"):
            with self.subTest(version=version):
                core = homekit_registry(version)
                command = "config/device_registry/list"
                original = core.read
                identifiers = core.rows[command][-1]["identifiers"]

                def reordered(command, **params):
                    if command == "config/device_registry/list":
                        identifiers.append(identifiers.pop(0))
                    return original(command, **params)

                core.read = reordered
                row = collect_consistent(core).projection.devices["synthetic-homekit-device"]
                self.assertEqual(row["identifiers"], expected)

    def test_device_identifier_rejects_invalid_shapes_with_safe_diagnostics(self):
        command = "config/device_registry/list"
        for raw, field, reason, shape in (
            ([], "identifiers[]", "invalid_format", "array"),
            (["synthetic-private"], "identifiers[]", "invalid_format", "array"),
            (["a", "b", "c", "d"], "identifiers[]", "invalid_format", "array"),
            ({"synthetic-private-key": "synthetic-private-value"}, "identifiers[]", "wrong_type", "object"),
            (["homekit", "synthetic-private", False], "identifiers[][]", "wrong_type", "boolean"),
            (["homekit", "synthetic-private", None], "identifiers[][]", "null", "null"),
            (["homekit", "synthetic-private", ""], "identifiers[][]", "invalid_format", "string"),
            (["homekit", "synthetic-private", "\x00"], "identifiers[][]", "invalid_format", "string"),
            (["homekit", "synthetic-private", "x" * 8193], "identifiers[][]", "out_of_bounds", "string"),
            (["homekit", {"synthetic-private-key": "synthetic-private-value"}], "identifiers[][]", "wrong_type", "object"),
        ):
            with self.subTest(field=field, reason=reason, shape=shape):
                core = homekit_registry("2026.11.3")
                core.rows[command][-1]["identifiers"] = [raw]
                with self.assertRaisesRegex(ProjectionError, "^invalid_projection$") as failure:
                    collect_consistent(core)
                self.assertEqual(failure.exception.diagnostic, ProjectionDiagnostic(command, field, reason, shape))


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_entities.EntityTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.path = self.fixture.path
        self.core = TaggedRegistry()

    def publish(self):
        attempt = begin_refresh(self.path)
        self.assertIsNotNone(attempt)
        self.assertTrue(publish_refresh(attempt, collect_consistent(self.core), self.core.version, self.path))

    def row(self, kind, key):
        with connect(self.path) as db:
            table = {"integrations": "ha_integrations", "devices": "ha_devices", "entities": "ha_entities"}[kind]
            identity = db.execute(f"SELECT id FROM {table} WHERE native_key=? ORDER BY epoch DESC LIMIT 1", (key,)).fetchone()[0]
            return observed(db, kind, identity)

    def include(self, integration):
        row = self.row("integrations", integration)
        edit_scope("integrations", [(row["id"], row["flag_revision"])], 1, self.path)

    def test_homekit_identifiers_round_trip_in_history_and_cold_recovery(self):
        self.core = homekit_registry("2026.12.0")
        key = "synthetic-homekit-device"
        identifiers = self.core.rows["config/device_registry/list"][-1]["identifiers"]
        before = [["bridge", "synthetic-pair"], ["homekit", "synthetic-homekit-entry", "synthetic-bridge-serial"]]
        after = [["bridge", "synthetic-pair"], ["homekit", "synthetic-homekit-entry", "replacement-serial"]]

        self.publish()
        identity = self.row("devices", key)["id"]
        identifiers.append(identifiers.pop(0))
        self.publish()
        identifiers[:] = after[::-1]
        self.publish()
        self.assertEqual(self.row("devices", key)["id"], identity)

        restored = self.path.with_name("restored-homekit.sqlite3")
        shutil.copyfile(self.path, restored)
        self.assertEqual(initialize(restored), SCHEMA_VERSION)
        self.path = restored
        self.publish()
        with connect(self.path) as db:
            device = db.execute("SELECT id,identifiers FROM ha_devices WHERE native_key=?", (key,)).fetchone()
            self.assertEqual(device["id"], identity)
            self.assertEqual(json.loads(device["identifiers"]), after)
            history = db.execute(
                """SELECT e.kind,e.previous_values,e.resulting_values FROM ha_observation_events e
                   JOIN ha_generations g ON g.id=e.generation_id
                   WHERE e.device_id=? ORDER BY g.rowid""", (identity,),
            ).fetchall()
            self.assertEqual([event["kind"] for event in history], ["present", "changed"])
            self.assertEqual(json.loads(json.loads(history[0]["resulting_values"])["identifiers"]), before)
            self.assertEqual(json.loads(json.loads(history[1]["previous_values"])["identifiers"]), before)
            self.assertEqual(json.loads(json.loads(history[1]["resulting_values"])["identifiers"]), after)

    def test_snapshot_reuse_missing_failure_and_continuity_fence(self):
        self.publish()
        entity = self.row("entities", "e1")
        self.assertEqual(entity["presence"], "Present")
        attempt = begin_refresh(self.path)
        self.assertIsNone(begin_refresh(self.path))
        self.assertTrue(fail_refresh(attempt, "timeout", None, self.path))
        with connect(self.path) as db:
            self.assertEqual(capture_status(db)["freshness"], "stale")
        self.assertEqual(self.row("entities", "e1")["presence"], "Present")
        self.core.rows["config/entity_registry/list"].pop(0)
        self.core.rows["entity/source"].pop("light.example")
        self.core.expansion["group.expanded"] = []
        self.publish()
        self.assertEqual(self.row("entities", "e1")["presence"], "Missing")
        self.core.rows["config/entity_registry/list"].append(
            _entity("e1", "light.renamed", "lights", device="child", entry="lighting")
        )
        self.publish()
        self.assertEqual(self.row("entities", "e1")["id"], entity["id"])
        attempt = begin_refresh(self.path)
        recover_on_startup(self.path)
        self.assertFalse(publish_refresh(attempt, collect_consistent(self.core), self.core.version, self.path))
        attempt = begin_refresh(self.path)
        declare_break(preview_break(self.path), declared_by="synthetic-admin", path=self.path)
        self.assertFalse(publish_refresh(attempt, collect_consistent(self.core), self.core.version, self.path))
        self.publish()
        self.assertNotEqual(self.row("entities", "e1")["id"], entity["id"])
        with connect(self.path) as db:
            self.assertEqual(observed(db, "entities", entity["id"])["presence"], "Historical")

    def test_publication_rollback_preserves_claims_observations_and_generation(self):
        self.publish()
        original = self.row("entities", "e1")
        with connect(self.path) as db:
            generation = capture_status(db)["generation"]["id"]
        attempt = begin_refresh(self.path)
        self.core.rows["config/entity_registry/list"][0]["name"] = "Should roll back"
        proposed = collect_consistent(self.core)
        with patch("hasset.ha_refresh._publish_auxiliary", side_effect=sqlite3.OperationalError("injected")):
            with self.assertRaises(sqlite3.OperationalError):
                publish_refresh(attempt, proposed, self.core.version, self.path)
        fail_refresh(attempt, "storage_failed", self.core.version, self.path)
        self.assertEqual(self.row("entities", "e1")["name"], original["name"])
        with connect(self.path) as db:
            status = capture_status(db)
            self.assertEqual(status["generation"]["id"], generation)
            self.assertEqual(status["freshness"], "stale")
            self.assertEqual(db.execute(
                "SELECT observation_id FROM ha_entity_claims WHERE generation_id=? AND entity_id='light.example'",
                (generation,),
            ).fetchone()[0], original["id"])

    def test_unique_id_persists_with_type_and_native_registry_identity(self):
        self.publish()
        identity = self.row("entities", "e1")["id"]
        for value in ("1234", 1234, -(2**100), "1234"):
            self.core.rows["config/entity_registry/list"][0]["unique_id"] = value
            self.publish()
            self.assertEqual(self.row("entities", "e1")["id"], identity)
        with connect(self.path) as db:
            rows = db.execute(
                """SELECT e.resulting_values FROM ha_observation_events e
                   JOIN ha_generations g ON g.id=e.generation_id
                   WHERE e.entity_id=? ORDER BY g.rowid""", (identity,),
            )
            self.assertEqual(
                [json.loads(row[0])["unique_id"] for row in rows],
                ["e1-unique", "1234", 1234, -(2**100), "1234"],
            )

    def test_detail_diagnostic_is_persisted_and_shown_without_private_values(self):
        self.publish()
        with connect(self.path) as db:
            previous = capture_status(db)["generation"]["id"]
        original = self.core.read
        detail_command = "config/entity_registry/get_entries"

        def malformed_detail(command, **params):
            reply = original(command, **params)
            if command == detail_command:
                reply["light.example"]["unique_id"] = {"private-key": "private-value"}
            return reply

        self.core.read = malformed_detail
        with patch("hasset.ha_refresh.CoreReads", return_value=self.core):
            _collect(begin_refresh(self.path), self.path)
        expected = {"command": detail_command, "field": "unique_id", "json_type": "object", "reason": "wrong_type"}
        with connect(self.path) as db:
            state = capture_status(db)
            self.assertEqual(state["terminal"]["failure_code"], "invalid_projection")
            self.assertEqual(json.loads(state["terminal"]["failure_summary"]), expected)
            self.assertEqual(state["generation"]["id"], previous)
            self.assertEqual(state["freshness"], "stale")
            self.assertFalse(state["running"])
        client = create_app(
            {"architecture": "amd64", "version": "0.7.0-beta.2", "input_digest": "a" * 64},
            database_path=self.path,
        ).test_client()
        ingress = dict(
            headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
            environ_overrides={"REMOTE_ADDR": "172.30.32.2"},
        )
        observation = client.get("/home-assistant", **ingress).get_data(as_text=True)
        self.assertIn("/settings/diagnostics", observation)
        self.assertNotIn(detail_command, observation)
        self.assertEqual(client.get("/settings/diagnostics").status_code, 403)
        page = client.get("/settings/diagnostics", **ingress).get_data(as_text=True)
        self.assertIn(detail_command, page)
        self.assertIn("wrong_type", page)
        self.assertNotIn("private-key", page)
        self.assertNotIn("private-value", page)

    def test_expired_worker_is_fenced_before_another_manual_refresh(self):
        self.publish()
        old = begin_refresh(self.path)
        _expire_lease(old, self.path)
        with connect(self.path) as db:
            status = capture_status(db)
            self.assertEqual(status["freshness"], "stale")
            self.assertEqual(status["terminal"]["failure_code"], "attempt_expired")
        self.assertFalse(publish_refresh(old, collect_consistent(self.core), self.core.version, self.path))
        newer = begin_refresh(self.path)
        _expire_lease(old, self.path)
        self.assertTrue(publish_refresh(newer, collect_consistent(self.core), self.core.version, self.path))

    def test_scope_inheritance_and_atomic_batch(self):
        self.publish()
        self.include("lights")
        entity = self.row("entities", "e1")
        child = self.row("devices", "child")
        parent = self.row("devices", "parent")
        self.assertEqual(entity["scope_reason"], "In scope")
        self.assertEqual(child["scope_reason"], "Integration not included")
        self.assertEqual(entity["area_display"], "Landing")
        with self.assertRaisesRegex(ValidationError, "changed"):
            edit_scope("devices", [(child["id"], child["flag_revision"]), (parent["id"], 99)], 1, self.path)
        self.assertEqual(self.row("devices", "child")["flag"], 0)
        edit_scope("devices", [(parent["id"], parent["flag_revision"])], 1, self.path)
        self.assertEqual(self.row("entities", "e1")["scope_reason"], "In scope")
        edit_scope("devices", [(child["id"], child["flag_revision"])], 1, self.path)
        self.assertEqual(self.row("entities", "e1")["scope_reason"], "Attached device excluded")
        with connect(self.path) as db:
            rows, _, _, _ = list_observed(db, "entities", {"preset": "discovery"})
            self.assertNotIn(entity["id"], {row["id"] for row in rows})

    def test_observed_register_filters_use_local_registry_relationships_and_flags(self):
        devices = self.core.rows["config/device_registry/list"]
        entities = self.core.rows["config/entity_registry/list"]
        devices[0]["manufacturer"] = "Synthetic Instruments"
        devices[1]["disabled_by"] = "user"
        entities[0]["hidden_by"] = "user"
        entities[1]["area_id"] = "unresolved-room"
        self.publish()
        self.include("lights")
        self.fixture.definition(self.fixture.domain("light"))
        self.fixture.fixture.create()
        with connect(self.path) as db:
            expected_id = db.execute("SELECT id FROM expected_entities LIMIT 1").fetchone()[0]
        observation = self.row("entities", "e1")
        association = {
            "kind": "entities", "observation_id": observation["id"], "action": "create",
            "target_kind": "entity", "target_id": expected_id,
        }
        commit_association(preview_association(association, self.path), self.path)

        with connect(self.path) as db:
            for kind, filters, expected in (
                ("devices", {"integration": "bridge", "area": "landing"}, {"parent", "child"}),
                ("devices", {"disabled": "1"}, {"child"}),
                ("devices", {"q": "instruments"}, {"parent"}),
                ("entities", {"area": "landing", "integration": "lights", "association": "1"}, {"e1"}),
                ("entities", {"hidden": "1", "disabled": "0"}, {"e1"}),
                ("entities", {"disabled": "1", "association": "0", "unresolved": "1"}, {"e2"}),
                ("entities", {"area": "unresolved-room", "unresolved": "0"}, set()),
            ):
                with self.subTest(kind=kind, filters=filters):
                    rows, _, _, count = list_observed(db, kind, filters)
                    self.assertEqual({row["native_key"] for row in rows}, expected)
                    self.assertEqual(count, len(expected))

        app = create_app(
            {"architecture": "amd64", "version": "0.9.0-beta.1", "input_digest": "a" * 64},
            database_path=self.path,
        )
        with app.test_client() as client:
            response = client.get(
                "/home-assistant/entities?integration=lights&area=landing&association=1&hidden=1",
                headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-Id": "synthetic"},
                environ_overrides={"REMOTE_ADDR": "172.30.32.2"},
            )
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('name="integration" value="lights"', html)
        self.assertIn('name="area" value="landing"', html)
        self.assertIn("light.example</a>", html)
        self.assertNotIn("light.disabled</a>", html)

    def test_stale_reconfirmation_and_advisory_claims(self):
        self.publish()
        self.include("lights")
        self.fixture.definition(self.fixture.domain("light"))
        self.fixture.fixture.create()
        with connect(self.path) as db:
            expected = db.execute("SELECT id FROM expected_entities LIMIT 1").fetchone()[0]
        entity = self.row("entities", "e1")
        command = {
            "kind": "entities", "observation_id": entity["id"], "action": "create",
            "target_kind": "entity", "target_id": expected,
        }
        proof = preview_association(command, self.path)
        self.publish()
        self.assertEqual(preview_association(command, self.path)["digest"], proof["digest"])
        fail_refresh(begin_refresh(self.path), "timeout", None, self.path)
        with self.assertRaisesRegex(AssociationPreviewChanged, "stale"):
            commit_association(dict(proof, freshness="current"), self.path)
        association = commit_association(dict(proof, freshness="stale"), self.path)
        with connect(self.path) as db:
            claims = observed_identifier_evidence(db, [
                ("asset", expected, "light.example"),
                ("asset", None, "light.source_only"),
                ("asset", None, "light.disabled"),
            ])
            self.assertEqual({warning["identifier"] for warning in claims["warnings"]}, {
                "light.source_only", "light.disabled",
            })
            self.assertEqual(db.execute(
                "SELECT freshness FROM ha_association_events WHERE association_id=?", (association,)
            ).fetchone()[0], "stale")
        command.update(action="remove", target_kind=None, target_id=None)
        declare_break(preview_break(self.path), declared_by="synthetic-admin", path=self.path)
        self.assertIsNone(commit_association(
            dict(preview_association(command, self.path), freshness=None), self.path
        ))

    def test_schema_eight_enforces_acceptance_identity_and_cascades_unlink(self):
        self.publish()
        self.include("lights")
        self.fixture.definition(self.fixture.domain("light"))
        self.fixture.fixture.create()
        with connect(self.path) as db:
            expected = db.execute("SELECT id FROM expected_entities LIMIT 1").fetchone()[0]
        command = {
            "kind": "entities", "observation_id": self.row("entities", "e1")["id"], "action": "create",
            "target_kind": "entity", "target_id": expected,
        }
        association = commit_association(preview_association(command, self.path), self.path)
        acceptance = str(uuid4())
        insert = """INSERT INTO reconciliation_acceptances
            (id, kind, entity_association_id, operands, accepted_at) VALUES (?, ?, ?, ?, ?)"""
        timestamp = "2026-12-06T12:00:00+00:00"
        finding, _ = action_preview("accept", ("entity_id", None, association, None, None, None, None), self.path)
        operands = finding.canonical

        with self.assertRaisesRegex(sqlite3.IntegrityError, "Invalid reconciliation acceptance relationship"):
            with connect(self.path, write=True) as db:
                db.execute(insert, (str(uuid4()), "entity_name", association, operands, timestamp))
        with connect(self.path, write=True) as db:
            db.execute(insert, (acceptance, "entity_id", association, operands, timestamp))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, (str(uuid4()), "entity_id", association, operands, timestamp))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute("UPDATE reconciliation_acceptances SET id=? WHERE id=?", (str(uuid4()), acceptance))

        self.assertEqual(initialize(self.path), SCHEMA_VERSION)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT id FROM reconciliation_acceptances").fetchone()[0], acceptance)
        command.update(action="remove", target_kind=None, target_id=None)
        commit_association(preview_association(command, self.path), self.path)
        with connect(self.path) as db:
            self.assertIsNone(db.execute("SELECT id FROM reconciliation_acceptances").fetchone())
            self.assertTrue(db.execute("SELECT id FROM expected_entities WHERE id=?", (expected,)).fetchone())

    def test_registration_and_association_commit_together_and_roll_back_together(self):
        self.publish()
        self.include("bridge")
        child = self.row("devices", "child")
        preview = self.fixture.fixture.create_preview(display_name="Synthetic registration")
        pair_preview(self.path, preview, "asset", child["id"])
        with patch("hasset.ha_registration.apply_association", side_effect=ValidationError("injected")):
            with self.assertRaisesRegex(ValidationError, "injected"):
                commit_registration(self.path, preview, self.fixture.assets.commit_preview)
        with connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM physical_assets").fetchone()[0], 0)
        asset = commit_registration(self.path, preview, self.fixture.assets.commit_preview)
        self.assertEqual(self.row("devices", "child")["asset_id"], asset)

    def test_opposing_claim_appears_after_preview_and_saved_result_is_advisory(self):
        group_classes = self.fixture.catalogue.save_register("group_classes", dict(code="gr", display_name="Group"))
        controller = self.fixture.catalogue.save_register("controllers", dict(code="ct", display_name="Controller"))
        domain = self.fixture.domain("light")
        catalogue = GroupCatalogue(self.path)
        form = dict(kind="group", action="create", technical_id="warning", group_class_id=group_classes,
                    controller_id=controller, domain_id=domain, display_name="Warning")
        preview = catalogue.preview(form)
        self.core.rows["entity/source"]["light.grct_warning"] = {"domain": "lights"}
        self.publish()
        group = catalogue.commit(preview)
        self.assertIsNotNone(group)
        self.assertEqual(preview["observation_evidence"]["warnings"][0]["identifier"], "light.grct_warning")

    def reconciliation_entity(self):
        self.publish()
        self.include("lights")
        self.fixture.definition(self.fixture.domain("light"))
        self.fixture.fixture.create()
        expected = self.fixture.rows()[0]["id"]
        command = {
            "kind": "entities", "observation_id": self.row("entities", "e1")["id"], "action": "create",
            "target_kind": "entity", "target_id": expected,
        }
        association = commit_association(preview_association(command, self.path), self.path)
        return expected, ("entity_id", None, association, None, None, None, None)

    def test_reconciliation_acceptance_revalidation_and_continuity_is_atomic(self):
        expected, key = self.reconciliation_entity()
        row, proof = action_preview("accept", key, self.path)
        self.assertEqual(row.expected_id, expected)
        self.assertTrue(commit_action(proof, note="Intentional difference", path=self.path))
        self.assertFalse(commit_action(proof, note="Duplicate must not replace note", path=self.path))
        saved = findings_view({"status": "accepted"}, self.path)
        self.assertEqual(saved["counts"]["accepted"], 1)
        self.assertEqual(overview(self.path)["findings"]["accepted"], saved["counts"]["accepted"])
        self.assertEqual(saved["counts"]["affected"], 0)
        self.assertEqual(saved["rows"][0].acceptance_note, "Intentional difference")

        self.core.rows["config/entity_registry/list"][0]["entity_id"] = "light.changed"
        attempt = begin_refresh(self.path)
        capture = collect_consistent(self.core)
        with patch("hasset.reconciliation_revalidation.revalidate_acceptances", side_effect=sqlite3.OperationalError("injected")):
            with self.assertRaisesRegex(sqlite3.OperationalError, "injected"):
                publish_refresh(attempt, capture, self.core.version, self.path)
        self.assertEqual(self.row("entities", "e1")["entity_id"], "light.example")
        self.assertEqual(findings_view({"status": "accepted"}, self.path)["counts"]["accepted"], 1)
        self.assertTrue(publish_refresh(attempt, capture, self.core.version, self.path))
        self.core.rows["config/entity_registry/list"][0]["entity_id"] = "light.example"
        self.publish()
        self.assertEqual(findings_view({"status": "accepted"}, self.path)["counts"]["accepted"], 0)
        self.assertEqual(findings_view({"status": "open"}, self.path)["counts"]["discrepancy"], 1)

        impact_before = preview_break(self.path)
        _, proof = action_preview("accept", key, self.path)
        self.assertTrue(commit_action(proof, path=self.path))
        with self.assertRaises(ContinuityPreviewChanged):
            declare_break(impact_before, declared_by="synthetic", path=self.path)
        impact = preview_break(self.path)
        self.assertEqual(len(impact.acceptance_ids), 1)
        declare_break(impact, declared_by="synthetic", path=self.path)
        self.assertEqual(findings_view({"status": "accepted"}, self.path)["counts"]["accepted"], 0)
        self.assertTrue(any("Previous identity epoch" in row.reason for row in
                            findings_view({"status": "suspended"}, self.path)["rows"] if row.reason))

    def test_suspended_acceptance_and_stale_withdrawal(self):
        _, key = self.reconciliation_entity()
        _, proof = action_preview("accept", key, self.path)
        fail_refresh(begin_refresh(self.path), "timeout", None, self.path)
        with self.assertRaisesRegex(FindingChanged, "now stale"):
            commit_action(proof, path=self.path)
        _, proof = action_preview("accept", key, self.path)
        with self.assertRaisesRegex(FindingChanged, "Confirm"):
            commit_action(proof, path=self.path)
        self.assertTrue(commit_action(proof, confirm_stale=True, path=self.path))
        record = self.row("entities", "e1")
        edit_scope("entities", [(record["id"], record["flag_revision"])], 1, self.path)
        pending = findings_view({"status": "suspended"}, self.path)["rows"]
        self.assertTrue(any(row.acceptance_id for row in pending))
        _, withdraw = action_preview("withdraw", key, self.path)
        self.assertTrue(commit_action(withdraw, path=self.path))

        record = self.row("entities", "e1")
        edit_scope("entities", [(record["id"], record["flag_revision"])], 0, self.path)
        self.assertTrue(commit_action(proof, confirm_stale=True, path=self.path))
        with self.assertRaisesRegex(FindingChanged, "acceptance changed"):
            commit_action(withdraw, path=self.path)
        self.assertEqual(findings_view({"status": "accepted"}, self.path)["counts"]["accepted"], 1)

    def test_device_findings_count_once_per_asset_and_invalidate_on_pending_catalogue_edit(self):
        self.publish()
        self.include("bridge")
        asset = self.fixture.fixture.create(display_name="Expected child", location="Synthetic shelf")
        child = self.row("devices", "child")
        command = dict(kind="devices", observation_id=child["id"], action="create", target_kind="asset", target_id=asset)
        commit_association(preview_association(command, self.path), self.path)
        results = findings_view({"category": "devices"}, self.path)
        self.assertEqual(results["counts"]["advisory"], 2)
        self.assertEqual(results["counts"]["affected"], 1)
        self.assertEqual({row.kind for row in results["rows"]}, {"device_name", "device_area"})

        name = next(row for row in results["rows"] if row.kind == "device_name")
        _, proof = action_preview("accept", name.acceptance_key, self.path)
        self.assertTrue(commit_action(proof, path=self.path))
        edit_scope("devices", [(child["id"], child["flag_revision"])], 1, self.path)
        self.fixture.fixture.apply(
            asset, "edit", display_name="Expected child", location="Synthetic shelf", notes="Unrelated",
        )
        pending = findings_view({"status": "suspended"}, self.path)
        self.assertTrue(any(row.acceptance_id for row in pending["rows"]))
        with patch("hasset.reconciliation_revalidation.revalidate_acceptances", side_effect=sqlite3.OperationalError("injected")):
            with self.assertRaisesRegex(sqlite3.OperationalError, "injected"):
                self.fixture.fixture.apply(asset, "edit", display_name="Changed", location="Synthetic shelf")
        self.assertEqual(self.fixture.assets.get(asset)["display_name"], "Expected child")
        self.fixture.fixture.apply(asset, "edit", display_name="Changed", location="Synthetic shelf")
        self.fixture.fixture.apply(asset, "edit", display_name="Expected child", location="Synthetic shelf")
        with connect(self.path) as db:
            self.assertIsNone(db.execute("SELECT id FROM reconciliation_acceptances").fetchone())

    def create_reconciliation_group(self, domain="group"):
        with connect(self.path) as db:
            domain_row = db.execute("SELECT id FROM domains WHERE code=?", (domain,)).fetchone()
        domain_id = domain_row["id"] if domain_row else self.fixture.domain(domain)
        group_class = self.fixture.catalogue.save_register("group_classes", dict(code="gr", display_name="Group"))
        controller = self.fixture.catalogue.save_register("controllers", dict(code="ct", display_name="Controller"))
        groups = GroupCatalogue(self.path)
        owner = groups.commit(groups.preview(dict(
            kind="group", action="create", technical_id="expected", group_class_id=group_class,
            controller_id=controller, domain_id=domain_id, display_name="Expected Group",
        )))
        return groups, owner

    def link_reconciliation_entity(self, native, kind, expected, action="create"):
        return commit_association(preview_association(dict(
            kind="entities", action=action, observation_id=self.row("entities", native)["id"],
            target_kind=kind, target_id=expected,
        ), self.path), self.path)

    def test_previous_epoch_member_suspends_unassociated_extra_without_hiding_typed_outsider(self):
        self.core.rows["config/entity_registry/list"][1]["config_entry_id"] = "lighting"
        self.core.rest["group.house"] = GroupEvidence(("light.example", "light.disabled"), "state_entity_id")
        member, _ = self.reconciliation_entity()
        self.include("group")
        groups, owner = self.create_reconciliation_group()
        self.link_reconciliation_entity("e4", "group", owner)
        other_asset = self.fixture.fixture.create(sequence=2)
        outsider = next(row["id"] for row in self.fixture.rows() if row["asset_id"] == other_asset)
        historical_uuid = self.row("entities", "e1")["id"]

        declare_break(preview_break(self.path), declared_by="synthetic", path=self.path)
        self.publish()
        self.include("group")
        self.include("lights")
        self.link_reconciliation_entity("e4", "group", owner, "reassign")
        self.link_reconciliation_entity("e2", "entity", outsider)
        current_uuid = self.row("entities", "e1")["id"]
        outsider_uuid = self.row("entities", "e2")["id"]
        self.assertNotEqual(historical_uuid, current_uuid)

        filters = {"expected_id": owner, "category": "membership", "status": "all"}
        open_edges = findings_view(filters, self.path)["rows"]
        extra = next(row for row in open_edges if row.observed_id == current_uuid)
        self.assertEqual(extra.kind, "unexpected_direct_edge")
        _, proof = action_preview("accept", extra.acceptance_key, self.path)
        self.assertTrue(commit_action(proof, path=self.path))

        groups.commit(groups.preview(dict(
            kind="membership", group_id=owner, revision=groups.get(owner)["revision"],
            members=[f"asset_entity:{member}"],
        )))
        rows = findings_view(filters, self.path)["rows"]
        self.assertTrue(any(row.observed_id == historical_uuid and row.status == "suspended" for row in rows))
        self.assertTrue(any(row.observed_id == current_uuid and row.status == "open" and row.classification == "incomplete" for row in rows))
        self.assertTrue(any(row.observed_id == current_uuid and row.pending_acceptance for row in rows))
        self.assertEqual([row.observed_id for row in rows if row.kind == "unexpected_direct_edge" and row.status == "open"],
                         [outsider_uuid])

        self.link_reconciliation_entity("e1", "entity", member, "reassign")
        rows = findings_view(filters, self.path)["rows"]
        self.assertTrue(any(row.observed_id == current_uuid and row.status == "matched" for row in rows))
        self.assertFalse(any(row.acceptance_id for row in rows))
        self.assertEqual([row.observed_id for row in rows if row.kind == "unexpected_direct_edge"], [outsider_uuid])

        self.core.rows["config/entity_registry/list"].append(_entity("e5", "light.extra", "lights", entry="lighting"))
        self.core.rest["group.house"] = GroupEvidence(("light.example", "light.disabled", "light.extra"), "state_entity_id")
        self.publish()
        unlinked_uuid = self.row("entities", "e5")["id"]
        current = self.row("entities", "e1")
        edit_scope("entities", [(current["id"], current["flag_revision"])], 1, self.path)
        rows = findings_view(filters, self.path)["rows"]
        self.assertTrue(any(row.observed_id == current_uuid and row.status == "suspended" for row in rows))
        self.assertEqual({row.observed_id for row in rows if row.kind == "unexpected_direct_edge"}, {outsider_uuid, unlinked_uuid})

    def test_pending_group_edges_keep_distinct_prior_evidence_and_withdrawal_instances(self):
        self.core.rows["config/entity_registry/list"][1]["config_entry_id"] = "lighting"
        for native in ("x1", "x2"):
            self.core.rows["config/entity_registry/list"].append(_entity(native, f"light.{native}", "lights", entry="lighting"))
        self.core.rest["group.house"] = GroupEvidence(("light.x1", "light.x2"), "state_entity_id")
        first, _ = self.reconciliation_entity()
        self.include("group")
        second_asset = self.fixture.fixture.create(sequence=2)
        second = next(row["id"] for row in self.fixture.rows() if row["asset_id"] == second_asset)
        self.link_reconciliation_entity("e2", "entity", second)
        groups, owner = self.create_reconciliation_group()
        self.link_reconciliation_entity("e4", "group", owner)
        groups.commit(groups.preview(dict(
            kind="membership", group_id=owner, revision=groups.get(owner)["revision"],
            members=[f"asset_entity:{first}", f"asset_entity:{second}"],
        )))
        filters = {"expected_id": owner, "category": "membership", "status": "all"}
        for row in findings_view(filters, self.path)["rows"]:
            self.assertIn(row.kind, ("missing_direct_edge", "unexpected_direct_edge"))
            _, proof = action_preview("accept", row.acceptance_key, self.path)
            self.assertTrue(commit_action(proof, path=self.path))

        self.core.rest["group.house"] = GroupEvidence(None, "state_members_unavailable")
        self.core.expansion["group.house"] = ["light.x1", "light.x2"]
        self.publish()
        pending = [row for row in findings_view(filters, self.path)["rows"] if row.pending_acceptance]
        self.assertEqual(len(pending), 4)
        self.assertEqual(len({row.identity for row in pending}), 4)
        self.assertEqual(len({row.prior_member_evidence for row in pending}), 4)
        self.assertEqual({row.kind for row in pending}, {"missing_direct_edge", "unexpected_direct_edge"})
        for item in pending:
            expected, observed = ("Present", "Absent") if item.kind == "missing_direct_edge" else ("Absent", "Present")
            self.assertEqual((item.expected_value, item.observed_value), (expected, observed))
            self.assertIsNone(item.acceptance_note)
            preview, proof = action_preview("withdraw", item.acceptance_key, self.path)
            self.assertTrue(preview.pending_acceptance)
            self.assertEqual(preview.prior_member_evidence, item.prior_member_evidence)
            self.assertEqual(proof["acceptance_id"], item.acceptance_id)

        _, withdraw = action_preview("withdraw", pending[0].acceptance_key, self.path)
        self.assertTrue(commit_action(withdraw, path=self.path))
        self.assertEqual({row.acceptance_id for row in findings_view(filters, self.path)["rows"] if row.pending_acceptance},
                         {item.acceptance_id for item in pending[1:]})

        # A known inverse association change invalidates an extra even during Expanded coverage.
        extra = next(item for item in pending[1:] if item.kind == "unexpected_direct_edge")
        new_asset = self.fixture.fixture.create(sequence=3)
        new_entity = next(row["id"] for row in self.fixture.rows() if row["asset_id"] == new_asset)
        self.link_reconciliation_entity(extra.observed_identifier.removeprefix("light."), "entity", new_entity)
        self.assertNotIn(extra.acceptance_id, {row.acceptance_id for row in findings_view(filters, self.path)["rows"]})

    def test_direct_membership_uses_typed_links_and_keeps_ambiguous_edges_incomplete(self):
        self.core.rest["group.house"] = GroupEvidence(("light.example", "light.source_only"), "state_entity_id")
        self.publish()
        self.include("lights")
        self.include("group")
        self.fixture.definition(self.fixture.domain("light"))
        self.fixture.fixture.create()
        expected = self.fixture.rows()[0]["id"]
        group_class = self.fixture.catalogue.save_register("group_classes", dict(code="gr", display_name="Group"))
        controller = self.fixture.catalogue.save_register("controllers", dict(code="ct", display_name="Controller"))
        group_domain = self.fixture.domain("group")
        groups = GroupCatalogue(self.path)
        owner = groups.commit(groups.preview(dict(
            kind="group", action="create", technical_id="expected", group_class_id=group_class,
            controller_id=controller, domain_id=group_domain, display_name="Expected Group",
        )))
        groups.commit(groups.preview(dict(
            kind="membership", group_id=owner, revision=groups.get(owner)["revision"],
            members=[f"asset_entity:{expected}"],
        )))
        commit_association(preview_association(dict(
            kind="entities", action="create", observation_id=self.row("entities", "e4")["id"],
            target_kind="group", target_id=owner,
        ), self.path), self.path)
        filters = {"expected_id": owner, "category": "membership", "status": "all"}
        unknown = findings_view(filters, self.path)
        self.assertEqual(unknown["counts"]["discrepancy"], 0)
        self.assertEqual(unknown["counts"]["affected"], 1)
        self.assertTrue(any(row.reason == "Source-only member" and row.observed_id is None for row in unknown["rows"]))

        commit_association(preview_association(dict(
            kind="entities", action="create", observation_id=self.row("entities", "e1")["id"],
            target_kind="entity", target_id=expected,
        ), self.path), self.path)
        matched = findings_view(filters, self.path)
        self.assertEqual(matched["counts"]["matched"], 1)
        self.assertEqual(matched["counts"]["incomplete"], 1)
        self.assertEqual(matched["counts"]["discrepancy"], 0)

        self.core.rest["group.house"] = GroupEvidence((), "state_entity_id")
        self.publish()
        missing = findings_view(filters, self.path)
        self.assertEqual(missing["counts"]["discrepancy"], 1)
        self.assertEqual(missing["counts"]["affected"], 1)
        missing_key = next(row.acceptance_key for row in missing["rows"] if row.kind == "missing_direct_edge")
        _, proof = action_preview("accept", missing_key, self.path)
        self.assertTrue(commit_action(proof, path=self.path))

        self.core.rest["group.house"] = GroupEvidence(None, "state_members_unavailable")
        self.core.expansion["group.house"] = ["light.example"]
        self.publish()
        unavailable = findings_view(filters, self.path)
        self.assertTrue(any(row.reason == "Only expanded membership is available" for row in unavailable["rows"]))
        self.assertTrue(any(row.status == "suspended" and row.acceptance_id for row in unavailable["rows"]))
        self.core.rest["group.house"] = GroupEvidence(("light.example",), "state_entity_id")
        self.publish()
        self.assertEqual(findings_view(filters, self.path)["counts"]["matched"], 1)
        self.assertEqual(findings_view(filters, self.path)["counts"]["accepted"], 0)

    def test_missing_link_uses_last_known_scope_and_can_resume_without_a_new_capture(self):
        expected, key = self.reconciliation_entity()
        filters = {"status": "all", "expected_id": expected}
        self.core.rows["config/entity_registry/list"].pop(0)
        self.core.rows["entity/source"].pop("light.example")
        self.publish()
        missing = findings_view(filters, self.path)
        self.assertEqual([row.kind for row in missing["rows"]], ["entity_missing"])
        self.assertIn("last-known relationships", missing["rows"][0].reason)
        missing_key = ("entity_missing", *key[1:])
        _, proof = action_preview("accept", missing_key, self.path)
        self.assertTrue(commit_action(proof, path=self.path))

        integration = self.row("integrations", "lights")
        edit_scope("integrations", [(integration["id"], integration["flag_revision"])], 0, self.path)
        suppressed = findings_view(filters, self.path)
        self.assertTrue(any(row.status == "suspended" and row.acceptance_id for row in suppressed["rows"]))
        self.assertEqual(suppressed["counts"]["affected"], 0)
        self.include("lights")
        self.assertEqual(findings_view(filters, self.path)["counts"]["accepted"], 1)

    def test_entity_device_consistency_is_a_discrepancy_and_reassignment_resolves_it(self):
        expected, _ = self.reconciliation_entity()
        owner = self.fixture.rows()[0]["asset_id"]
        other = self.fixture.fixture.create(sequence=2)
        self.include("bridge")
        child = self.row("devices", "child")
        command = dict(kind="devices", observation_id=child["id"], action="create", target_kind="asset", target_id=other)
        commit_association(preview_association(command, self.path), self.path)
        criteria = {"expected_id": expected, "classification": "discrepancy", "status": "all"}
        differences = findings_view(criteria, self.path)
        self.assertEqual(differences["counts"]["discrepancy"], 2)
        self.assertEqual(differences["counts"]["affected"], 1)
        row = next(row for row in differences["rows"] if row.kind == "entity_device_consistency")
        self.assertEqual(row.expected_value, self.fixture.assets.get(owner)["generated_identifier"])
        self.assertEqual(row.observed_value, self.fixture.assets.get(other)["generated_identifier"])
        self.assertNotEqual(row.expected_value, row.observed_value)
        _, proof = action_preview("accept", row.acceptance_key, self.path)
        self.assertTrue(commit_action(proof, path=self.path))
        command.update(action="remove", target_kind=None, target_id=None)
        commit_association(preview_association(command, self.path), self.path)
        command.update(action="create", target_kind="asset", target_id=owner)
        commit_association(preview_association(command, self.path), self.path)
        self.assertEqual(findings_view(criteria, self.path)["counts"]["accepted"], 0)
        self.assertEqual(findings_view(criteria, self.path)["counts"]["discrepancy"], 1)

    def test_reconciliation_summary_precedes_pagination_and_search_uses_identifiers(self):
        assets = [
            self.fixture.fixture.create(sequence=index, display_name=f"Synthetic Asset {index:02}")
            for index in range(1, 32)
        ]
        default = {"category": "devices", "sort": "expected"}
        first = findings_view(default, self.path)
        last = findings_view({**default, "page": "2"}, self.path)
        self.assertEqual(first["counts"], last["counts"])
        self.assertEqual(first["counts"]["affected"], 31)
        self.assertEqual(first["counts"]["incomplete"], 31)
        self.assertEqual([len(first["rows"]), len(last["rows"])], [30, 1])
        self.assertEqual(last["rows"][0].expected_id, assets[-1])
        identifier = self.fixture.assets.get(assets[-1])["generated_identifier"]
        filtered = findings_view({**default, "q": identifier, "page": "2"}, self.path)
        self.assertEqual(filtered["counts"]["affected"], 1)
        self.assertEqual(filtered["page"], 1)
        self.assertEqual(filtered["rows"][0].observed_id, None)

    def test_concurrent_accept_keeps_first_note_with_unchanged_new_generation(self):
        _, key = self.reconciliation_entity()
        _, proof = action_preview("accept", key, self.path)
        self.publish()
        notes = ["First synthetic actor", "Second synthetic actor"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda note: commit_action(proof, note=note, path=self.path), notes))
        self.assertEqual(results.count(True), 1)
        saved = findings_view({"status": "accepted"}, self.path)["rows"][0]
        self.assertEqual(saved.acceptance_note, notes[results.index(True)])

    def test_reconciliation_confirmation_uses_ingress_and_csrf(self):
        _, key = self.reconciliation_entity()
        self.assertIn("entity_id", key)
        prefix = "/api/hassio_ingress/synthetic"
        client = create_app(
            {"architecture": "amd64", "version": "0.8.0-beta.1", "input_digest": "a" * 64},
            database_path=self.path,
        ).test_client()
        headers = {"X-Ingress-Path": prefix, "X-Remote-User-ID": "synthetic"}
        ingress = dict(headers=headers, environ_overrides={"REMOTE_ADDR": "172.30.32.2"},
                       base_url="https://hasset.example")
        with patch("hasset.web.start_manual_refresh") as refresh:
            page = client.get("/reconciliation", **ingress)
            self.assertEqual(page.status_code, 200)
            self.assertIn("Entity ID", page.get_data(as_text=True))
            self.assertEqual(client.get("/reconciliation").status_code, 403)
            token = re.search(r'name="_csrf" value="([^"]+)"', page.get_data(as_text=True))[1]
            data = {"_csrf": token, "action": "accept", "key": json.dumps(key)}
            preview = client.post("/reconciliation/preview", data=data, **ingress)
            self.assertEqual(preview.status_code, 200)
            signed = re.search(r'name="preview" value="([^"]+)"', preview.get_data(as_text=True))[1]
            data = {"_csrf": token, "preview": signed}
            self.assertEqual(client.post("/reconciliation/confirm", data={**data, "preview": signed + "!"}, **ingress).status_code, 400)
            self.assertEqual(client.post("/reconciliation/confirm", data=data, **{**ingress, "headers": {
                **headers, "Origin": "https://unrelated.example",
            }}).status_code, 403)
            self.assertEqual(client.post("/reconciliation/confirm", data=data, **ingress).status_code, 303)
            self.assertEqual(findings_view({"status": "accepted"}, self.path)["counts"]["accepted"], 1)
            accepted = findings_view({"status": "accepted"}, self.path)["rows"][0]
            observed_entity = self.row("entities", "e1")
            edit_scope("entities", [(observed_entity["id"], observed_entity["flag_revision"])], 1, self.path)
            listing = client.get("/reconciliation?status=suspended", **ingress).get_data(as_text=True)
            self.assertIn("Prior accepted expected value", listing)
            self.assertIn(accepted.expected_value, listing)
            self.assertIn(accepted.observed_value, listing)
            preview = client.post("/reconciliation/preview", data={
                "_csrf": token, "action": "withdraw", "key": json.dumps(key),
            }, **ingress)
            self.assertEqual(preview.status_code, 200)
            display = preview.get_data(as_text=True)
            self.assertIn("Prior accepted observed value", display)
            self.assertIn(accepted.observed_value, display)
            signed = re.search(r'name="preview" value="([^"]+)"', display)[1]
            self.assertEqual(client.post("/reconciliation/confirm", data={"_csrf": token, "preview": signed}, **ingress).status_code, 303)
            self.assertFalse(any(row.pending_acceptance for row in findings_view({"status": "suspended"}, self.path)["rows"]))
            refresh.assert_not_called()

    def test_overview_counts_active_observations_and_uses_protected_refresh(self):
        self.fixture.definition(self.fixture.domain("light"))
        self.fixture.fixture.create()
        self.publish()
        self.include("lights")
        self.core.rows["config/entity_registry/list"] = [
            row for row in self.core.rows["config/entity_registry/list"] if row["id"] != "e1"
        ]
        self.publish()
        failed = begin_refresh(self.path)
        fail_refresh(failed, "timeout", None, self.path)
        prefix = "/api/hassio_ingress/synthetic"
        client = create_app(
            {"architecture": "amd64", "version": "0.9.0-beta.1", "input_digest": "a" * 64},
            database_path=self.path,
        ).test_client()
        ingress = dict(headers={"X-Ingress-Path": prefix, "X-Remote-User-Id": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        summary = overview(self.path)
        self.assertTrue(all(count for label, _, count in summary["catalogue"] if label != "Groups"))
        self.assertEqual(summary["capture"]["freshness"], "stale")
        self.assertEqual(summary["findings"], findings_view({"status": "all"}, self.path)["counts"])
        with connect(self.path) as db:
            self.assertGreater(list_observed(db, "entities", {"preset": "missing"})[3], 0)
            for kind, in_scope, present in summary["observed"]:
                self.assertEqual(in_scope, list_observed(db, kind, {"scope": "in"})[3])
                self.assertEqual(present, list_observed(db, kind, {})[3])
        with patch("hasset.web.start_manual_refresh", return_value=True) as refresh:
            page = client.get("/", **ingress)
            self.assertEqual(page.status_code, 200)
            html = page.get_data(as_text=True)
            self.assertIn("Stale observation", html)
            self.assertIn("Distinct catalogue records affected", html)
            for kind, in_scope, present in summary["observed"]:
                self.assertIn(f'aria-label="{in_scope} present {kind} in scope"', html)
                self.assertIn(f'aria-label="{present} present {kind} across all scopes"', html)
                self.assertEqual(client.get(f"/home-assistant/{kind}?preset=current&scope=in", **ingress).status_code, 200)
            self.assertIn("timeout", client.get("/settings/diagnostics", **ingress).get_data(as_text=True))
            refresh.assert_not_called()
            self.assertEqual(client.post("/home-assistant/refresh", **ingress).status_code, 403)
            token = re.search(r'name="_csrf" value="([^"]+)"', html)[1]
            response = client.post(
                "/home-assistant/refresh", data={"_csrf": token, "return_to": "overview"}, **ingress,
            )
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.location, prefix + "/")
            refresh.assert_called_once_with(self.path)

        pending = begin_refresh(self.path)
        self.assertIsNotNone(pending)
        active = overview(self.path)
        self.assertTrue(active["capture"]["running"])
        self.assertEqual(active["observed"], summary["observed"])
        declare_break(preview_break(self.path), declared_by="synthetic", path=self.path)
        new_epoch = overview(self.path)
        self.assertIsNone(new_epoch["capture"]["generation"])
        self.assertTrue(all(in_scope == present == 0 for _, in_scope, present in new_epoch["observed"]))
        with connect(self.path) as db:
            self.assertGreater(list_observed(db, "entities", {"preset": "history"})[3], 0)

    def test_observed_details_expose_reciprocal_relationships_and_readable_capture_time(self):
        from html import unescape

        self.publish()
        prefix = "/api/hassio_ingress/synthetic"
        ingress = dict(headers={"X-Ingress-Path": prefix, "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        app = create_app(
            {"architecture": "amd64", "version": "1.0.0-beta.2", "input_digest": "a" * 64},
            database_path=self.path,
        )
        bridge = self.row("integrations", "bridge")
        parent = self.row("devices", "parent")
        child = self.row("devices", "child")
        with app.test_client() as client:
            integration = client.get(f"/home-assistant/integrations/{bridge['id']}", **ingress)
            self.assertEqual(integration.status_code, 200)
            html = integration.get_data(as_text=True)
            self.assertIn("Home Assistant Integration</p>", html)
            link = re.search(r'href="([^"]+)">View integration Devices</a>', html)
            self.assertIsNotNone(link)
            destination = unescape(link[1]).removeprefix(prefix)
            self.assertIn(f"integration_id={bridge['id']}", destination)
            listing = client.get(destination, **ingress).get_data(as_text=True)
            parent_url = f"/home-assistant/devices/{parent['id']}"
            child_url = f"/home-assistant/devices/{child['id']}"
            self.assertIn(prefix + parent_url, listing)
            self.assertIn(prefix + child_url, listing)
            self.assertIn(prefix + child_url, client.get(parent_url, **ingress).get_data(as_text=True))
            self.assertIn(prefix + parent_url, client.get(child_url, **ingress).get_data(as_text=True))
            observation = client.get("/home-assistant", **ingress).get_data(as_text=True)
            self.assertRegex(observation, r'<time datetime="20[^"]+" data-local-time data-relative-time>[^<]+ UTC</time>')
            self.assertIn("Review a Home Assistant continuity break", observation)
            diagnostics = client.get("/settings/diagnostics", **ingress).get_data(as_text=True)
            with connect(self.path) as db:
                generation_id = capture_status(db)["generation"]["id"]
            self.assertIn(generation_id, diagnostics)
            self.assertNotIn(generation_id, observation)

    def test_refresh_only_starts_on_authenticated_post_and_register_renders(self):
        self.publish()
        self.include("lights")
        prefix = "/api/hassio_ingress/synthetic"
        client = create_app(
            {"architecture": "amd64", "version": "0.7.0-beta.1", "input_digest": "a" * 64},
            database_path=self.path,
        ).test_client()
        ingress = dict(headers={"X-Ingress-Path": prefix, "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        with patch("hasset.web.start_manual_refresh", return_value=True) as refresh:
            page = client.get("/home-assistant", **ingress)
            self.assertEqual(page.status_code, 200)
            self.assertEqual(client.get("/home-assistant/entities?preset=discovery", **ingress).status_code, 200)
            current = self.row("entities", "e1")
            self.assertEqual(client.get(f"/home-assistant/entities/{current['id']}", **ingress).status_code, 200)
            refresh.assert_not_called()
            self.assertEqual(client.post("/home-assistant/refresh", **ingress).status_code, 403)
            token = re.search(r'name="_csrf" value="([^"]+)"', page.get_data(as_text=True))[1]
            self.assertEqual(client.post("/home-assistant/refresh", data={"_csrf": token}, **ingress).status_code, 303)
            refresh.assert_called_once_with(self.path)
