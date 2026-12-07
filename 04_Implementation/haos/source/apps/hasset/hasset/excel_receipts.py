"""Schema for committed Excel Catalogue import receipts."""

from .asset_schema import _utc
from .entity_schema import _uuid

_COUNT_COLUMNS = (
    "created_count",
    "updated_count",
    "retired_count",
    "reactivated_count",
    "added_count",
    "removed_count",
    "induced_count",
)
_CONTROL_CHARACTERS = "".join(chr(code) for code in (*range(1, 32), *range(127, 160)))


def create_receipt_schema(db):
    counts = ",\n        ".join(
        f"{column} INTEGER NOT NULL CHECK(typeof({column})='integer' AND {column}>=0)"
        for column in _COUNT_COLUMNS
    )
    db.execute(
        f"""CREATE TABLE excel_imports (
        id TEXT NOT NULL PRIMARY KEY CHECK({_uuid("id")}),
        committed_at TEXT NOT NULL CHECK({_utc("committed_at")} AND instr(committed_at,char(0))=0),
        filename TEXT NOT NULL CHECK(
            length(filename) BETWEEN 1 AND 255 AND instr(filename,char(0))=0
            AND filename NOT IN ('.','..') AND instr(filename,'/')=0
            AND instr(filename,char(92))=0 AND filename NOT GLOB '*[{_CONTROL_CHARACTERS}]*'
        ),
        format_version INTEGER NOT NULL CHECK(typeof(format_version)='integer' AND format_version>0),
        {counts}
        )"""
    )
