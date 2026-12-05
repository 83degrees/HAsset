"""Schema 4 objects for the Physical Assets register."""

_RESTRICT = "ON UPDATE RESTRICT ON DELETE RESTRICT"
_REVISION = "INTEGER NOT NULL DEFAULT 1 CHECK(typeof(revision)='integer' AND revision>0)"
_SEQUENCE = "INTEGER NOT NULL CHECK(typeof(sequence)='integer' AND sequence>0)"


def _utc(column):
    return f"""(
        substr({column}, -6)='+00:00'
        AND {column} GLOB '????-??-??T??:??:??*'
        AND datetime({column}) IS NOT NULL
    )"""


def _identifier(column):
    return f"""(
        length({column}) BETWEEN 1 AND 255
        AND instr({column}, char(0))=0
        AND {column} NOT GLOB '*[^a-z0-9_]*'
        AND {column} NOT GLOB '_*'
        AND {column} NOT GLOB '*_'
        AND instr({column}, '__')=0
    )"""


def _pair(prefix):
    return f"""FOREIGN KEY(asset_id, {prefix}model_id, {prefix}sequence)
        REFERENCES physical_asset_sequence_allocations(asset_id, model_id, sequence)
        {_RESTRICT}"""


_LEDGERS = {
    "physical_asset_identities": ("id",),
    "physical_asset_sequence_allocations": ("model_id", "sequence"),
    "physical_asset_identifier_history": ("asset_id", "change_revision"),
    "physical_asset_lifecycle_events": ("asset_id", "event_revision"),
}

