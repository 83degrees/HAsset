
"""Keep audit identifiers at committed boundaries when commands are composed."""

from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar

_PENDING = ContextVar("catalogue_audit", default=None)

_MODEL = """INSERT INTO model_identifier_history
    (id,model_id,prior_identifier,replaced_at) VALUES (?,?,?,?)"""
_ASSET = """INSERT INTO physical_asset_identifier_history
    (asset_id,change_revision,prior_identifier,replaced_at) VALUES (?,?,?,?)"""
_GROUP = "INSERT INTO group_identifier_history VALUES (?,?,?,?,?,?,?,?)"
_ENTITY_EVENT = "INSERT INTO expected_entity_events VALUES (?,?,?,?,?,?,?)"
_GROUP_EVENT = "INSERT INTO group_events VALUES (?,?,?,?,?)"
_CREATED_MODEL = "created_model"
_TABLES = {
    _MODEL: ("models", "generated_identifier", 1),
    _ASSET: ("physical_assets", "generated_identifier", 0),
    _GROUP: ("groups", "group_identifier,expected_entity_id", 0),
}


@contextmanager
def catalogue_audit(db):
    """Buffer only audit inserts belonging to the current workbook transaction."""
    records = []
    token = _PENDING.set((db, records))
    try:
        yield
        _flush(db, records)
    finally:
        _PENDING.reset(token)


def _record(db, sql, row):
    active = _PENDING.get()
    if active is None or active[0] is not db:
        db.execute(sql, row)
        return
    active[1].append((sql, row))


@contextmanager
def audit_attempt(db):
    active = _PENDING.get()
    index = len(active[1]) if active is not None and active[0] is db else None
    try:
        yield
    except Exception:
        if index is not None:
            del active[1][index:]
        raise


def model_created(db, identity):
    active = _PENDING.get()
    if active is not None and active[0] is db:
        active[1].append((_CREATED_MODEL, (identity,)))


def model_identifier(db, identity, model, previous, now):
    _record(db, _MODEL, (identity, model, previous, now))


def asset_identifier(db, asset, revision, previous, now):
    _record(db, _ASSET, (asset, revision, previous, now))


def group_identifier(db, group, revision, now, prior_group, final_group, prior_entity, final_entity, cause):
    _record(db, _GROUP, (group, revision, now, prior_group, final_group, prior_entity, final_entity, cause))


def entity_event(db, entity, revision, event, cause, now, prior, final):
    _record(db, _ENTITY_EVENT, (entity, revision, event, cause, now, prior, final))


def group_event(db, group, revision, event, now, cause):
    _record(db, _GROUP_EVENT, (group, revision, event, now, cause))


def _history(db, sql, identity, rows):
    table, columns, _ = _TABLES[sql]
    final = db.execute(f"SELECT {columns} FROM {table} WHERE id=?", (identity,)).fetchone()
    first, last = rows[0], rows[-1]
    if final is None:
        return
    if sql == _GROUP:
        prior = first[3], first[5]
        if prior != tuple(final):
            yield (*last[:3], prior[0], final[0], prior[1], final[1], last[-1])
    elif first[2] != final[0]:
        yield (*last[:2], first[2], last[3])


def _entities(rows):
    pending = None
    for row in rows:
        if row[2] == "identifier_changed":
            if pending is None:
                pending = row
            else:
                # Keep the original operand and the final reviewed result.
                revision = pending[1] if pending[2] == "created" else row[1]
                pending = (row[0], revision, pending[2], pending[3], row[4], pending[5], row[6])
        else:
            if pending is not None and (pending[2] != "identifier_changed" or pending[5] != pending[6]):
                yield pending
            pending = row
    if pending is not None and (pending[2] != "identifier_changed" or pending[5] != pending[6]):
        yield pending


def _groups(rows):
    for index, row in enumerate(rows):
        if row[2] != "edited" or index == len(rows) - 1 or rows[index + 1][2] != "edited":
            yield row


def _flush(db, ordered):
    records = defaultdict(list)
    for sql, row in ordered:
        position = _TABLES[sql][2] if sql in _TABLES else 0
        records[sql, row[position]].append(row)
    # Do not add a history entry for a record created during this import.
    created = {
        entity for (sql, entity), changes in records.items()
        if sql == _GROUP_EVENT and changes[0][2] == "created"
    }
    for (sql, identity), rows in records.items():
        if sql == _CREATED_MODEL or sql == _MODEL and (_CREATED_MODEL, identity) in records:
            continue
        if sql == _GROUP and identity in created:
            continue
        if sql in _TABLES:
            payload = _history(db, sql, identity, rows)
        elif sql == _ENTITY_EVENT:
            payload = _entities(rows)
        else:
            payload = _groups(rows)
        db.executemany(sql, payload)
