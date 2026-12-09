"""Schema 8 storage for current intentional differences."""

import sqlite3

from .asset_schema import _utc
from .entity_schema import _uuid


DEVICE_KINDS = ("device_name", "device_manufacturer", "device_model", "device_area", "device_missing")
ENTITY_KINDS = ("entity_id", "entity_name", "entity_device_consistency", "entity_missing")
MISSING_EDGE = "missing_direct_edge"
UNEXPECTED_EDGE = "unexpected_direct_edge"
MISSING_REPORTED_EDGE = "missing_reported_edge"
UNEXPECTED_REPORTED_EDGE = "unexpected_reported_edge"
MISSING_EDGE_KINDS = (MISSING_EDGE, MISSING_REPORTED_EDGE)
UNEXPECTED_EDGE_KINDS = (UNEXPECTED_EDGE, UNEXPECTED_REPORTED_EDGE)
REPORTED_EDGE_KINDS = (MISSING_REPORTED_EDGE, UNEXPECTED_REPORTED_EDGE)
EDGE_KINDS = (*MISSING_EDGE_KINDS, *UNEXPECTED_EDGE_KINDS)
_CASCADE = "ON UPDATE RESTRICT ON DELETE CASCADE"


def create_reconciliation_schema(db, *, reported=False):
    missing = f"kind IN ('{MISSING_EDGE}', '{MISSING_REPORTED_EDGE}')" if reported else f"kind='{MISSING_EDGE}'"
    unexpected = f"kind IN ('{UNEXPECTED_EDGE}', '{UNEXPECTED_REPORTED_EDGE}')" if reported else f"kind='{UNEXPECTED_EDGE}'"
    device_kinds = ", ".join(f"'{kind}'" for kind in DEVICE_KINDS)
    entity_kinds = ", ".join(f"'{kind}'" for kind in ENTITY_KINDS)
    db.execute(f"""CREATE TABLE reconciliation_acceptances (
        id TEXT NOT NULL PRIMARY KEY CHECK({_uuid('id')}),
        kind TEXT NOT NULL,
        device_association_id TEXT REFERENCES ha_device_associations(id) {_CASCADE},
        entity_association_id TEXT REFERENCES ha_entity_associations(id) {_CASCADE},
        owner_association_id TEXT REFERENCES ha_entity_associations(id) {_CASCADE},
        membership_id TEXT REFERENCES group_memberships(id) {_CASCADE},
        member_association_id TEXT REFERENCES ha_entity_associations(id) {_CASCADE},
        observed_member_id TEXT REFERENCES ha_entities(id) ON UPDATE RESTRICT ON DELETE RESTRICT,
        operands BLOB NOT NULL CHECK(typeof(operands)='blob' AND length(operands)>0),
        accepted_at TEXT NOT NULL CHECK({_utc('accepted_at')}),
        note TEXT CHECK(note IS NULL OR (typeof(note)='text' AND instr(note,char(0))=0)),
        CHECK(
            (kind IN ({device_kinds}) AND device_association_id IS NOT NULL
                AND entity_association_id IS NULL AND owner_association_id IS NULL
                AND membership_id IS NULL AND member_association_id IS NULL AND observed_member_id IS NULL)
            OR (kind IN ({entity_kinds}) AND entity_association_id IS NOT NULL
                AND device_association_id IS NULL AND owner_association_id IS NULL
                AND membership_id IS NULL AND member_association_id IS NULL AND observed_member_id IS NULL)
            OR ({missing} AND owner_association_id IS NOT NULL
                AND membership_id IS NOT NULL AND member_association_id IS NOT NULL
                AND device_association_id IS NULL AND entity_association_id IS NULL AND observed_member_id IS NULL)
            OR ({unexpected} AND owner_association_id IS NOT NULL
                AND observed_member_id IS NOT NULL AND device_association_id IS NULL
                AND entity_association_id IS NULL AND membership_id IS NULL AND member_association_id IS NULL)
        )
    )""")
    for family, columns, predicate in (
        ("device", "device_association_id, kind", "device_association_id IS NOT NULL"),
        ("entity", "entity_association_id, kind", "entity_association_id IS NOT NULL"),
        ("missing_edge", "owner_association_id, membership_id, kind", missing),
        ("unexpected_edge", "owner_association_id, observed_member_id, kind", unexpected),
    ):
        db.execute(f"""CREATE UNIQUE INDEX reconciliation_acceptances_{family}
            ON reconciliation_acceptances ({columns}) WHERE {predicate}""")
    for column in ("owner_association_id", "membership_id", "member_association_id", "observed_member_id"):
        db.execute(f"""CREATE INDEX reconciliation_acceptances_{column}
            ON reconciliation_acceptances ({column}) WHERE {column} IS NOT NULL""")
    db.execute("""CREATE TRIGGER reconciliation_acceptances_immutable_id
        BEFORE UPDATE OF id ON reconciliation_acceptances
        BEGIN SELECT RAISE(ABORT, 'immutable reconciliation acceptance identity'); END""")


def extend_reconciliation_schema(db):
    db.execute("CREATE TEMP TABLE prior_reconciliation_acceptances AS SELECT * FROM reconciliation_acceptances ORDER BY rowid")
    db.execute("DROP TABLE reconciliation_acceptances")
    create_reconciliation_schema(db, reported=True)
    db.execute("INSERT INTO reconciliation_acceptances SELECT * FROM prior_reconciliation_acceptances ORDER BY rowid")
    db.execute("DROP TABLE prior_reconciliation_acceptances")


def verify_acceptance_roles(db):
    invalid = db.execute("""SELECT 1
        FROM reconciliation_acceptances AS acceptance
        LEFT JOIN ha_entity_associations AS entity_link ON entity_link.id=acceptance.entity_association_id
        LEFT JOIN ha_entity_associations AS owner ON owner.id=acceptance.owner_association_id
        LEFT JOIN group_memberships AS edge ON edge.id=acceptance.membership_id
        LEFT JOIN ha_entity_associations AS member ON member.id=acceptance.member_association_id
        WHERE (acceptance.kind='entity_name' AND entity_link.group_id IS NULL)
        OR (acceptance.kind='entity_device_consistency' AND entity_link.expected_entity_id IS NULL)
        OR (acceptance.owner_association_id IS NOT NULL AND (
            owner.group_id IS NULL OR
            (acceptance.membership_id IS NOT NULL AND (
                edge.owner_group_id IS NOT owner.group_id OR
                edge.asset_entity_id IS NOT member.expected_entity_id OR
                edge.member_group_id IS NOT member.group_id
            ))
        )) LIMIT 1""").fetchone()
    if invalid:
        raise sqlite3.IntegrityError("Invalid reconciliation acceptance relationship")
