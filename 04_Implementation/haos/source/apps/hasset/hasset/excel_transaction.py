
"""Revalidate a reviewed import plan and record its receipt inside one write lock."""

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import hmac
import json
from unicodedata import category

from .asset_impact import verify_impact
from .database import connect, table_is_activated
from .excel_format import FORMAT_VERSION, TARGET_FORMAT_VERSION
from .reconciliation_revalidation import revalidate_acceptances


class ImportPreviewChanged(RuntimeError):
    """The workbook stage cannot be committed against the current database."""


@dataclass(frozen=True)
class ImportCounts:
    created: int = 0
    updated: int = 0
    retired: int = 0
    reactivated: int = 0
    added: int = 0
    removed: int = 0
    induced: int = 0


def fingerprint(command, identities, read_set, effects):
    """Hash a versioned, canonical plan whose collections have already been ordered by the planner."""
    encoded = json.dumps(
        {"version": 1, "command": command, "identities": identities, "read_set": read_set, "effects": effects},
        ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False,
    ).encode("utf-8")
    return sha256(encoded).hexdigest()


def receipt_filename(filename):
    basename = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    safe = "".join(character for character in basename if category(character) not in {"Cc", "Cs"})
    safe = safe.strip()[:255].rstrip()
    return safe if safe and safe not in {".", ".."} else "Catalogue.xlsx"


def confirm_import(path, *, stage_id, filename, reviewed_fingerprint, ensure_available, replan, apply,
                   version=FORMAT_VERSION):
    """Recheck a bound stage and commit its freshly rebuilt domain plan.

    The stage owner must hold its session binding and prevent concurrent cancel for
    this call. The planner and writer take the supplied connection and never
    open a separate transaction. Failed plans propagate and leave no receipt.
    """
    with connect(path, write=True, revalidate=False) as db:
        ensure_available()
        current_version = TARGET_FORMAT_VERSION if table_is_activated(db) else FORMAT_VERSION
        if version != current_version:
            raise ImportPreviewChanged("Catalogue mode changed. Upload a workbook in the current format.")
        receipt = db.execute("SELECT * FROM excel_imports WHERE id=?", (stage_id,)).fetchone()
        if receipt is not None:
            return dict(receipt)
        plan, current_fingerprint = replan(db)
        if not hmac.compare_digest(reviewed_fingerprint, current_fingerprint):
            raise ImportPreviewChanged("The catalogue changed. Upload the workbook again to review a new preview.")
        ensure_available()
        counts = apply(db, plan)
        verify_impact(db)
        revalidate_acceptances(db)
        committed_at = datetime.now(UTC).isoformat()
        db.execute(
            """INSERT INTO excel_imports
                (id, committed_at, filename, format_version, created_count, updated_count, retired_count,
                 reactivated_count, added_count, removed_count, induced_count)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (stage_id, committed_at, receipt_filename(filename), int(version), counts.created, counts.updated,
             counts.retired, counts.reactivated, counts.added, counts.removed, counts.induced),
        )
        return dict(db.execute("SELECT * FROM excel_imports WHERE id=?", (stage_id,)).fetchone())
