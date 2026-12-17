"""Preview and record explicit catalogue decisions while legacy remains operational."""

from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
import json
import sqlite3

from .catalogue import ValidationError
from .database import _configure, connect, read_snapshot, verify_migration_preparation
from .intent_consequences import catalogue_consequences
from .migration_review import _source, _source_digest
from .migration_schema import PREPARED_SCHEMA_VERSION
from .staged_catalogue import Integration, ModelIntent, Selection, Survivor, _plan, materialize_target
from .staged_schema import create_staged_catalogue_schema


def _json(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _parse_intent(intent):
    """Decode the complete reviewed decision document without implicit selections."""
    if not isinstance(intent, dict) or set(intent) - {"integrations", "models", "selections", "survivors", "retirements"}:
        raise ValidationError("Supply the Integration register, Model matrix, Asset selections and any transition decisions.")
    try:
        integrations = tuple(Integration(**item) for item in intent.get("integrations", ()))
        models = tuple(ModelIntent(
            item["id"], item["concurrent"], tuple(item["integrations"]), tuple(tuple(cell) for cell in item["cells"]),
        ) for item in intent.get("models", ()))
        selections = tuple(Selection(item["asset"], tuple(item["integrations"])) for item in intent.get("selections", ()))
        survivors = tuple(Survivor(**item) for item in intent.get("survivors", ()))
        retirements = intent.get("retirements", {})
        if not isinstance(retirements, dict) or any(
            not isinstance(key, str) or not isinstance(reason, str) or not reason.strip()
            for key, reason in retirements.items()
        ):
            raise ValidationError("Give a retirement reason for each explicitly reviewed held Expectation UUID.")
        if any(not isinstance(item, str) for row in integrations for item in (row.id, row.code, row.name, row.domain)):
            raise ValueError
        if any(not isinstance(row.id, str) or any(len(cell) != 2 for cell in row.cells) or any(
            not isinstance(value, str) for value in (*row.integrations, *(value for cell in row.cells for value in cell))
        ) for row in models):
            raise ValueError
        if any(not isinstance(value, str) for row in selections for value in (row.asset, *row.integrations)):
            raise ValueError
        if any(not isinstance(value, str) for row in survivors for value in (row.asset, row.definition, row.entity, row.integration)
               or row.reason is not None and (not isinstance(row.reason, str) or not row.reason.strip())):
            raise ValueError
    except (KeyError, AttributeError, TypeError, ValueError):
        raise ValidationError("Review the typed Integration, Model, Asset and survivor fields.") from None
    return integrations, models, selections, survivors, retirements


def _latest(db):
    return db.execute("SELECT * FROM catalogue_migration_reviews ORDER BY revision DESC LIMIT 1").fetchone()


def _review(db, command, reason, intent, *, include_plan=False):
    if db.execute("PRAGMA user_version").fetchone()[0] != PREPARED_SCHEMA_VERSION:
        raise ValidationError("Confirm migration preparation before reviewing catalogue intent.")
    verify_migration_preparation(db)
    source = _source(db)
    del source["tables"]["catalogue_migration_reviews"]
    digest = _source_digest(source)
    integrations, models, selections, survivors, retirements = _parse_intent(intent)
    projection = _plan(db, command, reason, integrations, models, selections, survivors,
                       migration_source=bytes.fromhex(digest))
    current = {item.id: item for item in projection.legacy_expectations}
    held = {identity for identity, item in current.items() if item.disposition == "held"}
    if not retirements.keys() <= held:
        raise ValidationError("Approve retirement only for a currently held legacy expectation.")
    effects = {
        "reason": projection.reason,
        "impacts": [asdict(item) for item in projection.impacts],
        "inventory": [dict(asdict(item), retirement_reason=retirements.get(item.id)) for item in current.values()],
        "outstanding": sorted(held - retirements.keys()),
        "unresolved_assets": list(projection.unresolved_assets),
        "consequences": catalogue_consequences(db, projection, retirements=retirements, migration=True),
        "workbook": {
            "intended_integrations": len(projection.integrations),
            "model_integrations": sum(len(item.integrations) for item in projection.models),
            "definition_integrations": sum(len(item.cells) for item in projection.models),
            "asset_integrations": sum(len(item.integrations) for item in projection.selections),
        },
    }
    latest = _latest(db)
    result = {
        "command": command, "source": digest, "after_revision": latest["revision"] if latest else 0,
        "intent": intent, "effects": effects,
    }
    return (result, projection) if include_plan else result


def preview_migration_intent(path, *, command, reason, intent):
    with read_snapshot(path) as db:
        payload = _review(db, command, reason, intent)
        return payload, _source_digest(payload)


def save_migration_intent(path, *, command, reason, intent, digest, reviewed_by):
    """Re-run the full projection and persist only a current, explicitly confirmed review."""
    with connect(path, write=True, revalidate=False) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != PREPARED_SCHEMA_VERSION:
            raise ValidationError("Confirm migration preparation before saving catalogue intent.")
        previously = db.execute("SELECT * FROM catalogue_migration_reviews WHERE command=?", (command,)).fetchone()
        if previously:
            if (previously["plan_digest"] == digest and previously["reviewed_by"] == reviewed_by
                and previously["intent"] == _json(intent) and json.loads(previously["effects"])["reason"] == reason):
                return previously["revision"]
            raise ValidationError("The reviewed command identity was already used.")
        review = _review(db, command, reason, intent)
        if _source_digest(review) != digest:
            raise ValidationError("The catalogue or review changed. Create a fresh impact preview.")
        revision = review["after_revision"] + 1
        db.execute("INSERT INTO catalogue_migration_reviews VALUES (?,?,?,?,?,?,?,?)", (
            revision, command, datetime.now(UTC).isoformat(), reviewed_by, review["source"], digest,
            _json(intent), _json(review["effects"]),
        ))
        return revision


def latest_migration_intent(path):
    with read_snapshot(path) as db:
        latest = (_latest(db) if db.execute("PRAGMA user_version").fetchone()[0] == PREPARED_SCHEMA_VERSION else None)
        if latest:
            return json.loads(latest["intent"])
        return {"integrations": [], "models": [], "selections": [], "survivors": [], "retirements": {}}


def same_saved_effects(saved, current):
    # A review saved before consequences were added still has its original
    # inventory and source fingerprint. New activation proofs bind the full report.
    return _json(saved) == _json({key: value for key, value in current.items()
                                  if key in saved or key != "consequences"})


def activation_inventory(path):
    """Check the recorded dispositions against current legacy expectations."""
    with read_snapshot(path) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != PREPARED_SCHEMA_VERSION:
            raise ValidationError("Confirm migration preparation before reviewing activation inventory.")
        saved = _latest(db)
        if saved is None:
            raise ValidationError("Save a reviewed catalogue intent before checking activation inventory.")
        effects = json.loads(saved["effects"])
        current = _review(db, saved["command"], effects["reason"], json.loads(saved["intent"]))
        if current["source"] != saved["source_digest"] or not same_saved_effects(effects, current["effects"]):
            raise ValidationError("Catalogue records changed after the intent review. Review the current effects again.")
        source = {row[0] for row in db.execute("SELECT id FROM expected_entities")}
        inventory = effects["inventory"]
        reviewed_ids = {row["id"] for row in inventory}
        if source != reviewed_ids or len(inventory) != len(reviewed_ids):
            raise ValidationError("The reviewed inventory does not account for every retained legacy expectation.")
        counts = dict(mapped=0, retired=0, approved_retirement=0, held=0)
        for row in inventory:
            counts["approved_retirement" if row["retirement_reason"] else row["disposition"]] += 1
        return {"revision": saved["revision"], "inventory": inventory, "counts": counts,
                "consequences": current["effects"]["consequences"]}


@contextmanager
def target_review_snapshot(path):
    """Materialize the selected review in a disposable SQLite snapshot."""
    with read_snapshot(path) as source, closing(sqlite3.connect("", isolation_level=None)) as target:
        source.backup(target)
        _configure(target)
        target.execute("BEGIN")
        schema = target.execute("PRAGMA user_version").fetchone()[0]
        if schema == 10:
            create_staged_catalogue_schema(target)
        elif schema == PREPARED_SCHEMA_VERSION:
            existing = _latest(target)
            if existing:
                intent, effects = json.loads(existing["intent"]), json.loads(existing["effects"])
                review, plan = _review(target, existing["command"], effects["reason"], intent, include_plan=True)
                if review["source"] != existing["source_digest"] or not same_saved_effects(effects, review["effects"]):
                    raise ValidationError("The catalogue changed since the last intent review. Review it again.")
                materialize_target(target, plan)
        yield target
