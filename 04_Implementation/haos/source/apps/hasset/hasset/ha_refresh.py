"""Fence Home Assistant captures and publish a consistent generation atomically."""

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
import json
import logging
import sqlite3
from threading import Thread, Timer
from uuid import uuid4

from .database import DATABASE_PATH, DatabaseError, connect
from .ha_client import CaptureError, CoreReads
from .ha_projection import ProjectionError, collect_consistent

_LOG = logging.getLogger(__name__)
_ATTEMPT_LIMIT = timedelta(seconds=100)
# Text IDs cannot contain NUL. The tag keeps existing schema 7 rows and separates
# integers from every valid text ID without SQLite numeric coercion.
_INTEGER_UNIQUE_ID_TAG = "\x00"
_IDENTITIES = (
    ("ha_integrations", "integrations"),
    ("ha_config_entries", "entries"),
    ("ha_devices", "devices"),
    ("ha_entities", "entities"),
)
_SAFE_FAILURES = frozenset({
    "timeout", "transport", "authentication", "unsupported_core_version", "request_limit",
    "response_limit", "unsupported_read", "malformed_reply", "core_read_failed", "group_read_failed",
    "invalid_group_members", "invalid_projection", "duplicate_registry_key", "invalid_child_device",
    "missing_registry_detail", "registry_listing_omission", "unstable_projection", "duplicate_entity_id",
})


@dataclass(frozen=True)
class RefreshAttempt:
    id: str
    epoch: int
    fence: str


def _now():
    return datetime.now(UTC)


def _json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _control(db):
    row = db.execute("SELECT * FROM ha_refresh_control WHERE id=1").fetchone()
    if not row:
        raise DatabaseError("Missing Home Assistant refresh control")
    return row


def _matches(control, attempt):
    return (
        control["epoch"], control["in_flight_attempt_id"], control["fence"]
    ) == (attempt.epoch, attempt.id, attempt.fence)


def _finish(db, attempt, result, code, version=None, *, summary=None):
    completed = db.execute(
        """UPDATE ha_refresh_attempts SET result=?,finished_at=?,failure_code=?,core_version=?,failure_summary=?
           WHERE id=? AND epoch=? AND fence=? AND result IS NULL""",
        (result, _now().isoformat(), code, version, summary, attempt.id, attempt.epoch, attempt.fence),
    )
    if completed.rowcount != 1:
        raise DatabaseError("Invalid Home Assistant refresh attempt")
    db.execute(
        """UPDATE ha_refresh_control SET last_terminal_attempt_id=?,
              in_flight_attempt_id=NULL, fence=NULL WHERE id=1""",
        (attempt.id,),
    )


def _current_attempt(db, control):
    identifier = control["in_flight_attempt_id"]
    if identifier is None:
        return None, None
    row = db.execute(
        "SELECT started_at,result FROM ha_refresh_attempts WHERE id=?", (identifier,)
    ).fetchone()
    if row is None or row["result"] is not None:
        raise DatabaseError("Invalid Home Assistant refresh attempt")
    return RefreshAttempt(identifier, control["epoch"], control["fence"]), datetime.fromisoformat(row["started_at"])


def recover_on_startup(path=DATABASE_PATH):
    """Fence a capture left by a previous worker before accepting a new request."""
    with connect(path, write=True, revalidate=False) as db:
        attempt, _ = _current_attempt(db, _control(db))
        if attempt is not None:
            _finish(db, attempt, "abandoned", "worker_restarted")


def begin_refresh(path=DATABASE_PATH):
    """Reserve the one current attempt. The caller may then collect outside SQLite."""
    with connect(path, write=True, revalidate=False) as db:
        control = _control(db)
        active, started = _current_attempt(db, control)
        now = _now()
        if active is not None:
            if now - started < _ATTEMPT_LIMIT:
                return None
            _finish(db, active, "abandoned", "attempt_expired")
        attempt = RefreshAttempt(str(uuid4()), control["epoch"], str(uuid4()))
        db.execute(
            "INSERT INTO ha_refresh_attempts(id,epoch,fence,started_at) VALUES (?,?,?,?)",
            (attempt.id, attempt.epoch, attempt.fence, now.isoformat()),
        )
        db.execute(
            "UPDATE ha_refresh_control SET in_flight_attempt_id=?, fence=? WHERE id=1",
            (attempt.id, attempt.fence),
        )
        return attempt


