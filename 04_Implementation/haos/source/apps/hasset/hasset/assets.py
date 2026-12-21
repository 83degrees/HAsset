"""Physical asset registration, permanent allocations and lifecycle commands."""

from datetime import UTC, datetime
from contextlib import nullcontext
import re
import sqlite3
from uuid import uuid4

from .asset_impact import (
    finish_asset_impact, plan_assets, record_identifier, snapshot_digest, stage_assets, verify_impact,
)
from .entity_impact import finish_entities
from .catalogue import ValidationError, integer, text, translated
from .database import DATABASE_PATH, connect, read_snapshot

MAX_SEQUENCE = 2**63 - 1
PAGE_SIZE = 25
DETAIL_FIELDS = ("display_name", "serial_number", "location", "notes")
CONFIRMED_ACTIONS = ("created", "model_reassigned", "sequence_amended", "reactivated", "retired", "deleted")
ASSET_COLUMNS = """FROM physical_assets a
    JOIN models m ON m.id=a.model_id
    JOIN manufacturers mf ON mf.id=m.manufacturer_id
    JOIN device_classes dc ON dc.id=m.device_class_id"""


def parse_sequence(value):
    raw = str(value)
    if re.fullmatch(r"[0-9]+", raw):
        digits = raw.lstrip("0")
        if 1 <= len(digits) <= 19 and int(digits) <= MAX_SEQUENCE:
            return int(digits)
    raise ValidationError("Enter a sequence from 1 to 9223372036854775807 using digits only.", "sequence")


def _current(db, asset_id, revision):
    row = db.execute("SELECT * FROM physical_assets WHERE id=?", (asset_id,)).fetchone()
    if not row or row["revision"] != integer(revision, "revision", 1):
        raise ValidationError("This asset changed or was removed. Reload it before continuing.")
    return dict(row)


def _format(db, class_id):
    return db.execute(
        "SELECT * FROM device_class_asset_sequence_formats WHERE device_class_id=?", (class_id,)
    ).fetchone()


def _event(db, asset_id, revision, kind, now, prior=None, resulting=None):
    db.execute(
        """INSERT INTO physical_asset_lifecycle_events
           (asset_id, event_revision, event_kind, occurred_at, prior_model_id,
            prior_sequence, resulting_model_id, resulting_sequence) VALUES (?,?,?,?,?,?,?,?)""",
        (asset_id, revision, kind, now, *(prior or (None, None)), *(resulting or (None, None))),
    )


