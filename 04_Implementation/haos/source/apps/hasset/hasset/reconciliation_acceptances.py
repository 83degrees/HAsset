"""Signed-action inputs and transaction-bound current acceptances."""

from dataclasses import replace
from datetime import UTC, datetime
import json
from uuid import uuid4

from .database import DATABASE_PATH, connect
from .reconciliation import Snapshot, _base
from .reconciliation_membership import reported_evidence
from .reconciliation_schema import (
    DEVICE_KINDS, EDGE_KINDS, ENTITY_KINDS, MISSING_EDGE, MISSING_EDGE_KINDS, MISSING_REPORTED_EDGE,
    REPORTED_EDGE_KINDS, UNEXPECTED_EDGE, UNEXPECTED_EDGE_KINDS, UNEXPECTED_REPORTED_EDGE,
)

KEY_COLUMNS = (
    "kind", "device_association_id", "entity_association_id", "owner_association_id",
    "membership_id", "member_association_id", "observed_member_id",
)
_KEY_WHERE = " AND ".join(f"{column} IS ?" for column in KEY_COLUMNS)
_KEY_NAMES = ",".join(KEY_COLUMNS)
_KEY_PARAMS = ",".join("?" for _ in KEY_COLUMNS)
_MAX_NOTE = 2000
_DESCRIPTIVE_FIELDS = {
    "device_name": "Name", "device_manufacturer": "Manufacturer", "device_model": "Model",
    "device_area": "Location", "entity_name": "Name",
}


class FindingChanged(Exception):
    """Require review of the current evidence before applying a mutation."""


def key_from_row(row):
    return tuple(row[column] for column in KEY_COLUMNS)


def _stored(db, key):
    return db.execute(f"SELECT * FROM reconciliation_acceptances WHERE {_KEY_WHERE}", key).fetchone()


def _valid_key(key):
    if not isinstance(key, (list, tuple)) or len(key) != len(KEY_COLUMNS):
        return False
    if key[0] not in (*DEVICE_KINDS, *ENTITY_KINDS, *EDGE_KINDS):
        return False
    return all(value is None or isinstance(value, str) and len(value) == 36 for value in key[1:])


def mark_accepted(finding, acceptance, *, pending=False):
    return replace(
        finding, status="suspended" if pending else "accepted", acceptance_id=acceptance["id"],
        acceptance_note=acceptance["note"], acceptance_date=acceptance["accepted_at"],
    )


def _prior_values(kind, operands):
    if kind in _DESCRIPTIVE_FIELDS:
        return _DESCRIPTIVE_FIELDS[kind], "advisory", operands[-2][1], operands[-1][1]
    if kind == "entity_id":
        return "Entity ID", "discrepancy", operands[-2][1], operands[-1][1]
    if kind == "entity_device_consistency":
        return "Device consistency", "discrepancy", f"Asset UUID {operands[2][1]}", f"Asset UUID {operands[5][1]}"
    if kind == MISSING_EDGE:
        return "Missing direct member", "discrepancy", "Present", "Absent"
    if kind == UNEXPECTED_EDGE:
        return "Unexpected direct member", "discrepancy", "Absent", "Present"
    if kind == MISSING_REPORTED_EDGE:
        return "Missing from HA-reported membership", "discrepancy", "Present", "Absent"
    if kind == UNEXPECTED_REPORTED_EDGE:
        return "Unexpected in HA-reported membership", "discrepancy", "Absent", "Present"
    return "Registry presence", "discrepancy", "Present", "Missing"


def _pending(snapshot, acceptance):
    key = key_from_row(acceptance)
    kind, device_link, entity_link, owner_link, membership_id, _, observed_member_id = key
    if device_link:
        for identity, observations in snapshot.devices.items():
            for observed in observations:
                if observed["association_id"] == device_link:
                    base = _base("devices", "asset", snapshot.assets[identity], observed)
                    break
            else:
                continue
            break
        else:
            return None
    else:
        association = entity_link or owner_link
        for (expected_kind, identity), observed in snapshot.entity_links.items():
            if observed["association_id"] == association:
                category = "entities" if entity_link else "membership"
                base = _base(category, expected_kind, snapshot.expected[expected_kind][identity], observed)
                break
        else:
            return None
    operands = tuple(json.loads(acceptance["operands"])[1])
    comparison, classification, expected_value, observed_value = _prior_values(kind, operands)
    evidence = ()
    if kind in MISSING_EDGE_KINDS:
        expected_member_id, observed_member_id = operands[0][1], operands[1][1]
        member = snapshot.observed.get(observed_member_id)
        evidence = (f"Expected member UUID {expected_member_id}", f"HA Entity UUID {observed_member_id}")
    elif kind in UNEXPECTED_EDGE_KINDS:
        member = snapshot.observed.get(observed_member_id)
        evidence = (f"HA Entity UUID {observed_member_id}",)
    if kind in EDGE_KINDS:
        base = replace(
            base, observed_id=observed_member_id if member is not None else None,
            observed_label=member["display_name"] if member is not None else None,
            observed_identifier=member["entity_id"] if member is not None else None,
        )
    return mark_accepted(replace(
        base, comparison=comparison, classification=classification, kind=kind, key=key[1:],
        expected_value=expected_value, observed_value=observed_value, operands=operands,
        detail_id=membership_id or observed_member_id or acceptance["id"],
        reason="Pending reassessment", prior_member_evidence=evidence,
        evidence=reported_evidence(operands[-1][1]) if kind in REPORTED_EDGE_KINDS else None,
    ), acceptance, pending=True)