def fail_refresh(attempt, code, version, path=DATABASE_PATH, *, summary=None):
    with connect(path, write=True, revalidate=False) as db:
        if not _matches(_control(db), attempt):
            return False
        _finish(db, attempt, "failed", code, version, summary=summary)
        return True


def capture_status(db):
    control = _control(db)
    generation = db.execute(
        "SELECT * FROM ha_generations WHERE id=?", (control["current_generation_id"],)
    ).fetchone()
    terminal = db.execute(
        "SELECT * FROM ha_refresh_attempts WHERE id=?", (control["last_terminal_attempt_id"],)
    ).fetchone()
    failed = db.execute(
        """SELECT finished_at FROM ha_refresh_attempts
           WHERE result IN ('failed','abandoned') ORDER BY finished_at DESC LIMIT 1"""
    ).fetchone()
    active, started = _current_attempt(db, control)
    expired = active is not None and _now() - started >= _ATTEMPT_LIMIT
    freshness = None if generation is None else (
        "stale" if expired or terminal and terminal["result"] != "success" else "current"
    )
    return {
        "epoch": control["epoch"], "generation": generation, "terminal": terminal,
        "last_failed_at": failed["finished_at"] if failed else None,
        "running": active is not None and not expired, "expired": expired, "freshness": freshness,
        "continuity": control["continuity"],
        "coverage": json.loads(generation["coverage"]) if generation else None,
    }


def _insert(db, table, fields):
    columns = ",".join(fields)
    placeholders = ",".join("?" for _ in fields)
    db.execute(f"INSERT INTO {table}({columns}) VALUES ({placeholders})", tuple(fields.values()))


def _identity_maps(db, epoch, projection):
    existing = {
        table: {
            record["native_key"]: record
            for record in db.execute(f"SELECT * FROM {table} WHERE epoch=?", (epoch,))
        }
        for table, _ in _IDENTITIES
    }
    identities = {
        name: {
            key: existing[table][key]["id"] if key in existing[table] else str(uuid4())
            for key in getattr(projection, name)
        }
        for table, name in _IDENTITIES
    }
    return existing, identities


def _resolved_rows(projection, identities):
    entries = {
        key: {**row, "integration_id": identities["integrations"][row["native_integration_key"]]}
        for key, row in projection.entries.items()
    }
    devices = {}
    for key, row in sorted(projection.devices.items(), key=lambda item: item[1]["is_child"]):
        entry = entries.get(row["entry_key"])
        area = row["native_area_id"]
        devices[key] = {
            **{key: value for key, value in row.items() if key != "is_service"},
            "identifiers": _json(row["identifiers"]),
            "entry_id": identities["entries"].get(row["entry_key"]),
            "integration_id": entry["integration_id"] if entry else None,
            "parent_device_id": identities["devices"].get(row["parent_device_key"]),
            "area_id": area if area in projection.areas else None,
        }
    entities = {}
    for key, row in projection.entities.items():
        entry = entries.get(row["entry_key"])
        area = row["native_area_id"]
        integration = entry["integration_id"] if entry else (
            identities["integrations"][row["platform"]] if row["entry_key"] is None else None
        )
        entities[key] = {
            **row,
            "unique_id": _stored_unique_id(row["unique_id"]),
            "entry_id": identities["entries"].get(row["entry_key"]),
            "integration_id": integration,
            "device_id": identities["devices"].get(row["device_key"]),
            "area_id": area if area in projection.areas else None,
        }
    return dict(integrations=projection.integrations, entries=entries, devices=devices, entities=entities)


