"""Group commands and typed direct membership."""

from collections import Counter, defaultdict, deque
from contextlib import nullcontext
from datetime import UTC, datetime
import sqlite3
from uuid import uuid4

from .asset_impact import snapshot_digest
from .catalogue import Catalogue, ValidationError, integer, text, translated
from .database import DATABASE_PATH, connect, read_snapshot
from .group_impact import DIRECT_EDGES, GROUP_ROWS, REFERENCES, finish_groups, plan_group_impact, render_group, stage_groups

_PAGE_SIZE = 25
_MEMBER_CHOICES = """SELECT 'asset_entity:'||e.id AS key, e.id, 'asset_entity' AS member_type,
    e.expected_entity_id AS identifier, d.name, e.status, e.revision,
    a.id AS asset_id, a.generated_identifier AS asset_identifier
    FROM expected_entities e JOIN expected_entity_identities i ON i.id=e.id
    JOIN expected_entity_definitions d ON d.id=i.definition_id
    JOIN physical_assets a ON a.id=e.asset_id
    UNION ALL
    SELECT 'group:'||g.id,g.id,'group',g.expected_entity_id,g.display_name,g.status,g.revision,NULL,NULL
    FROM groups g"""
_TEXT_FIELDS = ("technical_id", "display_name", "description")
_FIELDS = tuple(field for field, _ in REFERENCES.values()) + _TEXT_FIELDS


def _review(command, result):
    return {"command": command, "impact": result, "digest": snapshot_digest(command, result)}


def _get_group(db, group_id):
    row = db.execute(GROUP_ROWS + " WHERE g.id=?", (group_id,)).fetchone()
    if row is None:
        raise ValidationError("This Group no longer exists.")
    return dict(row)


def _check_revision(current, submitted):
    if current["revision"] != integer(submitted.get("revision"), "revision", 1):
        raise ValidationError("This Group changed in another session. Reload before saving.")


def _member_key(row):
    return f"{row['member_type']}:{row['asset_entity_id'] or row['member_group_id']}"


def _validate_graph(edges):
    outgoing = defaultdict(list)
    incoming_counts = Counter()
    for owner, member in edges:
        outgoing[owner].append(member)
        incoming_counts[member] += 1
        incoming_counts.setdefault(owner, 0)
    ready = deque(node for node, count in incoming_counts.items() if count == 0)
    visited = 0
    while ready:
        owner = ready.popleft()
        visited += 1
        for member in outgoing[owner]:
            incoming_counts[member] -= 1
            if incoming_counts[member] == 0:
                ready.append(member)
    if visited != len(incoming_counts):
        raise ValidationError("These memberships would create a cycle, including retained inactive memberships.",
                              "members")


def _planned_memberships(db, submitted):
    group = _get_group(db, submitted.get("group_id"))
    _check_revision(group, submitted)
    if group["status"] != "active":
        raise ValidationError("Reactivate this Group before changing its outgoing memberships.")
    selected = submitted.get("members", ())
    if not isinstance(selected, (tuple, list)) or not all(isinstance(key, str) for key in selected):
        raise ValidationError("Select available Group or asset-derived Entity members.", "members")
    if len(set(selected)) != len(selected):
        raise ValidationError("Select each direct member only once.", "members")
    own_id = group["id"]
    if f"group:{own_id}" in selected:
        raise ValidationError("A Group cannot contain itself.", "members")
    options = {row["key"]: dict(row) for row in db.execute(_MEMBER_CHOICES)}
    if any(key not in options for key in selected):
        raise ValidationError("One or more selected members are no longer available.", "members")
    rows = [dict(row) for row in db.execute(DIRECT_EDGES + " ORDER BY m.id")]
    existing = {_member_key(row): row for row in rows if row["owner_group_id"] == own_id}
    graph = [(row["owner_group_id"], row["member_group_id"]) for row in rows
             if row["member_type"] == "group" and row["owner_group_id"] != own_id]
    graph.extend((own_id, options[key]["id"]) for key in selected if options[key]["member_type"] == "group")
    _validate_graph(graph)
    command = dict(kind="membership", group_id=own_id, revision=group["revision"], members=sorted(selected))
    return command, {
        "group": group, "edges": rows,
        "final": [options[key] for key in command["members"]],
        "added": [options[key] for key in sorted(set(selected) - existing.keys())],
        "removed": [existing[key] for key in sorted(existing.keys() - set(selected))],
    }


