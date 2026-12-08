"""Plan and commit explicit typed links between expected and observed records."""

from datetime import UTC, datetime
from uuid import uuid4

from .asset_impact import snapshot_digest
from .catalogue import ValidationError
from .database import DATABASE_PATH, connect
from .ha_refresh import capture_status
from .ha_registers import observed

_TARGETS = {
    "asset": (
        "physical_assets", "asset_id", "generated_identifier", "display_name",
        "physical_asset_identities",
    ),
    "entity": (
        "expected_entities", "expected_entity_id", "expected_entity_id", "name",
        "expected_entity_identities",
    ),
    "group": ("groups", "group_id", "expected_entity_id", "display_name", "group_identities"),
}


class AssociationPreviewChanged(ValidationError):
    """The association needs a fresh explicit confirmation."""


def _target_query(kind):
    table, _, full_id, name, _ = _TARGETS[kind]
    if kind == "entity":
        return """
            SELECT r.id,r.expected_entity_id AS identifier,d.name,r.status,r.revision,k.asset_id
            FROM expected_entities AS r
            JOIN expected_entity_identities AS k ON k.id=r.id
            JOIN expected_entity_definitions AS d ON d.id=k.definition_id
        """
    model = ",r.model_id" if kind == "asset" else ""
    return f"SELECT r.id,r.{full_id} AS identifier,r.{name} AS name,r.status,r.revision{model} FROM {table} AS r"


def target_options(db, observed_kind, query):
    options = []
    for kind in ("asset",) if observed_kind == "devices" else ("entity", "group"):
        options.extend(
            dict(row, kind=kind) for row in db.execute(
                "SELECT * FROM (" + _target_query(kind) + ") WHERE status='active' "
                "AND (instr(lower(identifier),lower(?))>0 OR instr(lower(name),lower(?))>0) "
                "ORDER BY identifier,id LIMIT 50",
                (query[:128], query[:128]),
            )
        )
    return options


def _lookup_target(db, kind, identifier):
    row = db.execute(_target_query(kind) + " WHERE r.id=?", (identifier,)).fetchone()
    if row is None:
        raise ValidationError("The expected record is unavailable.")
    return dict(row, kind=kind)


def _existing_links(db, kind, observation_id, target_kind, target_id):
    if kind == "devices":
        links = db.execute(
            "SELECT id,device_id AS observation_id,asset_id,revision "
            "FROM ha_device_associations WHERE device_id=?", (observation_id,)
        )
        return [dict(row, target_kind="asset", target_id=row["asset_id"]) for row in links]
    if target_kind is None:
        statement = "entity_id=?"
        arguments = (observation_id,)
    else:
        column = _TARGETS[target_kind][1]
        statement = f"entity_id=? OR {column}=?"
        arguments = (observation_id, target_id)
    rows = db.execute(
        "SELECT id,entity_id AS observation_id,expected_entity_id,group_id,revision "
        f"FROM ha_entity_associations WHERE {statement} ORDER BY id", arguments
    )
    return [
        dict(row, target_kind="group" if row["group_id"] else "entity",
             target_id=row["group_id"] or row["expected_entity_id"])
        for row in rows
    ]


def _material_observation(record, kind):
    keys = (
        "id", "epoch", "identifier", "display_name", "presence",
        "scope_reason", "flag_revision", "integration_id",
    )
    if kind == "entities":
        keys += ("device_id",)
    return {key: record[key] for key in keys}


