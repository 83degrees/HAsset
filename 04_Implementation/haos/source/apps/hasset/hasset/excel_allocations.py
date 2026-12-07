
"""Choose import sequences from the permanent ledger without writing to it."""

from collections import defaultdict
from dataclasses import dataclass

from .assets import MAX_SEQUENCE
from .catalogue import text
from .excel_format import Diagnostic

_DETAILS = ("Display Name", "Serial Number", "Location", "Notes")


@dataclass(frozen=True)
class AssetAllocation:
    command: object
    model_id: str
    requested: int | None


def _sort_key(allocation):
    command = allocation.command
    if command.local_key is not None:
        return 0, (command.local_key.encode("utf-8"),)
    parts = tuple(text(command.fields.get(field), field, True) for field in _DETAILS)
    return 1, tuple((value is not None, value.encode("utf-8") if value else b"") for value in parts)


def plan_allocations(db, allocations):
    """Return candidate sequences and allocation predicates for the reviewed read set."""
    by_model = defaultdict(list)
    for allocation in allocations:
        by_model[allocation.model_id].append(allocation)
    sequences, predicates, problems = {}, [], []

    def error(allocation, code, reason):
        command = allocation.command
        problems.append(Diagnostic(code, reason, command.worksheet, command.row, "Sequence"))

    for model_id, rows in sorted(by_model.items()):
        explicit = defaultdict(list)
        automatic = defaultdict(list)
        for allocation in rows:
            if allocation.requested is None:
                automatic[_sort_key(allocation)].append(allocation)
            else:
                explicit[allocation.requested].append(allocation)
        high = None
        if automatic:
            high = db.execute(
                "SELECT max(sequence) FROM physical_asset_sequence_allocations WHERE model_id=?", (model_id,),
            ).fetchone()[0] or 0
            predicates.append(("high_water", model_id, high))
        for sequence, claims in sorted(explicit.items()):
            prior = db.execute(
                "SELECT asset_id FROM physical_asset_sequence_allocations WHERE model_id=? AND sequence=?",
                (model_id, sequence),
            ).fetchone()
            predicates.append(("explicit", model_id, sequence, prior[0] if prior else None))
            if len(claims) > 1:
                for claim in claims:
                    error(claim, "sequence.duplicate", "Several operations request the same Model and sequence.")
            elif prior:
                error(claims[0], "sequence.reserved", "This Model sequence is permanently reserved.")
            else:
                sequences[claims[0].command.row] = sequence
                if high is not None:
                    high = max(high, sequence)
        for key, tied in sorted(automatic.items()):
            if len(tied) > 1:
                for allocation in tied:
                    error(allocation, "sequence.tie", "Supply distinct Workbook References for identical automatic claims.")
                continue
            allocation = tied[0]
            if high >= MAX_SEQUENCE:
                error(allocation, "sequence.exhausted", "The Model's permanent sequence ledger has no higher value.")
                continue
            high += 1
            sequences[allocation.command.row] = high
    return sequences, predicates, sorted(problems, key=lambda entry: entry.row)