class AssetCatalogue:
    def __init__(self, path=DATABASE_PATH):
        self.path = path

    def options(self):
        with connect(self.path) as db:
            return {
                "models": db.execute(
                    "SELECT id, display_name, generated_identifier FROM models ORDER BY generated_identifier, id"
                ).fetchall(),
                "manufacturers": db.execute(
                    "SELECT id, display_name FROM manufacturers ORDER BY casefold(display_name), id"
                ).fetchall(),
                "classes": db.execute(
                    "SELECT id, display_name FROM device_classes ORDER BY casefold(display_name), id"
                ).fetchall(),
            }

    def list_assets(self, filters, *, db=None, count_only=False, with_count=False):
        conditions, values = [], []
        status = filters.get("status", "active")
        if status in ("active", "retired"):
            conditions.append("a.status=?")
            values.append(status)
        elif status != "all":
            raise ValidationError("Choose a valid lifecycle filter.", "status")
        for field, column in (
            ("manufacturer_id", "m.manufacturer_id"), ("device_class_id", "m.device_class_id"),
            ("model_id", "a.model_id"),
        ):
            if filters.get(field):
                conditions.append(f"{column}=?")
                values.append(filters[field])
        if query := filters.get("q", "").strip().casefold():
            conditions.append(
                "(instr(a.generated_identifier, ?) OR instr(m.generated_identifier, ?) OR "
                "instr(casefold(coalesce(a.display_name,'')), ?) OR "
                "instr(casefold(coalesce(a.serial_number,'')), ?) OR "
                "instr(casefold(coalesce(a.location,'')), ?) OR "
                "instr(casefold(coalesce(a.notes,'')), ?))"
            )
            values.extend([query] * 6)
        where = "WHERE " + " AND ".join(conditions) if conditions else ""
        order = {
            "identifier": "a.generated_identifier",
            "model": "m.generated_identifier",
            "name": "casefold(coalesce(a.display_name,''))",
            "location": "casefold(coalesce(a.location,''))",
            "status": "a.status",
        }.get(filters.get("sort"), "a.generated_identifier")
        direction = "DESC" if filters.get("direction") == "desc" else "ASC"
        with read_snapshot(self.path, db=db) as db:
            count = db.execute(f"SELECT count(*) {ASSET_COLUMNS} {where}", values).fetchone()[0]
            if count_only:
                return count
            pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
            page = min(pages, integer(filters.get("page", "1"), "page", 1))
            rows = db.execute(
                f"""SELECT a.*, m.generated_identifier AS model_identifier
                    {ASSET_COLUMNS} {where} ORDER BY {order} {direction}, a.id
                    LIMIT ? OFFSET ?""", (*values, PAGE_SIZE, (page - 1) * PAGE_SIZE),
            ).fetchall()
        return (rows, page, pages, count) if with_count else (rows, page, pages)

    def get(self, asset_id):
        with connect(self.path) as db:
            db.execute("BEGIN")
            row = db.execute(
                f"""SELECT a.*, m.generated_identifier AS model_identifier,
                           m.display_name AS model_name, mf.display_name AS manufacturer,
                           dc.display_name AS device_class {ASSET_COLUMNS} WHERE a.id=?""",
                (asset_id,),
            ).fetchone()
            if row is None:
                return None
            history = db.execute(
                """SELECT * FROM physical_asset_identifier_history WHERE asset_id=?
                   ORDER BY change_revision DESC""", (asset_id,),
            ).fetchall()
            events = db.execute(
                """SELECT e.*, prior.display_name AS prior_model, final.display_name AS resulting_model
                   FROM physical_asset_lifecycle_events e
                   LEFT JOIN models prior ON prior.id=e.prior_model_id
                   LEFT JOIN models final ON final.id=e.resulting_model_id
                   WHERE e.asset_id=? ORDER BY e.event_revision DESC""", (asset_id,),
            ).fetchall()
            attributes = db.execute(
                """SELECT d.display_name, d.numeric_unit, c.display_label,
                          v.text_value, v.number_value, v.boolean_value, v.attribute_definition_id AS stored
                   FROM device_class_attribute_definitions d
                   LEFT JOIN model_attribute_values v ON v.attribute_definition_id=d.id AND v.model_id=?
                   LEFT JOIN device_class_attribute_choices c ON c.id=v.choice_id
                   WHERE d.device_class_id=(SELECT device_class_id FROM models WHERE id=?)
                   ORDER BY d.display_order,d.id""", (row["model_id"], row["model_id"]),
            ).fetchall()
        return dict(row, history=history, events=events, attributes=attributes)

    def suggestion(self, model_id):
        with connect(self.path) as db:
            highest = db.execute(
                "SELECT max(sequence) FROM physical_asset_sequence_allocations WHERE model_id=?",
                (model_id,),
            ).fetchone()[0]
        return (highest or 0) + 1 if highest != MAX_SEQUENCE else None

    def _asset_command(self, db, values, *, asset_id=None, new_id=None):
        event = values.get("event")
        if event not in CONFIRMED_ACTIONS or (asset_id is None) != (event == "created"):
            raise ValidationError("Choose a supported asset action.")
        row = _current(db, asset_id, values.get("revision")) if asset_id else None
        if row and event != "deleted" and (row["status"] == "retired") != (event == "reactivated"):
            raise ValidationError("This action is unavailable for the current lifecycle status.")
        if event in ("reactivated", "retired", "deleted"):
            model_id, sequence = row["model_id"], row["sequence"]
        else:
            model_id = row["model_id"] if event == "sequence_amended" else values.get("model_id")
            sequence = parse_sequence(values.get("sequence"))
            if event == "model_reassigned" and model_id == row["model_id"]:
                raise ValidationError("Select a different model to reassign this asset.", "model_id")
            if db.execute(
                "SELECT 1 FROM physical_asset_sequence_allocations WHERE model_id=? AND sequence=?",
                (model_id, sequence),
            ).fetchone():
                raise ValidationError("This sequence is permanently allocated to this model. Choose an unallocated value.", "sequence")
        if event == "deleted" and db.execute(
            "SELECT 1 FROM physical_asset_identifier_history WHERE asset_id=?", (asset_id,)
        ).fetchone():
            raise ValidationError("This asset has identifier history and cannot be deleted. Retire it to remove it from the active register.")
        model = db.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        if not model:
            raise ValidationError("Select an existing model.", "model_id")
        command = {
            "event": event, "asset_id": asset_id, "new_id": new_id,
            "revision": row["revision"] if row else None,
            "model_id": model_id, "sequence": str(sequence),
        }
        if not row:
            from .database import table_is_activated

            command.update({field: text(values.get(field), field, True) for field in DETAIL_FIELDS
                            if field != "location" or not table_is_activated(db)})
            command.setdefault("location", None)
        proposed = {
            "id": asset_id or new_id, "model_id": model_id, "sequence": sequence,
            "device_class_id": model["device_class_id"], "model_revision": model["revision"],
            "model_identifier": model["generated_identifier"],
            "status": {"retired": "retired", "deleted": "deleted"}.get(event, "active"),
            "generated_identifier": row["generated_identifier"] if row else None,
            "revision": row["revision"] if row else 0,
            "display_name": row["display_name"] if row else command["display_name"],
        }
        return command, proposed

    def _build(self, db, values, *, asset_id=None, new_id=None):
        command, proposed = self._asset_command(db, values, asset_id=asset_id, new_id=new_id)
        plan = plan_assets(db, action={"event": command["event"], "row": proposed})
        return command, plan

    def _register_asset(self, db, command, change, now):
        asset_id = change["id"]
        pair = (command["model_id"], int(command["sequence"]))
        db.execute("INSERT INTO physical_asset_identities VALUES (?,?)", (asset_id, now))
        db.execute(
            """INSERT INTO physical_asset_sequence_allocations
               (model_id, sequence, asset_id, allocated_at) VALUES (?,?,?,?)""", (*pair, asset_id, now),
        )
        db.execute(
            """INSERT INTO physical_assets
               (id, model_id, sequence, generated_identifier, status, display_name, serial_number, location, notes)
               VALUES (?,?,?,?,'active',?,?,?,?)""",
            (asset_id, *pair, change["new"], *(command[field] for field in DETAIL_FIELDS)),
        )
        _event(db, asset_id, change["revision"] + 1, "created", now, resulting=pair)
        return asset_id

    def preview(self, values, asset_id=None, *, new_id=None, db=None):
        if asset_id is None:
            new_id = new_id or str(uuid4())
        with read_snapshot(self.path, db=db) as db:
            command, plan = self._build(db, values, asset_id=asset_id, new_id=new_id)
        previous, intended, _ = plan["dependencies"][0]
        return {
            "command": command, "asset_changes": plan["changes"], "entity_plan": plan["entities"],
            "digest": snapshot_digest(command, plan),
            "assignment": {"previous": previous if asset_id else None, "intended": intended},
        }

    def commit_preview(self, preview, *, db=None, entity_id_for=None):
        submitted = preview["command"]
        try:
            with (connect(self.path, write=True) if db is None else nullcontext(db)) as db:
                command, plan = self._build(
                    db, submitted, asset_id=submitted["asset_id"], new_id=submitted["new_id"]
                )
                if snapshot_digest(command, plan) != preview["digest"]:
                    raise ValidationError("This preview is stale. Review the recalculated change.")
                preview["observation_evidence"] = plan["entities"]["groups"].get("observation_evidence")
                change = plan["changes"][0]
                event, asset_id = command["event"], change["id"]
                pair = (command["model_id"], int(command["sequence"]))
                revision = change["revision"] + 1
                now = datetime.now(UTC).isoformat()
                if event == "created":
                    self._register_asset(db, command, change, now)
                else:
                    current = _current(db, asset_id, command["revision"])
                    prior = (current["model_id"], current["sequence"])
                    if event in ("retired", "deleted"):
                        self._finish_lifecycle(db, asset_id, event, pair, revision, now, plan["entities"])
                        return asset_id
                    if event != "reactivated":
                        db.execute(
                            """INSERT INTO physical_asset_sequence_allocations
                               (model_id, sequence, asset_id, allocated_at) VALUES (?,?,?,?)""",
                            (*pair, asset_id, now),
                        )
                    stage_assets(db, plan)
                    db.execute(
                        """UPDATE physical_assets SET model_id=?, sequence=?, generated_identifier=?,
                           status='active', retired_at=NULL, revision=? WHERE id=?""",
                        (*pair, change["new"], revision, asset_id),
                    )
                    record_identifier(db, change, revision, now)
                    _event(db, asset_id, revision, event, now, prior, pair)
                finish_entities(db, plan["entities"], now=now, entity_id_for=entity_id_for)
                verify_impact(db)
                return asset_id
        except sqlite3.IntegrityError as error:
            raise translated(error) from None

    def _finish_lifecycle(self, db, asset_id, event, pair, revision, now, entity_plan):
        finish_entities(db, entity_plan, now=now)
        if event == "deleted":
            _event(db, asset_id, revision, event, now, pair)
            db.execute("DELETE FROM physical_assets WHERE id=?", (asset_id,))
        else:
            db.execute(
                "UPDATE physical_assets SET status='retired', retired_at=?, revision=? WHERE id=?",
                (now, revision, asset_id),
            )
            _event(db, asset_id, revision, event, now, pair, pair)
        verify_impact(db)

    def apply(self, asset_id, values, *, db=None):
        action = values.get("action")
        if action not in ("edit", "retire", "delete"):
            raise ValidationError("Choose a supported asset action.")
        try:
            with (connect(self.path, write=True) if db is None else nullcontext(db)) as db:
                row = _current(db, asset_id, values.get("revision"))
                if action != "delete" and row["status"] != "active":
                    raise ValidationError("Retired assets are read-only until reactivated.")
                if action == "edit":
                    from .database import table_is_activated

                    active_catalogue = table_is_activated(db)
                    details = [row[field] if field == "location" and active_catalogue else
                               text(values.get(field), field, True) for field in DETAIL_FIELDS]
                    db.execute(
                        """UPDATE physical_assets SET display_name=?, serial_number=?, location=?,
                           notes=?, revision=revision+1 WHERE id=?""", (*details, asset_id),
                    )
                    return
                event = {"retire": "retired", "delete": "deleted"}[action]
                _, plan = self._build(db, dict(values, event=event), asset_id=asset_id)
                if plan["entities"]["changes"]:
                    raise ValidationError("Review the generated Expected Entity changes before confirming.")
                self._finish_lifecycle(
                    db, asset_id, event, (row["model_id"], row["sequence"]), row["revision"] + 1,
                    datetime.now(UTC).isoformat(), plan["entities"],
                )
        except sqlite3.IntegrityError as error:
            raise translated(error) from None

    def format(self, class_id):
        with connect(self.path) as db:
            owner = db.execute("SELECT * FROM device_classes WHERE id=?", (class_id,)).fetchone()
            return owner, _format(db, class_id)

    def _format_plan(self, db, class_id, values):
        owner = db.execute("SELECT revision FROM device_classes WHERE id=?", (class_id,)).fetchone()
        if not owner:
            raise ValidationError("This device class no longer exists.")
        current = _format(db, class_id)
        revision = integer(values.get("revision", 0), "revision", 0)
        if revision != (current["revision"] if current else 0):
            raise ValidationError("The suffix changed in another session. Reload it before saving.")
        remove = values.get("remove") in (True, "yes")
        if remove and (
            not current or db.execute(
                """SELECT 1 FROM physical_assets a JOIN models m ON m.id=a.model_id
                   WHERE m.device_class_id=?""", (class_id,),
            ).fetchone()
        ):
            raise ValidationError("Only a configured suffix with no active or retired assets can be removed.")
        separator = "" if remove else values.get("separator")
        if separator not in ("", "_"):
            raise ValidationError("Choose no separator or one underscore.", "separator")
        width = 1 if remove else integer(values.get("minimum_width"), "minimum_width", 1)
        if width > 19:
            raise ValidationError("Use a minimum width from 1 to 19.", "minimum_width")
        command = {
            "device_class_id": class_id, "owner_revision": owner["revision"], "revision": revision,
            "remove": remove, "separator": separator, "minimum_width": width,
        }
        return command, plan_assets(db, suffix=command)

    def preview_format(self, class_id, values, *, db=None):
        with read_snapshot(self.path, db=db) as db:
            command, plan = self._format_plan(db, class_id, values)
        return {
            "command": command, "asset_changes": plan["changes"], "entity_plan": plan["entities"],
            "digest": snapshot_digest(command, plan),
        }

    def commit_format(self, preview, *, db=None, entity_id_for=None):
        submitted = preview["command"]
        class_id = submitted["device_class_id"]
        try:
            with (connect(self.path, write=True) if db is None else nullcontext(db)) as db:
                command, plan = self._format_plan(db, class_id, submitted)
                if snapshot_digest(command, plan) != preview["digest"]:
                    raise ValidationError("This preview is stale. Review the recalculated suffix impact.")
                stage_assets(db, plan)
                if command["remove"]:
                    db.execute(
                        "DELETE FROM device_class_asset_sequence_formats WHERE device_class_id=?", (class_id,)
                    )
                else:
                    db.execute(
                        """INSERT INTO device_class_asset_sequence_formats
                           (device_class_id, separator, minimum_width) VALUES (?,?,?)
                           ON CONFLICT(device_class_id) DO UPDATE SET separator=excluded.separator,
                           minimum_width=excluded.minimum_width, revision=revision+1""",
                        (class_id, command["separator"], command["minimum_width"]),
                    )
                preview["observation_evidence"] = plan["entities"]["groups"].get("observation_evidence")
                finish_asset_impact(db, plan, entity_id_for=entity_id_for)
        except sqlite3.IntegrityError as error:
            raise translated(error) from None
