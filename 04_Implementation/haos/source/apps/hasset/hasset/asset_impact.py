"""Physical asset pass of the identifier impact planner."""

from datetime import UTC, datetime
import hashlib
import json
import re
from uuid import uuid4

from .catalogue_audit import asset_identifier
from .catalogue import ValidationError
from .database import _check_integrity
from .entity_impact import finish_entities, plan_entities, stage_entities, verify_entities


def _blocking_impact(result):
    if isinstance(result, dict):
        return {key: _blocking_impact(value) for key, value in result.items() if key != "observation_evidence"}
    if isinstance(result, (list, tuple)):
        return [_blocking_impact(value) for value in result]
    return result


def snapshot_digest(command, result):
    payload = json.dumps(
        {"command": command, "result": _blocking_impact(result)},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def plan_assets(db, models=(), *, suffix=None, action=None, creates=()):
    """Evaluate against the final model, allocation and format values."""
    candidates = {row["id"]: row for row in models}
    formats = {
        row["device_class_id"]: dict(row)
        for row in db.execute(
            "SELECT * FROM device_class_asset_sequence_formats ORDER BY device_class_id"
        )
    }
    changes, dependencies, holders = [], [], {}
    rows = [
        dict(row) for row in db.execute(
            """SELECT a.id, a.model_id, a.sequence, a.generated_identifier, a.status,
                      a.revision, a.display_name, m.device_class_id, m.revision AS model_revision,
                      m.generated_identifier AS model_identifier
               FROM physical_assets a JOIN models m ON m.id=a.model_id ORDER BY a.id"""
        )
    ]
    created = {row["id"]: row for row in creates}
    if action and action["event"] == "created":
        created[action["row"]["id"]] = action["row"]
    rows.extend(created.values())
    for row in rows:
        explicit = action and action["row"]["id"] == row["id"]
        target = action["row"] if explicit else row
        model = candidates.get(target["model_id"])
        class_id = model.get("device_class_id", target["device_class_id"]) if model else target["device_class_id"]
        affected = explicit or row["id"] in created or model is not None or (
            suffix and suffix["device_class_id"] == class_id
        )
        current_format = formats.get(class_id)
        result_format = suffix if suffix and suffix["device_class_id"] == class_id else current_format
        identifier = row["generated_identifier"]
        if affected and target["status"] == "active":
            if not result_format or result_format.get("remove"):
                raise ValidationError(
                    f"Configure a sequence suffix for the device class of model {target['model_identifier']}.",
                    "model_id",
                )
            base = model["new"] if model else target["model_identifier"]
            digits = str(target["sequence"]).zfill(result_format["minimum_width"])
            identifier = base + result_format["separator"] + digits
            if len(identifier) > 255 or not re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)*", identifier):
                raise ValidationError(f"Model {base} and sequence {target['sequence']} do not produce a valid asset identifier of at most 255 characters.")
        if affected:
            changes.append({
                "id": row["id"], "old": row["generated_identifier"], "new": identifier,
                "status": target["status"], "name": row["display_name"],
                "revision": row["revision"],
            })
            dependencies.append([row, target, current_format])
        holders.setdefault(identifier, []).append((row["id"], row["display_name"], target["status"]))
    for identifier, claimants in holders.items():
        if len(claimants) > 1:
            labels = ", ".join(
                f"{name} ({state}, {asset_id})" if name else f"{asset_id} ({state})"
                for asset_id, name, state in claimants
            )
            raise ValidationError(f"Asset identifier {identifier} is claimed by {labels}. Resolve the collision before saving.")
    causes = {
        "created": "asset_registration", "retired": "asset_retirement",
        "reactivated": "asset_reactivation", "model_reassigned": "asset_reassignment",
        "deleted": "asset_deletion",
    }
    final_assets = [
        dict(target, generated_identifier=change["new"])
        for change, (_, target, _) in zip(changes, dependencies, strict=True)
    ]
    entities = plan_entities(
        db, final_assets, affected_models=candidates,
        cause=causes.get(action["event"], "identifier_impact") if action else
        "asset_registration" if created else "identifier_impact",
    )
    return {"changes": changes, "dependencies": dependencies, "entities": entities}


def stage_assets(db, plan):
    for row in plan["changes"]:
        if row["old"] is not None and row["old"] != row["new"]:
            db.execute(
                "UPDATE physical_assets SET generated_identifier=? WHERE id=?",
                (f"__hasset_rekey__asset_{uuid4().hex}_{row['id']}", row["id"]),
            )

    stage_entities(db, plan["entities"])


def record_identifier(db, row, revision, now):
    if row["old"] != row["new"]:
        asset_identifier(db, row["id"], revision, row["old"], now)


def finish_asset_impact(db, plan, *, entity_id_for=None):
    now = datetime.now(UTC).isoformat()
    for row in plan["changes"]:
        if row["old"] != row["new"]:
            db.execute(
                """UPDATE physical_assets SET generated_identifier=?, revision=revision+1
                   WHERE id=?""", (row["new"], row["id"]),
            )
            record_identifier(db, row, row["revision"] + 1, now)
    if "entities" in plan:
        finish_entities(db, plan["entities"], now=now, entity_id_for=entity_id_for)
    verify_impact(db)


def verify_impact(db):
    for table in ("models", "physical_assets"):
        if db.execute(
            f"SELECT 1 FROM {table} WHERE generated_identifier GLOB '__hasset_rekey__*'"
        ).fetchone():
            raise ValidationError("The identifier update did not complete safely.")
    verify_entities(db)
    _check_integrity(db)
