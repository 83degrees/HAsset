"""Revalidate stored acceptance evidence after the transaction's final material changes."""

import json

from .ha_registers import observed
from .reconciliation import _text, group_name
from .reconciliation_schema import MISSING_EDGE_KINDS, REPORTED_EDGE_KINDS


def _entity_target(db, link):
    if link["group_id"] is not None:
        return db.execute("SELECT * FROM groups WHERE id=?", (link["group_id"],)).fetchone()
    return db.execute("SELECT * FROM expected_entities WHERE id=?", (link["expected_entity_id"],)).fetchone()


def _entity_link(db, identity):
    return db.execute("SELECT * FROM ha_entity_associations WHERE id=?", (identity,)).fetchone()


def _domain_conflict(target, row):
    return target["expected_entity_id"].partition(".")[0] != row["entity_id"].partition(".")[0]


def _same_text(expected, actual, old):
    return expected == old[-2][1] and (_text(actual) is None or actual == old[-1][1])


def _device_valid(db, entry, epoch, generation, old):
    link = db.execute("SELECT * FROM ha_device_associations WHERE id=?", (entry["device_association_id"],)).fetchone()
    row = observed(db, "devices", link["device_id"])
    if row["epoch"] != epoch:
        return False
    present = row["last_generation_id"] == generation
    kind = entry["kind"]
    if kind == "device_missing":
        return not present
    if not present:
        return False
    asset = db.execute("""
        SELECT a.*, m.display_name AS model, m.manufacturer_id, f.display_name AS manufacturer
        FROM physical_assets AS a LEFT JOIN models AS m ON m.id=a.model_id
        LEFT JOIN manufacturers AS f ON f.id=m.manufacturer_id WHERE a.id=?
    """, (link["asset_id"],)).fetchone()
    if kind == "device_name":
        return _same_text(asset["display_name"], _text(row["name_by_user"]) or row["name"], old)
    if kind == "device_area":
        area = old[-3]
        known_source = row["effective_area_source"]
        if known_source is None and row["parent_device_key"] is not None and row["parent_device_id"] is None:
            # The parent could not be identified, so its prior area cannot be reassessed.
            return asset["location"] == old[-2][1]
        return (
            [known_source, row["effective_area_key"]] == area[1:]
            and _same_text(asset["location"], row["resolved_area_name"], old)
        )
    if row["is_child"] or asset["model_id"] != old[2][1]:
        return False
    if kind == "device_model":
        return _same_text(asset["model"], row["model"], old)
    return asset["manufacturer_id"] == old[3][1] and _same_text(asset["manufacturer"], row["manufacturer"], old)


def _entity_valid(db, target, row, kind, epoch, generation, old):
    if row["epoch"] != epoch or _domain_conflict(target, row):
        return False
    present = row["last_generation_id"] == generation
    if kind == "entity_missing":
        return not present
    if not present:
        return False
    if kind == "entity_id":
        return _same_text(target["expected_entity_id"], row["entity_id"], old)
    if kind == "entity_name":
        return _same_text(target["display_name"], group_name(row), old)
    if target["asset_id"] != old[2][1] or row["device_key"] is None:
        return False
    if row["device_id"] is None:
        prior_device = db.execute("SELECT native_key FROM ha_devices WHERE id=? AND epoch=?", (old[3][1], epoch)).fetchone()
        return prior_device is not None and row["device_key"] == prior_device["native_key"]
    return (
        row["device_id"] == old[3][1]
        and row["device_association_id"] == old[4][1]
        and row["device_asset_id"] == old[5][1]
    )


def _owner_coverage(db, owner, epoch, generation):
    return db.execute("""
        SELECT g.id, g.coverage, g.producer FROM ha_group_observations AS g
        JOIN ha_entity_claims AS c USING (generation_id, epoch, entity_id)
        WHERE g.generation_id=? AND g.epoch=? AND g.observation_id=? AND g.entity_id=?
          AND c.observation_id=g.observation_id
    """, (generation, epoch, owner["id"], owner["entity_id"])).fetchone()


