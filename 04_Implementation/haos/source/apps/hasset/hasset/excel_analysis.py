
"""Export a read-only workbook from one catalogue and observation snapshot."""

from collections import Counter
from datetime import UTC, datetime
import json
from operator import itemgetter

from .database import connect, table_is_activated
from .excel_catalogue_export import catalogue_rows
from .excel_format import CATALOGUE_HEADERS, WorkbookError
from .excel_workbooks import write_workbook
from .ha_registers import export_observations
from .reconciliation import Snapshot, _status
from .reconciliation_acceptances import accepted_findings
from .reconciliation_membership import _resolve


_EXPECTED = (
    ("Expected Assets", ("UUID", "Model UUID", "Sequence", "Identifier", "Display Name",
                         "Serial Number", "Location", "Notes", "Status"), """
        SELECT id, model_id, sequence, generated_identifier, display_name, serial_number, location, notes, status
        FROM physical_assets ORDER BY generated_identifier, id
    """),
    ("Expected Entities", ("Owner Type", "Entity UUID or Group UUID", "Asset UUID", "Definition UUID",
                           "Domain", "Entity ID", "Expected Name", "Status"), """
        SELECT 'Entity', e.id, i.asset_id, i.definition_id,
               substr(e.expected_entity_id, 1, instr(e.expected_entity_id,'.')-1),
               e.expected_entity_id, d.name, e.status
        FROM expected_entities AS e
        JOIN expected_entity_identities AS i ON i.id=e.id
        JOIN expected_entity_definitions AS d ON d.id=i.definition_id
        UNION ALL
        SELECT 'Group', g.id, NULL, NULL, dom.code, g.expected_entity_id, g.display_name, g.status
        FROM groups AS g JOIN domains AS dom ON dom.id=g.domain_id ORDER BY 1, 6, 2
    """),
    ("Expected Groups", ("Group UUID", "Class", "Controller", "Domain", "Technical ID", "Group Identifier",
                         "Entity ID", "Display Name", "Description", "Status"), """
        SELECT g.id, c.code, r.code, d.code, g.technical_id, g.group_identifier, g.expected_entity_id,
               g.display_name, g.description, g.status
        FROM groups AS g JOIN group_classes AS c ON c.id=g.group_class_id
        JOIN controllers AS r ON r.id=g.controller_id JOIN domains AS d ON d.id=g.domain_id
        ORDER BY g.group_identifier, g.id
    """),
    ("Expected Group Members", ("Edge UUID", "Group UUID", "Member Type", "Member UUID", "Member Entity ID",
                               "Active"), """
        SELECT m.id, m.owner_group_id, CASE m.member_type WHEN 'group' THEN 'Group' ELSE 'Entity' END,
               coalesce(m.member_group_id, m.asset_entity_id),
               coalesce(g.expected_entity_id, e.expected_entity_id),
               CASE WHEN owner.status='active' AND coalesce(g.status,e.status)='active'
                    THEN 'Yes' ELSE 'No' END
        FROM group_memberships AS m JOIN groups AS owner ON owner.id=m.owner_group_id
        LEFT JOIN groups AS g ON g.id=m.member_group_id
        LEFT JOIN expected_entities AS e ON e.id=m.asset_entity_id ORDER BY 2, 3, 4, 1
    """),
)

_OBSERVED_HEADINGS = {
    "Observed Integrations": ("Epoch", "Last Seen Generation", "Integration Record ID", "Domain",
                              "Display Name", "Name Available", "Presence", "Configured Inclusion", "Scope"),
    "Observed Devices": ("Epoch", "Generation", "Device Record ID", "Integration Record ID", "Name",
                         "Manufacturer", "Model", "Area", "Presence", "Scope", "Coverage"),
    "Observed Entities": ("Epoch", "Generation", "Entity Record ID", "Entity ID", "Name", "Integration Record ID",
                          "Device Record ID", "Area", "Disabled Status", "Presence", "Scope", "Coverage"),
    "Observed Areas": ("Epoch", "Generation", "Area Record ID", "Name", "Presence", "Scope", "Coverage"),
    "Observed Groups": ("Epoch", "Generation", "Group Observation ID", "Group Entity Record ID",
                        "Group Entity ID", "Provenance", "Coverage", "Presence", "Scope"),
    "Observed Group Members": ("Epoch", "Generation", "Group Observation ID", "Observed Member Entity ID",
                               "Member Resolution", "Member Entity Record ID", "Coverage"),
}
_ASSOCIATION_HEADINGS = (
    "Association UUID", "Association Type", "Expected Owner Type", "Expected Owner UUID",
    "Observed Record ID", "Epoch", "Status",
)
_FINDING_HEADINGS = (
    "Finding Type", "Classification", "Expected Owner Type", "Expected Owner UUID", "Observed Type",
    "Observed Record ID", "Field or Relationship", "Expected", "Observed", "Scope", "Coverage",
    "Freshness", "Captured At", "Acceptance Status", "Acceptance Note",
)


