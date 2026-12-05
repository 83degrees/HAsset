"""Schema 5 objects for Model-owned Expected Entities."""

from .asset_schema import _RESTRICT, _REVISION, _utc


def _uuid(column):
    return f"""length({column})=36 AND length(replace({column},'-',''))=32
        AND instr({column},char(0))=0 AND {column} NOT GLOB '*[^a-f0-9-]*'
        AND substr({column},9,1)='-' AND substr({column},14,1)='-'
        AND substr({column},19,1)='-' AND substr({column},24,1)='-'"""


def _domain(column):
    return f"""length({column}) BETWEEN 1 AND 64 AND instr({column},char(0))=0
        AND {column} NOT GLOB '*[^a-z0-9_]*' AND {column} NOT GLOB '_*'
        AND {column} NOT GLOB '*_' AND instr({column},'__')=0"""


def _identifier(column):
    domain = f"substr({column},1,instr({column},'.')-1)"
    obj = f"substr({column},instr({column},'.')+1)"
    return f"""length({column})<=255 AND ({_domain(domain)})
        AND length({obj})>0 AND instr({obj},char(0))=0
        AND {obj} NOT GLOB '*[^a-z0-9_]*'
        AND {obj} NOT GLOB '_*' AND {obj} NOT GLOB '*_'"""


_STATUS = """status TEXT NOT NULL CHECK(status IN ('active','retired')),
    retired_at TEXT,
    CHECK((status='retired')=(retired_at IS NOT NULL))"""
_RETIRED = f"CHECK(retired_at IS NULL OR {_utc('retired_at')})"
_DESCRIPTION = """description TEXT CHECK(description IS NULL OR
    (length(trim(description))>0 AND description=trim(description)))"""
_EVENT_REVISION = "INTEGER NOT NULL CHECK(typeof(event_revision)='integer' AND event_revision>0)"
_CAUSES = {
    "created": ("asset_registration", "asset_reactivation", "asset_reassignment",
                "definition_creation", "definition_restoration"),
    "identifier_changed": ("identifier_impact",),
    "retired": ("asset_retirement", "asset_reassignment", "definition_retirement"),
    "reactivated": ("asset_reactivation", "asset_reassignment", "definition_restoration"),
    "deleted": ("asset_deletion",),
}


def _cause_check():
    return " OR ".join(
        f"(event_kind='{kind}' AND cause IN ({','.join(repr(cause) for cause in causes)}))"
        for kind, causes in _CAUSES.items()
    )


_APPEND_ONLY = {
    "expected_entity_definitions": "id=NEW.id OR "
        "(model_id=NEW.model_id AND domain_id=NEW.domain_id AND suffix=NEW.suffix)",
    "expected_entity_definition_events": "definition_id=NEW.definition_id AND event_revision=NEW.event_revision",
    "expected_entity_identities": "id=NEW.id OR (asset_id=NEW.asset_id AND definition_id=NEW.definition_id)",
    "expected_entity_events": "entity_id=NEW.entity_id AND event_revision=NEW.event_revision",
}