def _stored_unique_id(value):
    return _INTEGER_UNIQUE_ID_TAG + str(value) if type(value) is int else value


def _event_values(fields):
    if fields is None:
        return None
    if (value := fields.get("unique_id")) is not None and value.startswith(_INTEGER_UNIQUE_ID_TAG):
        fields = {**fields, "unique_id": int(value[1:])}
    return _json(fields)


_EVENT_FIELDS = {
    "integrations": "integration_id", "entries": "entry_id",
    "devices": "device_id", "entities": "entity_id",
}
_FLAGS = {
    "integrations": "ha_integration_scope",
    "devices": "ha_device_exclusions",
    "entities": "ha_entity_exclusions",
}


def _observation_event(db, name, identifier, generation, now, kind, before=None, after=None):
    _insert(db, "ha_observation_events", {
        "id": str(uuid4()), "generation_id": generation, "occurred_at": now, "kind": kind,
        _EVENT_FIELDS[name]: identifier,
        "previous_values": _event_values(before),
        "resulting_values": _event_values(after),
    })


def _publish_rows(db, epoch, generation, now, previous, existing, ids, rows):
    for table, name in _IDENTITIES:
        for key, values in rows[name].items():
            identifier = ids[name][key]
            old = existing[table].get(key)
            if old is None:
                _insert(db, table, {
                    "id": identifier, "epoch": epoch, "native_key": key,
                    "first_generation_id": generation, "last_generation_id": generation, **values,
                })
                if name in _FLAGS:
                    _insert(db, _FLAGS[name], {"id": identifier})
                _observation_event(db, name, identifier, generation, now, "present", after=values)
                continue
            changed = {field: value for field, value in values.items() if old[field] != value}
            updates = {"last_generation_id": generation, **changed}
            assignment = ",".join(f"{field}=?" for field in updates)
            db.execute(f"UPDATE {table} SET {assignment} WHERE id=?", (*updates.values(), identifier))
            if old["last_generation_id"] != previous or changed:
                _observation_event(
                    db, name, identifier, generation, now,
                    "reappeared" if old["last_generation_id"] != previous else "changed",
                    {field: old[field] for field in changed}, changed,
                )
        for key in existing[table].keys() - rows[name].keys():
            row = existing[table][key]
            if row["last_generation_id"] == previous:
                _observation_event(db, name, row["id"], generation, now, "missing")


def _publish_auxiliary(db, epoch, generation, previous, ids, projection):
    entity_ids = {full_id: ids["entities"].get(key) for full_id, (key, _) in projection.claims.items()}
    db.executemany(
        """INSERT INTO ha_entity_claims(generation_id,epoch,entity_id,observation_id,source_domain)
           VALUES (?,?,?,?,?)""",
        (
            (generation, epoch, full_id, entity_ids[full_id], source)
            for full_id, (_, source) in projection.claims.items()
        ),
    )
    for full_id, group in projection.groups.items():
        identifier = str(uuid4())
        _insert(db, "ha_group_observations", {
            "id": identifier, "generation_id": generation, "epoch": epoch, "entity_id": full_id,
            "observation_id": entity_ids.get(full_id),
            "coverage": group["coverage"], "provenance": group["provenance"],
            "producer": group.get("producer"), "effective_name": group.get("effective_name"),
            "name_source": group.get("name_source"),
        })
        db.executemany(
            """INSERT INTO ha_group_members(group_id,epoch,member_entity_id,member_observation_id)
               VALUES (?,?,?,?)""",
            ((identifier, epoch, member, entity_ids.get(member)) for member in group["members"]),
        )
    if previous is not None:
        db.execute(
            """DELETE FROM ha_group_members WHERE group_id IN
               (SELECT id FROM ha_group_observations WHERE generation_id=?)""", (previous,)
        )
        db.execute("DELETE FROM ha_group_observations WHERE generation_id=?", (previous,))
        db.execute("DELETE FROM ha_entity_claims WHERE generation_id=?", (previous,))
    db.execute(
        """DELETE FROM ha_areas AS a WHERE a.generation_id<>?
           AND NOT EXISTS(SELECT 1 FROM ha_devices WHERE last_generation_id=a.generation_id AND area_id=a.native_area_id)
           AND NOT EXISTS(SELECT 1 FROM ha_entities WHERE last_generation_id=a.generation_id AND area_id=a.native_area_id)""",
        (generation,),
    )


