"""Direct membership evidence for reconciliation."""

from collections import defaultdict
from dataclasses import replace

from .reconciliation import _base, _status
from .reconciliation_schema import MISSING_EDGE, MISSING_REPORTED_EDGE, UNEXPECTED_EDGE, UNEXPECTED_REPORTED_EDGE


REPORTED_SCOPE = "HA-reported Entity membership"
_PRODUCER_NAMES = {"hue": "Hue", "zha": "ZHA"}


def reported_evidence(producer, provenance=None):
    label = _PRODUCER_NAMES[producer]
    return f"{label} · {provenance.replace('_', ' ')}" if provenance else label


def membership_findings(snapshot, db):
    membership = defaultdict(list)
    for edge in db.execute("SELECT * FROM group_memberships"):
        membership[edge["owner_group_id"]].append(edge)
    coverage = {
        row["observation_id"]: row for row in db.execute("""
            SELECT g.* FROM ha_group_observations AS g
            JOIN ha_entity_claims AS claim USING (generation_id, epoch, entity_id)
            WHERE g.generation_id=? AND g.epoch=? AND claim.observation_id=g.observation_id
        """, (snapshot.generation_id, snapshot.capture["epoch"]))
    }
    members = defaultdict(list)
    for edge in db.execute("""
        SELECT m.* FROM ha_group_members AS m JOIN ha_group_observations AS g ON g.id=m.group_id
        WHERE g.generation_id=? AND m.epoch=?
    """, (snapshot.generation_id, snapshot.capture["epoch"])):
        members[edge["group_id"]].append(edge)
    for identity, group in snapshot.expected["group"].items():
        owner = snapshot.entity_links.get(("group", identity))
        base = replace(_base("membership", "group", group, owner), comparison="Direct membership")
        outcome, reason = _status(group, owner, snapshot.capture)
        observation = coverage.get(owner["id"]) if owner is not None else None
        producer = observation["producer"] if observation is not None else None
        if producer is not None:
            base = replace(base, comparison=REPORTED_SCOPE, evidence=reported_evidence(producer, observation["provenance"]))
        if outcome != "eligible":
            yield replace(base, status="suspended" if outcome == "suspended" else "context", reason=reason)
            continue
        if observation is None or observation["coverage"] not in {"direct", "reported"}:
            reason = (
                "Only expanded membership is available" if observation and observation["coverage"] == "expanded"
                else f"{base.comparison} evidence unavailable"
            )
            yield replace(base, reason=reason)
            continue
        yield from _compare(snapshot, base, owner, membership[identity], members[observation["id"]], producer)


def _resolve(snapshot, actual_edges):
    resolved, unresolved = {}, {}
    for edge in actual_edges:
        name = edge["member_entity_id"]
        claim = snapshot.claims.get(name)
        actual = snapshot.observed.get(claim["observation_id"]) if claim else None
        if (
            actual is not None and actual["presence"] == "Present" and actual["entity_id"] == name
            and edge["member_observation_id"] in (None, actual["id"])
        ):
            resolved[actual["id"]] = actual
        else:
            unresolved[name] = (
                "Source-only member" if claim and claim["observation_id"] is None and edge["member_observation_id"] is None
                else "Member identity could not be resolved"
            )
    return resolved, unresolved


