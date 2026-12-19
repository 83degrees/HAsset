"""Final namespace and lifecycle pass for Expected Entities."""

from collections import defaultdict
from datetime import UTC, datetime
from uuid import uuid4

from .catalogue_audit import entity_event
from .catalogue import DOMAIN_CODE, ValidationError
from .database import table_is_activated
from .group_impact import OBJECT_ID, finish_groups, plan_group_impact, stage_groups
from .ha_catalogue_impact import association_dependency

_DEFINITION_ROWS = """SELECT d.*, r.code AS domain_code, r.revision AS domain_revision
    FROM expected_entity_definitions d JOIN domains r ON r.id=d.domain_id"""
_LIVE_ROWS = """SELECT e.*, i.definition_id, d.model_id
    FROM expected_entities e JOIN expected_entity_identities i ON i.id=e.id
    JOIN expected_entity_definitions d ON d.id=i.definition_id"""
_ASSET_ROWS = """SELECT id,model_id,sequence,generated_identifier,display_name,status,revision
    FROM physical_assets"""


def render_entity_id(definition, asset):
    suffix = definition["suffix"]
    code = definition["domain_code"]
    obj = asset["generated_identifier"] + ("_" + suffix if suffix else "")
    result = f"{code}.{obj}"
    if len(result) > 255 or len(code) > 64 or not DOMAIN_CODE.fullmatch(code) or not OBJECT_ID.fullmatch(obj):
        raise ValidationError(
            f"Definition {definition['name']} and asset {asset['generated_identifier']} "
            "must produce a valid entity ID of at most 255 characters."
        )
    return result


def _restrictive_dependencies(db, table, ids, *, exclude=()):
    if not ids:
        return []
    blockers = []
    for (child,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"):
        if child in exclude:
            continue
        for fk in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (child,)):
            if fk["table"] != table or fk["to"] not in (None, "id"):
                continue
            child_sql = '"' + child.replace('"', '""') + '"'
            column = '"' + fk["from"].replace('"', '""') + '"'
            for row_id in ids:
                if db.execute(f"SELECT 1 FROM {child_sql} WHERE {column}=? LIMIT 1", (row_id,)).fetchone():
                    blockers.append((child, row_id))
    return blockers