def publish_refresh(attempt, capture, version, path=DATABASE_PATH):
    """Publish only while the reserved attempt still owns the newest fencing token."""
    from .reconciliation_revalidation import revalidate_acceptances

    with connect(path, write=True, revalidate=False) as db:
        control = _control(db)
        if not _matches(control, attempt):
            return False
        _, started = _current_attempt(db, control)
        if _now() - started >= _ATTEMPT_LIMIT:
            _finish(db, attempt, "abandoned", "attempt_expired", version)
            return False
        previous = control["current_generation_id"]
        generation = str(uuid4())
        projection = capture.projection
        existing, identities = _identity_maps(db, attempt.epoch, projection)
        rows = _resolved_rows(projection, identities)
        _insert(db, "ha_generations", {
            "id": generation, "epoch": attempt.epoch, "attempt_id": attempt.id,
            "capture_started_at": capture.started_at, "capture_finished_at": capture.finished_at,
            "counts": _json(projection.counts), "coverage": _json(projection.coverage),
        })
        db.executemany(
            "INSERT INTO ha_areas(generation_id,native_area_id,name) VALUES (?,?,?)",
            ((generation, key, name) for key, name in projection.areas.items()),
        )
        _publish_rows(
            db, attempt.epoch, generation, capture.finished_at, previous, existing, identities, rows
        )
        _publish_auxiliary(db, attempt.epoch, generation, previous, identities, projection)
        _finish(db, attempt, "success", None, version)
        db.execute(
            """UPDATE ha_refresh_control SET current_generation_id=?,
                 observation_revision=observation_revision+1,continuity='current' WHERE id=1""",
            (generation,),
        )
        revalidate_acceptances(db)
    return True


def _collect(attempt, path):
    reader = CoreReads()
    summary = None
    try:
        with reader.session():
            capture = collect_consistent(reader)
        publish_refresh(attempt, capture, reader.version, path)
    except CaptureError as error:
        code = error.code if error.code in _SAFE_FAILURES else "capture_failed"
        if isinstance(error, ProjectionError):
            summary = _json(asdict(error.diagnostic))
    except (DatabaseError, sqlite3.Error):
        code = "storage_failed"
    except Exception:
        code = "capture_failed"
    else:
        return
    try:
        fail_refresh(attempt, code, reader.version, path, summary=summary)
    except (DatabaseError, sqlite3.Error):
        _LOG.error("Could not record Home Assistant refresh failure")


def _expire_lease(attempt, path):
    try:
        with connect(path, write=True, revalidate=False) as db:
            if _matches(_control(db), attempt):
                _finish(db, attempt, "abandoned", "attempt_expired")
    except (DatabaseError, sqlite3.Error):
        _LOG.error("Could not fence an expired Home Assistant refresh")


def _run_capture(attempt, path, watchdog):
    try:
        _collect(attempt, path)
    finally:
        watchdog.cancel()


def start_manual_refresh(path=DATABASE_PATH):
    attempt = begin_refresh(path)
    if attempt is None:
        return False
    watchdog = Timer(_ATTEMPT_LIMIT.total_seconds(), _expire_lease, (attempt, path))
    watchdog.daemon = True
    task = Thread(target=_run_capture, args=(attempt, path, watchdog), daemon=True, name="hasset-ha-refresh")
    try:
        watchdog.start()
        task.start()
    except RuntimeError:
        watchdog.cancel()
        fail_refresh(attempt, "task_start_failed", None, path)
        return False
    return True
