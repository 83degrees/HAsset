"""Final Group identities and the shared Expected Entity namespace."""

import re
from uuid import uuid4

from .catalogue import DOMAIN_CODE, ValidationError
from .ha_catalogue_impact import association_dependency, observed_identifier_evidence

OBJECT_ID = re.compile(r"[a-z0-9](?:[a-z0-9_]*[a-z0-9])?")
REFERENCES = {
    "group_classes": ("group_class_id", "group_class"),
    "controllers": ("controller_id", "controller"),
    "domains": ("domain_id", "domain"),
}
GROUP_ROWS = """SELECT g.*, cl.code AS group_class_code, cl.revision AS group_class_revision,
    cl.display_name AS group_class_name, c.code AS controller_code, c.revision AS controller_revision,
    c.display_name AS controller_name, d.code AS domain_code, d.revision AS domain_revision
    FROM groups g JOIN group_classes cl ON cl.id=g.group_class_id
    JOIN controllers c ON c.id=g.controller_id JOIN domains d ON d.id=g.domain_id"""

DIRECT_EDGES = """SELECT m.*, coalesce(e.expected_entity_id,g.expected_entity_id) AS identifier,
    coalesce(d.name,g.display_name) AS name, coalesce(e.status,g.status) AS member_status,
    owner.status AS owner_status, owner.group_identifier AS owner_identifier,
    owner.display_name AS owner_name, a.generated_identifier AS asset_identifier
    FROM group_memberships m JOIN groups owner ON owner.id=m.owner_group_id
    LEFT JOIN groups g ON g.id=m.member_group_id
    LEFT JOIN expected_entities e ON e.id=m.asset_entity_id
    LEFT JOIN expected_entity_identities i ON i.id=e.id
    LEFT JOIN expected_entity_definitions d ON d.id=i.definition_id
    LEFT JOIN physical_assets a ON a.id=e.asset_id"""

_ASSET_HOLDERS = """SELECT e.id,e.expected_entity_id,e.status,a.id AS asset_id,
    a.generated_identifier AS asset,d.name AS definition FROM expected_entities e
    JOIN expected_entity_identities i ON i.id=e.id
    JOIN expected_entity_definitions d ON d.id=i.definition_id
    JOIN physical_assets a ON a.id=e.asset_id"""


def render_group(row):
    technical_id = row["technical_id"]
    if not isinstance(technical_id, str) or len(technical_id) > 255 or not OBJECT_ID.fullmatch(technical_id):
        raise ValidationError("Enter up to 255 lowercase letters, digits or internal underscores.",
                              "technical_id")
    identifier = f"{row['group_class_code']}{row['controller_code']}_{technical_id}"
    domain = row["domain_code"]
    full_id = f"{domain}.{identifier}"
    if len(full_id) > 255 or len(domain) > 64 or not DOMAIN_CODE.fullmatch(domain) or not OBJECT_ID.fullmatch(identifier):
        raise ValidationError(
            f"Group {row['display_name']} must produce a valid full ID of at most 255 characters.",
            "technical_id",
        )
    return dict(row, group_identifier=identifier, expected_entity_id=full_id)


def _collision(message, field, *claimants):
    error = ValidationError(message, field)
    error.claimants = claimants
    return error


