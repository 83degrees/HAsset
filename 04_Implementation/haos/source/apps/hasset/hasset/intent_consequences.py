"""Named, reproducible consequences of a reviewed target projection."""

from collections import defaultdict
from dataclasses import asdict
import json

from .reconciliation import Snapshot
from .reconciliation_acceptances import accepted_findings
from .staged_reconciliation import _Comparison
from .staged_reconciliation_results import Reference


def catalogue_consequences(db, plan, *, retirements=(), migration=False):
    current = _Comparison(db)
    previous = current.project(db)
    target = _Comparison(db, intent_plan=plan, retirements=retirements)
    projected = target.project(db)
    ids = {change.after.id for change in plan.impacts} | set(retirements)
    assets = {change.after.asset for change in plan.impacts}
    assets.update(row.asset for row in plan.legacy_expectations if row.id in retirements)
    assets.update(key for key in current.selections.keys() | target.selections.keys()
                  if current.selections.get(key, set()) != target.selections.get(key, set()))

    links = []
    link_ids = set()
    for kind, records, statuses in (
        ("Device", target.devices, target.device_status), ("Entity", target.entities, target.entity_status),
    ):
        for row in records.values():
            observed = row["association_id"]
            key = row["asset_id"] if kind == "Device" else row["expected_uuid"]
            if not observed or (key not in assets if kind == "Device" else key not in ids):
                continue
            link_ids.add(observed)
            expected = target.expected.get(Reference("expected_entity", key)) if kind == "Entity" else None
            state, reason = statuses[row["id"]]
            links.append({
                "id": observed, "kind": kind, "name": row["display_name"], "identifier": row["identifier"],
                "observed_uuid": row["id"], "target_uuid": key, "current": row["expected_identifier"],
                "proposed": expected.identifier if expected else row["expected_identifier"],
                "target_state": expected.state if expected else "unchanged",
                "state": state, "reason": reason, "domain": row["integration_key"], "entry": row["entry_key"],
            })

    memberships = []
    for row in db.execute("""SELECT m.id,m.asset_entity_id,g.display_name,g.expected_entity_id,g.status
                             FROM group_memberships m JOIN groups g ON g.id=m.owner_group_id
                             WHERE m.asset_entity_id IS NOT NULL ORDER BY g.expected_entity_id,m.id"""):
        identity = row["asset_entity_id"]
        if identity in ids:
            before = current.snapshot.expected["entity"].get(identity)
            # The comparison overlays the target state onto its own snapshot. Use
            # the committed row for the current member identifier.
            original = db.execute("SELECT expected_entity_id,status FROM expected_entities WHERE id=?", (identity,)).fetchone()
            after = target.expected[Reference("expected_entity", identity)]
            memberships.append({
                "id": row["id"], "group": row["display_name"], "group_identifier": row["expected_entity_id"],
                "target_uuid": identity, "current": original[0] if original else before["expected_entity_id"],
                "proposed": after.identifier,
                "state": "Retained" if row["status"] == after.state == "active" else "Suspended",
            })

    prior = {item.id: item for item in previous.acceptances}
    prior_findings = {item.key: item for item in previous.results}
    findings = {item.key: item for item in projected.results}
    membership_ids = {row["id"] for row in memberships}
    legacy = {row["id"]: row for row in db.execute("SELECT * FROM reconciliation_acceptances")}
    legacy_status = {item.acceptance_id: item.status for item in accepted_findings(db, Snapshot(db))
                     if item.acceptance_id} if migration and legacy else {}
    acceptances = []
    for item in projected.acceptances:
        row = legacy.get(item.id)
        related = row and (row["membership_id"] in membership_ids or any(row[key] in link_ids for key in (
            "entity_association_id", "device_association_id", "owner_association_id", "member_association_id",
        )))
        if not (migration or related or item != prior.get(item.id)):
            continue
        finding = findings.get(item.result)
        before_finding = prior_findings.get(prior[item.id].result) if item.id in prior else None
        try:
            material = json.loads(row["operands"])[1] if row else before_finding.operands if before_finding else None
        except (ValueError, TypeError, IndexError, KeyError):
            material = None
        acceptances.append({
            **asdict(item), "current": legacy_status.get(item.id, "Recorded") if migration else prior[item.id].disposition,
            "material": material, "proposed_material": finding.operands if finding else None,
            "scope": finding.key.scope if finding else None,
            "epoch": projected.evidence.epoch, "generation": projected.evidence.generation,
        })

    affected = defaultdict(list)
    representations = [asdict(item) for item in plan.impacts]
    represented = {item["after"]["id"] for item in representations}
    for row in plan.legacy_expectations:
        if row.id in retirements and row.id not in represented:
            state = dict(id=row.id, asset=row.asset, definition=row.definition, identifier=row.identifier,
                         active=True, integration=None)
            representations.append({"before": state, "after": dict(state, active=False)})
    for item in representations:
        item["retirement_reason"] = retirements.get(item["after"]["id"]) if retirements else None
        affected[item["after"]["asset"]].append(item)
    labels = dict(db.execute("SELECT id,generated_identifier FROM physical_assets"))
    definitions = dict(db.execute("SELECT id,name FROM expected_entity_definitions"))
    integrations = {row.id: row.name for row in plan.integrations}
    integrations.update({row[0]: row[1] for row in db.execute("SELECT id,name FROM staged_integrations")
                         if row[0] not in integrations})
    return {
        "assets": [{"label": labels[key], "representations": affected[key],
                    "current": [integrations.get(item, item) for item in sorted(current.selections.get(key, ()))],
                    "proposed": [integrations.get(item, item) for item in sorted(target.selections.get(key, ()))]}
                   for key in sorted(assets, key=labels.get)],
        "definitions": definitions, "integrations": integrations,
        "links": sorted(links, key=lambda row: (row["kind"], row["identifier"], row["id"])),
        "memberships": memberships, "acceptances": acceptances,
        "representations": len(representations),
    }