SCHEMA_4 = [
    f"""CREATE TABLE device_class_asset_sequence_formats (
        device_class_id TEXT NOT NULL PRIMARY KEY REFERENCES device_classes(id) {_RESTRICT},
        separator TEXT NOT NULL CHECK(separator IN ('','_')),
        minimum_width INTEGER NOT NULL
            CHECK(typeof(minimum_width)='integer' AND minimum_width BETWEEN 1 AND 19),
        revision {_REVISION}
    )""",
    f"""CREATE TABLE physical_asset_identities (
        id TEXT NOT NULL PRIMARY KEY CHECK(
            length(id)=36 AND length(replace(id,'-',''))=32
            AND instr(id, char(0))=0
            AND id NOT GLOB '*[^a-f0-9-]*'
            AND substr(id,9,1)='-' AND substr(id,14,1)='-'
            AND substr(id,19,1)='-' AND substr(id,24,1)='-'
        ),
        created_at TEXT NOT NULL CHECK({_utc('created_at')})
    )""",
    f"""CREATE TABLE physical_asset_sequence_allocations (
        model_id TEXT NOT NULL REFERENCES models(id) {_RESTRICT},
        sequence {_SEQUENCE},
        asset_id TEXT NOT NULL REFERENCES physical_asset_identities(id) {_RESTRICT},
        allocated_at TEXT NOT NULL CHECK({_utc('allocated_at')}),
        PRIMARY KEY(model_id, sequence),
        UNIQUE(asset_id, model_id, sequence)
    )""",
    f"""CREATE TABLE physical_assets (
        id TEXT NOT NULL PRIMARY KEY REFERENCES physical_asset_identities(id) {_RESTRICT},
        model_id TEXT NOT NULL,
        sequence {_SEQUENCE},
        generated_identifier TEXT NOT NULL COLLATE BINARY UNIQUE
            CHECK({_identifier('generated_identifier')}
                OR generated_identifier GLOB '__hasset_rekey__*'),
        display_name TEXT,
        serial_number TEXT,
        location TEXT,
        notes TEXT,
        status TEXT NOT NULL CHECK(status IN ('active','retired')),
        retired_at TEXT CHECK(retired_at IS NULL OR {_utc('retired_at')}),
        revision {_REVISION},
        CHECK((status='retired')=(retired_at IS NOT NULL)),
        FOREIGN KEY(id, model_id, sequence)
            REFERENCES physical_asset_sequence_allocations(asset_id, model_id, sequence)
            {_RESTRICT}
    )""",
    f"""CREATE TABLE physical_asset_identifier_history (
        asset_id TEXT NOT NULL REFERENCES physical_assets(id) {_RESTRICT},
        change_revision INTEGER NOT NULL
            CHECK(typeof(change_revision)='integer' AND change_revision>0),
        prior_identifier TEXT NOT NULL CHECK({_identifier('prior_identifier')}),
        replaced_at TEXT NOT NULL CHECK({_utc('replaced_at')}),
        PRIMARY KEY(asset_id, change_revision)
    )""",
    f"""CREATE TABLE physical_asset_lifecycle_events (
        asset_id TEXT NOT NULL REFERENCES physical_asset_identities(id) {_RESTRICT},
        event_revision INTEGER NOT NULL
            CHECK(typeof(event_revision)='integer' AND event_revision>0),
        event_kind TEXT NOT NULL CHECK(event_kind IN
            ('created','retired','reactivated','model_reassigned','sequence_amended','deleted')),
        occurred_at TEXT NOT NULL CHECK({_utc('occurred_at')}),
        prior_model_id TEXT,
        prior_sequence INTEGER CHECK(prior_sequence IS NULL
            OR (typeof(prior_sequence)='integer' AND prior_sequence>0)),
        resulting_model_id TEXT,
        resulting_sequence INTEGER CHECK(resulting_sequence IS NULL
            OR (typeof(resulting_sequence)='integer' AND resulting_sequence>0)),
        CHECK((prior_model_id IS NULL)=(prior_sequence IS NULL)),
        CHECK((resulting_model_id IS NULL)=(resulting_sequence IS NULL)),
        CHECK((event_kind='created')=(prior_model_id IS NULL)),
        CHECK((event_kind='deleted')=(resulting_model_id IS NULL)),
        CHECK(event_kind NOT IN ('retired','reactivated')
            OR (prior_model_id=resulting_model_id AND prior_sequence=resulting_sequence)),
        CHECK(event_kind<>'model_reassigned' OR prior_model_id<>resulting_model_id),
        CHECK(event_kind<>'sequence_amended'
            OR (prior_model_id=resulting_model_id AND prior_sequence<>resulting_sequence)),
        PRIMARY KEY(asset_id, event_revision),
        {_pair('prior_')},
        {_pair('resulting_')}
    )""",
    "CREATE INDEX physical_assets_model_status ON physical_assets(model_id, status)",
    "CREATE INDEX physical_assets_status ON physical_assets(status)",
    "CREATE INDEX physical_asset_allocations_by_asset ON physical_asset_sequence_allocations(asset_id)",
    *[
        f"""CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table}
        BEGIN SELECT RAISE(ABORT,'physical asset records are append-only'); END"""
        for table in _LEDGERS
        for action in ("UPDATE", "DELETE")
    ],
    *[
        f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
        WHEN EXISTS(SELECT 1 FROM {table}
            WHERE {" AND ".join(f"{key}=NEW.{key}" for key in keys)})
        BEGIN SELECT RAISE(ABORT,'physical asset records are append-only'); END"""
        for table, keys in _LEDGERS.items()
    ],
    """CREATE TRIGGER asset_format_immutable_owner
        BEFORE UPDATE OF device_class_id ON device_class_asset_sequence_formats
        BEGIN SELECT RAISE(ABORT,'immutable asset format owner'); END""",
    """CREATE TRIGGER asset_format_in_use
        BEFORE DELETE ON device_class_asset_sequence_formats
        WHEN EXISTS(
            SELECT 1 FROM physical_assets a JOIN models m ON m.id=a.model_id
            WHERE m.device_class_id=OLD.device_class_id
        )
        BEGIN SELECT RAISE(ABORT,'asset sequence format is in use'); END""",
    """CREATE TRIGGER physical_assets_immutable_id BEFORE UPDATE OF id ON physical_assets
        BEGIN SELECT RAISE(ABORT,'immutable asset id'); END""",
    """CREATE TRIGGER physical_assets_no_resurrection BEFORE INSERT ON physical_assets
        WHEN EXISTS(
            SELECT 1 FROM physical_asset_lifecycle_events
            WHERE asset_id=NEW.id AND event_kind='deleted'
        )
        BEGIN SELECT RAISE(ABORT,'deleted asset identity cannot be reused'); END""",
]
