"""Additive Home Assistant observation schema and retained identity anchors."""

from .entity_schema import _uuid

_RESTRICT = "ON UPDATE RESTRICT ON DELETE RESTRICT"
_REVISION = "INTEGER NOT NULL DEFAULT 1 CHECK(typeof(revision)='integer' AND revision>0)"


def _reference(table):
    return f"REFERENCES {table}(id) {_RESTRICT}"


def _identity(table, fields):
    return f"""CREATE TABLE {table} (
        id TEXT NOT NULL PRIMARY KEY CHECK({_uuid('id')}),
        epoch INTEGER NOT NULL CHECK(typeof(epoch)='integer' AND epoch>0),
        native_key TEXT NOT NULL COLLATE BINARY CHECK(length(native_key)>0),
        first_generation_id TEXT NOT NULL,
        last_generation_id TEXT NOT NULL,
        {fields},
        UNIQUE(epoch,native_key),
        UNIQUE(epoch,id),
        FOREIGN KEY(epoch,first_generation_id) REFERENCES ha_generations(epoch,id) {_RESTRICT},
        FOREIGN KEY(epoch,last_generation_id) REFERENCES ha_generations(epoch,id) {_RESTRICT}
    )"""


def _resolved(column, table):
    return f"FOREIGN KEY(epoch,{column}) REFERENCES {table}(epoch,id) {_RESTRICT}"


def _area():
    return f"""FOREIGN KEY(last_generation_id,area_id)
        REFERENCES ha_areas(generation_id,native_area_id) {_RESTRICT}"""


def _flag(table, owner, flag):
    return f"""CREATE TABLE {table} (
        id TEXT NOT NULL PRIMARY KEY {_reference(owner)},
        {flag} INTEGER NOT NULL DEFAULT 0 CHECK(typeof({flag})='integer' AND {flag} IN (0,1)),
        revision {_REVISION}
    )"""


def _event_id():
    return f"id TEXT NOT NULL PRIMARY KEY CHECK({_uuid('id')})"


def _immutable(table, columns, predicate):
    return (
        f"""CREATE TRIGGER {table}_immutable BEFORE UPDATE {columns} ON {table}
            BEGIN SELECT RAISE(ABORT,'immutable Home Assistant history or identity'); END""",
        f"""CREATE TRIGGER {table}_retain BEFORE DELETE ON {table}
            BEGIN SELECT RAISE(ABORT,'retained Home Assistant history or identity'); END""",
        f"""CREATE TRIGGER {table}_no_replacement BEFORE INSERT ON {table} WHEN {predicate}
            BEGIN SELECT RAISE(ABORT,'duplicate Home Assistant history or identity'); END""",
    )


def _typed_observation():
    return f"""integration_id TEXT {_reference('ha_integrations')},
        device_id TEXT {_reference('ha_devices')},
        entity_id TEXT {_reference('ha_entities')},
        CHECK((integration_id IS NOT NULL)+(device_id IS NOT NULL)+(entity_id IS NOT NULL)=1)"""


