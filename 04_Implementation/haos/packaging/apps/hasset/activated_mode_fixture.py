"""Produce and verify a disposable activated catalogue with real synthetic relationships."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from openpyxl import load_workbook

from hasset.database import read_snapshot
from hasset.excel_analysis_v2 import export_active_analysis
from hasset.ha_associations import commit_association, preview_association
from hasset.migration_activation import activate_catalogue, preview_activation
from hasset.migration_intent import preview_migration_intent, save_migration_intent
from hasset.migration_review import prepare_migration, review_migration


def seed(path):
    from test_ha_discovery import DiscoveryTests

    fixture = DiscoveryTests()
    try:
        fixture.setUp()
        entity, _ = fixture.reconciliation_entity()
        fixture.include("group")
        fixture.include("bridge")
        groups, group = fixture.create_reconciliation_group()
        fixture.link_reconciliation_entity("e4", "group", group)
        groups.commit(groups.preview({
            "kind": "membership", "group_id": group, "revision": groups.get(group)["revision"],
            "members": [f"asset_entity:{entity}"],
        }))
        asset = fixture.fixture.rows()[0]["asset_id"]
        commit_association(preview_association({
            "kind": "devices", "action": "create", "observation_id": fixture.row("devices", "child")["id"],
            "target_kind": "asset", "target_id": asset,
        }, fixture.path), fixture.path)
        source = review_migration(fixture.path)
        expected = source["expectations"][0]
        prepare_migration(fixture.path, command=str(uuid4()), source_digest=source["digest"],
                          prepared_by="synthetic")
        integration = str(uuid4())
        intent = {
            "integrations": [{"id": integration, "code": "lights", "name": "Lights", "domain": "lights"}],
            "models": [{"id": expected["model_id"], "concurrent": False, "integrations": [integration],
                        "cells": [[expected["definition_id"], integration]]}],
            "selections": [{"asset": expected["asset_id"], "integrations": [integration]}],
        }
        command, reason = str(uuid4()), "Synthetic activated update"
        _, digest = preview_migration_intent(fixture.path, command=command, reason=reason, intent=intent)
        save_migration_intent(fixture.path, command=command, reason=reason, intent=intent, digest=digest,
                              reviewed_by="synthetic")
        reviewed = preview_activation(fixture.path)
        activate_catalogue(fixture.path, command=reviewed["command"], digest=reviewed["digest"], actor="synthetic")
        with read_snapshot(fixture.path) as db, closing(sqlite3.connect(path)) as destination:
            db.backup(destination)
    finally:
        fixture.doCleanups()


def fingerprint(path):
    with read_snapshot(path) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchone() is None
        assert db.execute("PRAGMA user_version").fetchone()[0] == 12
        assert [tuple(row) for row in db.execute("SELECT id, review_revision FROM catalogue_activation")] == [(1, 1)]
        assert [row[0] for row in db.execute("SELECT revision FROM catalogue_migration_reviews")] == [1]
        database = sha256("\n".join(db.iterdump()).encode()).hexdigest()
    with export_active_analysis(path, "synthetic") as stream, closing(load_workbook(stream, read_only=True)) as book:
        snapshot = dict(book["Snapshot"].iter_rows(max_col=2, values_only=True))
        assert snapshot["Catalogue Mode"] == "activated" and snapshot["Observation Generation"]
        names = ("Expected Assets", "Expected Entities", "Expected Groups", "Expected Group Members", "Associations")
        inventory = {}
        for sheet in book:
            if sheet.title in names or sheet.title.startswith("Observed "):
                rows = list(sheet.values)
                inventory[sheet.title] = sorted(json.dumps(row) for row in rows[1:] if any(row))
        assert [len(inventory[name]) for name in names] == [1, 2, 1, 1, 3]
        assert inventory["Observed Devices"] and inventory["Observed Entities"] and inventory["Observed Groups"]
        for key in ("Scope", "Registry Epoch", "Observation Generation", "Observation Captured At"):
            inventory[key] = snapshot[key]
        print(database, sha256(json.dumps(inventory, sort_keys=True).encode()).hexdigest())


if __name__ == "__main__":
    operation, database_path = sys.argv[1:]
    {"seed": seed, "fingerprint": fingerprint}[operation](Path(database_path))
