"""Accept and withdraw exact v2 comparisons without rewriting legacy evidence."""

from dataclasses import asdict, replace
from datetime import UTC, datetime
from uuid import uuid4

from .catalogue import ValidationError
from .database import connect, read_snapshot, table_is_activated
from .migration_review import _source_digest
from .staged_reconciliation_results import AcceptanceDisposition


def result_identity(key):
    return _source_digest(asdict(key))


def _material(result):
    return _source_digest({"kind": result.key.kind, "operands": result.operands, "reason": result.reason})


def _latest(db):
    return {row["result_id"]: row for row in db.execute(
        """SELECT e.* FROM catalogue_acceptance_events e
            JOIN (SELECT result_id,max(revision) AS revision FROM catalogue_acceptance_events GROUP BY result_id) x
            ON x.revision=e.revision ORDER BY e.id"""
    )}


def apply_active_acceptances(db, comparison):
    if not table_is_activated(db):
        return ()
    results = {result_identity(row.key): row for row in comparison.results.values()}
    dispositions = []
    for identity, event in _latest(db).items():
        result = results.get(identity)
        if event["action"] == "withdraw":
            if result and result.disposition == "accepted":
                comparison.results[result.key] = replace(result, disposition="outstanding", acceptance_id=None)
            continue
        current_key = None
        if comparison.capture["epoch"] != event["epoch"]:
            disposition, reason = "epoch_invalidated", "The observation identity epoch changed."
        elif comparison.capture["freshness"] != "current":
            disposition, reason = "suspended", "Comparable observation evidence is temporarily unavailable."
        elif result is None:
            disposition, reason = "resolved", "This comparison is absent from current findings."
        elif _material(result) != event["material_digest"]:
            disposition, reason = "materially_changed", "The current comparison has different material inputs."
        else:
            current_key = result.key
            disposition, reason = "current", "The reviewed comparison remains current."
            comparison.results[result.key] = replace(result, disposition="accepted", acceptance_id=event["id"])
        dispositions.append(AcceptanceDisposition(event["id"], event["comparison"], disposition, reason, current_key))
    return tuple(dispositions)


def _review(db, identity, action):
    if action not in {"accept", "withdraw"} or not table_is_activated(db):
        raise ValidationError("Choose an available v2 acceptance action.")
    from .staged_reconciliation import _Comparison

    projected = _Comparison(db).project(db)
    result = next((item for item in projected.results if result_identity(item.key) == identity), None)
    if result is None or projected.evidence.freshness != "current":
        raise ValidationError("The comparison is unavailable. Refresh or review the current worklist.")
    if action == "accept" and (result.disposition != "outstanding" or result.classification != "discrepancy"):
        raise ValidationError("Choose an outstanding, comparable discrepancy.")
    if action == "withdraw" and result.disposition != "accepted":
        raise ValidationError("The comparison is no longer accepted.")
    before = _latest(db).get(identity)
    return result, _source_digest({
        "finding": identity, "action": action, "material": _material(result),
        "evidence": asdict(projected.evidence), "prior": before["id"] if before else None,
    })


def acceptance_preview(path, identity, action):
    with read_snapshot(path) as db:
        result, digest = _review(db, identity, action)
        return result, {"id": str(uuid4()), "finding": identity, "action": action, "digest": digest}


def confirm_acceptance(path, proof, *, note, actor):
    with connect(path, write=True, revalidate=False) as db:
        existing = db.execute("SELECT * FROM catalogue_acceptance_events WHERE id=?", (proof["id"],)).fetchone()
        if existing:
            if existing["actor"] == actor and existing["result_id"] == proof["finding"] and existing["action"] == proof["action"]:
                return
            raise ValidationError("This comparison command identity has already been used.")
        result, digest = _review(db, proof["finding"], proof["action"])
        if digest != proof["digest"]:
            raise ValidationError("The comparison changed. Review the current worklist again.")
        db.execute("""INSERT INTO catalogue_acceptance_events
            SELECT coalesce(max(revision),0)+1,?,?,?,?,?,?,?,?,? FROM catalogue_acceptance_events""", (
            proof["id"], proof["finding"], result.key.kind, result.key.epoch, _material(result),
            proof["action"], note, actor, datetime.now(UTC).isoformat(),
        ))