SCHEMA_7 = (
    f"""CREATE TABLE ha_identity_epochs (
        id INTEGER PRIMARY KEY CHECK(typeof(id)='integer' AND id>0),
        declared_at TEXT NOT NULL CHECK(length(declared_at)>0),
        declared_by TEXT NOT NULL CHECK(length(trim(declared_by))>0),
        previous_epoch INTEGER NOT NULL UNIQUE,
        CHECK(id>1 AND previous_epoch=id-1)
    )""",
    f"""CREATE TABLE ha_refresh_attempts (
        {_event_id()},
        epoch INTEGER NOT NULL CHECK(typeof(epoch)='integer' AND epoch>0),
        fence TEXT NOT NULL UNIQUE CHECK({_uuid('fence')}),
        started_at TEXT NOT NULL CHECK(length(started_at)>0),
        finished_at TEXT,
        core_version TEXT,
        result TEXT CHECK(result IN ('success','failed','abandoned')),
        failure_code TEXT CHECK(failure_code IS NULL OR length(failure_code) BETWEEN 1 AND 64),
        failure_summary TEXT CHECK(failure_summary IS NULL OR length(failure_summary) BETWEEN 1 AND 256),
        UNIQUE(epoch,id),
        UNIQUE(epoch,id,fence),
        CHECK((result IS NULL AND finished_at IS NULL AND failure_code IS NULL AND failure_summary IS NULL)
            OR (result='success' AND finished_at IS NOT NULL AND core_version IS NOT NULL
                AND failure_code IS NULL AND failure_summary IS NULL)
            OR (result IN ('failed','abandoned') AND finished_at IS NOT NULL AND failure_code IS NOT NULL))
    )""",
    f"""CREATE TABLE ha_generations (
        {_event_id()},
        epoch INTEGER NOT NULL CHECK(typeof(epoch)='integer' AND epoch>0),
        attempt_id TEXT NOT NULL UNIQUE,
        capture_started_at TEXT NOT NULL,
        capture_finished_at TEXT NOT NULL,
        counts TEXT NOT NULL CHECK(json_valid(counts) AND json_type(counts)='object'),
        coverage TEXT NOT NULL CHECK(json_valid(coverage) AND json_type(coverage)='object'),
        UNIQUE(epoch,id),
        FOREIGN KEY(epoch,attempt_id) REFERENCES ha_refresh_attempts(epoch,id) {_RESTRICT}
    )""",
    f"""CREATE TABLE ha_refresh_control (
        id INTEGER PRIMARY KEY CHECK(id=1),
        epoch INTEGER NOT NULL DEFAULT 1 CHECK(typeof(epoch)='integer' AND epoch>0),
        current_generation_id TEXT,
        last_terminal_attempt_id TEXT {_reference('ha_refresh_attempts')},
        in_flight_attempt_id TEXT,
        fence TEXT,
        observation_revision INTEGER NOT NULL DEFAULT 0
            CHECK(typeof(observation_revision)='integer' AND observation_revision>=0),
        continuity TEXT NOT NULL DEFAULT 'initial'
            CHECK(continuity IN ('initial','current','break_declared')),
        CHECK((in_flight_attempt_id IS NULL)=(fence IS NULL)),
        FOREIGN KEY(epoch,current_generation_id) REFERENCES ha_generations(epoch,id) {_RESTRICT},
        FOREIGN KEY(epoch,in_flight_attempt_id,fence)
            REFERENCES ha_refresh_attempts(epoch,id,fence) {_RESTRICT}
    )""",
    f"""CREATE TABLE ha_areas (
        generation_id TEXT NOT NULL {_reference('ha_generations')},
        native_area_id TEXT NOT NULL COLLATE BINARY CHECK(length(native_area_id)>0),
        name TEXT NOT NULL,
        PRIMARY KEY(generation_id,native_area_id)
    )""",
    _identity("ha_integrations", """name TEXT NOT NULL,
        name_available INTEGER NOT NULL CHECK(typeof(name_available)='integer' AND name_available IN (0,1))"""),
    _identity("ha_config_entries", f"""native_integration_key TEXT NOT NULL,
        integration_id TEXT NOT NULL,
        title TEXT NOT NULL,
        {_resolved('integration_id','ha_integrations')}"""),
    _identity("ha_devices", f"""entry_key TEXT,
        subentry_key TEXT,
        parent_device_key TEXT,
        native_area_id TEXT,
        entry_id TEXT,
        integration_id TEXT,
        parent_device_id TEXT,
        area_id TEXT,
        name TEXT,
        name_by_user TEXT,
        manufacturer TEXT,
        model TEXT,
        is_child INTEGER NOT NULL CHECK(typeof(is_child)='integer' AND is_child IN (0,1)),
        disabled_by TEXT,
        identifiers TEXT NOT NULL CHECK(json_valid(identifiers) AND json_type(identifiers)='array'),
        CHECK((is_child=1 AND parent_device_key IS NOT NULL AND manufacturer IS NULL AND model IS NULL)
            OR (is_child=0 AND parent_device_key IS NULL AND parent_device_id IS NULL)),
        {_resolved('entry_id','ha_config_entries')},
        {_resolved('integration_id','ha_integrations')},
        {_resolved('parent_device_id','ha_devices')},
        {_area()}"""),
    _identity("ha_entities", f"""entity_id TEXT NOT NULL COLLATE BINARY,
        unique_id TEXT NOT NULL,
        platform TEXT NOT NULL,
        entry_key TEXT,
        device_key TEXT,
        native_area_id TEXT,
        entry_id TEXT,
        integration_id TEXT,
        device_id TEXT,
        area_id TEXT,
        original_name TEXT,
        name TEXT,
        device_class TEXT,
        original_device_class TEXT,
        disabled_by TEXT,
        hidden_by TEXT,
        {_resolved('entry_id','ha_config_entries')},
        {_resolved('integration_id','ha_integrations')},
        {_resolved('device_id','ha_devices')},
        {_area()}"""),
    f"""CREATE TABLE ha_entity_claims (
        generation_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        entity_id TEXT NOT NULL COLLATE BINARY,
        observation_id TEXT,
        source_domain TEXT,
        PRIMARY KEY(generation_id,entity_id),
        CHECK(observation_id IS NOT NULL OR source_domain IS NOT NULL),
        FOREIGN KEY(epoch,generation_id) REFERENCES ha_generations(epoch,id) {_RESTRICT},
        {_resolved('observation_id','ha_entities')}
    )""",
    f"""CREATE TABLE ha_group_observations (
        {_event_id()},
        generation_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        entity_id TEXT NOT NULL COLLATE BINARY,
        observation_id TEXT,
        coverage TEXT NOT NULL CHECK(coverage IN ('direct','expanded','unavailable')),
        provenance TEXT NOT NULL CHECK(length(provenance)>0),
        UNIQUE(generation_id,entity_id),
        UNIQUE(epoch,id),
        FOREIGN KEY(epoch,generation_id) REFERENCES ha_generations(epoch,id) {_RESTRICT},
        {_resolved('observation_id','ha_entities')}
    )""",
    f"""CREATE TABLE ha_group_members (
        group_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        member_entity_id TEXT NOT NULL COLLATE BINARY,
        member_observation_id TEXT,
        PRIMARY KEY(group_id,member_entity_id),
        {_resolved('group_id','ha_group_observations')},
        {_resolved('member_observation_id','ha_entities')}
    )""",
    _flag("ha_integration_scope","ha_integrations","included"),
    _flag("ha_device_exclusions","ha_devices","excluded"),
    _flag("ha_entity_exclusions","ha_entities","excluded"),
    f"""CREATE TABLE ha_association_identities (
        {_event_id()},
        kind TEXT NOT NULL CHECK(kind IN ('device','entity')),
        UNIQUE(id,kind)
    )""",
    f"""CREATE TABLE ha_device_associations (
        id TEXT NOT NULL PRIMARY KEY,
        kind TEXT NOT NULL DEFAULT 'device' CHECK(kind='device'),
        device_id TEXT NOT NULL UNIQUE {_reference('ha_devices')},
        asset_id TEXT NOT NULL {_reference('physical_assets')},
        revision {_REVISION},
        FOREIGN KEY(id,kind) REFERENCES ha_association_identities(id,kind) {_RESTRICT}
    )""",
    f"""CREATE TABLE ha_entity_associations (
        id TEXT NOT NULL PRIMARY KEY,
        kind TEXT NOT NULL DEFAULT 'entity' CHECK(kind='entity'),
        entity_id TEXT NOT NULL UNIQUE {_reference('ha_entities')},
        expected_entity_id TEXT {_reference('expected_entities')},
        group_id TEXT {_reference('groups')},
        revision {_REVISION},
        CHECK((expected_entity_id IS NULL)<>(group_id IS NULL)),
        FOREIGN KEY(id,kind) REFERENCES ha_association_identities(id,kind) {_RESTRICT}
    )""",
    f"""CREATE TABLE ha_observation_events (
        {_event_id()},
        generation_id TEXT NOT NULL {_reference('ha_generations')},
        occurred_at TEXT NOT NULL,
        entry_id TEXT {_reference('ha_config_entries')},
        kind TEXT NOT NULL CHECK(kind IN ('present','missing','reappeared','changed')),
        previous_values TEXT CHECK(previous_values IS NULL OR json_valid(previous_values)),
        resulting_values TEXT CHECK(resulting_values IS NULL OR json_valid(resulting_values)),
        integration_id TEXT {_reference('ha_integrations')},
        device_id TEXT {_reference('ha_devices')},
        entity_id TEXT {_reference('ha_entities')},
        CHECK((entry_id IS NOT NULL)+(integration_id IS NOT NULL)+(device_id IS NOT NULL)+(entity_id IS NOT NULL)=1)
    )""",
    f"""CREATE TABLE ha_scope_events (
        {_event_id()},
        occurred_at TEXT NOT NULL,
        previous_value INTEGER NOT NULL CHECK(previous_value IN (0,1)),
        resulting_value INTEGER NOT NULL CHECK(resulting_value IN (0,1) AND resulting_value<>previous_value),
        {_typed_observation()}
    )""",
    f"""CREATE TABLE ha_association_events (
        {_event_id()},
        association_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('device','entity')),
        action TEXT NOT NULL CHECK(action IN ('create','remove','reassign')),
        occurred_at TEXT NOT NULL,
        device_id TEXT {_reference('ha_devices')},
        entity_id TEXT {_reference('ha_entities')},
        asset_id TEXT {_reference('physical_asset_identities')},
        expected_entity_id TEXT {_reference('expected_entity_identities')},
        group_id TEXT {_reference('group_identities')},
        generation_id TEXT {_reference('ha_generations')},
        freshness TEXT CHECK(freshness IN ('current','stale')),
        CHECK((kind='device' AND device_id IS NOT NULL AND asset_id IS NOT NULL
            AND entity_id IS NULL AND expected_entity_id IS NULL AND group_id IS NULL)
            OR (kind='entity' AND entity_id IS NOT NULL AND device_id IS NULL AND asset_id IS NULL
                AND ((expected_entity_id IS NULL)<>(group_id IS NULL)))),
        CHECK((generation_id IS NULL)=(freshness IS NULL)),
        CHECK(action='remove' OR generation_id IS NOT NULL),
        FOREIGN KEY(association_id,kind) REFERENCES ha_association_identities(id,kind) {_RESTRICT}
    )""",
    """CREATE TRIGGER ha_identity_epochs_require_previous BEFORE INSERT ON ha_identity_epochs
        WHEN NEW.previous_epoch>1
            AND NOT EXISTS(SELECT 1 FROM ha_identity_epochs WHERE id=NEW.previous_epoch)
        BEGIN SELECT RAISE(ABORT,'Home Assistant epoch predecessor is missing'); END""",
    """CREATE TRIGGER ha_device_associations_no_replacement BEFORE INSERT ON ha_device_associations
        WHEN EXISTS(SELECT 1 FROM ha_device_associations WHERE id=NEW.id OR device_id=NEW.device_id)
        BEGIN SELECT RAISE(ABORT,'an existing Home Assistant link must be explicitly removed'); END""",
    """CREATE TRIGGER ha_entity_associations_no_replacement BEFORE INSERT ON ha_entity_associations
        WHEN EXISTS(SELECT 1 FROM ha_entity_associations WHERE id=NEW.id OR entity_id=NEW.entity_id
            OR expected_entity_id=NEW.expected_entity_id OR group_id=NEW.group_id)
        BEGIN SELECT RAISE(ABORT,'an existing Home Assistant link must be explicitly removed'); END""",
    """CREATE TRIGGER ha_device_associations_immutable BEFORE UPDATE OF id,kind,device_id,asset_id
        ON ha_device_associations BEGIN SELECT RAISE(ABORT,'immutable Home Assistant link endpoints'); END""",
    """CREATE TRIGGER ha_entity_associations_immutable BEFORE UPDATE OF id,kind,entity_id,expected_entity_id,group_id
        ON ha_entity_associations BEGIN SELECT RAISE(ABORT,'immutable Home Assistant link endpoints'); END""",
    *(
        trigger
        for table in ("ha_integration_scope","ha_device_exclusions","ha_entity_exclusions")
        for trigger in _immutable(table,"OF id",f"EXISTS(SELECT 1 FROM {table} WHERE id=NEW.id)")
    ),
    "CREATE INDEX ha_areas_generation_name ON ha_areas(generation_id,name)",
    "CREATE INDEX ha_integrations_generation ON ha_integrations(last_generation_id)",
    "CREATE INDEX ha_entries_integration ON ha_config_entries(integration_id,last_generation_id)",
    "CREATE INDEX ha_devices_integration ON ha_devices(integration_id,last_generation_id)",
    "CREATE INDEX ha_devices_entry ON ha_devices(entry_id)",
    "CREATE INDEX ha_devices_parent ON ha_devices(parent_device_id)",
    "CREATE INDEX ha_devices_area ON ha_devices(last_generation_id,area_id)",
    "CREATE INDEX ha_entities_integration ON ha_entities(integration_id,last_generation_id)",
    "CREATE INDEX ha_entities_entry ON ha_entities(entry_id)",
    "CREATE INDEX ha_entities_device ON ha_entities(device_id)",
    "CREATE INDEX ha_entities_area ON ha_entities(last_generation_id,area_id)",
    "CREATE INDEX ha_entities_current_id ON ha_entities(last_generation_id,entity_id)",
    "CREATE INDEX ha_device_associations_asset ON ha_device_associations(asset_id)",
    "CREATE UNIQUE INDEX ha_entity_associations_expected ON ha_entity_associations(expected_entity_id) WHERE expected_entity_id IS NOT NULL",
    "CREATE UNIQUE INDEX ha_entity_associations_group ON ha_entity_associations(group_id) WHERE group_id IS NOT NULL",
    """CREATE TRIGGER ha_group_members_require_coverage BEFORE INSERT ON ha_group_members
        WHEN (SELECT coverage FROM ha_group_observations WHERE id=NEW.group_id)='unavailable'
        BEGIN SELECT RAISE(ABORT,'unavailable Home Assistant group has no membership'); END""",
    """CREATE TRIGGER ha_group_coverage_require_empty BEFORE UPDATE OF coverage ON ha_group_observations
        WHEN NEW.coverage='unavailable' AND EXISTS(SELECT 1 FROM ha_group_members WHERE group_id=OLD.id)
        BEGIN SELECT RAISE(ABORT,'unavailable Home Assistant group has no membership'); END""",
    """CREATE TRIGGER ha_refresh_control_retain BEFORE DELETE ON ha_refresh_control
        BEGIN SELECT RAISE(ABORT,'Home Assistant refresh control is required'); END""",
    """CREATE TRIGGER ha_refresh_control_no_replacement BEFORE INSERT ON ha_refresh_control
        WHEN EXISTS(SELECT 1 FROM ha_refresh_control)
        BEGIN SELECT RAISE(ABORT,'Home Assistant refresh control already exists'); END""",
    """CREATE TRIGGER ha_refresh_attempts_immutable_identity BEFORE UPDATE OF id,epoch,fence,started_at
        ON ha_refresh_attempts BEGIN SELECT RAISE(ABORT,'immutable Home Assistant refresh attempt'); END""",
    """CREATE TRIGGER ha_refresh_attempts_terminal BEFORE UPDATE ON ha_refresh_attempts
        WHEN OLD.result IS NOT NULL
        BEGIN SELECT RAISE(ABORT,'terminal Home Assistant refresh attempt'); END""",
    """CREATE TRIGGER ha_refresh_attempts_retain BEFORE DELETE ON ha_refresh_attempts
        BEGIN SELECT RAISE(ABORT,'retained Home Assistant refresh attempt'); END""",
    """CREATE TRIGGER ha_refresh_attempts_no_replacement BEFORE INSERT ON ha_refresh_attempts
        WHEN EXISTS(SELECT 1 FROM ha_refresh_attempts WHERE id=NEW.id OR fence=NEW.fence)
        BEGIN SELECT RAISE(ABORT,'duplicate Home Assistant refresh attempt'); END""",
    *(
        trigger
        for table in ("ha_integrations","ha_config_entries","ha_devices","ha_entities")
        for trigger in _immutable(
            table,
            "OF id,epoch,native_key,first_generation_id",
            f"EXISTS(SELECT 1 FROM {table} WHERE id=NEW.id OR (epoch=NEW.epoch AND native_key=NEW.native_key))",
        )
    ),
    *(
        trigger
        for table in (
            "ha_identity_epochs","ha_association_identities","ha_observation_events",
            "ha_scope_events","ha_association_events",
        )
        for trigger in _immutable(table,"",f"EXISTS(SELECT 1 FROM {table} WHERE id=NEW.id)")
    ),
    *_immutable("ha_generations","",
        "EXISTS(SELECT 1 FROM ha_generations WHERE id=NEW.id OR attempt_id=NEW.attempt_id)"),
)