def _member_evidence(db, group, generation):
    return db.execute("""
        SELECT m.member_entity_id, m.member_observation_id, c.observation_id AS claimed_id,
               e.id AS resolved_id
        FROM ha_group_members AS m
        LEFT JOIN ha_entity_claims AS c
          ON c.generation_id=? AND c.epoch=m.epoch AND c.entity_id=m.member_entity_id
        LEFT JOIN ha_entities AS e
          ON e.id=c.observation_id AND e.epoch=c.epoch AND e.entity_id=c.entity_id AND e.last_generation_id=c.generation_id
        WHERE m.group_id=?
    """, (generation, group["id"])).fetchall()


def _edge_valid(db, entry, epoch, generation, old):
    owner_link = _entity_link(db, entry["owner_association_id"])
    owner = observed(db, "entities", owner_link["entity_id"])
    if owner["epoch"] != epoch or _domain_conflict(_entity_target(db, owner_link), owner):
        return False
    if entry["kind"] in MISSING_EDGE_KINDS:
        member_link = _entity_link(db, entry["member_association_id"])
        member = observed(db, "entities", member_link["entity_id"])
        if member["epoch"] != epoch or _domain_conflict(_entity_target(db, member_link), member):
            return False
    else:
        member = observed(db, "entities", entry["observed_member_id"])
        if member["epoch"] != epoch or member["last_generation_id"] != generation:
            return False
        inverse = ["uuid", member["association_id"]] if member["association_id"] else ["no_association"]
        if inverse != old[3]:
            return False
        if member["association_id"] is not None:
            member_link = _entity_link(db, member["association_id"])
            if _domain_conflict(_entity_target(db, member_link), member):
                return False
            if db.execute("""
                SELECT 1 FROM group_memberships
                WHERE owner_group_id=? AND (asset_entity_id=? OR member_group_id=?)
            """, (owner_link["group_id"], member_link["expected_entity_id"], member_link["group_id"])).fetchone():
                return False
    group = _owner_coverage(db, owner, epoch, generation)
    if group is None:
        return True
    reported = entry["kind"] in REPORTED_EDGE_KINDS
    if reported and group["producer"] is not None and old[-1] != ["producer", group["producer"]]:
        return False
    if group["coverage"] not in {"reported", "direct"}:
        return True
    if reported != (group["coverage"] == "reported"):
        return False
    edges = _member_evidence(db, group, generation)
    resolved = {
        row["resolved_id"] for row in edges
        if row["resolved_id"] is not None and row["member_observation_id"] in (None, row["resolved_id"])
    }
    if entry["kind"] in MISSING_EDGE_KINDS:
        return member["id"] not in resolved
    if member["id"] in resolved:
        return True
    return any(
        row["member_entity_id"] == member["entity_id"] and row["resolved_id"] not in resolved for row in edges
    )


def invalid_acceptances(db):
    entries = db.execute("SELECT * FROM reconciliation_acceptances").fetchall()
    if not entries:
        return
    epoch, generation = db.execute("SELECT epoch,current_generation_id FROM ha_refresh_control").fetchone()
    for entry in entries:
        version, operands = json.loads(entry["operands"])
        if version != 1:
            raise ValueError("Unsupported reconciliation operand version")
        if entry["device_association_id"] is not None:
            valid = _device_valid(db, entry, epoch, generation, operands)
        elif entry["entity_association_id"] is not None:
            link = _entity_link(db, entry["entity_association_id"])
            row = observed(db, "entities", link["entity_id"])
            valid = _entity_valid(db, _entity_target(db, link), row, entry["kind"], epoch, generation, operands)
        else:
            valid = _edge_valid(db, entry, epoch, generation, operands)
        if not valid:
            yield entry["id"]


def revalidate_acceptances(db):
    from .database import table_is_activated

    if table_is_activated(db):
        return
    for identity in invalid_acceptances(db):
        db.execute("DELETE FROM reconciliation_acceptances WHERE id=?", (identity,))
