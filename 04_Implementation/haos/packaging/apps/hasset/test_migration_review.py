"""Synthetic migration source and evidence checks."""

from shutil import copyfile
import re
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from hasset.catalogue import ValidationError
from hasset.database import DatabaseError, connect, initialize
from hasset.ha_associations import commit_association, preview_association
from hasset.ha_refresh import begin_refresh, fail_refresh
from hasset.ha_registers import edit_scope
from hasset.migration_review import prepare_migration, review_migration
from hasset.observation_continuity import declare_break, preview_break
from ingress_test_client import create_app
from legacy_fixture import drop_empty_staging_tables
import test_ha_discovery


class MigrationReviewTests(TestCase):
    def setUp(self):
        self.source = test_ha_discovery.DiscoveryTests()
        self.addCleanup(self.source.doCleanups)
        self.source.setUp()
        self.path = self.source.path

    def test_source_inventory_for_schema_ten_and_eleven(self):
        expected, _ = self.source.reconciliation_entity()
        before = self.path.read_bytes()
        staged = review_migration(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(staged["schema"], 11)
        self.assertEqual(staged["tables"]["ha_entity_associations"]["count"], 1)
        self.assertEqual(staged["tables"]["physical_asset_sequence_allocations"]["count"], 1)
        self.assertEqual(staged["expectations"][0]["id"], expected)
        with connect(self.path, write=True) as db:
            drop_empty_staging_tables(db)
            db.execute("PRAGMA user_version=10")
        before = self.path.read_bytes()
        stable = review_migration(self.path)
        self.assertEqual(stable["schema"], 10)
        self.assertEqual(stable["tables"], {
            table: item for table, item in staged["tables"].items() if not table.startswith("staged_")
        })
        self.assertEqual(stable["expectations"], staged["expectations"])
        self.assertEqual(self.path.read_bytes(), before)

    def test_device_evidence_does_not_supply_definition_applicability(self):
        self.source.reconciliation_entity()
        owner = self.source.fixture.rows()[0]["asset_id"]
        other = self.source.fixture.fixture.create(sequence=2)
        self.source.include("bridge")
        child = self.source.row("devices", "child")
        commit_association(preview_association(dict(
            kind="devices", observation_id=child["id"], action="create",
            target_kind="asset", target_id=other,
        ), self.path), self.path)
        review = review_migration(self.path)
        first = next(row for row in review["expectations"] if row["asset_id"] == owner)
        second = next(row for row in review["expectations"] if row["asset_id"] == other)
        self.assertEqual(review["assets"][other]["domain"], "bridge")
        self.assertEqual(review["definitions"][first["definition_id"]]["domain"], "lights")
        self.assertIsNone(second["suggestion"]["domain"])
        evidence = first["suggestion"]["evidence"][0]
        self.assertEqual((evidence["domain"], evidence["entry"], evidence["attached_domain"]),
                         ("lights", "lighting", "bridge"))

    def test_stale_evidence_is_retained_but_cannot_suggest_intent(self):
        self.source.reconciliation_entity()
        self.assertTrue(fail_refresh(begin_refresh(self.path), "timeout", None, self.path))
        review = review_migration(self.path)
        suggestion = review["expectations"][0]["suggestion"]
        self.assertEqual(suggestion["status"], "unresolved")
        self.assertEqual(suggestion["evidence"][0]["status"], "stale")
        self.assertTrue(suggestion["evidence"][0]["association"])

    def test_excluded_and_historical_links_do_not_suggest_intent(self):
        self.source.reconciliation_entity()
        entity = self.source.row("entities", "e1")
        edit_scope("entities", [(entity["id"], entity["flag_revision"])], 1, self.path)
        suggestion = review_migration(self.path)["expectations"][0]["suggestion"]
        self.assertIsNone(suggestion["domain"])
        self.assertEqual(suggestion["evidence"][0]["status"], "excluded")

        declare_break(preview_break(self.path), declared_by="synthetic", path=self.path)
        self.source.publish()
        self.source.include("lights")
        suggestion = review_migration(self.path)["expectations"][0]["suggestion"]
        self.assertIsNone(suggestion["domain"])
        self.assertEqual(suggestion["evidence"][0]["status"], "historical")
        self.assertEqual(suggestion["evidence"][0]["epoch"], entity["epoch"])

    def test_conflicting_domains_remain_ambiguous_at_definition_level(self):
        source_entries = self.source.core.rows["config_entries/get"]
        source_entries.append({"entry_id": "other", "domain": "other", "title": "Other"})
        entity = self.source.core.rows["config/entity_registry/list"][1]
        entity.update(config_entry_id="other", platform="other", disabled_by=None)
        expected, _ = self.source.reconciliation_entity()
        self.source.include("other")
        other_asset = self.source.fixture.fixture.create(sequence=2)
        other = next(row for row in self.source.fixture.rows() if row["asset_id"] == other_asset)
        self.source.link_reconciliation_entity("e2", "entity", other["id"])
        review = review_migration(self.path)
        first = next(row for row in review["expectations"] if row["id"] == expected)
        summary = review["definitions"][first["definition_id"]]
        self.assertEqual(summary["status"], "ambiguous")
        self.assertIsNone(summary["domain"])
        self.assertEqual({item["domain"] for item in summary["evidence"]}, {"lights", "other"})

    def test_preflight_refuses_unrecognised_layout(self):
        with connect(self.path, write=True) as db:
            db.execute("CREATE TABLE unexpected_source(id INTEGER PRIMARY KEY)")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(DatabaseError, "Unexpected schema 11 database layout"):
            review_migration(self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_review_is_read_only_and_requires_authenticated_ingress(self):
        self.source.reconciliation_entity()
        client = create_app(build={"version": "synthetic"}, database_path=self.path).test_client()
        url = "/settings/catalogue-migration"
        before = self.path.read_bytes()
        self.assertEqual(client.get(url).status_code, 403)
        ingress = dict(
            headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
            environ_overrides={"REMOTE_ADDR": "172.30.32.2"},
        )
        response = client.get(url, **ingress)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Catalogue migration preflight", response.data)
        for label in ("Source schema", "Source inventory", "Legacy expectations"):
            self.assertIn(label, response.text)
        self.assertNotIn("Historical migration preparation.", response.text)
        self.assertIn(b"lights", response.data)
        self.assertEqual(client.post(url, **ingress).status_code, 403)
        self.assertEqual(self.path.read_bytes(), before)

    def test_stale_preflight_does_not_create_migration_state(self):
        review = review_migration(self.path)
        self.source.reconciliation_entity()
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValidationError, "changed since preflight"):
            prepare_migration(self.path, command=str(uuid4()), source_digest=review["digest"], prepared_by="synthetic")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(initialize(self.path), 11)

    def test_preparation_confirmation_is_bound_to_the_review_and_ingress_user(self):
        self.source.reconciliation_entity()
        client = create_app(build={"version": "synthetic"}, database_path=self.path).test_client()
        url = "/settings/catalogue-migration"
        user = {"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"}
        peer = {"REMOTE_ADDR": "172.30.32.2"}
        response = client.get(url + "?prepare=1", headers=user, environ_overrides=peer)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(initialize(self.path), 11)
        fields = {name: re.search(fr'name="{name}" value="([^"]+)"', response.text).group(1)
                  for name in ("preview", "_csrf")}
        action = url + "/prepare"
        other = dict(user, **{"X-Remote-User-ID": "different-user"})
        self.assertEqual(client.post(action, data=dict(fields, backup_verified="yes"),
                                     headers=other, environ_overrides=peer).status_code, 403)
        self.assertEqual(client.post(action, data=fields, headers=user, environ_overrides=peer).status_code, 409)
        self.assertEqual(initialize(self.path), 11)
        fields["backup_verified"] = "yes"
        self.assertEqual(client.post(action, data=fields, headers=user, environ_overrides=peer).status_code, 303)
        self.assertEqual(client.post(action, data=fields, headers=user, environ_overrides=peer).status_code, 303)
        self.assertEqual(initialize(self.path), 12)
        verify = client.get(url, headers=user, environ_overrides=peer)
        self.assertIn("Catalogue mode is staged", verify.text)
        for label in ("Source schema", "Source inventory", "Legacy expectations"):
            self.assertIn(label, verify.text)
        self.assertRegex(verify.text, r"Prepared from schema\s+11 at .+\.")
        self.assertNotIn("Historical migration preparation.", verify.text)
        self.assertIn("Download staging Analysis v2", verify.text)
        self.assertIn("Review catalogue intent", verify.text)
        self.assertNotIn("View active catalogue Assets", verify.text)
        diagnostics = client.get("/diagnostics", headers=user, environ_overrides=peer)
        self.assertEqual(diagnostics.json["schema_version"], 12)

    def test_explicit_preparation_failure_retry_and_paired_recovery(self):
        self.source.reconciliation_entity()
        for version in (10, 11):
            with self.subTest(version=version):
                path = self.path.with_name(f"synthetic-schema-{version}.sqlite3")
                copyfile(self.path, path)
                if version == 10:
                    with connect(path, write=True) as db:
                        drop_empty_staging_tables(db)
                        db.execute("PRAGMA user_version=10")
                backup = path.with_name(f"cold-schema-{version}.sqlite3")
                copyfile(path, backup)
                options = path.with_name(f"options-{version}.json")
                options.write_text('{"log_level":"info"}', encoding="utf-8")
                opts_copy = path.with_name(f"cold-options-{version}.json")
                copyfile(options, opts_copy)
                self.assertEqual(initialize(path), version)
                before = review_migration(path)
                args = dict(command=str(uuid4()), source_digest=before["digest"], prepared_by="synthetic")
                with patch("hasset.migration_review._check_model_schema",
                           side_effect=self._failure_after_upgrade()):
                    with self.assertRaisesRegex(DatabaseError, "synthetic preparation failure"):
                        prepare_migration(path, **args)
                self.assertEqual(path.read_bytes(), backup.read_bytes())
                self.assertEqual(initialize(path), version)
                receipt = prepare_migration(path, **args)
                self.assertEqual(receipt["schema_version"], version)
                self.assertEqual(receipt, prepare_migration(path, **args))
                self.assertEqual(initialize(path), 12)
                after = review_migration(path)
                self.assertEqual(after["expectations"], before["expectations"])
                self.assertEqual({name: after["tables"][name] for name in before["tables"]}, before["tables"])
                with patch("hasset.database.SCHEMA_VERSION", version), patch(
                    "hasset.database.PREPARED_SCHEMA_VERSION", 99
                ):
                    with self.assertRaisesRegex(DatabaseError, "Unsupported database schema"):
                        initialize(path)
                    copyfile(backup, path)
                    copyfile(opts_copy, options)
                    self.assertEqual(initialize(path), version)
                self.assertEqual(review_migration(path), before)
                self.assertEqual(options.read_bytes(), opts_copy.read_bytes())

    @staticmethod
    def _failure_after_upgrade():
        from hasset.database import _check_model_schema

        def check(db, actual):
            if actual == 12:
                raise DatabaseError("synthetic preparation failure")
            _check_model_schema(db, actual)
        return check
