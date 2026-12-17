"""Native smoke fixtures. Run only against disposable Docker volumes."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys

DATA = Path("/data")
APP_DIR = DATA / "hasset"
DATABASE = APP_DIR / "hasset.sqlite3"
OPTIONS = DATA / "options.json"
APP_ID = 10001


def metadata(path):
    info = path.stat()
    return info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)


def copy_restored_data():
    source = Path("/source")
    shutil.copytree(source, DATA, symlinks=True, dirs_exist_ok=True)
    source_db = source / "hasset" / DATABASE.name
    assert metadata(source_db)[:2] == (APP_ID, APP_ID)
    assert metadata(DATABASE) == (0, 0, metadata(source_db)[2])
    assert metadata(APP_DIR) == (0, 0, 0o700)
    assert metadata(OPTIONS) == (0, 0, 0o640)
    assert OPTIONS.read_bytes() == b"{}\n"
    source_journal = source_db.with_name(DATABASE.name + "-journal")
    if source_journal.exists():
        journal = DATABASE.with_name(DATABASE.name + "-journal")
        assert metadata(journal) == (0, 0, metadata(source_journal)[2])
        assert journal.read_bytes() == source_journal.read_bytes()


def make_hot_journal():
    assert (os.geteuid(), os.getegid()) == (APP_ID, APP_ID)
    connection = sqlite3.connect(DATABASE, isolation_level=None)
    connection.execute("BEGIN IMMEDIATE")
    connection.executemany(
        "INSERT INTO controllers (id,code,display_name,description) VALUES (?,?,?,?)",
        [(f"hot{n}", f"hot{n}", "Fixture", "a" * 3000) for n in range(60)],
    )
    connection.commit()
    connection.execute("PRAGMA cache_size=3")
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("UPDATE controllers SET description=?", ("b" * 3000,))
    journal = DATABASE.with_name(DATABASE.name + "-journal")
    # A nonzero signature confirms SQLite spilled dirty pages to the database.
    with journal.open("rb") as file:
        assert file.read(8) == bytes.fromhex("d9d505f920a163d7")
    os._exit(0)


def verify_hot_recovery():
    assert (os.geteuid(), os.getegid()) == (APP_ID, APP_ID)
    with sqlite3.connect(DATABASE) as connection:
        assert connection.execute(
            "SELECT count(*) FROM controllers WHERE description=?", ("a" * 3000,)
        ).fetchone() == (60,)
        assert connection.execute("SELECT count(*) FROM controllers").fetchone() == (
            60,
        )
    assert not DATABASE.with_name(DATABASE.name + "-journal").exists()


def exercise_catalogue(phase):
    from hasset.catalogue import Catalogue

    assert (os.geteuid(), os.getegid()) == (APP_ID, APP_ID)
    assert metadata(APP_DIR) == (APP_ID, APP_ID, 0o700)
    assert metadata(DATABASE) == (APP_ID, APP_ID, 0o600)
    store = Catalogue()
    if phase == "populate":
        record_id = store.save_register(
            "controllers", {"code": "fixture", "display_name": "Before restore"}
        )
        assert store.get("controllers", record_id)["revision"] == 1
        print(record_id)
    else:
        record_id = sys.argv[2]
        original = store.get("controllers", record_id)
        assert original["display_name"] == "Before restore"
        store.save_register(
            "controllers",
            {**dict(original), "display_name": "After restore"},
            record_id,
        )
        changed = store.get("controllers", record_id)
        assert (changed["display_name"], changed["revision"]) == ("After restore", 2)
        store.delete_register("controllers", record_id, changed["revision"])
        assert store.get("controllers", record_id) is None


def exercise_restored_models(phase):
    from hasset.catalogue import Catalogue
    from hasset.models import ModelCatalogue

    assert (os.geteuid(), os.getegid()) == (APP_ID, APP_ID)
    catalogue, models = Catalogue(), ModelCatalogue()
    if phase == "create-model":
        manufacturer = catalogue.save_register("manufacturers", {
            "code": "recover", "display_name": "Synthetic recovery fixture",
            "model_number_min": str(-(2**63)), "model_number_max": "0",
        })
        device_class = catalogue.save_register("device_classes", {
            "code": "restore", "display_name": "Synthetic recovery class",
        })
        models.save_mask(device_class, [
            {"component_kind": kind}
            for kind in ("device_class_code", "manufacturer_code", "model_number")
        ])
        record_id = models.commit_preview(models.preview({
            "manufacturer_id": manufacturer, "device_class_id": device_class,
            "model_number": str(-(2**63)), "display_name": "Recovered model",
        }))
        print(record_id)
    else:
        record_id = sys.argv[2]
        row, _, _ = models.get(record_id)
        assert row["model_number"] == -(2**63)
        assert row["generated_identifier"] == "restorerecovern9223372036854775808"
        command = {**dict(row), "display_name": "Writable after restart"}
        assert models.commit_preview(models.preview(command, record_id)) == record_id
        row, _, history = models.get(record_id)
        assert (row["display_name"], row["revision"], history) == ("Writable after restart", 2, [])


def exercise_restored_assets(phase):
    from hasset.assets import AssetCatalogue, MAX_SEQUENCE
    from hasset.models import ModelCatalogue

    assert (os.geteuid(), os.getegid()) == (APP_ID, APP_ID)
    assets = AssetCatalogue()
    record_id = sys.argv[2]
    if phase == "create-asset":
        model, _, _ = ModelCatalogue().get(record_id)
        assert model["generated_identifier"] == "restorerecovern9223372036854775808"
        assert model["display_name"] == "Recovered model"
        assert model["revision"] == 1
        owner = model["device_class_id"]
        assert assets.format(owner)[1] is None
        assets.commit_format(assets.preview_format(owner, {
            "separator": "_", "minimum_width": 19, "revision": 0,
        }))
        asset_id = assets.commit_preview(assets.preview({
            "event": "created", "model_id": record_id, "sequence": str(MAX_SEQUENCE),
        }))
        print(asset_id)
    else:
        record = assets.get(record_id)
        assert record["sequence"] == MAX_SEQUENCE
        assert record["generated_identifier"] == "restorerecovern9223372036854775808_9223372036854775807"
        assets.apply(record_id, {"revision": record["revision"], "action": "edit",
                                "display_name": "Writable after restart"})
        assert assets.get(record_id)["display_name"] == "Writable after restart"


def exercise_restored_entities(phase):
    from hasset.assets import AssetCatalogue
    from hasset.catalogue import Catalogue
    from hasset.database import connect
    from hasset.entities import EntityCatalogue

    assert (os.geteuid(), os.getegid()) == (APP_ID, APP_ID)
    asset_id = sys.argv[2]
    asset = AssetCatalogue().get(asset_id)
    assert asset["generated_identifier"] == "restorerecovern9223372036854775808_9223372036854775807"
    catalogue, entities = Catalogue(), EntityCatalogue()
    if phase == "create-entities":
        with connect() as db:
            for table in (
                "domains", "expected_entity_definitions", "expected_entity_definition_events",
                "expected_entity_identities", "expected_entities", "expected_entity_events",
            ):
                assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        domain_id = catalogue.save_register("domains", {"code": "binary_sensor", "display_name": "Fixture"})
        entities.commit(entities.preview({
            "kind": "definition", "model_id": asset["model_id"], "definition_id": None,
            "action": "create", "domain_id": domain_id, "name": "Fixture",
        }))
    elif phase == "seed-retired-entity":
        definition = entities.definitions(asset["model_id"])[0]
        entities.commit(entities.preview({
            "kind": "definition", "model_id": asset["model_id"], "definition_id": None,
            "action": "create", "domain_id": definition["domain_id"], "suffix": "frozen",
            "name": "Retired fixture",
        }))
        retired = next(row for row in entities.definitions(asset["model_id"]) if row["suffix"] == "frozen")
        entities.commit(entities.preview(dict(retired, definition_id=retired["id"],
                                              action="retire", kind="definition")))
    else:
        rows, _, _ = entities.list_entities({"asset_id": asset_id})
        assert len(rows) == 1
        row = rows[0]
        assert row["expected_entity_id"] == "binary_sensor." + asset["generated_identifier"]
        definition = entities.definitions(asset["model_id"])[0]
        assert entities.save_definition(dict(definition, definition_id=definition["id"], action="edit",
                                             name="Writable after restart")) is None
        assert entities.get(row["id"])["name"] == "Writable after restart"


def fingerprint_entities():
    from hasset.database import connect

    with connect() as db:
        tables = (
            "domains", "expected_entity_definitions", "expected_entity_definition_events",
            "expected_entity_identities", "expected_entities", "expected_entity_events", "app_metadata",
        )
        data = [sorted(tuple(row) for row in db.execute(f"SELECT * FROM {table}")) for table in tables]
        owners = db.execute("SELECT id,expected_entity_id,status FROM expected_entities ORDER BY id").fetchall()
        assert {row["status"] for row in owners} == {"active", "retired"}
        if db.execute("PRAGMA user_version").fetchone()[0] >= 6:
            assert [tuple(row) for row in db.execute(
                "SELECT asset_entity_id,expected_entity_id,group_id FROM expected_entity_identifiers ORDER BY asset_entity_id"
            )] == [(row["id"], row["expected_entity_id"], None) for row in owners]
            for table in ("groups", "group_identities", "group_memberships", "group_membership_identities"):
                assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        print(hashlib.sha256(json.dumps(data).encode()).hexdigest())


def exercise_restored_groups(phase):
    from hasset.catalogue import Catalogue
    from hasset.entities import EntityCatalogue
    from hasset.groups import GroupCatalogue

    catalogue, groups = Catalogue(), GroupCatalogue()
    if phase == "create-group":
        group_class = catalogue.save_register("group_classes", {"code": "gr", "display_name": "Group class"})
        controller = catalogue.save_register("controllers", {"code": "ct", "display_name": "Controller"})
        domain = catalogue.list_register("domains")[0]["id"]
        group_id = groups.commit(groups.preview({
            "action": "create", "group_class_id": group_class, "controller_id": controller, "domain_id": domain,
            "technical_id": "fixture", "display_name": "Recovery Group",
        }))
        entities = EntityCatalogue().list_entities({"source_type": "asset", "status": "all"})[0]
        groups.commit(groups.preview({
            "kind": "membership", "group_id": group_id, "revision": 1,
            "members": [f"asset_entity:{row['id']}" for row in entities],
        }))
        print(group_id)
    else:
        row = groups.get(sys.argv[2])
        assert row["expected_entity_id"] == "binary_sensor.grct_fixture"
        assert {member["member_status"] for member in row["members"]} == {"active", "retired"}
        assert len(row["members"]) == 2
        assert groups.save_group(dict(dict(row), group_id=row["id"], action="edit",
                                      display_name="Writable after restart")) is None
        assert groups.get(row["id"])["display_name"] == "Writable after restart"



def fingerprint_catalogue():
    from hasset.database import connect

    digest = hashlib.sha256()
    with connect() as db:
        for (table,) in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*' "
            "AND name NOT GLOB 'ha_*' AND name NOT GLOB 'staged_*' AND name NOT IN ('reconciliation_acceptances','excel_imports') ORDER BY name"
        ):
            digest.update(table.encode() + b"\0")
            for row in db.execute(f'SELECT * FROM "{table}" ORDER BY rowid'):
                digest.update(repr(tuple(row)).encode() + b"\0")
    print(digest.hexdigest())


def exercise_continuity(action):
    from hasset.observation_continuity import declare_break, preview_break

    preview = preview_break()
    if action == "declare-continuity":
        assert preview.epoch == 1
        assert declare_break(preview, declared_by="synthetic-recovery-operator") == 2
    else:
        assert preview.epoch == 2 and preview.link_count == 0


def exercise_refresh_failure(action):
    from hasset.database import connect
    from hasset.ha_refresh import begin_refresh, capture_status, fail_refresh

    if action == "seed-refresh-failure":
        attempt = begin_refresh()
        assert fail_refresh(attempt, "invalid_projection", "2026.11.3")
        print(attempt.id)
    else:
        with connect() as db:
            status = capture_status(db)
            assert status["generation"] is None and not status["running"]
            terminal = status["terminal"]
            assert terminal["id"] == sys.argv[2]
            assert terminal["failure_code"] == "invalid_projection"
            assert terminal["failure_summary"] is None


def exercise_excel_receipt(action):
    from dataclasses import asdict

    from hasset.database import DATABASE_PATH, connect
    from hasset.excel_format import CATALOGUE_HEADERS, CatalogueRow
    from hasset.excel_import import commit_stage, preview_import
    from hasset.excel_staging import Stage

    stage_id = "e5502a06-2745-4556-82a2-1e663dd10e90"
    if action == "create-excel-receipt":
        cells = dict.fromkeys(CATALOGUE_HEADERS["Domains"]) | {
            "Operation": "Create", "Code": "restore_excel", "Display Name": "Synthetic Excel recovery",
        }
        rows = [CatalogueRow("Domains", 2, cells)]
        _, fingerprint = preview_import(DATABASE_PATH, stage_id, rows)
        stage = Stage(stage_id, "synthetic-recovery", 0, 900, {
            "rows": [asdict(row) for row in rows], "filename": "Recovery.xlsx", "fingerprint": fingerprint,
        })
        receipt = commit_stage(DATABASE_PATH, stage, lambda: None)
        assert receipt["created_count"] == 1
    with connect(DATABASE_PATH) as db:
        receipt = db.execute("SELECT * FROM excel_imports WHERE id=?", (stage_id,)).fetchone()
        assert receipt["filename"] == "Recovery.xlsx" and receipt["created_count"] == 1
        assert db.execute("SELECT display_name FROM domains WHERE code='restore_excel'").fetchone()[0] == "Synthetic Excel recovery"


def fingerprint_prior_rows(*, schema_nine):
    from contextlib import closing

    digest = hashlib.sha256()
    with closing(sqlite3.connect(f"file:{DATABASE}?mode=ro", uri=True)) as db:
        for (table,) in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
        ):
            if table.startswith("staged_"):
                assert db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone() is None
                continue
            if table in {"catalogue_migration_preparation", "catalogue_migration_reviews", "catalogue_activation",
                         "catalogue_activation_acceptances", "catalogue_association_batches",
                         "catalogue_association_evidence", "catalogue_acceptance_events"}:
                continue
            columns = "id,generation_id,epoch,entity_id,observation_id,coverage,provenance" if (
                schema_nine and table == "ha_group_observations"
            ) else "*"
            digest.update(table.encode())
            for row in db.execute(f'SELECT {columns} FROM "{table}" ORDER BY rowid'):
                digest.update(repr(row).encode() + b"\0")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("SELECT count(*) FROM reconciliation_acceptances WHERE kind='missing_direct_edge'").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM ha_entity_associations").fetchone() == (2,)
    print(digest.hexdigest())


def main():
    action = sys.argv[1]
    if action == "configure":
        assert metadata(DATABASE)[:2] == (APP_ID, APP_ID)
        DATABASE.chmod(int(sys.argv[2], 8))
        if not OPTIONS.exists():
            OPTIONS.write_bytes(b"{}\n")
            OPTIONS.chmod(0o640)
    elif action == "copy":
        copy_restored_data()
    elif action == "fingerprint":
        with DATABASE.open("rb") as file:
            print(hashlib.file_digest(file, "sha256").hexdigest())
    elif action == "verify":
        assert metadata(DATABASE) == (APP_ID, APP_ID, 0o600)
        assert metadata(APP_DIR) == (APP_ID, APP_ID, 0o700)
        assert metadata(OPTIONS) == (0, 0, 0o640)
        assert OPTIONS.read_bytes() == b"{}\n"
    elif action in ("populate", "restore"):
        exercise_catalogue(action)
    elif action in ("create-model", "verify-model"):
        exercise_restored_models(action)
    elif action in ("create-asset", "verify-asset"):
        exercise_restored_assets(action)
    elif action in ("create-entities", "verify-entities", "seed-retired-entity"):
        exercise_restored_entities(action)
    elif action == "fingerprint-schema-nine-rows":
        fingerprint_prior_rows(schema_nine=True)
    elif action == "fingerprint-schema-ten-rows":
        fingerprint_prior_rows(schema_nine=False)
    elif action == "fingerprint-catalogue":
        fingerprint_catalogue()
    elif action in ("declare-continuity", "verify-continuity"):
        exercise_continuity(action)
    elif action in ("seed-refresh-failure", "verify-refresh-failure"):
        exercise_refresh_failure(action)
    elif action == "fingerprint-entities":
        fingerprint_entities()
    elif action in ("create-group", "verify-group"):
        exercise_restored_groups(action)
    elif action in ("create-excel-receipt", "verify-excel-receipt"):
        exercise_excel_receipt(action)
    elif action == "make-hot":
        make_hot_journal()
    elif action == "verify-hot":
        verify_hot_recovery()
    else:
        raise SystemExit("Unknown fixture action")


if __name__ == "__main__":
    main()
