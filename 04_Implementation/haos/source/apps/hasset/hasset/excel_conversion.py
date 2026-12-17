"""Private dry-run translation of legacy Catalogue input."""

from collections import defaultdict
from contextlib import closing
from dataclasses import asdict
import sqlite3

from .database import _configure, read_snapshot
from .excel_commands import parse_commands
from .excel_format import (
    CATALOGUE_V2_HEADERS, DIAGNOSTICS, DIAGNOSTIC_HEADERS, FORMAT_VERSION,
    TARGET_FORMAT_VERSION, CatalogueRow, Diagnostic, WorkbookError,
)
from .excel_identities import _KINDS, _TABLES, EntityTarget, IdentityResolver
from .excel_import import ImportDiagnostics, _planner, workbook_version
from .excel_workbooks import read_catalogue, write_catalogue, write_workbook

_INTENT_DATA = {"Models", "Expected Entity Definitions", "Physical Assets"}
_REVIEW_FIELDS = ("Worksheet", "Row", "Field", "Disposition", "Record Type", "Record UUID", "Reason")


def _review_row(row, field, disposition, reason, identity=None):
    return (row.worksheet, str(row.row), field, disposition, _KINDS.get(row.worksheet), identity, reason)


def _baseline_uuid(db, row):
    kind = _KINDS.get(row.worksheet)
    identity = row.values.get("UUID")
    if not kind or not identity:
        return None
    match = db.execute(f"SELECT id FROM {_TABLES[kind]} WHERE id=?", (identity,)).fetchone()
    return match[0] if match else None


def _needs_intent(row):
    operation = row.values["Operation"]
    if operation == "Create":
        return row.worksheet in _INTENT_DATA
    if operation in {"Retire", "Reactivate"}:
        return row.worksheet in _INTENT_DATA
    return (
        row.worksheet == "Physical Assets" and bool(row.values["Model"])
        or row.worksheet == "Expected Entity Definitions" and any(
            row.values[field] is not None for field in ("Model", "Domain", "Suffix")
        )
    )


def _allocation_conflicts(rows, bound):
    candidates = defaultdict(list)
    for row in rows:
        if row.worksheet != "Physical Assets" or row.values["Operation"] != "Create":
            continue
        if row.values["Sequence"] is not None or row.values["Workbook Reference"] is not None:
            continue
        command = bound.get((row.worksheet, row.row))
        model = command.fields.get("Model") if command else row.values["Model"]
        payload = (model, *((row.values[field] or "").strip() for field in ("Display Name", "Serial Number", "Notes")))
        candidates[payload].append(row.row)
    return {number for group in candidates.values() if len(group) > 1 for number in group}


def _candidate_values(row, member=None):
    values = row.values.copy()
    location = values.pop("Location", None)
    if member is not None:
        values["Member"] = f"uuid:{member}"
    if location and values["Operation"] == "Update" and not any(
        values[field] is not None for field in ("Model", "Sequence", "Display Name", "Serial Number", "Notes")
    ):
        values["Operation"] = None
    return tuple(values.get(field) for field in CATALOGUE_V2_HEADERS[row.worksheet])


def _entity_member(source, command):
    if command is None:
        return None, False
    value = command.fields.get("Member")
    if value is None:
        return None, False
    if not isinstance(value, EntityTarget):
        row = source.execute("SELECT id FROM expected_entities WHERE id=?", (value,)).fetchone()
        return (row["id"] if row else None), False
    candidates = [row[0] for row in source.execute("""SELECT id FROM expected_entity_identities
        WHERE asset_id=? AND definition_id=? ORDER BY id""", (value.asset_id, value.definition_id))]
    return (candidates[0] if len(candidates) == 1 else None), len(candidates) > 1


def _validate_operations(copy, path, stage_id, rows, version, diagnostics, reports):
    if diagnostics or not rows:
        return
    try:
        _planner(copy, path, stage_id, rows, version=version)
    except ImportDiagnostics as error:
        diagnostics.extend(error.diagnostics)
        reports.extend(
            (item.worksheet, str(item.row) if item.row is not None else None, item.field or None,
             "refused", None, None, item.reason)
            for item in error.diagnostics
        )