def _finish_memberships(db, result, now):
    group = result["group"]
    owner = group["id"]
    if result["added"] or result["removed"]:
        revision = group["revision"] + 1
        db.execute("UPDATE groups SET revision=? WHERE id=?", (revision, owner))
        db.execute("INSERT INTO group_events VALUES (?,?,'membership_changed',?,'membership')",
                   (owner, revision, now))
    for row in result["removed"]:
        db.execute("INSERT INTO group_membership_events VALUES (?,2,'removed',?,?,?,?,?)", (
            row["id"], now, owner, row["member_type"], row["asset_entity_id"], row["member_group_id"],
        ))
        db.execute("DELETE FROM group_memberships WHERE id=?", (row["id"],))
    for row in result["added"]:
        member_id = row.get("new_id") or str(uuid4())
        targets = (row["id"], None) if row["member_type"] == "asset_entity" else (None, row["id"])
        db.execute("INSERT INTO group_membership_identities VALUES (?,?)", (member_id, now))
        db.execute("INSERT INTO group_memberships VALUES (?,?,?,?,?)",
                   (member_id, owner, row["member_type"], *targets))
        db.execute("INSERT INTO group_membership_events VALUES (?,1,'added',?,?,?,?,?)",
                   (member_id, now, owner, row["member_type"], *targets))
    return owner