def accepted_findings(db, snapshot):
    acceptances = {key_from_row(row): row for row in db.execute("SELECT * FROM reconciliation_acceptances")}
    for finding in snapshot.findings(db):
        acceptance = acceptances.get(finding.acceptance_key)
        if acceptance is not None and acceptance["operands"] == finding.canonical:
            yield mark_accepted(finding, acceptances.pop(finding.acceptance_key))
        else:
            yield finding
    for acceptance in acceptances.values():
        pending = _pending(snapshot, acceptance)
        if pending is not None:
            yield pending


def action_preview(action, key, path=DATABASE_PATH):
    if action not in ("accept", "withdraw") or not _valid_key(key):
        raise FindingChanged("The finding could not be identified.")
    key = tuple(key)
    with connect(path) as db:
        db.execute("BEGIN")
        snapshot = Snapshot(db)
        if action == "accept":
            row = next((row for row in snapshot.findings(db) if row.acceptance_key == key), None)
            if row is None or _stored(db, key) is not None:
                raise FindingChanged("This difference is no longer available to accept.")
            immutable = None
            canonical = row.canonical
        else:
            acceptance = _stored(db, key)
            if acceptance is None:
                raise FindingChanged("This acceptance is no longer current.")
            current = next((row for row in snapshot.findings(db) if row.acceptance_key == key), None)
            canonical = acceptance["operands"]
            row = mark_accepted(current, acceptance) if current and current.canonical == canonical else _pending(snapshot, acceptance)
            if row is None:
                raise FindingChanged("This acceptance is no longer current.")
            immutable = acceptance["id"]
        return row, {
            "action": action, "key": key, "canonical": canonical.decode("utf-8"),
            "acceptance_id": immutable, "stale": snapshot.capture["freshness"] == "stale",
        }


def commit_action(proof, *, note=None, confirm_stale=False, path=DATABASE_PATH):
    action, key = proof["action"], proof["key"]
    if action not in ("accept", "withdraw") or not _valid_key(key):
        raise FindingChanged("The finding could not be identified.")
    if action == "accept" and note is not None and (len(note) > _MAX_NOTE or "\x00" in note):
        raise FindingChanged("Use a plain-text note of at most 2000 characters.")
    with connect(path, write=True) as db:
        acceptance = _stored(db, key)
        canonical = proof["canonical"].encode("utf-8")
        if action == "withdraw":
            if acceptance is None:
                return False
            if acceptance["id"] != proof["acceptance_id"] or acceptance["operands"] != canonical:
                raise FindingChanged("The acceptance changed. Review the current acceptance before withdrawing it.")
            db.execute("DELETE FROM reconciliation_acceptances WHERE id=?", (acceptance["id"],))
            return True
        snapshot = Snapshot(db)
        current = next((row for row in snapshot.findings(db) if row.acceptance_key == tuple(key)), None)
        if current is None or current.canonical != canonical:
            raise FindingChanged("The evidence changed. Review the current finding.")
        if snapshot.capture["freshness"] == "stale" and not proof["stale"]:
            raise FindingChanged("The observation is now stale. Review the warning before accepting.")
        if proof["stale"] and not confirm_stale:
            raise FindingChanged("Confirm that you reviewed the stale observation warning.")
        if acceptance is not None:
            if acceptance["operands"] != canonical:
                raise FindingChanged("The acceptance changed. Review the current finding.")
            return False
        db.execute(
            f"INSERT INTO reconciliation_acceptances(id,{_KEY_NAMES},operands,accepted_at,note) "
            f"VALUES (?,{_KEY_PARAMS},?,?,?)",
            (str(uuid4()), *key, canonical, datetime.now(UTC).isoformat(), note or None),
        )
        return True
