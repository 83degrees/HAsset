"""Derive current reconciliation findings from a single catalogue and observation snapshot."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import json

from .database import DATABASE_PATH, read_snapshot
from .ha_refresh import capture_status
from .ha_registers import reconciliation_observations


@dataclass(frozen=True)
class Finding:
    category: str
    expected_kind: str
    expected_id: str
    expected_label: str
    observed_id: str | None
    observed_label: str | None
    comparison: str
    classification: str
    status: str
    expected_identifier: str | None = None
    observed_identifier: str | None = None
    observed_area: str | None = None
    expected_value: str | None = None
    observed_value: str | None = None
    reason: str | None = None
    kind: str | None = None
    key: tuple[str | None, ...] = (None,) * 6
    operands: tuple = ()
    detail_id: str = ""
    acceptance_id: str | None = None
    acceptance_note: str | None = None
    acceptance_date: str | None = None
    prior_member_evidence: tuple[str, ...] = ()
    evidence: str | None = None

    @property
    def pending_acceptance(self):
        return self.status == "suspended" and self.acceptance_id is not None

    @property
    def identity(self):
        return (
            self.category, self.expected_kind, self.expected_id, self.observed_id or "",
            self.kind or self.comparison, self.detail_id,
        )

    @property
    def canonical(self):
        return json.dumps((1, self.operands), ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    @property
    def acceptance_key(self):
        return (self.kind, *self.key)

    @property
    def action_key(self):
        return json.dumps(self.acceptance_key, separators=(",", ":"))


def _text(value):
    return value if value is not None and value.strip() else None


def _status(expected, observation, capture, *, device=False):
    if expected["status"] != "active":
        return "suspended", "Expected record retired"
    if observation is None:
        return "incomplete", "Unassociated"
    if observation["epoch"] != capture["epoch"]:
        return "suspended", "Previous identity epoch. Reassociation required."
    if capture["generation"] is None:
        return "incomplete", "No successful observation in the active epoch"
    missing = observation["presence"] == "Missing"
    if observation["flag"]:
        return "suspended", "Device excluded" if device else "Entity excluded"
    if observation["integration_included"] == 0:
        return "suspended", "Integration not included"
    if not device and observation["attached_device_excluded"]:
        return "suspended", "Attached device excluded"
    if missing:
        unresolved = (
            observation["integration_included"] is None
            or observation["entry_key"] is not None and observation["entry_id"] is None
        )
        if device:
            unresolved |= observation["parent_device_key"] is not None and observation["parent_device_id"] is None
        else:
            unresolved |= observation["device_key"] is not None and observation["attached_device_excluded"] is None
        if unresolved:
            return "incomplete", "Last-known same-epoch scope could not be resolved"
        return "missing", "Missing in the last successful observation. Scope uses last-known relationships and current flags."
    if observation["scope_reason"] != "In scope":
        return "incomplete", observation["scope_reason"]
    if not device:
        expected_domain = expected["expected_entity_id"].partition(".")[0]
        actual_domain = observation["entity_id"].partition(".")[0]
        if expected_domain != actual_domain:
            return "incompatible", f"Expected domain {expected_domain}; observed domain {actual_domain}"
    return "eligible", None


def _base(category, expected_kind, expected, observation):
    actual_area = None
    if category == "entities" and observation and observation["area_source"] in ("Entity area", "Device area", "Parent area"):
        actual_area = observation["area_display"]
    return Finding(
        category=category,
        expected_kind=expected_kind,
        expected_id=expected["id"],
        expected_label=expected["label"],
        observed_id=observation["id"] if observation else None,
        observed_label=observation["display_name"] if observation else None,
        comparison="Eligibility",
        classification="incomplete",
        status="open",
        expected_identifier=expected["generated_identifier" if expected_kind == "asset" else "expected_entity_id"],
        observed_identifier=observation["identifier"] if observation else None,
        observed_area=actual_area,
    )


def _association_key(observation, *, device):
    link = observation["association_id"]
    return (link, None, None, None, None, None) if device else (None, link, None, None, None, None)


def _eligibility_row(base, observation, outcome, reason, *, device):
    if outcome == "missing":
        return replace(
            base, comparison="Registry presence", classification="discrepancy", reason=reason,
            expected_value="Present", observed_value="Missing",
            kind="device_missing" if device else "entity_missing",
            key=_association_key(observation, device=device),
            operands=(("uuid", base.expected_id), ("uuid", base.observed_id), ("present",), ("missing",)),
        )
    return replace(base, reason=reason, status="suspended" if outcome == "suspended" else "open")


def _description(base, label, kind, expected, observed, key, identities):
    if _text(expected) is None:
        return False, None
    if _text(observed) is None:
        return True, replace(
            base, comparison=label, expected_value=expected, reason="Observed value unavailable",
        )
    if expected == observed:
        return True, None
    return True, replace(
        base, comparison=label, classification="advisory", kind=kind, key=key,
        expected_value=expected, observed_value=observed,
        operands=(*identities, ("text", expected), ("text", observed)),
    )


def _device_findings(asset, observation, capture):
    base = _base("devices", "asset", asset, observation)
    outcome, reason = _status(asset, observation, capture, device=True)
    if outcome != "eligible":
        return [_eligibility_row(base, observation, outcome, reason, device=True)]
    key = _association_key(observation, device=True)
    identities = (("uuid", base.expected_id), ("uuid", base.observed_id))
    fields = [
        ("Name", "device_name", asset["display_name"], _text(observation["name_by_user"]) or observation["name"], identities),
        (
            "Location", "device_area", asset["location"], observation["resolved_area_name"],
            (*identities, ("area", observation["area_source"], observation["resolved_area_key"])),
        ),
    ]
    if not observation["is_child"]:
        fields.extend((
            ("Manufacturer", "device_manufacturer", asset["manufacturer"], observation["manufacturer"],
             (*identities, ("uuid", asset["model_id"]), ("uuid", asset["manufacturer_id"]))),
            ("Model", "device_model", asset["model"], observation["model"], (*identities, ("uuid", asset["model_id"]))),
        ))
    assessments = [
        _description(base, label, kind, expected, actual, key, identity)
        for label, kind, expected, actual, identity in fields
    ]
    rows = [row for _, row in assessments if row is not None]
    if rows:
        return rows
    if any(compared for compared, _ in assessments):
        return [replace(base, comparison="Device comparison", classification="matched", status="matched")]
    return [replace(base, comparison="Device comparison", reason="No applicable expected fields")]


def group_name(observation):
    # A null provenance indicates a capture made before effective names were projected.
    if observation["group_name_source"] is not None:
        return observation["group_effective_name"]
    return _text(observation["name"]) or observation["original_name"]


def _entity_findings(expected, observation, capture, expected_kind):
    base = _base("entities", expected_kind, expected, observation)
    outcome, reason = _status(expected, observation, capture)
    if outcome != "eligible":
        return [_eligibility_row(base, observation, outcome, reason, device=False)]
    key = _association_key(observation, device=False)
    expected_id = expected["expected_entity_id"]
    actual_id = observation["entity_id"]
    identities = (("uuid", base.expected_id), ("uuid", base.observed_id))
    rows = []
    if expected_id != actual_id:
        rows.append(replace(
            base, comparison="Entity ID", classification="discrepancy", kind="entity_id", key=key,
            expected_value=expected_id, observed_value=actual_id,
            operands=(*identities, ("text", expected_id), ("text", actual_id)),
        ))
    if expected_kind == "group":
        _, row = _description(
            base, "Name", "entity_name", expected["label"], group_name(observation),
            key, identities,
        )
        if row is not None:
            source = observation["group_name_source"]
            evidence = source.replace("_", " ").capitalize() if source not in (None, "unavailable") else None
            rows.append(replace(row, evidence=evidence))
    elif observation["device_id"] is not None:
        device_asset = observation["device_asset_id"]
        if device_asset is None:
            rows.append(replace(base, comparison="Device consistency", reason="Attached Device has no Asset association"))
        elif device_asset != expected["asset_id"]:
            rows.append(replace(
                base, comparison="Device consistency", classification="discrepancy",
                kind="entity_device_consistency", key=key,
                expected_value=expected["asset_label"], observed_value=observation["device_asset_name"],
                reason="Attached Device is associated with another Asset",
                operands=(
                    *identities, ("uuid", expected["asset_id"]), ("uuid", observation["device_id"]),
                    ("uuid", observation["device_association_id"]), ("uuid", device_asset),
                ),
            ))
    return rows or [replace(base, comparison="Entity comparison", classification="matched", status="matched")]


class Snapshot:
    """Catalogue, links, observation and claims read inside the caller's transaction."""

    def __init__(self, db):
        self.capture = capture_status(db)
        self.generation_id = self.capture["generation"]["id"] if self.capture["generation"] else None
        self.assets = {row["id"]: row for row in db.execute("""
            SELECT a.*, coalesce(a.display_name, a.generated_identifier) AS label, m.display_name AS model, m.manufacturer_id,
                   f.display_name AS manufacturer
            FROM physical_assets AS a LEFT JOIN models AS m ON m.id=a.model_id
            LEFT JOIN manufacturers AS f ON f.id=m.manufacturer_id
        """)}
        self.expected = {
            "entity": {row["id"]: row for row in db.execute("""
                SELECT e.*, e.expected_entity_id AS label,
                       coalesce(a.display_name,a.generated_identifier) AS asset_label
                FROM expected_entities AS e JOIN physical_assets AS a ON a.id=e.asset_id
            """)},
            "group": {row["id"]: row for row in db.execute("SELECT *, display_name AS label FROM groups")},
        }
        self.devices = defaultdict(list)
        for row in reconciliation_observations(db, "devices"):
            if row["asset_id"] is not None:
                self.devices[row["asset_id"]].append(row)
        self.observed = {row["id"]: row for row in reconciliation_observations(db, "entities")}
        self.entity_links = {
            ("entity", row["expected_uuid"]) if row["expected_uuid"] is not None else ("group", row["group_id"]): row
            for row in self.observed.values() if row["association_id"] is not None
        }
        self.claims = {row["entity_id"]: row for row in db.execute(
            "SELECT * FROM ha_entity_claims WHERE generation_id=? AND epoch=?",
            (self.generation_id, self.capture["epoch"]),
        )}

    def findings(self, db):
        from .reconciliation_membership import membership_findings

        for asset in self.assets.values():
            for observation in self.devices.get(asset["id"], (None,)):
                yield from _device_findings(asset, observation, self.capture)
        for kind, records in self.expected.items():
            for identity, expected in records.items():
                observation = self.entity_links.get((kind, identity))
                yield from _entity_findings(expected, observation, self.capture, kind)
                claim = self.claims.get(expected["expected_entity_id"])
                if expected["status"] != "active" or claim is None:
                    continue
                if observation is not None and claim["observation_id"] == observation["id"]:
                    continue
                holder = self.observed.get(claim["observation_id"])
                yield replace(
                    _base("entities", kind, expected, holder),
                    comparison="Current identifier claim", classification="advisory", status="context",
                    observed_value=claim["entity_id"],
                    reason="Another current holder claims this identifier" if holder else "Source-only claim",
                )
        yield from membership_findings(self, db)