class GroupCatalogue:
    def __init__(self, path=DATABASE_PATH):
        self.path = path

    def _group_candidate(self, db, submitted, *, new_id=None):
        group_id, action = submitted.get("group_id"), submitted.get("action")
        current = _get_group(db, group_id) if group_id else None
        if current:
            _check_revision(current, submitted)
        allowed = ("create",) if current is None else (
            ("edit", "retire", "delete") if current["status"] == "active" else ("reactivate", "delete")
        )
        if action not in allowed:
            raise ValidationError("Choose an action available for the Group’s current status.")
        proposed = None
        if action in ("create", "edit", "reactivate"):
            values = current if action == "reactivate" else submitted
            proposed = {
                "id": group_id or new_id, "status": "active", "technical_id": values.get("technical_id"),
                "display_name": text(values.get("display_name"), "display_name"),
                "description": text(values.get("description"), "description", True),
            }
            for table, (field, label) in REFERENCES.items():
                reference = db.execute(f"SELECT * FROM {table} WHERE id=?", (values.get(field),)).fetchone()
                if reference is None:
                    raise ValidationError(f"Select an existing {label.replace('_', ' ').title()}.", field)
                proposed.update({field: reference["id"], f"{label}_code": reference["code"],
                                 f"{label}_revision": reference["revision"]})
            proposed = render_group(proposed)
        elif action == "retire":
            proposed = dict(current, status="retired")
        else:
            if db.execute("SELECT 1 FROM group_identifier_history WHERE group_id=?", (group_id,)).fetchone():
                raise ValidationError("This Group has retained identifier history. Retire it instead.")
            if db.execute("SELECT 1 FROM group_memberships WHERE owner_group_id=?", (group_id,)).fetchone():
                if current["status"] == "retired":
                    raise ValidationError("Reactivate this Group, then remove its outgoing memberships before deleting.")
                raise ValidationError("Remove this Group’s outgoing memberships before deleting.")
            if db.execute("SELECT 1 FROM group_memberships WHERE member_group_id=?", (group_id,)).fetchone():
                raise ValidationError("Remove incoming memberships from their owning Groups before deleting.")
        event = {"create": "created", "edit": "edited", "retire": "retired",
                 "reactivate": "reactivated", "delete": "deleted"}[action]
        command = dict(kind="group", action=action, group_id=group_id,
                       revision=current["revision"] if current else None)
        if action in ("create", "edit"):
            command.update((key, proposed[key]) for key in _FIELDS)
        if action == "edit" and all(current[key] == proposed[key] for key in _FIELDS):
            return command, None
        return command, {
            "key": group_id or new_id or "new", "old": current, "new": proposed, "event": event, "cause": action,
        }

    def _group_plan(self, db, submitted):
        command, change = self._group_candidate(db, submitted)
        if change is None:
            return command, {"changes": [], "members": [], "holders": []}
        return command, plan_group_impact(db, change=change)

    def _reference_plan(self, db, submitted):
        table, reference_id = submitted["table"], submitted["reference_id"]
        if table not in ("controllers", "group_classes"):
            raise ValidationError("This reference does not support Group code changes.")
        current = db.execute(f"SELECT * FROM {table} WHERE id=?", (reference_id,)).fetchone()
        if current is None:
            raise ValidationError("This reference record no longer exists.")
        store = Catalogue(self.path)
        proposed = store._save_register(table, submitted["values"], reference_id,
                                        impact_db=db, preview=True)
        command = dict(kind="reference", table=table, reference_id=reference_id, values={
            key: proposed[key] for key in ("code", "display_name", "description", "revision")
        })
        return command, dict(plan_group_impact(db, reference=(table, proposed)),
                             current_reference=dict(current), final_reference=proposed)

    def _plan(self, db, submitted):
        kind = submitted.get("kind")
        if kind == "membership":
            return _planned_memberships(db, submitted)
        if kind == "reference":
            return self._reference_plan(db, submitted)
        return self._group_plan(db, submitted)

    def preview(self, submitted, *, db=None):
        with read_snapshot(self.path, db=db) as db:
            return _review(*self._plan(db, submitted))

    def save_group(self, submitted):
        """Apply display-only edits immediately and return previews for the other actions."""
        try:
            with connect(self.path, write=True) as db:
                command, result = self._group_plan(db, submitted)
                if command["action"] == "edit":
                    if not result["changes"]:
                        return None
                    change = result["changes"][0]
                    if all(change["old"][key] == change["new"][key] for key in _FIELDS[:-2]):
                        finish_groups(db, result, datetime.now(UTC).isoformat())
                        return None
                return _review(command, result)
        except sqlite3.IntegrityError as error:
            raise translated(error) from None

    def commit(self, preview, *, db=None, new_id=None):
        try:
            with (connect(self.path, write=True) if db is None else nullcontext(db)) as db:
                command, result = self._plan(db, preview["command"])
                if snapshot_digest(command, result) != preview["digest"]:
                    raise ValidationError("This preview is stale. Review the recalculated change.")
                now = datetime.now(UTC).isoformat()
                if command["kind"] == "membership":
                    return _finish_memberships(db, result, now)
                stage_groups(db, result)
                if command["kind"] == "reference":
                    Catalogue(self.path)._save_register(
                        command["table"], command["values"], command["reference_id"], impact_db=db,
                    )
                preview["observation_evidence"] = result.get("observation_evidence")
                return finish_groups(db, result, now, new_id=new_id) or command.get("group_id")
        except sqlite3.IntegrityError as error:
            raise translated(error) from None

    def options(self):
        store = Catalogue(self.path)
        return {field: store.list_register(table) for table, (field, _) in REFERENCES.items()}

    def list_groups(self, filters, *, db=None, count_only=False, with_count=False):
        conditions, params = [], []
        status = filters.get("status", "active")
        if status not in ("active", "retired", "all"):
            raise ValidationError("Choose Active, Retired or All.", "status")
        if status != "all":
            conditions.append("g.status=?")
            params.append(status)
        for field, _ in REFERENCES.values():
            if filters.get(field):
                conditions.append(f"g.{field}=?")
                params.append(filters[field])
        q = filters.get("q", "").strip().casefold()
        if q:
            fields = ("group_identifier", "expected_entity_id", "display_name", "description")
            conditions.append("(" + " OR ".join(f"instr(casefold(coalesce(g.{field},'')),?)>0"
                                               for field in fields) + ")")
            params.extend([q] * len(fields))
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        sort = {
            "identifier": "g.group_identifier", "domain": "d.code", "name": "casefold(g.display_name)",
            "members": "total_members", "status": "g.status",
        }.get(filters.get("sort"), "g.group_identifier")
        direction = "DESC" if filters.get("direction") == "desc" else "ASC"
        page = integer(filters.get("page", "1"), "page", 1)
        select, sources = GROUP_ROWS.split("FROM groups", maxsplit=1)
        with read_snapshot(self.path, db=db) as db:
            count = db.execute(f"SELECT count(*) FROM groups{sources}{where}", params).fetchone()[0]
            if count_only:
                return count
            pages = max(1, (count + _PAGE_SIZE - 1) // _PAGE_SIZE)
            page = min(page, pages)
            rows = db.execute(
                f"""{select},
                    (SELECT count(*) FROM group_memberships m WHERE m.owner_group_id=g.id) AS total_members,
                    (SELECT count(*) FROM group_memberships m
                     LEFT JOIN expected_entities e ON e.id=m.asset_entity_id
                     LEFT JOIN groups child ON child.id=m.member_group_id
                     WHERE m.owner_group_id=g.id AND g.status='active'
                     AND coalesce(e.status,child.status)='active') AS active_members
                    FROM groups{sources}{where} ORDER BY {sort} {direction},g.id LIMIT ? OFFSET ?""",
                (*params, _PAGE_SIZE, (page - 1) * _PAGE_SIZE),
            ).fetchall()
        return (rows, page, pages, count) if with_count else (rows, page, pages)

    def get(self, group_id):
        with connect(self.path) as db:
            db.execute("BEGIN")
            row = db.execute(GROUP_ROWS + " WHERE g.id=?", (group_id,)).fetchone()
            if not row:
                return None
            return dict(
                row,
                members=db.execute(DIRECT_EDGES + " WHERE m.owner_group_id=? ORDER BY identifier,m.id",
                                   (group_id,)).fetchall(),
                containing=db.execute(DIRECT_EDGES + " WHERE m.member_group_id=? ORDER BY owner_identifier,m.id",
                                      (group_id,)).fetchall(),
                history=db.execute("SELECT * FROM group_identifier_history WHERE group_id=? ORDER BY event_revision DESC",
                                   (group_id,)).fetchall(),
                events=db.execute("SELECT * FROM group_events WHERE group_id=? ORDER BY event_revision DESC",
                                  (group_id,)).fetchall(),
                membership_history=db.execute(
                    """SELECT * FROM group_membership_events WHERE owner_group_id=?
                       ORDER BY occurred_at DESC,membership_id,event_revision DESC""", (group_id,),
                ).fetchall(),
            )

    def choices(self, group_id):
        with connect(self.path) as db:
            return db.execute(
                f"SELECT * FROM ({_MEMBER_CHOICES}) WHERE key<>? ORDER BY member_type,identifier,id",
                (f"group:{group_id}",),
            ).fetchall()
