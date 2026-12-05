"""Schema 6 catalogue tables and shared Expected Entity reservations."""

import sqlite3

from .asset_schema import _RESTRICT, _REVISION, _utc
from .entity_schema import (
    _DESCRIPTION, _EVENT_REVISION, _RETIRED, _STATUS, _identifier, _uuid,
)

_DEFERRED = "ON UPDATE NO ACTION ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED"
_ENTITY_COLUMNS = "id,asset_id,expected_entity_id,revision,status,retired_at"
_STAGING = "__hasset_rekey__"


def _staged(column, kind):
    prefix = f"{_STAGING}{kind}_"
    nonce = f"substr({column},{len(prefix) + 1},32)"
    owner = f"substr({column},{len(prefix) + 34})"
    return f"""instr({column},char(0))=0 AND substr({column},1,{len(prefix)})='{prefix}'
        AND {nonce} NOT GLOB '*[^0-9a-f]*'
        AND substr({column},{len(prefix) + 33},1)='_'
        AND ({_uuid(owner)})"""


def _object_id(column):
    return f"""length({column}) BETWEEN 1 AND 255 AND instr({column},char(0))=0
        AND {column} NOT GLOB '*[^a-z0-9_]*'
        AND {column} NOT GLOB '_*' AND {column} NOT GLOB '*_'"""


def _full_id(column):
    return f"({_identifier(column)}) OR ({_staged(column, 'identifier')})"


def _member_type(group_column):
    return f"""CHECK(
        (member_type='asset_entity' AND asset_entity_id IS NOT NULL AND {group_column} IS NULL) OR
        (member_type='group' AND asset_entity_id IS NULL AND {group_column} IS NOT NULL)
    )"""


def _anchor(table):
    return f"""CREATE TABLE {table} (
        id TEXT NOT NULL PRIMARY KEY CHECK({_uuid('id')}),
        created_at TEXT NOT NULL CHECK({_utc('created_at')})
    )"""


_ASSET_ENTITIES = f"""CREATE TABLE expected_entities (
    id TEXT NOT NULL PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES physical_assets(id) {_RESTRICT},
    expected_entity_id TEXT NOT NULL COLLATE BINARY UNIQUE CHECK({_full_id('expected_entity_id')}),
    revision {_REVISION}, {_STATUS}, {_RETIRED},
    FOREIGN KEY(id,asset_id) REFERENCES expected_entity_identities(id,asset_id) {_RESTRICT},
    FOREIGN KEY(expected_entity_id,id)
        REFERENCES expected_entity_identifiers(expected_entity_id,asset_entity_id) {_DEFERRED}
)"""