def plan_group_impact(db, *, reference=None, change=None, changes=(), entity_changes=()):
    current = {row["id"]: dict(row) for row in db.execute(GROUP_ROWS + " ORDER BY g.id")}
    final = current.copy()
    events = []
    field = "code" if reference else None
    if reference:
        table, record = reference
        fk, label = REFERENCES[table]
        for key, row in current.items():
            if row[fk] == record["id"] and row["status"] == "active":
                proposed = render_group(dict(row, **{f"{label}_code": record["code"]}))
                if proposed["expected_entity_id"] != row["expected_entity_id"]:
                    final[key] = proposed
                    events.append({"old": row, "new": proposed, "event": "edited", "cause": table})
    for change in (*changes, *((change,) if change else ())):
        if change["event"] in {"created", "edited"}:
            field = "technical_id"
        key = change["key"]
        proposed = change["new"]
        if proposed:
            final[key] = proposed
        else:
            del final[key]
        events.append({name: change[name] for name in ("old", "new", "event", "cause", "key")})

    by_group_id = {}
    for row in final.values():
        identifier = row["group_identifier"]
        if identifier in by_group_id:
            other = by_group_id[identifier]
            raise _collision(
                f"Group identifier {identifier} is used by {other['display_name']} "
                f"({other['status']}) and {row['display_name']} ({row['status']}).",
                field,
                *((item.get("id"), "group", item["display_name"]) for item in (other, row)),
            )
        by_group_id[identifier] = row

    current_assets = {row["id"]: dict(row) for row in db.execute(_ASSET_HOLDERS + " ORDER BY e.id")}
    assets = current_assets.copy()
    for row in entity_changes:
        if row["new"] is None:
            del assets[row["id"]]
        else:
            assets[row["id"] or (row["asset_id"], row["definition_id"])] = dict(
                row, expected_entity_id=row["new"],
            )
    holders = {}
    for row in assets.values():
        label = f"Asset-derived {row['definition']} on {row['asset']} ({row['status']})"
        holders[row["expected_entity_id"]] = (row["asset_id"], "asset", label)
    for row in final.values():
        identifier = row["expected_entity_id"]
        label = f"Group-derived {row['display_name']} ({row['status']})"
        group = (row.get("id"), "group", label)
        if identifier in holders:
            first = holders[identifier]
            raise _collision(
                f"Expected entity ID {identifier} is claimed by {first[2]} and {label}. Resolve the collision before saving.",
                field, first, group,
            )
        holders[identifier] = group

    ids = {event["old"]["id"] for event in events if event["old"]}
    changing_assets = {row["id"]: row for row in entity_changes if row["id"]}
    candidate_ids = {key for row in entity_changes for key in (row["old"], row["new"]) if key}
    candidate_ids.update(
        row["expected_entity_id"] for event in events for row in (event["old"], event["new"]) if row
    )
    edges = [
        dict(row) for row in db.execute(DIRECT_EDGES + " ORDER BY m.id")
        if row["owner_group_id"] in ids or row["member_group_id"] in ids
        or row["asset_entity_id"] in changing_assets
    ] if ids or changing_assets else []
    members = []
    for row in edges:
        owner = final[row["owner_group_id"]]
        member = final.get(row["member_group_id"]) or changing_assets.get(row["asset_entity_id"])
        new_status = member["status"] if member else row["member_status"]
        members.append(dict(row, final_owner_status=owner["status"], final_member_status=new_status))
    dependencies = []
    candidates = []
    for event in events:
        old, new = event["old"], event["new"]
        if old is not None:
            final_id = new["expected_entity_id"] if new else None
            dependency = association_dependency(
                db, "group", old["id"], final_id,
                enforce_domain=bool(new and (event["event"] == "reactivated" or (
                    old["expected_entity_id"].partition(".")[0] != final_id.partition(".")[0]
                ))),
            )
            if dependency:
                dependencies.append(dependency)
        if new and (old is None or new["expected_entity_id"] != old["expected_entity_id"] or event["event"] == "reactivated"):
            candidates.append(("group", old["id"] if old else None, new["expected_entity_id"]))
    if reference and reference[0] == "domains":
        grouped = {event["old"]["id"] for event in events if event["old"]}
        for identifier, row in current.items():
            if identifier not in grouped and row["domain_id"] == reference[1]["id"]:
                dependency = association_dependency(db, "group", identifier, reference[1]["code"] + ".placeholder")
                if dependency:
                    dependencies.append(dependency)
    candidates.extend(("asset", row["id"], row["new"]) for row in entity_changes if row["new"] and (
        row["old"] != row["new"] or row["event"] == "reactivated"
    ))
    return {
        "changes": events, "members": members, "ha_dependencies": dependencies,
        "observation_evidence": observed_identifier_evidence(db, candidates),
        "holders": [
            dict(row) for row in db.execute(
                "SELECT * FROM expected_entity_identifiers ORDER BY expected_entity_id"
            ) if row["expected_entity_id"] in candidate_ids
        ],
    }


def stage_groups(db, plan):
    nonce = uuid4().hex
    for event in plan["changes"]:
        old, new = event["old"], event["new"]
        if old is None or new is None:
            continue
        if old["group_identifier"] != new["group_identifier"]:
            db.execute("UPDATE groups SET group_identifier=? WHERE id=?",
                       (f"__hasset_rekey__group_{nonce}_{old['id']}", old["id"]))
        if old["expected_entity_id"] != new["expected_entity_id"]:
            staged = f"__hasset_rekey__identifier_{nonce}_{old['id']}"
            db.execute("UPDATE groups SET expected_entity_id=? WHERE id=?", (staged, old["id"]))
            db.execute("UPDATE expected_entity_identifiers SET expected_entity_id=? WHERE group_id=?",
                       (staged, old["id"]))


def finish_groups(db, plan, now, *, new_id=None):
    group_id = None
    fields = ("group_class_id", "controller_id", "domain_id", "technical_id",
              "group_identifier", "expected_entity_id", "display_name", "description", "status")
    for change in plan["changes"]:
        old, new, event = change["old"], change["new"], change["event"]
        group_id = old["id"] if old else new_id or new.get("id") or str(uuid4())
        revision = old["revision"] + 1 if old else 1
        if new is None:
            db.execute("DELETE FROM groups WHERE id=?", (group_id,))
            db.execute("DELETE FROM expected_entity_identifiers WHERE group_id=?", (group_id,))
        elif old is None:
            db.execute("INSERT INTO group_identities VALUES (?,?)", (group_id, now))
            db.execute(
                """INSERT INTO groups (id,group_class_id,controller_id,domain_id,technical_id,
                   group_identifier,expected_entity_id,display_name,description,status)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (group_id, *(new[key] for key in fields)),
            )
            db.execute("INSERT INTO expected_entity_identifiers (expected_entity_id,group_id) VALUES (?,?)",
                       (new["expected_entity_id"], group_id))
        else:
            db.execute(
                """UPDATE groups SET group_class_id=?,controller_id=?,domain_id=?,technical_id=?,
                   group_identifier=?,expected_entity_id=?,display_name=?,description=?,status=?,
                   retired_at=?,revision=? WHERE id=?""",
                (*(new[key] for key in fields), now if event == "retired" else None, revision, group_id),
            )
            if old["expected_entity_id"] != new["expected_entity_id"]:
                db.execute("UPDATE expected_entity_identifiers SET expected_entity_id=? WHERE group_id=?",
                           (new["expected_entity_id"], group_id))
            if any(old[key] != new[key] for key in ("group_identifier", "expected_entity_id")):
                db.execute("INSERT INTO group_identifier_history VALUES (?,?,?,?,?,?,?,?)", (
                    group_id, revision, now, old["group_identifier"], new["group_identifier"],
                    old["expected_entity_id"], new["expected_entity_id"], change["cause"],
                ))
        db.execute("INSERT INTO group_events VALUES (?,?,?,?,?)",
                   (group_id, revision, event, now, change["cause"]))
    return group_id
