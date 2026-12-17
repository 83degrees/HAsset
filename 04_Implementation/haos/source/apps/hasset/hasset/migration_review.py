"""Read-only preflight and association evidence for v2 migration review."""

from collections import defaultdict
from datetime import UTC, datetime
import hashlib
import json
from uuid import UUID

from .catalogue import ValidationError
from .database import (
    DatabaseError, _catalogue_digest, _check_model_schema, _migrate_ten_to_eleven, _read_marker,
    connect, read_snapshot, verify_migration_preparation,
)
from .ha_refresh import capture_status
from .ha_registers import reconciliation_observations
from .migration_schema import PREPARED_SCHEMA_VERSION, create_migration_schema
from .staged_reconciliation import observation_status


def _inventory(db, tables=None):
    if tables is None:
        tables = [row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' "
            "AND (name NOT GLOB 'sqlite_*' OR name='sqlite_sequence') ORDER BY name"
        )]
    inventory = {}
    for table in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        inventory[table] = {
            "count": db.execute(f"SELECT count(*) FROM {quoted}").fetchone()[0],
            "digest": _catalogue_digest(db, (table,)).hex(),
        }
    return inventory


def _source(db, *, allow_prepared=True):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    allowed = (10, 11, PREPARED_SCHEMA_VERSION) if allow_prepared else (10, 11)
    if version not in allowed:
        raise DatabaseError("Unsupported source schema for v2 migration review")
    if [tuple(row) for row in db.execute("PRAGMA integrity_check")] != [("ok",)]:
        raise DatabaseError("Migration source failed integrity verification")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise DatabaseError("Migration source failed relationship verification")
    _check_model_schema(db, version)
    if version >= 11 and db.execute("SELECT 1 FROM staged_preview_copy").fetchone():
        raise DatabaseError("Review migration from the operational catalogue source")
    return {"schema": version, "initialized_at": _read_marker(db), "tables": _inventory(db)}


def _source_digest(source):
    payload = json.dumps(source, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def prepare_migration(path, *, command, source_digest, prepared_by):
    """Prepare a previously reviewed source under the writer lock, with an idempotent receipt."""
    try:
        valid = str(UUID(command)) == command
    except (AttributeError, TypeError, ValueError):
        valid = False
    if not valid or not isinstance(prepared_by, str) or not prepared_by.strip():
        raise ValidationError("Migration preparation requires a valid reviewed command and operator.")
    with connect(path, write=True, revalidate=False) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == PREPARED_SCHEMA_VERSION:
            prior = verify_migration_preparation(db)
            if (prior["command"], prior["source_digest"], prior["prepared_by"]) == (
                command, source_digest, prepared_by,
            ):
                return dict(prior)
            raise ValidationError("This catalogue already has a migration preparation receipt.")
        source = _source(db, allow_prepared=False)
        if _source_digest(source) != source_digest:
            raise ValidationError("The catalogue changed since preflight. Review a fresh inventory.")
        if version == 10:
            _migrate_ten_to_eleven(db)
        create_migration_schema(db)
        db.execute("INSERT INTO catalogue_migration_preparation VALUES (1,?,?,?,?,?,?,?)", (
            command, version, source["initialized_at"], datetime.now(UTC).isoformat(),
            prepared_by, source_digest, json.dumps(source["tables"], sort_keys=True),
        ))
        db.execute(f"PRAGMA user_version={PREPARED_SCHEMA_VERSION}")
        _check_model_schema(db, PREPARED_SCHEMA_VERSION)
        if _inventory(db, source["tables"]) != source["tables"]:
            raise DatabaseError("Catalogue rows changed during migration preparation")
        return dict(verify_migration_preparation(db))


def _confirmed_evidence(rows, capture, *, devices, attached_domains=None):
    target_key = "asset_id" if devices else "expected_uuid"
    evidence = defaultdict(list)
    for row in rows:
        target = row[target_key]
        if target is None or row["association_id"] is None:
            continue
        status, reason = observation_status(row, capture, device=devices)
        if status == "comparable" and capture["freshness"] != "current":
            status, reason = "stale", "The last successful capture is stale."
        evidence[target].append({
            "association": row["association_id"], "observation": row["id"], "epoch": row["epoch"],
            "generation": row["last_generation_id"], "domain": row["integration_key"],
            "entry": row["entry_key"], "entry_title": row["entry_title"], "status": status,
            "reason": reason, "attached_device": None if devices else row["device_id"],
            "attached_domain": None if devices else attached_domains.get(row["device_id"]),
        })
    return evidence


def _suggestion(evidence):
    evidence = sorted(evidence, key=lambda row: row["association"])
    domains = sorted({row["domain"] for row in evidence if row["status"] == "comparable"})
    return {
        "domain": domains[0] if len(domains) == 1 else None,
        "status": "suggested" if len(domains) == 1 else "ambiguous" if domains else "unresolved",
        "evidence": evidence,
    }


def _expectations(db, entities):
    rows = db.execute("""SELECT e.id, e.expected_entity_id AS identifier, e.status,
            i.asset_id, i.definition_id, a.model_id, a.generated_identifier AS asset_identifier
        FROM expected_entities e JOIN expected_entity_identities i ON i.id=e.id
        JOIN physical_assets a ON a.id=i.asset_id
        ORDER BY a.generated_identifier, e.expected_entity_id, e.id""")
    return [dict(row, suggestion=_suggestion(entities[row["id"]])) for row in rows]


def review_migration(path):
    """Verify a supported source and derive intent suggestions in one snapshot."""
    with read_snapshot(path) as db:
        source = _source(db)
        prepared = source["schema"] == PREPARED_SCHEMA_VERSION
        preparation = dict(verify_migration_preparation(db)) if prepared else None

        capture = capture_status(db)
        device_rows = list(reconciliation_observations(db, "devices"))
        entities = _confirmed_evidence(
            reconciliation_observations(db, "entities"), capture, devices=False,
            attached_domains={row["id"]: row["integration_key"] for row in device_rows},
        )
        devices = _confirmed_evidence(device_rows, capture, devices=True)
        expectations = _expectations(db, entities)
        by_definition = defaultdict(list)
        by_asset = defaultdict(list)
        for row in expectations:
            if row["status"] == "active":
                by_definition[row["definition_id"]].extend(entities[row["id"]])
                by_asset[row["asset_id"]].extend(entities[row["id"]])
        definitions = db.execute("SELECT id FROM expected_entity_definitions ORDER BY id")
        assets = db.execute("SELECT id FROM physical_assets ORDER BY id")
        return {
            **source, "digest": _source_digest(source), "preparation": preparation,
            "epoch": capture["epoch"], "freshness": capture["freshness"],
            "expectations": expectations,
            "definitions": {row[0]: _suggestion(by_definition[row[0]]) for row in definitions},
            "assets": {row[0]: _suggestion(by_asset[row[0]] + devices[row[0]]) for row in assets},
        }