def create_observation_schema(db):
    """Create empty observation tables and their singleton inside the caller's transaction."""
    for sql in SCHEMA_7:
        db.execute(sql)
    db.execute("INSERT INTO ha_refresh_control(id) VALUES (1)")


def extend_group_observation_schema(db):
    group_statements = [
        statement for statement in SCHEMA_7 if statement.startswith((
            "CREATE TABLE ha_group_observations ", "CREATE TABLE ha_group_members ",
            "CREATE TRIGGER ha_group_members_require_coverage ", "CREATE TRIGGER ha_group_coverage_require_empty ",
        ))
    ]
    db.execute("CREATE TEMP TABLE prior_group_observations AS SELECT * FROM ha_group_observations ORDER BY rowid")
    db.execute("CREATE TEMP TABLE prior_group_members AS SELECT * FROM ha_group_members ORDER BY rowid")
    db.execute("DROP TABLE ha_group_members")
    db.execute("DROP TABLE ha_group_observations")
    for statement in group_statements:
        if statement.startswith("CREATE TABLE ha_group_observations "):
            statement = statement.replace("'expanded','unavailable'", "'expanded','reported','unavailable'")
            statement = statement.replace(
                "UNIQUE(generation_id,entity_id),",
                """producer TEXT CHECK(producer IN ('hue','zha')),
        effective_name TEXT,
        name_source TEXT CHECK(name_source IN ('registry_name','registry_original_name','state_friendly_name')),
        CHECK(coverage<>'reported' OR producer IS NOT NULL),
        CHECK(producer IS NULL OR (observation_id IS NOT NULL AND coverage IN ('reported','unavailable'))),
        CHECK((effective_name IS NULL)=(name_source IS NULL)),
        CHECK(effective_name IS NULL OR producer IS NOT NULL),
        UNIQUE(generation_id,entity_id),""",
            )
        db.execute(statement)
    db.execute("""INSERT INTO ha_group_observations(id,generation_id,epoch,entity_id,observation_id,coverage,provenance)
        SELECT * FROM prior_group_observations""")
    db.execute("INSERT INTO ha_group_members SELECT * FROM prior_group_members ORDER BY rowid")
    db.execute("DROP TABLE prior_group_members")
    db.execute("DROP TABLE prior_group_observations")