_GROUP_TABLES = (
    _anchor("group_identities"),
    f"""CREATE TABLE groups (
        id TEXT NOT NULL PRIMARY KEY REFERENCES group_identities(id) {_RESTRICT},
        group_class_id TEXT NOT NULL REFERENCES group_classes(id) {_RESTRICT},
        controller_id TEXT NOT NULL REFERENCES controllers(id) {_RESTRICT},
        domain_id TEXT NOT NULL REFERENCES domains(id) {_RESTRICT},
        technical_id TEXT NOT NULL CHECK({_object_id('technical_id')}),
        group_identifier TEXT NOT NULL COLLATE BINARY UNIQUE CHECK(
            ({_object_id('group_identifier')}) OR ({_staged('group_identifier', 'group')})),
        expected_entity_id TEXT NOT NULL COLLATE BINARY CHECK({_full_id('expected_entity_id')}),
        display_name TEXT NOT NULL CHECK(length(trim(display_name))>0 AND display_name=trim(display_name)),
        {_DESCRIPTION}, revision {_REVISION}, {_STATUS}, {_RETIRED},
        FOREIGN KEY(expected_entity_id,id)
            REFERENCES expected_entity_identifiers(expected_entity_id,group_id) {_DEFERRED}
    )""",
    f"""CREATE TABLE group_identifier_history (
        group_id TEXT NOT NULL REFERENCES group_identities(id) {_RESTRICT},
        event_revision {_EVENT_REVISION},
        occurred_at TEXT NOT NULL CHECK({_utc('occurred_at')}),
        prior_group_identifier TEXT NOT NULL CHECK({_object_id('prior_group_identifier')}),
        resulting_group_identifier TEXT NOT NULL CHECK({_object_id('resulting_group_identifier')}),
        prior_expected_entity_id TEXT NOT NULL CHECK({_identifier('prior_expected_entity_id')}),
        resulting_expected_entity_id TEXT NOT NULL CHECK({_identifier('resulting_expected_entity_id')}),
        cause TEXT NOT NULL CHECK(length(trim(cause))>0),
        CHECK(prior_group_identifier<>resulting_group_identifier OR
              prior_expected_entity_id<>resulting_expected_entity_id),
        PRIMARY KEY(group_id,event_revision)
    )""",
    f"""CREATE TABLE group_events (
        group_id TEXT NOT NULL REFERENCES group_identities(id) {_RESTRICT},
        event_revision {_EVENT_REVISION},
        event_kind TEXT NOT NULL CHECK(event_kind IN (
            'created','edited','retired','reactivated','deleted','membership_changed')),
        occurred_at TEXT NOT NULL CHECK({_utc('occurred_at')}),
        cause TEXT NOT NULL CHECK(length(trim(cause))>0),
        CHECK((event_kind='created')=(event_revision=1)),
        PRIMARY KEY(group_id,event_revision)
    )""",
    f"""CREATE TABLE expected_entity_identifiers (
        expected_entity_id TEXT NOT NULL COLLATE BINARY PRIMARY KEY CHECK({_full_id('expected_entity_id')}),
        asset_entity_id TEXT UNIQUE REFERENCES expected_entities(id) {_DEFERRED},
        group_id TEXT UNIQUE REFERENCES groups(id) {_DEFERRED},
        CHECK((asset_entity_id IS NOT NULL)+(group_id IS NOT NULL)=1),
        UNIQUE(expected_entity_id,asset_entity_id),
        UNIQUE(expected_entity_id,group_id)
    )""",
    _anchor("group_membership_identities"),
    f"""CREATE TABLE group_memberships (
        id TEXT NOT NULL PRIMARY KEY REFERENCES group_membership_identities(id) {_RESTRICT},
        owner_group_id TEXT NOT NULL REFERENCES groups(id) {_RESTRICT},
        member_type TEXT NOT NULL CHECK(member_type IN ('asset_entity','group')),
        asset_entity_id TEXT REFERENCES expected_entities(id) {_RESTRICT},
        member_group_id TEXT REFERENCES groups(id) {_RESTRICT},
        {_member_type('member_group_id')},
        CHECK(owner_group_id<>member_group_id)
    )""",
    f"""CREATE TABLE group_membership_events (
        membership_id TEXT NOT NULL REFERENCES group_membership_identities(id) {_RESTRICT},
        event_revision {_EVENT_REVISION},
        event_kind TEXT NOT NULL CHECK(event_kind IN ('added','removed')),
        occurred_at TEXT NOT NULL CHECK({_utc('occurred_at')}),
        owner_group_id TEXT NOT NULL REFERENCES group_identities(id) {_RESTRICT},
        member_type TEXT NOT NULL CHECK(member_type IN ('asset_entity','group')),
        asset_entity_id TEXT REFERENCES expected_entity_identities(id) {_RESTRICT},
        member_group_id TEXT REFERENCES group_identities(id) {_RESTRICT},
        {_member_type('member_group_id')},
        CHECK(owner_group_id<>member_group_id),
        CHECK((event_kind='added' AND event_revision=1) OR
              (event_kind='removed' AND event_revision=2)),
        PRIMARY KEY(membership_id,event_revision)
    )""",
)

