"""Atomic publication of a fully reviewed v2 catalogue storage projection."""

from contextlib import closing
from datetime import UTC, datetime
import json
import sqlite3
from uuid import UUID, uuid4

from .catalogue import ValidationError
from .database import (
    DatabaseError, _catalogue_digest, _check_integrity, _check_model_schema, _configure, read_snapshot,
    table_is_activated,
)
from .entity_impact import finish_entities, stage_entities
from .group_impact import plan_group_impact
from .migration_intent import _latest, _review, same_saved_effects
from .migration_review import _source_digest
from .migration_schema import PREPARED_SCHEMA_VERSION, use_v2_expected_anchors
from .staged_catalogue import materialize_target
from .staged_reconciliation import _Comparison

_PROTECTED = (
    "physical_asset_identities", "physical_asset_sequence_allocations", "physical_assets", "groups",
    "group_memberships", "group_membership_events", "ha_device_associations", "ha_entity_associations",
    "ha_devices", "ha_entities", "ha_generations", "ha_config_entries", "ha_group_observations",
    "reconciliation_acceptances",
)


def _activation_review(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != PREPARED_SCHEMA_VERSION:
        raise ValidationError("Confirm migration preparation before reviewing activation.")
    if table_is_activated(db):
        raise ValidationError("This catalogue has already been activated.")
    saved = _latest(db)
    if saved is None:
        raise ValidationError("Save a reviewed catalogue intent before activating.")
    effects = json.loads(saved["effects"])
    intent = json.loads(saved["intent"])
    current, plan = _review(db, saved["command"], effects["reason"], intent, include_plan=True)
    if current["source"] != saved["source_digest"] or not same_saved_effects(effects, current["effects"]):
        raise ValidationError("The catalogue changed since the saved intent review.")
    if effects["outstanding"]:
        raise ValidationError("Every held legacy expectation requires an explicit mapping or approved retirement.")
    source = {row[0] for row in db.execute("SELECT id FROM expected_entities")}
    inventory = effects["inventory"]
    if len(source) != len(inventory) or {row["id"] for row in inventory} != source:
        raise ValidationError("The activation inventory does not account for every legacy expectation.")
    return {
        "revision": saved["revision"], "source": current["source"], "effects": current["effects"],
    }, plan


def preview_activation(path):
    with read_snapshot(path) as db:
        review, _ = _activation_review(db)
    return {**review, "command": str(uuid4()), "digest": _source_digest(review)}


def _namespace_plan(db, retirements, *, cause="catalogue_activation"):
    current = {row["id"]: row for row in db.execute("SELECT * FROM expected_entities")}
    assets = dict(db.execute("SELECT id,generated_identifier FROM physical_assets"))
    definitions = dict(db.execute("SELECT id,name FROM expected_entity_definitions"))
    changes = []
    for row in db.execute("SELECT * FROM staged_expected_entities ORDER BY id"):
        identity = row["id"]
        previous = current.get(identity)
        status = "active" if row["active"] else "retired"
        if previous and previous["status"] == status and previous["expected_entity_id"] == row["identifier"]:
            continue
        if previous is None and not row["active"]:
            raise ValidationError("A retired target representation must retain its existing identity.")
        event = ("created" if previous is None else
                 "retired" if status == "retired" else
                 "reactivated" if previous["status"] == "retired" else "identifier_changed")
        identifier = previous["expected_entity_id"] if event == "retired" else row["identifier"]
        changes.append({
            "id": identity if previous else None, "new_id": identity if not previous else None,
            "asset_id": row["asset_id"], "definition_id": row["definition_id"],
            "asset": assets[row["asset_id"]], "definition": definitions[row["definition_id"]],
            "old": previous["expected_entity_id"] if previous else None, "new": identifier,
            "status": status, "event": event, "cause": cause,
            "revision": previous["revision"] + 1 if previous else 1,
        })
    changed = {row["id"] for row in changes}
    for identity in sorted(retirements - changed):
        row = current[identity]
        if row["status"] == "active":
            definition_id = db.execute("SELECT definition_id FROM expected_entity_identities WHERE id=?", (identity,)).fetchone()[0]
            changes.append({
                "id": identity, "asset_id": row["asset_id"],
                "asset": assets[row["asset_id"]], "definition": definitions[definition_id],
                "old": row["expected_entity_id"], "new": row["expected_entity_id"],
                "status": "retired", "event": "retired", "cause": cause, "revision": row["revision"] + 1,
            })
    return {"changes": changes, "groups": plan_group_impact(db, entity_changes=changes)}


def _receipt(db, command, digest, actor):
    row = db.execute("SELECT * FROM catalogue_activation WHERE id=1").fetchone()
    if row and (row["command"], row["source_digest"], row["activated_by"]) != (command, digest, actor):
        raise ValidationError("This catalogue has already been activated under a different reviewed command.")
    return dict(row) if row else None


def activate_catalogue(path, *, command, digest, actor):
    """Confirm an exhaustive plan and update the namespace and mode in one transaction."""
    try:
        canonical = str(UUID(command)) == command
    except (ValueError, TypeError, AttributeError):
        canonical = False
    if not canonical or not isinstance(actor, str) or not actor.strip():
        raise ValidationError("Activation requires a reviewed command and an identified operator.")
    uri = path.absolute().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=30)) as db:
        _configure(db)
        # Only this connection can rebuild the referenced identity table. Check
        # every foreign key before committing and retain the old data on failure.
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("BEGIN IMMEDIATE")
        try:
            if table_is_activated(db):
                result = _receipt(db, command, digest, actor)
                db.rollback()
                return result
            review, plan = _activation_review(db)
            if _source_digest(review) != digest:
                raise ValidationError("Activation evidence changed. Review the current inventory again.")
            protected = _catalogue_digest(db, _PROTECTED)
            materialize_target(db, plan)
            retirements = {row["id"] for row in review["effects"]["inventory"] if row["retirement_reason"]}
            comparison = _Comparison(db, retirements=retirements).project(db)
            now = datetime.now(UTC).isoformat()
            db.execute("INSERT INTO catalogue_activation VALUES (1,?,?,?,?,?)",
                       (command, review["revision"], digest, actor, now))
            for result in comparison.acceptances:
                db.execute("INSERT INTO catalogue_activation_acceptances VALUES (1,?,?,?)",
                           (result.id, result.disposition, result.reason))
            use_v2_expected_anchors(db)
            updates = _namespace_plan(db, retirements)
            stage_entities(db, updates)
            finish_entities(db, updates, now=now)
            _check_model_schema(db, PREPARED_SCHEMA_VERSION)
            _check_integrity(db)
            if _catalogue_digest(db, _PROTECTED) != protected:
                raise DatabaseError("Preserved catalogue and Home Assistant relationships changed during activation.")
            _verify_target(db)
            result = _receipt(db, command, digest, actor)
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise


def _verify_target(db):
    if db.execute("""SELECT 1
        FROM staged_expected_entities s LEFT JOIN expected_entities e ON e.id=s.id
        WHERE e.id IS NULL OR e.expected_entity_id<>s.identifier OR (e.status='active')<>s.active
        UNION ALL
        SELECT 1 FROM expected_entities e LEFT JOIN staged_expected_entities s ON s.id=e.id
        WHERE e.status='active' AND s.id IS NULL LIMIT 1""").fetchone():
        raise DatabaseError("The activated namespace does not match the reviewed target catalogue.")


def apply_active_target_plan(db, plan):
    """Apply an activated intent edit into the same canonical namespace and association anchors."""
    if not table_is_activated(db):
        raise ValidationError("The v2 catalogue is not active.")
    materialize_target(db, plan)
    updates = _namespace_plan(db, set(), cause="catalogue_intent")
    stage_entities(db, updates)
    finish_entities(db, updates)
    _verify_target(db)
