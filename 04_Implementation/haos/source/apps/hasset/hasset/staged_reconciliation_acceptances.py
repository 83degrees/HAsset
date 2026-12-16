"""Read-only disposition of existing acceptances against target comparison evidence."""

from dataclasses import replace
import json

from .reconciliation_acceptances import key_from_row
from .reconciliation_revalidation import _edge_valid
from .reconciliation_schema import DEVICE_KINDS, EDGE_KINDS, MISSING_EDGE_KINDS
from .staged_reconciliation_results import AcceptanceDisposition, Reference


_OBSOLETE = {
    "device_name", "device_model", "device_manufacturer", "device_area", "entity_name",
}
_SUPPORTED = {"entity_id", "device_missing", "entity_missing", *EDGE_KINDS}


def _uuid_operand(operands, position):
    tag, value = operands[position]
    if tag != "uuid" or not isinstance(value, str):
        raise ValueError("Expected a typed immutable endpoint")
    return value


def _endpoints(comparison, row, operands, devices, entities):
    kind = row["kind"]
    if kind in DEVICE_KINDS:
        device = devices[row["device_association_id"]]
        return [device]
    if kind not in EDGE_KINDS:
        entity = entities[row["entity_association_id"]]
        return [entity]
    owner = entities[row["owner_association_id"]]
    if kind in MISSING_EDGE_KINDS:
        member = entities[row["member_association_id"]]
    else:
        member = comparison.entities[_uuid_operand(operands, 2)]
        if member["id"] != row["observed_member_id"]:
            raise ValueError("Observed member differs")
    return [owner, member]


def _name_or_presence(comparison, kind, actual, old):
    device = kind == "device_missing"
    if device:
        target = Reference("asset", actual["asset_id"])
        status = comparison.device_status[actual["id"]][0]
        retired = comparison.snapshot.assets[target.id]["status"] != "active"
    else:
        target = comparison.links[actual["id"]]
        expected = comparison.expected[target]
        status = comparison.entity_status[actual["id"]][0]
        retired = expected.state == "retired"
    if (target.id, actual["id"]) != (_uuid_operand(old, 0), _uuid_operand(old, 1)):
        return "review", "Stored comparison endpoints cannot be mapped exactly."
    if retired:
        return "removed", "The target representation has retired."
    if kind == "entity_id":
        if len(old) != 4 or any(len(value) != 2 or value[0] != "text" for value in old[2:]):
            return "review", "Stored Entity ID operands cannot be mapped exactly."
        if expected.identifier != old[2][1] or actual["entity_id"] != old[3][1]:
            return "removed", "An Entity ID operand changed."
        if expected.identifier == actual["entity_id"]:
            return "removed", "The Entity ID difference is resolved."
    else:
        if old[2:] != [["present"], ["missing"]]:
            return "review", "Stored presence operands cannot be mapped exactly."
        if status == "comparable":
            return "removed", "The linked endpoint is present."
    if status in ("unavailable", "excluded") or kind == "entity_id" and status == "missing":
        return "suspended", "The same comparison is temporarily unavailable."
    if expected := comparison.expected.get(target):
        if expected.state == "held" and kind == "entity_missing":
            return "suspended", "The expectation is held while intent is reviewed."
    return "review", "Current evidence cannot establish an equivalent comparison."


def _membership(db, comparison, row, endpoints, operands):
    for endpoint in endpoints:
        target = comparison.links.get(endpoint["id"])
        if target is not None and comparison.expected[target].state == "retired":
            return "removed", "A membership comparison endpoint retired."
    if _edge_valid(db, row, comparison.capture["epoch"], comparison.snapshot.generation_id, operands):
        return "suspended", "Comparable direct membership evidence is temporarily unavailable."
    return "removed", "Membership was resolved or its evidence scope or operands changed."


def preview_acceptances(db, comparison):
    projected = {row.acceptance_key: row for row in comparison.results.values() if row.acceptance_key}
    devices = {row["association_id"]: row for row in comparison.devices.values() if row["association_id"]}
    entities = {row["association_id"]: row for row in comparison.entities.values() if row["association_id"]}
    report = []
    for row in db.execute("SELECT * FROM reconciliation_acceptances ORDER BY id"):
        kind = row["kind"]
        result = projected.get(key_from_row(row))
        key = None
        try:
            if kind in _OBSOLETE:
                disposition, reason = "obsolete", "Descriptive comparisons are retired from the target."
            elif kind == "entity_device_consistency":
                disposition, reason = "removed", "Association conflicts require review of the confirmed links."
            elif kind not in _SUPPORTED:
                disposition, reason = "review", "Comparison semantics could not be mapped."
            else:
                version, operands = json.loads(row["operands"])
                if version != 1 or not isinstance(operands, list):
                    raise ValueError("Unsupported legacy operands")
                endpoints = _endpoints(comparison, row, operands, devices, entities)
                if any(endpoint["epoch"] != comparison.capture["epoch"] for endpoint in endpoints):
                    disposition, reason = "removed", "The registry identity epoch changed."
                elif result is not None:
                    material = result.operands[:-1] if kind in EDGE_KINDS else result.operands
                    key = result.key
                    if json.loads(json.dumps(material)) == operands:
                        disposition, reason = "retained", "Same typed endpoints, comparison scope and material operands."
                        comparison.results[key] = replace(result, disposition="accepted", acceptance_id=row["id"])
                    else:
                        disposition, reason = "removed", "The comparison's material operands changed."
                elif kind in EDGE_KINDS:
                    disposition, reason = _membership(db, comparison, row, endpoints, operands)
                else:
                    disposition, reason = _name_or_presence(comparison, kind, endpoints[0], operands)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            disposition, reason = "review", "Legacy comparison operands or endpoints could not be mapped exactly."
        report.append(AcceptanceDisposition(row["id"], kind, disposition, reason, key))
    return tuple(report)
