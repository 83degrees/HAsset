"""Private dry-run translation of legacy Catalogue input."""

from collections import defaultdict
from contextlib import closing
from dataclasses import asdict
import sqlite3

from .database import _configure, read_snapshot
from .excel_format import (
    CATALOGUE_V2_HEADERS, DIAGNOSTICS, DIAGNOSTIC_HEADERS, TARGET_FORMAT_VERSION, Diagnostic, WorkbookError,
)
from .excel_identities import _KINDS, _TABLES
from .excel_import import ImportDiagnostics, _planner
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


def _allocation_conflicts(rows):
    candidates = defaultdict(list)
    for row in rows:
        if row.worksheet != "Physical Assets" or row.values["Operation"] != "Create":
            continue
        if row.values["Sequence"] is not None or row.values["Workbook Reference"] is not None:
            continue
        payload = tuple((row.values[field] or "").strip() for field in ("Model", "Display Name", "Serial Number", "Notes"))
        candidates[payload].append(row.row)
    return {number for group in candidates.values() if len(group) > 1 for number in group}


def _candidate_values(row):
    values = row.values.copy()
    location = values.pop("Location", None)
    if location and values["Operation"] == "Update" and not any(
        values[field] is not None for field in ("Model", "Sequence", "Display Name", "Serial Number", "Notes")
    ):
        values["Operation"] = None
    return tuple(values.get(field) for field in CATALOGUE_V2_HEADERS[row.worksheet])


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
    conflicts = _allocation_conflicts(rows)
    with read_snapshot(path) as source, closing(sqlite3.connect("", isolation_level=None)) as copy:
        source.backup(copy)
        _configure(copy)
        active = [row for row in rows if row.values["Operation"] is not None]
        try:
            _planner(copy, path, stage_id, active)
        except ImportDiagnostics as error:
            diagnostics.extend(error.diagnostics)
            reports.extend(
                (item.worksheet, str(item.row) if item.row is not None else None, item.field or None,
                 "refused", None, None, item.reason)
                for item in error.diagnostics
            )
        rejected = {(item.worksheet, item.row) for item in diagnostics}
        for row in rows:
            diagnostic_count = len(diagnostics)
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
            if row.worksheet == "Group Memberships" and row.values["Operation"] and row.values["Member Type"] == "Entity":
                reason = "Review the typed Entity target and any affected representation before translating the edge."
                diagnostics.append(Diagnostic("conversion.member", reason, row.worksheet, row.row, "Member"))
                reports.append(_review_row(row, "Member", "held", reason))
            proposed = _candidate_values(row)
            translated[row.worksheet].append(proposed)
            if (row.values["Operation"] is not None and len(diagnostics) == diagnostic_count
                    and (row.worksheet, row.row) not in rejected):
                reports.append(_review_row(
                    row, "Operation", "translated" if proposed[0] else "unchanged",
                    "Retain the reviewed operation." if proposed[0] else "No writable edit remains.", identity,
                ))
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