def _text(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(value)


def _text_rows(rows):
    for row in rows:
        yield tuple(map(_text, row))


def _utc(value):
    return value.replace("+00:00", "Z") if value else None


def _yes_no(flag):
    return "Yes" if flag else "No" if flag is not None else None


def _specifications(db):
    for name, rows in catalogue_rows(db, escaped=False).items():
        if name in {"Physical Assets", "Groups", "Group Memberships"}:
            continue
        positions = [
            index for index, heading in enumerate(CATALOGUE_HEADERS[name])
            if heading not in {"Operation", "Workbook Reference"}
        ]
        yield name, tuple(CATALOGUE_HEADERS[name][index] for index in positions), (
            map(itemgetter(*positions), rows)
        )


def _observed_rows(db, snapshot):
    epoch, generation = snapshot.capture["epoch"], snapshot.generation_id
    integrations = {row["id"]: row for row in export_observations(db, "integrations")}
    devices = {row["id"]: row for row in export_observations(db, "devices")}
    entities = {row["id"]: row for row in export_observations(db, "entities")}
    yield "Observed Integrations", (
        (row["epoch"], row["last_generation_id"], row["id"], row["native_key"], row["name"],
         _yes_no(row["name_available"]), row["presence"], _yes_no(row["flag"]), row["scope_reason"])
        for row in integrations.values()
    )
    yield "Observed Devices", (
        (row["epoch"], row["last_generation_id"], row["id"], row["integration_id"] if row["integration_id"] in integrations else None,
         row["display_name"], row["manufacturer"], row["model"], row["resolved_area_name"], row["presence"], row["scope_reason"],
         "Registry snapshot" if row["last_generation_id"] == generation else "Last-known registry record")
        for row in devices.values()
    )
    yield "Observed Entities", (
        (row["epoch"], row["last_generation_id"], row["id"], row["entity_id"], row["display_name"],
         row["integration_id"] if row["integration_id"] in integrations else None,
         row["device_id"] if row["device_id"] in devices else None,
         row["area_display"] if row["area_source"] and not row["area_source"].startswith("Unresolved") else None,
         row["disabled_by"], row["presence"], row["scope_reason"],
         "Registry snapshot" if row["last_generation_id"] == generation else "Last-known registry record")
        for row in entities.values()
    )
    yield "Observed Areas", db.execute("""
        SELECT ?, generation_id, native_area_id, name, 'Present', 'Active observation epoch', 'Registry snapshot'
        FROM ha_areas WHERE generation_id=? ORDER BY native_area_id
    """, (epoch, generation))
    group_rows = db.execute("""
        SELECT * FROM ha_group_observations
        WHERE generation_id=? AND epoch=? ORDER BY entity_id, id
    """, (generation, epoch))
    yield "Observed Groups", (
        (row["epoch"], row["generation_id"], row["id"], row["observation_id"], row["entity_id"],
         row["provenance"], row["coverage"], "Present",
         entities[row["observation_id"]]["scope_reason"] if row["observation_id"] in entities else "Source-only")
        for row in group_rows
    )
    edges = db.execute("""
        SELECT m.*, g.generation_id, g.coverage
        FROM ha_group_members AS m JOIN ha_group_observations AS g ON g.id=m.group_id
        WHERE g.generation_id=? AND m.epoch=? ORDER BY m.group_id, m.member_entity_id
    """, (generation, epoch))
    yield "Observed Group Members", _observed_members(snapshot, edges)


def _observed_members(snapshot, edges):
    for row in edges:
        resolved, missing = _resolve(snapshot, (row,))
        identity = next(iter(resolved), None)
        status = missing.get(row["member_entity_id"], "Resolved")
        yield (row["epoch"], row["generation_id"], row["group_id"], row["member_entity_id"],
               status, identity, row["coverage"])


def _associations(snapshot):
    for identity, observations in sorted(snapshot.devices.items()):
        for observed in sorted(observations, key=lambda row: row["association_id"]):
            status, _ = _status(snapshot.assets[identity], observed, snapshot.capture, device=True)
            yield observed["association_id"], "Device", "Asset", identity, observed["id"], observed["epoch"], status
    for (kind, identity), observed in sorted(snapshot.entity_links.items()):
        status, _ = _status(snapshot.expected[kind][identity], observed, snapshot.capture)
        yield observed["association_id"], "Entity", kind.title(), identity, observed["id"], observed["epoch"], status


def _finding_rows(snapshot, findings):
    capture = snapshot.capture
    group_coverage = capture["coverage"] or {}
    generation = capture["generation"]
    for row in findings:
        scope = row.reason
        if row.observed_id:
            if row.expected_kind == "asset":
                observation = next(
                    (candidate for candidate in snapshot.devices[row.expected_id] if candidate["id"] == row.observed_id),
                    None,
                )
            else:
                observation = snapshot.observed.get(row.observed_id)
            if observation is not None:
                scope = observation["scope_reason"]
        yield (
            row.kind or row.category, row.classification, row.expected_kind, row.expected_id,
            ("Device" if row.expected_kind == "asset" else "Entity") if row.observed_id else None,
            row.observed_id, row.comparison, row.expected_value, row.observed_value, scope,
            group_coverage.get("group_membership") if row.category == "membership" else group_coverage.get(row.category),
            capture["freshness"], _utc(generation["capture_finished_at"]) if generation else None,
            ("Pending" if row.pending_acceptance else "Accepted") if row.acceptance_id else None, row.acceptance_note,
        )


def _snapshot_rows(snapshot, app_version, version, names, findings):
    capture = snapshot.capture
    generation, terminal = capture["generation"], capture["terminal"]
    counts = Counter(row.classification if row.status == "open" else row.status for row in findings)
    return (
        ("Exported At", _utc(datetime.now(UTC).isoformat())), ("App Version", app_version),
        ("Schema Version", version), ("Scope", "Authenticated HAsset instance and configured observation boundary"),
        ("Registry Epoch", capture["epoch"]), ("Observation Generation", snapshot.generation_id),
        ("Observation Captured At", _utc(generation["capture_finished_at"]) if generation else None),
        ("Last Refresh Status", "running" if capture["running"] else "expired" if capture["expired"]
         else terminal["result"] if terminal else None),
        ("Last Refresh At", _utc(terminal["finished_at"]) if terminal else None),
        ("Last Failed Refresh At", _utc(capture["last_failed_at"])),
        ("Freshness", capture["freshness"]), ("Coverage", capture["coverage"]),
        ("Current Findings Totals", dict(counts)), ("Worksheets", names),
    )


def export_analysis(database_path, app_version):
    with connect(database_path) as db:
        db.execute("BEGIN")
        if table_is_activated(db):
            raise WorkbookError("catalogue.mode", "Catalogue mode changed. Open the current Analysis profile.")
        snapshot = Snapshot(db)
        findings = sorted(accepted_findings(db, snapshot), key=lambda entry: entry.identity)
        version = db.execute("PRAGMA user_version").fetchone()[0]
        sections = list(_specifications(db))
        sections.extend((name, columns, db.execute(query)) for name, columns, query in _EXPECTED)
        sections.extend((name, _OBSERVED_HEADINGS[name], rows) for name, rows in _observed_rows(db, snapshot))
        sections.extend((
            ("Associations", _ASSOCIATION_HEADINGS, _associations(snapshot)),
            ("Current Findings", _FINDING_HEADINGS, _finding_rows(snapshot, findings)),
        ))
        names = ["Workbook Information", "Snapshot", *(name for name, _, _ in sections)]
        sections.insert(0, ("Snapshot", ("Property", "Value"), _snapshot_rows(
            snapshot, app_version, version, names, findings,
        )))
        return write_workbook("Analysis", [(name, headings, _text_rows(rows)) for name, headings, rows in sections])