def plan_entities(db, targets=(), *, cause="identifier_impact", affected_models=(),
                  definition=None, domain=None, group_change=None):
    """Plan changes with final asset data and stable pair keys for proposed rows."""
    if table_is_activated(db):
        return _plan_active_entities(db, targets, cause=cause, affected_models=affected_models,
                                     definition=definition, domain=domain, group_change=group_change)
    definitions = {
        row["id"]: dict(row) for row in db.execute(_DEFINITION_ROWS + " ORDER BY d.id")
    }
    if definition:
        affected_models = (*affected_models, definition["model_id"])
    if domain:
        affected_models = (*affected_models, *(
            row["model_id"] for row in definitions.values() if row["domain_id"] == domain["id"]
        ))
    live = {(row["asset_id"], row["definition_id"]): dict(row)
            for row in db.execute(_LIVE_ROWS + " ORDER BY e.asset_id,i.definition_id")}
    current_assets = {
        row["id"]: dict(row) for row in db.execute(_ASSET_ROWS + " ORDER BY id")
    }
    intended = {
        key: row for key, row in current_assets.items() if row["model_id"] in affected_models
    }
    intended.update((row["id"], row) for row in targets)
    final_definitions = dict(definitions)
    if definition:
        final_definitions[definition["id"]] = definition
    if domain:
        final_definitions = {
            key: dict(row, domain_code=domain["code"]) if row["domain_id"] == domain["id"] else row
            for key, row in definitions.items()
        }
    by_asset = defaultdict(dict)
    for (asset_id, definition_id), row in live.items():
        by_asset[asset_id][definition_id] = row
    active_by_model = defaultdict(set)
    for key, row in final_definitions.items():
        if row["status"] == "active":
            active_by_model[row["model_id"]].add(key)
    models = set(affected_models)
    states = {pair: row["status"] for pair, row in live.items()}
    changes = []
    final = {pair: row["expected_entity_id"] for pair, row in live.items()}
    for asset_id, asset in sorted(intended.items()):
        models.add(asset["model_id"])
        if asset_id in current_assets:
            models.add(current_assets[asset_id]["model_id"])
        existing = by_asset[asset_id]
        inherited = active_by_model[asset["model_id"]] if asset["status"] == "active" else set()
        for definition_id in sorted(existing.keys() | inherited):
            pair = (asset_id, definition_id)
            previous = existing.get(definition_id)
            old = previous["expected_entity_id"] if previous else None
            old_status = previous["status"] if previous else None
            item = final_definitions[definition_id]
            if asset["status"] == "deleted":
                status, new, event = None, None, "deleted"
                del final[pair]
            elif definition_id in inherited:
                status, new = "active", render_entity_id(item, asset)
                event = (
                    "created" if previous is None else
                    "reactivated" if old_status == "retired" else
                    "identifier_changed" if new != old else None
                )
                final[pair] = new
            else:
                status, new = "retired", old
                event = "retired" if old_status == "active" else None
            states[pair] = status
            if event:
                changes.append({
                    "id": previous["id"] if previous else None,
                    "asset_id": asset_id, "definition_id": definition_id,
                    "asset": asset["generated_identifier"], "definition": item["name"],
                    "old": old, "new": new, "old_status": old_status, "status": status,
                    "event": event, "cause": "identifier_impact" if event == "identifier_changed" else cause,
                    "revision": previous["revision"] + 1 if previous else 1,
                })
    holders = {}
    for pair, identifier in sorted(final.items()):
        other = holders.setdefault(identifier, pair)
        if other != pair:
            labels = []
            for asset_id, definition_id in (other, pair):
                asset = intended.get(asset_id, current_assets.get(asset_id))
                item = final_definitions[definition_id]
                labels.append(f"{item['name']} on {asset['generated_identifier']} ({states[(asset_id, definition_id)]}, asset {asset_id})")
            raise ValidationError(f"Expected entity ID {identifier} is claimed by {' and '.join(labels)}. Resolve the collision before saving.")
    candidates = {identifier for row in changes for identifier in (row["new"], row["old"]) if identifier}
    for asset_id, asset in sorted(intended.items()):
        if asset["status"] == "deleted":
            children = sorted(row["id"] for row in by_asset[asset_id].values())
            blockers = _restrictive_dependencies(db, "physical_assets", [asset_id],
                                                 exclude=("expected_entities",))
            blockers.extend(_restrictive_dependencies(
                db, "expected_entities", children, exclude=("expected_entity_identifiers",),
            ))
            if blockers:
                raise ValidationError("This asset or a generated entity has dependencies. Remove them or retire the asset.")
    relevant_definitions = [
        row for row in final_definitions.values() if row["model_id"] in models
    ]
    counts = {event: sum(row["event"] == event for row in changes)
              for event in ("created", "retired", "reactivated", "deleted")}
    counts["identifier_changed"] = sum(
        row["old"] is not None and row["new"] is not None and row["old"] != row["new"]
        for row in changes
    )
    model_inputs = [
        dict(row) for row in db.execute(
            """SELECT id,revision,manufacturer_id,device_class_id,generated_identifier
               FROM models ORDER BY id"""
        ) if row["id"] in models
    ]
    ha_dependencies = []
    for pair, row in sorted(live.items()):
        final_definition = final_definitions[pair[1]]
        changed = final.get(pair) != row["expected_entity_id"]
        domain_changed = final_definition["domain_code"] != definitions[pair[1]]["domain_code"]
        if changed or domain_changed or states[pair] != row["status"]:
            final_id = final.get(pair)
            if domain_changed and final_id is not None:
                final_id = final_definition["domain_code"] + "." + final_id.partition(".")[2]
            dependency = association_dependency(
                db, "asset", row["id"], final_id,
                enforce_domain=domain_changed or (row["status"] == "retired" and states[pair] == "active"),
            )
            if dependency:
                ha_dependencies.append(dependency)
    return {
        "changes": changes, "counts": counts, "models": model_inputs,
        "ha_dependencies": ha_dependencies,
        "groups": plan_group_impact(
            db, reference=("domains", domain) if domain else None,
            change=group_change, entity_changes=changes,
        ),
        "assets": [[current_assets.get(key), value] for key, value in sorted(intended.items())],
        "definitions": [dict(current=definitions.get(row["id"]), final=row)
                        for row in sorted(relevant_definitions, key=lambda item: item["id"])],
        "holders": [row for pair, row in sorted(live.items())
                    if pair[0] in intended or row["expected_entity_id"] in candidates],
    }