def _plan(db, command, *, capture=None):
    kind = command["kind"]
    if kind not in ("devices", "entities"):
        raise ValidationError("Choose an observed Device or Entity.")
    action = command["action"]
    if action not in ("create", "remove", "reassign"):
        raise ValidationError("Choose an association action.")
    row = observed(db, kind, command["observation_id"])
    if row is None:
        raise ValidationError("The observed record is unavailable.")
    target_kind, target_id = command["target_kind"], command["target_id"]
    target = None
    if action == "remove":
        if target_kind is not None or target_id is not None:
            raise ValidationError("Select the link to remove from its observed record.")
    else:
        if (kind == "devices" and target_kind != "asset") or (
            kind == "entities" and target_kind not in ("entity", "group")
        ):
            raise ValidationError("Choose a compatible expected record.")
        target = _lookup_target(db, target_kind, target_id)
        if target["status"] != "active":
            raise ValidationError("Choose an active expected record.")
        if row["presence"] != "Present" or row["scope_reason"] != "In scope":
            raise ValidationError("The observed record must be present and in scope.")
        if kind == "entities" and (
            target["identifier"].partition(".")[0] != row["identifier"].partition(".")[0]
        ):
            raise ValidationError("The expected and observed entity domains must match.")

    links = _existing_links(db, kind, row["id"], target_kind, target_id)
    if action == "create" and links:
        raise ValidationError("An endpoint is already linked. Review an explicit reassignment.")
    if action in ("reassign", "remove") and not links:
        raise ValidationError("There is no existing link for this action.")
    if target and any(
        link["observation_id"] == row["id"] and link["target_id"] == target_id
        and link["target_kind"] == target_kind for link in links
    ):
        raise ValidationError("These records are already associated.")
    removed = []
    for link in links:
        old_observation = observed(db, kind, link["observation_id"])
        old_expected = _lookup_target(db, link["target_kind"], link["target_id"])
        removed.append({
            **link, "observation": _material_observation(old_observation, kind),
            "expected": old_expected,
        })

    current = (capture if capture is not None else capture_status(db)) if target else None
    if target and current["generation"] is None:
        raise ValidationError("A successful observation in the current identity epoch is required.")
    evidence = {
        "generation": current["generation"]["id"],
        "captured_at": current["generation"]["capture_finished_at"],
        "freshness": current["freshness"],
    } if target else None
    impact = {
        "observation": _material_observation(row, kind), "target": target, "removed": removed,
    }
    if action == "remove":
        # Unlinking must remain available after a refresh, scope or lifecycle change.
        blocking = {"removed": [
            {field: link[field] for field in ("id", "observation_id", "target_kind", "target_id", "revision")}
            for link in removed
        ]}
    else:
        blocking = impact
    return {
        "command": command, "digest": snapshot_digest(command, blocking), "impact": impact,
        "evidence": evidence,
    }


def preview_association(command, path=DATABASE_PATH):
    with connect(path) as db:
        db.execute("BEGIN")
        return _plan(db, command)


def _record(db, kind, identifier, observation_id, target_kind, target_id, action, evidence, now):
    column = _TARGETS[target_kind][1]
    observation_column = "device_id" if kind == "devices" else "entity_id"
    db.execute(
        f"""INSERT INTO ha_association_events
            (id,association_id,kind,action,occurred_at,{observation_column},{column},generation_id,freshness)
            VALUES (?,?,?,?,?,?,?,?,?)""",
        (str(uuid4()), identifier, "device" if kind == "devices" else "entity", action,
         now, observation_id, target_id, evidence["generation"] if evidence else None,
         evidence["freshness"] if evidence else None),
    )


def apply_association(db, preview):
    """Apply the verified link plan using the caller's SQLite writer transaction."""
    command = preview["command"]
    fresh = _plan(db, command)
    if fresh["digest"] != preview["digest"]:
        raise AssociationPreviewChanged("An endpoint or link changed. Confirm a new preview.")
    evidence = fresh["evidence"]
    if evidence and evidence["freshness"] == "stale" and preview["freshness"] != "stale":
        raise AssociationPreviewChanged("The last observation is now stale. Review the warning before confirming.")

    action, kind = command["action"], command["kind"]
    now = datetime.now(UTC).isoformat()
    table = "ha_device_associations" if kind == "devices" else "ha_entity_associations"
    for prior in fresh["impact"]["removed"]:
        db.execute(f"DELETE FROM {table} WHERE id=?", (prior["id"],))
        _record(
            db, kind, prior["id"], prior["observation_id"], prior["target_kind"],
            prior["target_id"], "remove", None, now,
        )
    if action == "remove":
        return None
    return create_association(db, fresh, str(uuid4()), now)


def create_association(db, plan, identifier, now):
    """Insert a validated link and its audit event in the caller's transaction."""
    command, evidence = plan["command"], plan["evidence"]
    action, kind = command["action"], command["kind"]
    table = "ha_device_associations" if kind == "devices" else "ha_entity_associations"
    db.execute(
        "INSERT INTO ha_association_identities(id,kind) VALUES (?,?)",
        (identifier, "device" if kind == "devices" else "entity"),
    )
    target_kind, target_id = command["target_kind"], command["target_id"]
    observation_column = "device_id" if kind == "devices" else "entity_id"
    column = _TARGETS[target_kind][1]
    db.execute(
        f"INSERT INTO {table}(id,{observation_column},{column}) VALUES (?,?,?)",
        (identifier, command["observation_id"], target_id),
    )
    _record(db, kind, identifier, command["observation_id"], target_kind, target_id, action, evidence, now)
    return identifier


def commit_association(preview, path=DATABASE_PATH):
    with connect(path, write=True) as db:
        return apply_association(db, preview)