def findings_view(args, path=DATABASE_PATH, *, db=None):
    from .reconciliation_acceptances import accepted_findings

    with read_snapshot(path, db=db) as db:
        snapshot = Snapshot(db)
        rows = list(accepted_findings(db, snapshot))
    category = args.get("category")
    classification = args.get("classification")
    status = args.get("status", "open")
    query = args.get("q", "").strip()[:128].casefold()
    filters = {
        key: args[key] for key in (
            "category", "classification", "status", "q", "sort", "direction", "expected_kind", "expected_id", "observed_id",
        ) if args.get(key)
    }
    facet_rows = [
        row for row in rows
        if (not category or row.category == category)
        and (not args.get("expected_kind") or row.expected_kind == args["expected_kind"])
        and (not args.get("expected_id") or row.expected_id == args["expected_id"])
        and (not args.get("observed_id") or row.observed_id == args["observed_id"])
        and (not query or any(query in value.casefold() for value in (
            row.expected_label, row.observed_label, row.comparison, row.expected_value,
            row.observed_value, row.expected_identifier, row.observed_identifier,
            row.expected_id, row.observed_id, row.reason,
        ) if value))
    ]
    filtered = [
        row for row in facet_rows
        if (not classification or row.classification == classification)
        and (status == "all" or row.status == status)
    ]

    def tally(items):
        return Counter(row.classification if row.status == "open" else row.status
                       for row in items if row.status != "context")

    facets = tally(facet_rows)
    counts = tally(filtered)
    counts["affected"] = len({(row.expected_kind, row.expected_id) for row in filtered if row.status == "open"})
    sort = {"observed": "observed_label", "comparison": "comparison", "expected": "expected_label"}
    field = sort.get(args.get("sort"), "expected_label")
    filtered.sort(key=lambda row: row.identity)
    filtered.sort(key=lambda row: (getattr(row, field) or "").casefold(), reverse=args.get("direction") == "desc")
    size = 30
    pages = max(1, (len(filtered) + size - 1) // size)
    try:
        page = max(1, min(pages, int(args.get("page", 1))))
    except (TypeError, ValueError):
        page = 1
    return {
        "rows": filtered[(page - 1) * size:page * size], "counts": counts, "facets": facets, "page": page,
        "pages": pages, "total": len(filtered), "base_count": len(rows), "capture": snapshot.capture, "filters": filters,
    }