def review_conversion(path, stage_id, stream):
    """Validate v1 against an isolated snapshot and produce a non-committable review."""
    result = {"kind": "conversion", "diagnostics": [], "conversion": [], "candidate": None, "acknowledge": False}
    try:
        rows, diagnostics = read_catalogue(stream, include_context=True)
    except WorkbookError as error:
        diagnostics, rows = [error.diagnostic], []
    if diagnostics:
        result["diagnostics"] = [asdict(item) for item in diagnostics]
        return result

    reports = result["conversion"]
    translated = defaultdict(list)
    with read_snapshot(path) as source, closing(sqlite3.connect("", isolation_level=None)) as copy:
        source.backup(copy)
        _configure(copy)
        version = workbook_version(copy)
        active = [row for row in rows if row.values["Operation"] is not None]
        parsed, grammar = parse_commands(active)
        diagnostics.extend(grammar)
        bound, binding = IdentityResolver(source, parsed, stage_id).bind(parsed)
        diagnostics.extend(binding)
        bound = {(row.worksheet, row.row): row for row in bound}
        conflicts = _allocation_conflicts(rows, bound)
        if version == FORMAT_VERSION:
            _validate_operations(copy, path, stage_id, active, version, diagnostics, reports)
        rejected = {(item.worksheet, item.row) for item in diagnostics}
        proposed_commands = []
        operation_reports = []
        for row in rows:
            diagnostic_count = len(diagnostics)
            member = None
            identity = _baseline_uuid(source, row)
            if row.worksheet in _KINDS and row.values.get("UUID") and identity is None:
                reason = "This typed UUID could not be verified in the local catalogue."
                diagnostics.append(Diagnostic("conversion.uuid", reason, row.worksheet, row.row, "UUID"))
                reports.append(_review_row(row, "UUID", "refused", reason))
            if row.values.get("Location") is not None:
                reports.append(_review_row(
                    row, "Location", "location_removed", "Location is omitted from Catalogue v2.", identity,
                ))
                result["acknowledge"] = True
            if row.worksheet == "Physical Assets" and row.row in conflicts:
                reason = "Automatic allocation is ambiguous after translation. Use distinct workbook references."
                diagnostics.append(Diagnostic("conversion.allocation", reason, row.worksheet, row.row, "Workbook Reference"))
                reports.append(_review_row(row, "Workbook Reference", "ambiguous", reason, identity))
            if row.values["Operation"] is not None and _needs_intent(row):
                reason = "Review Integration applicability, concurrency and selections for this catalogue change."
                diagnostics.append(Diagnostic("conversion.intent", reason, row.worksheet, row.row, "Operation"))
                reports.append(_review_row(row, "Operation", "held", reason, identity))
            elif row.worksheet == "Physical Assets" and identity and row.values["Operation"] is None and version == FORMAT_VERSION:
                retained = source.execute("SELECT 1 FROM expected_entities WHERE asset_id=? AND status='active'", (identity,)).fetchone()
                if retained:
                    reports.append(_review_row(
                        row, "Intent Status", "held", "Existing expectations require a reviewed target mapping.", identity,
                    ))
            if row.worksheet == "Group Memberships" and row.values["Operation"] and row.values["Member Type"] == "Entity":
                member, ambiguous = _entity_member(source, bound.get((row.worksheet, row.row)))
                if member is None:
                    reason = ("Multiple retained representations match this Asset and Definition."
                              if ambiguous else "Review the typed Entity target before translating this membership.")
                    diagnostics.append(Diagnostic("conversion.member", reason, row.worksheet, row.row, "Member"))
                    reports.append(_review_row(row, "Member", "ambiguous" if ambiguous else "held", reason))
            proposed = _candidate_values(row, member)
            translated[row.worksheet].append(proposed)
            if (row.values["Operation"] is not None and len(diagnostics) == diagnostic_count
                    and (row.worksheet, row.row) not in rejected):
                if proposed[0] and version == TARGET_FORMAT_VERSION:
                    values = dict(zip(CATALOGUE_V2_HEADERS[row.worksheet], proposed, strict=True))
                    proposed_commands.append(CatalogueRow(row.worksheet, row.row, values))
                operation_reports.append(_review_row(
                    row, "Operation", "translated" if proposed[0] else "unchanged",
                    "Retain the reviewed operation." if proposed[0] else "No writable edit remains.", identity,
                ))
        if version == TARGET_FORMAT_VERSION:
            _validate_operations(copy, path, stage_id, proposed_commands, version, diagnostics, reports)
        # A failed destination plan must never label its affected commands as reviewed.
        refused = {(item.worksheet, str(item.row)) for item in diagnostics}
        reports.extend(row for row in operation_reports if row[:2] not in refused)
    if not diagnostics:
        result["candidate"] = dict(translated)
    result["diagnostics"] = [asdict(item) for item in diagnostics]
    return result


def conversion_report(data):
    diagnostics = (Diagnostic(**item).cells() for item in data["diagnostics"])
    return write_workbook("Validation Report", [
        (DIAGNOSTICS, DIAGNOSTIC_HEADERS, diagnostics),
        ("Conversion Review", _REVIEW_FIELDS, data["conversion"]),
    ], version=TARGET_FORMAT_VERSION)


def conversion_candidate(data):
    return write_catalogue(data["candidate"], version=TARGET_FORMAT_VERSION)