def _plan_active_entities(db, targets, *, cause, affected_models, definition, domain, group_change):
    definitions = {row["id"]: dict(row) for row in db.execute(_DEFINITION_ROWS)}
    assets = {row["id"]: dict(row) for row in db.execute(_ASSET_ROWS)}
    intended = {key: dict(row) for key, row in assets.items() if row["model_id"] in affected_models}
    intended.update((row["id"], row) for row in targets)
    for asset_id, asset in intended.items():
        if asset["status"] != "deleted":
            continue
        has_intent = db.execute("""SELECT 1 FROM staged_asset_selections WHERE asset_id=?
            UNION ALL SELECT 1 FROM staged_retired_asset_selections WHERE asset_id=?
            UNION ALL SELECT 1 FROM staged_expected_entities WHERE asset_id=? LIMIT 1""",
            (asset_id, asset_id, asset_id)).fetchone()
        if has_intent or _restrictive_dependencies(db, "physical_assets", (asset_id,)):
            raise ValidationError("This Asset has catalogue dependencies. Retire it to retain its identity and history.")
    if definition:
        definitions[definition["id"]] = definition
    if domain:
        definitions = {key: dict(row, domain_code=domain["code"]) if row["domain_id"] == domain["id"] else row
                       for key, row in definitions.items()}
    selections = defaultdict(set)
    for row in db.execute("SELECT asset_id,model_id,integration_id FROM staged_asset_selections"):
        final = intended.get(row["asset_id"])
        if final and final["model_id"] != row["model_id"]:
            raise ValidationError("Review the Asset's Integration selections before changing to another Model.")
        selections[row["asset_id"]].add(row["integration_id"])
    cells = {(row[0], row[1]) for row in db.execute("SELECT definition_id,integration_id FROM staged_definition_integrations")}
    integrations = dict(db.execute("SELECT id,code FROM staged_integrations"))
    changes, dependencies, holders = [], [], {}
    for row in db.execute("""SELECT e.*,s.definition_id,s.integration_id,s.concurrent
        FROM expected_entities e LEFT JOIN staged_expected_entities s ON s.id=e.id ORDER BY e.id"""):
        original = row["expected_entity_id"]
        identifier, status, event = original, row["status"], None
        if row["definition_id"] and (
            row["asset_id"] in intended
            or definition and definition["id"] == row["definition_id"]
            or domain and definitions[row["definition_id"]]["domain_id"] == domain["id"]
        ):
            asset = intended.get(row["asset_id"], assets[row["asset_id"]])
            item = definitions[row["definition_id"]]
            active = (asset["status"] == "active" and item["status"] == "active"
                      and asset["model_id"] == item["model_id"]
                      and row["integration_id"] in selections[asset["id"]]
                      and (item["id"], row["integration_id"]) in cells)
            if active:
                code = integrations[row["integration_id"]] if row["concurrent"] else None
                rendered = dict(asset, generated_identifier=asset["generated_identifier"] + ("_" + code if code else ""))
                identifier = render_entity_id(item, rendered)
                status = "active"
                event = ("reactivated" if row["status"] == "retired" else
                         "identifier_changed" if original != identifier else None)
            elif row["status"] == "active":
                event, status = "retired", "retired"
            if event:
                changes.append({
                    "id": row["id"], "asset_id": asset["id"], "definition_id": item["id"],
                    "asset": asset["generated_identifier"], "definition": item["name"],
                    "old": original, "new": identifier, "old_status": row["status"], "status": status, "event": event,
                    "cause": "identifier_impact" if event == "identifier_changed" else cause,
                    "revision": row["revision"] + 1, "target_entity": True,
                })
                dependency = association_dependency(db, "asset", row["id"], identifier, enforce_domain=(
                    original.partition(".")[0] != identifier.partition(".")[0] or event == "reactivated"
                ))
                if dependency:
                    dependencies.append(dependency)
        if identifier in holders:
            raise ValidationError(f"Expected entity ID {identifier} is claimed by {holders[identifier]} and {row['id']}.")
        holders[identifier] = row["id"]
    counts = {event: sum(row["event"] == event for row in changes)
              for event in ("created", "retired", "reactivated", "deleted", "identifier_changed")}
    return {
        "changes": changes, "counts": counts, "models": [], "ha_dependencies": dependencies,
        "groups": plan_group_impact(db, reference=("domains", domain) if domain else None,
                                    change=group_change, entity_changes=changes),
        "assets": [[assets.get(key), value] for key, value in sorted(intended.items())],
        "definitions": [definition] if definition else [], "holders": sorted(holders.items()),
    }


def stage_entities(db, plan):
    nonce = uuid4().hex
    for row in plan["changes"]:
        if row["id"] and row["new"] is not None and row["old"] != row["new"]:
            temporary_id = f"__hasset_rekey__identifier_{nonce}_{row['id']}"
            db.execute("UPDATE expected_entities SET expected_entity_id=? WHERE id=?",
                       (temporary_id, row["id"]))
            db.execute("UPDATE expected_entity_identifiers SET expected_entity_id=? WHERE asset_entity_id=?",
                       (temporary_id, row["id"]))
            if row.get("target_entity"):
                db.execute("UPDATE staged_expected_entities SET identifier=? WHERE id=?",
                           (f"__hasset_staged_rekey__{nonce}_{row['id']}", row["id"]))
    stage_groups(db, plan["groups"])


