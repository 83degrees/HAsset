"""Review and atomically create a bounded set of explicit HA associations."""

from collections import defaultdict
from datetime import UTC, datetime
from hashlib import sha256
import json
from uuid import UUID, uuid4

from .catalogue import ValidationError
from .database import connect
from .ha_associations import (
    AssociationPreviewChanged, _existing_links, _lookup_target, _plan, _target_query,
    create_association,
)
from .ha_refresh import capture_status
from .ha_registers import _register, observed

OPERATION = "bulk-association-v1"
MAX_COMMANDS = 100
MAX_RAW_COMMANDS = 200
MAX_PROOF = 48 * 1024
PAGE_SIZE = 50


def uuid_text(value):
    if not isinstance(value, str) or len(value) != 36 or str(UUID(value)) != value:
        raise ValueError("Invalid record identity.")
    return value


def selection(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError("Invalid pair.")
    basis, target, expected, actual = value
    if target not in ("entity", "group", "asset") or basis not in (
        ("manual", "derived") if target == "asset" else ("manual", "exact")
    ):
        raise ValueError("Invalid matching basis.")
    return basis, target, uuid_text(expected), uuid_text(actual)


def canonical(values):
    if len(values) > MAX_RAW_COMMANDS:
        raise ValidationError("Too many submitted pairs. Form a smaller batch.")
    pairs = {}
    for value in values:
        pair = selection(value)
        basis, *key = pair
        key = tuple(key)
        if key not in pairs or basis == ("manual" if key[0] == "asset" else "exact"):
            pairs[key] = pair
    if len(pairs) > MAX_COMMANDS:
        raise ValidationError("Review at most 100 new associations at a time.")
    return [pairs[key] for key in sorted(pairs)]


def _kind(target):
    return "devices" if target == "asset" else "entities"


def _eligible(record):
    return (
        record is not None and record["presence"] == "Present"
        and record["scope_reason"] == "In scope" and not record["unresolved_link"]
    )


def _same_domain(first, second):
    return first.partition(".")[0] == second.partition(".")[0]


def _exact(db, generation, expected, actual):
    if generation is None or expected != actual["identifier"]:
        return False
    claim = db.execute(
        """SELECT c.observation_id, e.id
           FROM ha_entity_claims c
           JOIN ha_entities e ON e.last_generation_id=c.generation_id
                AND e.entity_id=c.entity_id COLLATE BINARY
           WHERE c.generation_id=? AND c.entity_id=? COLLATE BINARY
             AND c.epoch=? AND e.epoch=c.epoch
           LIMIT 2""",
        (generation["id"], expected, generation["epoch"]),
    ).fetchall()
    return len(claim) == 1 and claim[0][0] == claim[0][1] == actual["id"]


def _link_reason(db, target, expected, actual):
    links = _existing_links(db, _kind(target), actual, target, expected)
    if any(link["target_kind"] == target and link["target_id"] == expected
           and link["observation_id"] == actual for link in links):
        return "Already associated"
    return "An endpoint is linked to a different record" if links else None


def _page(db, sql, params, page):
    rows = db.execute(sql + " LIMIT ? OFFSET ?", (*params, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()
    return rows[:PAGE_SIZE], len(rows) > PAGE_SIZE


def exact_page(db, capture, query, page):
    generation = capture["generation"]
    if generation is None:
        return [], False
    rows, more = _page(db, """
        SELECT x.expected_entity_id AS identifier,
               CASE WHEN x.group_id IS NULL THEN 'entity' ELSE 'group' END AS target,
               coalesce(x.asset_entity_id,x.group_id) AS expected, c.observation_id AS actual
        FROM expected_entity_identifiers x
        JOIN ha_entity_claims c ON c.generation_id=? AND c.epoch=?
             AND c.entity_id=x.expected_entity_id COLLATE BINARY
        WHERE instr(casefold(x.expected_entity_id),casefold(?))>0 OR ?=''
        ORDER BY x.expected_entity_id COLLATE BINARY,target,expected,actual
        """, (generation["id"], capture["epoch"], query, query), page)
    results = []
    for row in rows:
        actual = observed(db, "entities", row["actual"])
        expected = _lookup_target(db, row["target"], row["expected"])
        reason = None
        if row["actual"] is None:
            reason = "Source-only claim"
        elif actual is None or not _exact(db, generation, row["identifier"], actual):
            reason = "The current claim is unresolved or ambiguous"
        elif (reason := _link_reason(db, row["target"], expected["id"], actual["id"])):
            pass
        elif expected["status"] != "active":
            reason = "Expected record retired"
        elif not _eligible(actual):
            reason = actual["scope_reason"] if actual["scope_reason"] != "In scope" else "Unresolved relationship"
        pair = ("exact", row["target"], expected["id"], row["actual"])
        results.append(dict(pair=pair, expected=expected, actual=actual, reason=reason))
    return results, more


def manual_page(db, capture, target, side, query, page):
    if capture["generation"] is None:
        return [], False
    kind = _kind(target)
    query_filter = " AND (?='' OR instr(casefold(identifier),casefold(?))>0 OR instr(casefold(name),casefold(?))>0)"
    if side == "expected":
        occupancy = "" if target == "asset" else (
            " AND NOT EXISTS (SELECT 1 FROM ha_entity_associations l WHERE l."
            + ("group_id" if target == "group" else "expected_entity_id") + "=options.id)"
        )
        sql = ("SELECT * FROM (" + _target_query(target) + ") options WHERE status='active'"
               + occupancy + query_filter)
    else:
        sql = (_register(kind) + " SELECT id,identifier,display_name AS name FROM records"
               " WHERE presence='Present' AND scope_reason='In scope' AND NOT unresolved_link"
               " AND association_id IS NULL" + query_filter.replace("casefold(name)", "casefold(display_name)"))
    return _page(db, sql + " ORDER BY identifier COLLATE BINARY,id", (query, query, query), page)


def _consider(db, pair, capture):
    basis, target, expected, actual = pair
    kind = _kind(target)
    row = observed(db, kind, actual)
    if not _eligible(row):
        raise ValidationError("Observed record unavailable: " + (
            row["scope_reason"] if row and row["scope_reason"] != "In scope" else "unresolved relationship or identity"
        ) + ".")
    plan = _plan(db, dict(action="create", kind=kind, target_kind=target,
                         target_id=expected, observation_id=actual), capture=capture)
    exact = kind == "entities" and _exact(db, capture["generation"], plan["impact"]["target"]["identifier"], row)
    if basis == "exact" and not exact:
        raise ValidationError("The exact current Entity ID claim changed.")
    relationship = [row["device_id"], row["device_key"]] if kind == "entities" else [
        row["parent_device_id"], row["parent_device_key"]
    ]
    return dict(pair=pair, plan=plan, actual=row, expected=plan["impact"]["target"],
                relationship=relationship, exact=exact)


def _device_evidence(db, device, selected):
    evidence = []
    for item in selected:
        if item["pair"][1] != "entity":
            continue
        actual, expected = item["actual"], item["expected"]
        if actual["device_id"] == device:
            evidence.append(dict(asset=expected["asset_id"], actual=actual["identifier"],
                                 expected=expected["identifier"], pair=item["pair"][1:],
                                 source="Selected exact" if item["exact"] else "Selected manual",
                                 material=item["plan"]["digest"]))
    for link in db.execute(_register("entities") + """
        SELECT l.id,l.revision,r.id AS actual_id,r.identifier,r.display_name,r.flag_revision,r.integration_id,
               e.id AS expected_id,e.expected_entity_id,e.revision AS expected_revision,e.asset_id
        FROM records r
        JOIN ha_entity_associations l ON l.id=r.association_id
        JOIN expected_entities e ON e.id=l.expected_entity_id
        WHERE r.device_id=? AND r.presence='Present' AND r.scope_reason='In scope'
            AND NOT r.unresolved_link AND e.status='active'
        ORDER BY l.id
        """, (device,)):
        if _same_domain(link["identifier"], link["expected_entity_id"]):
            evidence.append(dict(asset=link["asset_id"], actual=link["identifier"],
                                 expected=link["expected_entity_id"],
                                 pair=("entity", link["expected_id"], link["actual_id"]),
                                 source="Existing link",
                                 material=(link["id"], link["revision"], link["expected_revision"],
                                           link["display_name"], link["flag_revision"], link["integration_id"])))
    owners = {asset: _lookup_target(db, "asset", asset) for asset in {row["asset"] for row in evidence}}
    for row in evidence:
        owner = owners[row["asset"]]
        row["asset_identifier"] = owner["identifier"]
        row["asset_revision"] = owner["revision"]
    return evidence


def inspect_selection(db, values, capture):
    pairs = canonical(values)
    manual_devices = {p[3] for p in pairs if p[:2] == ("manual", "asset")}
    superseded = {p for p in pairs if p[0] == "derived" and p[3] in manual_devices}
    claimed = defaultdict(int)
    for pair in pairs:
        if pair in superseded:
            continue
        _, target, expected, actual = pair
        claimed[(_kind(target), actual)] += 1
        if target != "asset":
            claimed[(target, expected)] += 1

    errors, items, removed = [], [], []
    for pair in pairs:
        basis, target, expected, actual = pair
        try:
            if pair in superseded:
                raise ValidationError("Device suggestion cleared because a manual Device pair was selected.")
            if claimed[(_kind(target), actual)] > 1 or (target != "asset" and claimed[(target, expected)] > 1):
                raise ValidationError("Another selected pair claims this endpoint.")
            items.append(_consider(db, pair, capture))
        except ValidationError as error:
            errors.append((pair, str(error)))
            if basis == "derived":
                removed.append(pair)

    entities = [item for item in items if item["pair"][1] != "asset"]
    devices = {item["actual"]["device_id"] for item in entities
               if item["pair"][1] == "entity" and item["exact"] and item["actual"]["device_id"]}
    devices.update(item["pair"][3] for item in items if item["pair"][1] == "asset")
    evidence = {device: _device_evidence(db, device, entities) for device in sorted(devices)}
    proposals = []
    for device, rows in evidence.items():
        supported = sorted({row["asset"] for row in rows if row["source"] == "Selected exact"})
        for asset in supported:
            pair = ("derived", "asset", asset, device)
            reason = None
            actual, expected = observed(db, "devices", device), _lookup_target(db, "asset", asset)
            if any(row["asset"] != asset for row in rows):
                reason = "Competing Asset ownership"
            elif (reason := _link_reason(db, "asset", asset, device)):
                pass
            elif not _eligible(actual) or expected["status"] != "active":
                reason = "The attached Device or owning Asset is ineligible"
            elif any(p[1] == "asset" and p[3] == device and p[0] == "manual" for p in pairs):
                reason = "A manual Device pair is selected"
            proposals.append(dict(pair=pair, expected=expected, actual=actual, reason=reason, evidence=rows))

    allowed = {item["pair"] for item in proposals if item["reason"] is None}
    retained = []
    for item in items:
        basis, target, expected, actual = item["pair"]
        if basis == "derived" and item["pair"] not in allowed:
            errors.append((item["pair"], "Device selection cleared because its support or eligibility changed."))
            removed.append(item["pair"])
            continue
        if target == "asset":
            item["evidence"] = [row for row in evidence[actual]
                                if row["source"] == "Selected exact" or row["asset"] != expected]
        elif target == "group":
            item["note"] = "A Group-derived Entity does not supply Asset ownership."
        elif item["actual"]["device_id"] is None:
            item["note"] = "The Entity has no resolved attached Device."
        elif not item["exact"]:
            item["note"] = "A non-exact Entity pair does not support a Device suggestion."
        retained.append(item)
    return dict(items=retained, errors=errors, pairs=[pair for pair in pairs if pair not in removed],
                proposals=proposals)


def _row_digest(item):
    material = (item["pair"], item["plan"]["digest"], item["relationship"], item.get("evidence", []))
    return sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def changed_pairs(proof, items):
    reviewed = dict(zip(map(tuple, proof["pairs"]), proof["digests"], strict=True))
    return {item["pair"] for item in items if _row_digest(item) != reviewed.get(item["pair"])}


def build_proof(result, capture):
    generation = capture["generation"]
    if result["errors"] or not result["items"] or generation is None:
        raise ValidationError("Select eligible pairs before reviewing the batch.")
    return dict(operation=OPERATION, pairs=[list(pair) for pair in result["pairs"]], digests=[_row_digest(item) for item in result["items"]],
                ids=[str(uuid4()) for _ in result["items"]], epoch=capture["epoch"],
                generation=generation["id"], captured_at=generation["capture_finished_at"],
                freshness=capture["freshness"])


def validate_proof(proof):
    if not isinstance(proof, dict) or set(proof) != {
        "operation", "pairs", "digests", "ids", "epoch", "generation", "captured_at", "freshness"
    } or proof["operation"] != OPERATION:
        raise ValueError("Invalid operation.")
    pairs, ids = proof["pairs"], proof["ids"]
    if not isinstance(pairs, list) or not 1 <= len(pairs) <= MAX_COMMANDS or not isinstance(ids, list):
        raise ValueError("Invalid batch size.")
    if len(ids) != len(pairs) or [list(pair) for pair in canonical(pairs)] != pairs:
        raise ValueError("Invalid canonical pairs.")
    if len({uuid_text(identifier) for identifier in ids}) != len(ids):
        raise ValueError("Duplicate association identity.")
    uuid_text(proof["generation"])
    if (type(proof["epoch"]) is not int or not 0 < proof["epoch"] < 2**63
            or proof["freshness"] not in ("current", "stale")
            or not isinstance(proof["captured_at"], str) or len(proof["captured_at"]) > 40
            or not isinstance(proof["digests"], list) or len(proof["digests"]) != len(pairs)
            or any(not isinstance(digest, str) or len(digest) != 64
                   or any(c not in "0123456789abcdef" for c in digest) for digest in proof["digests"])):
        raise ValueError("Invalid review evidence.")


def commit_bulk(proof, path):
    validate_proof(proof)
    with connect(path, write=True) as db:
        if any(db.execute("SELECT 1 FROM ha_association_identities WHERE id=?", (identifier,)).fetchone()
               for identifier in proof["ids"]):
            raise AssociationPreviewChanged("This batch was already saved. Check the current links and their history.")
        capture = capture_status(db)
        if capture["epoch"] != proof["epoch"] or capture["generation"] is None:
            raise AssociationPreviewChanged("The Home Assistant identity epoch changed. Review current records.")
        if capture["freshness"] == "stale" and proof["freshness"] != "stale":
            raise AssociationPreviewChanged("The observation is now stale. Review the warning before confirming.")
        result = inspect_selection(db, proof["pairs"], capture)
        if result["errors"] or changed_pairs(proof, result["items"]):
            raise AssociationPreviewChanged("A selected endpoint, link or its evidence changed. Review the batch again.")
        now = datetime.now(UTC).isoformat()
        for item, identifier in zip(result["items"], proof["ids"], strict=True):
            create_association(db, item["plan"], identifier, now)
        devices = sum(item["pair"][1] == "asset" for item in result["items"])
    return len(result["items"]) - devices, devices