def _compare(snapshot, base, owner, edges, actual_edges, producer):
    reported = producer is not None
    scope = (("membership_scope", "ha_reported_entity"), ("producer", producer)) if reported else ()
    expected_comparison = REPORTED_SCOPE if reported else "Expected direct member"
    actual_comparison = REPORTED_SCOPE if reported else "Observed direct member"
    resolved, unresolved = _resolve(snapshot, actual_edges)
    if not edges and not actual_edges:
        reason = "Both comparable member lists are empty" if reported else "Both direct member lists are empty"
        yield replace(base, classification="matched", status="matched", reason=reason)
        return
    retained = set()
    used_evidence = set()
    ambiguous = False
    for edge in edges:
        kind = "entity" if edge["member_type"] == "asset_entity" else "group"
        identity = edge["asset_entity_id"] if kind == "entity" else edge["member_group_id"]
        expected = snapshot.expected[kind][identity]
        actual = snapshot.entity_links.get((kind, identity))
        outcome, reason = _status(expected, actual, snapshot.capture)
        actual_id = actual["id"] if actual else None
        result = replace(
            base, comparison=expected_comparison, detail_id=edge["id"], expected_value=expected["label"],
            observed_id=actual_id, observed_label=actual["display_name"] if actual else None,
            observed_identifier=actual["identifier"] if actual else None,
            observed_value=actual["identifier"] if actual else None,
        )
        if actual_id is not None:
            retained.add(actual_id)
        if outcome == "suspended":
            # A retained link rules out other current UUIDs only in the active epoch.
            ambiguous |= actual is None or actual["epoch"] != snapshot.capture["epoch"]
            yield replace(result, status="suspended", reason=reason)
            continue
        if outcome not in ("eligible", "missing"):
            ambiguous = True
            yield replace(result, reason=reason)
            continue
        if outcome == "eligible" and actual_id in resolved:
            yield replace(result, classification="matched", status="matched")
            continue
        uncertain = set(unresolved) if outcome == "missing" else {actual["entity_id"]} & unresolved.keys()
        if uncertain:
            used_evidence.update(uncertain)
            ambiguous = True
            yield replace(result, reason="A captured member could not be ruled out")
            continue
        yield replace(
            result, classification="discrepancy",
            reason="Missing from HA-reported membership" if reported else "Expected direct member is missing",
            observed_value="Absent",
            kind=MISSING_REPORTED_EDGE if reported else MISSING_EDGE,
            key=(None, None, owner["association_id"], edge["id"], actual["association_id"], None),
            operands=(("uuid", identity), ("uuid", actual_id), ("present",), ("absent",), *scope),
        )

    for identity, actual in resolved.items():
        if identity in retained:
            continue
        observed_link = actual["association_id"]
        result = replace(
            base, comparison=actual_comparison, detail_id=identity, expected_value="Absent",
            observed_id=identity, observed_label=actual["display_name"],
            observed_identifier=actual["entity_id"], observed_value=actual["entity_id"],
        )
        if actual["flag"] or actual["integration_included"] == 0 or actual["attached_device_excluded"]:
            yield replace(result, status="suspended", reason="Observed member excluded")
            continue
        expected_kind = "group" if actual["group_id"] is not None else "entity"
        expected_id = actual["group_id"] if expected_kind == "group" else actual["expected_uuid"]
        if actual["scope_reason"] != "In scope":
            yield replace(result, reason=actual["scope_reason"])
            continue
        if observed_link is not None:
            linked_record = snapshot.expected[expected_kind][expected_id]
            if linked_record["expected_entity_id"].partition(".")[0] != actual["entity_id"].partition(".")[0]:
                yield replace(result, reason="Observed member has an incompatible association")
                continue
        elif ambiguous:
            yield replace(result, reason="An unresolved expected member could account for this observation")
            continue
        yield replace(
            result, classification="discrepancy",
            reason="Unexpected in HA-reported membership" if reported else "Unexpected direct member",
            kind=UNEXPECTED_REPORTED_EDGE if reported else UNEXPECTED_EDGE,
            key=(None, None, owner["association_id"], None, None, identity),
            operands=(("absent",), ("present",), ("uuid", identity),
                      ("uuid", observed_link) if observed_link else ("no_association",), *scope),
        )

    for name in unresolved.keys() - used_evidence:
        yield replace(
            base, comparison=actual_comparison, detail_id=name, observed_id=None, observed_label=None,
            observed_identifier=name, observed_value=name, reason=unresolved[name],
        )