def finish_entities(db, plan, *, definition_id=None, now=None, entity_id_for=None):
    now = now or datetime.now(UTC).isoformat()
    for row in plan["changes"]:
        entity_id = row["id"]
        if row["event"] == "deleted":
            db.execute("DELETE FROM expected_entities WHERE id=?", (entity_id,))
            db.execute("DELETE FROM expected_entity_identifiers WHERE asset_entity_id=?", (entity_id,))
        elif row["event"] == "created":
            owner = definition_id if row["definition_id"] == "new" else row["definition_id"]
            entity_id = row.get("new_id")
            if entity_id is None:
                entity_id = entity_id_for(row["asset_id"], owner) if entity_id_for else str(uuid4())
            db.execute("INSERT INTO expected_entity_identities VALUES (?,?,?,?)",
                       (entity_id, row["asset_id"], owner, now))
            db.execute(
                """INSERT INTO expected_entities (id,asset_id,expected_entity_id,status)
                   VALUES (?,?,?,'active')""", (entity_id, row["asset_id"], row["new"]),
            )
            db.execute(
                "INSERT INTO expected_entity_identifiers (expected_entity_id,asset_entity_id) VALUES (?,?)",
                (row["new"], entity_id),
            )
        else:
            db.execute(
                """UPDATE expected_entities SET expected_entity_id=?,status=?,retired_at=?,revision=?
                   WHERE id=?""", (row["new"], row["status"],
                                   now if row["status"] == "retired" else None,
                                   row["revision"], entity_id),
            )
            if row["old"] != row["new"]:
                db.execute(
                    "UPDATE expected_entity_identifiers SET expected_entity_id=? WHERE asset_entity_id=?",
                    (row["new"], entity_id),
                )
        entity_event(db, entity_id, row["revision"], row["event"], row["cause"], now, row["old"], row["new"])
        if row.get("target_entity"):
            db.execute("UPDATE staged_expected_entities SET identifier=?,active=? WHERE id=?",
                       (row["new"], int(row["status"] == "active"), entity_id))
            record_active_identity_change(db, row, entity_id, now)
    finish_groups(db, plan["groups"], now)


def verify_entities(db):
    """Check committed candidates against current ownership and rendering inputs."""
    if table_is_activated(db):
        from .migration_activation import _verify_target

        _verify_target(db)
        return
    assets = {row["id"]: row for row in db.execute(_ASSET_ROWS)}
    definitions = {row["id"]: row for row in db.execute(_DEFINITION_ROWS)}
    for row in db.execute(_LIVE_ROWS):
        if row["expected_entity_id"].startswith("__hasset_rekey__"):
            raise ValidationError("The expected entity identifier update did not complete safely.")
        if row["status"] == "active":
            asset = assets[row["asset_id"]]
            item = definitions[row["definition_id"]]
            if (asset["status"] != "active" or item["status"] != "active"
                    or item["model_id"] != asset["model_id"]
                    or row["expected_entity_id"] != render_entity_id(item, asset)):
                raise ValidationError("Expected entities do not match current asset inheritance.")
    if db.execute(
        """SELECT 1 FROM physical_assets a JOIN expected_entity_definitions d ON d.model_id=a.model_id
           LEFT JOIN expected_entity_identities i ON i.asset_id=a.id AND i.definition_id=d.id
           LEFT JOIN expected_entities e ON e.id=i.id AND e.status='active'
           WHERE a.status='active' AND d.status='active' AND e.id IS NULL LIMIT 1"""
    ).fetchone():
        raise ValidationError("Expected entities are missing for a current asset definition.")


def record_active_identity_change(db, change, entity_id, now):
    """Keep the typed transition audit in the same write as the canonical event."""
    import json
    current = dict(db.execute("SELECT * FROM staged_expected_entities WHERE id=?", (entity_id,)).fetchone())
    command = str(uuid4())
    db.execute("""INSERT INTO staged_commands
        SELECT ?,coalesce(max(revision),0)+1,?,?,? FROM staged_commands""",
        (command, change["cause"], json.dumps({"selections": [
            {"asset": asset} for asset, in db.execute("SELECT DISTINCT asset_id FROM staged_asset_selections")
        ]}), now))
    prior = dict(current, identifier=change["old"], active=int(change["old_status"] == "active"))
    db.execute("INSERT INTO staged_identity_events VALUES (?,?,?,?)",
               (command, entity_id, json.dumps(prior), json.dumps(current)))