SCHEMA_5 = [
    f"""CREATE TABLE domains (
        id TEXT NOT NULL PRIMARY KEY CHECK({_uuid('id')}),
        code TEXT NOT NULL COLLATE BINARY UNIQUE CHECK({_domain('code')}),
        display_name TEXT NOT NULL CHECK(length(trim(display_name))>0 AND display_name=trim(display_name)),
        {_DESCRIPTION}, revision {_REVISION}
    )""",
    f"""CREATE TABLE expected_entity_definitions (
        id TEXT NOT NULL PRIMARY KEY CHECK({_uuid('id')}),
        model_id TEXT NOT NULL REFERENCES models(id) {_RESTRICT},
        domain_id TEXT NOT NULL REFERENCES domains(id) {_RESTRICT},
        name TEXT NOT NULL CHECK(length(trim(name))>0 AND name=trim(name)),
        suffix TEXT NOT NULL COLLATE BINARY CHECK(instr(suffix,char(0))=0
            AND suffix NOT GLOB '*[^a-z0-9_]*' AND suffix NOT GLOB '*_'),
        {_DESCRIPTION}, revision {_REVISION}, {_STATUS}, {_RETIRED},
        UNIQUE(model_id,domain_id,suffix)
    )""",
    f"""CREATE TABLE expected_entity_definition_events (
        definition_id TEXT NOT NULL REFERENCES expected_entity_definitions(id) {_RESTRICT},
        event_revision {_EVENT_REVISION},
        event_kind TEXT NOT NULL CHECK(event_kind IN ('created','retired','restored')),
        occurred_at TEXT NOT NULL CHECK({_utc('occurred_at')}),
        CHECK((event_kind='created')=(event_revision=1)),
        PRIMARY KEY(definition_id,event_revision)
    )""",
    f"""CREATE TABLE expected_entity_identities (
        id TEXT NOT NULL PRIMARY KEY CHECK({_uuid('id')}),
        asset_id TEXT NOT NULL REFERENCES physical_asset_identities(id) {_RESTRICT},
        definition_id TEXT NOT NULL REFERENCES expected_entity_definitions(id) {_RESTRICT},
        created_at TEXT NOT NULL CHECK({_utc('created_at')}),
        CHECK(id<>asset_id AND id<>definition_id),
        UNIQUE(asset_id,definition_id), UNIQUE(id,asset_id)
    )""",
    f"""CREATE TABLE expected_entities (
        id TEXT NOT NULL PRIMARY KEY,
        asset_id TEXT NOT NULL REFERENCES physical_assets(id) {_RESTRICT},
        expected_entity_id TEXT NOT NULL COLLATE BINARY UNIQUE CHECK(
            ({_identifier('expected_entity_id')}) OR expected_entity_id GLOB '__hasset_rekey__entity_*'),
        revision {_REVISION}, {_STATUS}, {_RETIRED},
        FOREIGN KEY(id,asset_id) REFERENCES expected_entity_identities(id,asset_id) {_RESTRICT}
    )""",
    f"""CREATE TABLE expected_entity_events (
        entity_id TEXT NOT NULL REFERENCES expected_entity_identities(id) {_RESTRICT},
        event_revision {_EVENT_REVISION},
        event_kind TEXT NOT NULL,
        cause TEXT NOT NULL CHECK({_cause_check()}),
        occurred_at TEXT NOT NULL CHECK({_utc('occurred_at')}),
        prior_identifier TEXT CHECK(prior_identifier IS NULL OR ({_identifier('prior_identifier')})),
        resulting_identifier TEXT CHECK(resulting_identifier IS NULL OR ({_identifier('resulting_identifier')})),
        CHECK((event_kind='created')=(prior_identifier IS NULL)),
        CHECK((event_kind='created')=(event_revision=1)),
        CHECK((event_kind='deleted')=(resulting_identifier IS NULL)),
        CHECK(event_kind<>'retired' OR prior_identifier=resulting_identifier),
        CHECK(event_kind<>'identifier_changed' OR prior_identifier<>resulting_identifier),
        PRIMARY KEY(entity_id,event_revision)
    )""",
    "CREATE INDEX entity_definitions_model_status ON expected_entity_definitions(model_id,status)",
    "CREATE INDEX entity_definitions_domain ON expected_entity_definitions(domain_id)",
    "CREATE INDEX expected_entities_asset_status ON expected_entities(asset_id,status)",
    *[
        f"""CREATE TRIGGER {table}_immutable_identity BEFORE UPDATE OF {columns} ON {table}
        BEGIN SELECT RAISE(ABORT,'immutable entity identity'); END"""
        for table, columns in (
            ("domains", "id"), ("expected_entity_definitions", "id,model_id"),
            ("expected_entities", "id,asset_id"),
        )
    ],
    *[
        f"""CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table}
        BEGIN SELECT RAISE(ABORT,'entity records are retained'); END"""
        for table in _APPEND_ONLY
        for action in (("DELETE",) if table == "expected_entity_definitions" else ("UPDATE", "DELETE"))
    ],
    *[
        f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
        WHEN EXISTS(SELECT 1 FROM {table} WHERE {condition})
        BEGIN SELECT RAISE(ABORT,'entity records are retained'); END"""
        for table, condition in _APPEND_ONLY.items()
    ],
    """CREATE TRIGGER expected_entities_no_resurrection BEFORE INSERT ON expected_entities
        WHEN EXISTS(SELECT 1 FROM expected_entity_events WHERE entity_id=NEW.id AND event_kind='deleted')
        BEGIN SELECT RAISE(ABORT,'deleted entity identity cannot be reused'); END""",
]