_ASSET_OBJECT_NAMES = (
    "expected_entities_asset_status",
    "expected_entities_immutable_identity",
    "expected_entities_no_resurrection",
)
_GROUP_INDEXES = (
    "CREATE INDEX groups_status ON groups(status)",
    "CREATE INDEX groups_group_class ON groups(group_class_id)",
    "CREATE INDEX groups_controller ON groups(controller_id)",
    "CREATE INDEX groups_domain ON groups(domain_id)",
    "CREATE INDEX group_memberships_owner ON group_memberships(owner_group_id)",
    "CREATE INDEX group_memberships_asset_entity ON group_memberships(asset_entity_id)",
    "CREATE INDEX group_memberships_member_group ON group_memberships(member_group_id)",
    """CREATE UNIQUE INDEX group_memberships_unique_asset
       ON group_memberships(owner_group_id,asset_entity_id) WHERE member_type='asset_entity'""",
    """CREATE UNIQUE INDEX group_memberships_unique_group
       ON group_memberships(owner_group_id,member_group_id) WHERE member_type='group'""",
)

_RETAINED_KEYS = {
    "group_identities": "id=NEW.id",
    "group_identifier_history": "group_id=NEW.group_id AND event_revision=NEW.event_revision",
    "group_events": "group_id=NEW.group_id AND event_revision=NEW.event_revision",
    "group_membership_identities": "id=NEW.id",
    "group_membership_events": "membership_id=NEW.membership_id AND event_revision=NEW.event_revision",
}
_GROUP_TRIGGERS = (
    *(
        f"""CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table}
        BEGIN SELECT RAISE(ABORT,'group records are retained'); END"""
        for table in _RETAINED_KEYS
        for action in ("UPDATE", "DELETE")
    ),
    *(
        f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
        WHEN EXISTS(SELECT 1 FROM {table} WHERE {condition})
        BEGIN SELECT RAISE(ABORT,'group records are retained'); END"""
        for table, condition in _RETAINED_KEYS.items()
    ),
    """CREATE TRIGGER groups_immutable_identity BEFORE UPDATE OF id ON groups
       BEGIN SELECT RAISE(ABORT,'immutable group identity'); END""",
    """CREATE TRIGGER group_memberships_immutable_edge BEFORE UPDATE ON group_memberships
       BEGIN SELECT RAISE(ABORT,'immutable membership edge'); END""",
    """CREATE TRIGGER groups_no_replace BEFORE INSERT ON groups
       WHEN EXISTS(SELECT 1 FROM groups WHERE id=NEW.id OR group_identifier=NEW.group_identifier)
       BEGIN SELECT RAISE(ABORT,'existing groups cannot be replaced'); END""",
    """CREATE TRIGGER group_memberships_no_replace BEFORE INSERT ON group_memberships
       WHEN EXISTS(SELECT 1 FROM group_memberships
                   WHERE id=NEW.id OR (owner_group_id=NEW.owner_group_id AND
                       (asset_entity_id=NEW.asset_entity_id OR member_group_id=NEW.member_group_id)))
       BEGIN SELECT RAISE(ABORT,'existing memberships cannot be replaced'); END""",
    """CREATE TRIGGER groups_no_resurrection BEFORE INSERT ON groups
       WHEN EXISTS(SELECT 1 FROM group_events WHERE group_id=NEW.id AND event_kind='deleted')
       BEGIN SELECT RAISE(ABORT,'deleted group identity cannot be reused'); END""",
    """CREATE TRIGGER group_memberships_no_resurrection BEFORE INSERT ON group_memberships
       WHEN EXISTS(SELECT 1 FROM group_membership_events WHERE membership_id=NEW.id AND event_kind='removed')
       BEGIN SELECT RAISE(ABORT,'removed membership identity cannot be reused'); END""",
)


def rebuild_group_schema(db):
    """Install schema 6 and backfill reservations inside the caller's transaction."""
    asset_objects = [
        db.execute("SELECT sql FROM sqlite_schema WHERE name=?", (name,)).fetchone()[0]
        for name in _ASSET_OBJECT_NAMES
    ]
    db.execute("ALTER TABLE expected_entities RENAME TO expected_entities_v5")
    db.execute(_ASSET_ENTITIES)
    for sql in _GROUP_TABLES:
        db.execute(sql)
    db.execute(
        f"""INSERT INTO expected_entities ({_ENTITY_COLUMNS})
            SELECT {_ENTITY_COLUMNS} FROM expected_entities_v5"""
    )
    db.execute(
        """INSERT INTO expected_entity_identifiers (expected_entity_id,asset_entity_id)
           SELECT expected_entity_id,id FROM expected_entities"""
    )
    if db.execute(
        f"""SELECT {_ENTITY_COLUMNS} FROM expected_entities_v5
            EXCEPT SELECT {_ENTITY_COLUMNS} FROM expected_entities"""
    ).fetchone() or db.execute(
        """SELECT (SELECT count(*) FROM expected_entities_v5)
               <> (SELECT count(*) FROM expected_entities)"""
    ).fetchone()[0]:
        raise sqlite3.IntegrityError("Schema 6 migration changed existing Expected Entities")
    db.execute("DROP TABLE expected_entities_v5")
    for sql in (*asset_objects, *_GROUP_INDEXES, *_GROUP_TRIGGERS):
        db.execute(sql)


def verify_group_state(db):
    """Check derivation, reciprocal reservations and all retained nesting edges."""
    if db.execute(
        """WITH owners AS (
               SELECT expected_entity_id,id AS asset_entity_id,NULL AS group_id FROM expected_entities
               UNION ALL
               SELECT expected_entity_id,NULL,id FROM groups
           ), missing AS (
               SELECT * FROM owners EXCEPT SELECT * FROM expected_entity_identifiers
           ), unexpected AS (
               SELECT * FROM expected_entity_identifiers EXCEPT SELECT * FROM owners
           )
           SELECT 1 FROM missing UNION ALL SELECT 1 FROM unexpected LIMIT 1"""
    ).fetchone():
        raise sqlite3.IntegrityError("Expected Entity reservations do not match their owners")
    if db.execute(
        """SELECT 1 FROM expected_entity_identifiers
           WHERE substr(expected_entity_id,1,?)=?
           UNION ALL SELECT 1 FROM groups WHERE substr(group_identifier,1,?)=? LIMIT 1""",
        (len(_STAGING), _STAGING, len(_STAGING), _STAGING),
    ).fetchone():
        raise sqlite3.IntegrityError("Reserved rekey identifiers remain")
    if db.execute(
        """SELECT 1 FROM groups g
           JOIN group_classes cl ON cl.id=g.group_class_id
           JOIN controllers c ON c.id=g.controller_id
           JOIN domains d ON d.id=g.domain_id
           WHERE g.status='active' AND (
               g.group_identifier<>cl.code||c.code||'_'||g.technical_id OR
               g.expected_entity_id<>d.code||'.'||g.group_identifier
           ) LIMIT 1"""
    ).fetchone():
        raise sqlite3.IntegrityError("Active Group identifiers do not match their references")
    if db.execute(
        """WITH RECURSIVE reachable(owner_id,member_id) AS (
               SELECT owner_group_id,member_group_id FROM group_memberships WHERE member_type='group'
               UNION
               SELECT r.owner_id,m.member_group_id FROM reachable r
               JOIN group_memberships m ON m.owner_group_id=r.member_id AND m.member_type='group'
           )
           SELECT 1 FROM reachable WHERE owner_id=member_id LIMIT 1"""
    ).fetchone():
        raise sqlite3.IntegrityError("Group membership contains a cycle")
