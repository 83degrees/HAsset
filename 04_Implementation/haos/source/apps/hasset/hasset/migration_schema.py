"""Schema used only after confirmed migration preparation."""


PREPARED_SCHEMA_VERSION = 12


def create_migration_schema(db):
    db.execute("""CREATE TABLE catalogue_migration_preparation (
        id INTEGER PRIMARY KEY CHECK(id=1),
        command TEXT NOT NULL UNIQUE,
        schema_version INTEGER NOT NULL CHECK(schema_version IN (10,11)),
        initialized_at TEXT NOT NULL,
        prepared_at TEXT NOT NULL,
        prepared_by TEXT NOT NULL CHECK(length(trim(prepared_by))>0),
        source_digest TEXT NOT NULL,
        inventory TEXT NOT NULL CHECK(json_valid(inventory) AND json_type(inventory)='object')
    ) STRICT""")
    db.execute("""CREATE TABLE catalogue_migration_reviews (
        revision INTEGER PRIMARY KEY CHECK(revision>0),
        command TEXT NOT NULL UNIQUE,
        reviewed_at TEXT NOT NULL,
        reviewed_by TEXT NOT NULL CHECK(length(trim(reviewed_by))>0),
        source_digest TEXT NOT NULL,
        plan_digest TEXT NOT NULL,
        intent TEXT NOT NULL CHECK(json_valid(intent) AND json_type(intent)='object'),
        effects TEXT NOT NULL CHECK(json_valid(effects) AND json_type(effects)='object')
    ) STRICT""")
    db.execute("""CREATE TABLE catalogue_activation (
        id INTEGER PRIMARY KEY CHECK(id=1),
        command TEXT NOT NULL UNIQUE,
        review_revision INTEGER NOT NULL REFERENCES catalogue_migration_reviews(revision),
        source_digest TEXT NOT NULL,
        activated_by TEXT NOT NULL CHECK(length(trim(activated_by))>0),
        activated_at TEXT NOT NULL
    ) STRICT""")
    db.execute("""CREATE TABLE catalogue_activation_acceptances (
        activation_id INTEGER NOT NULL DEFAULT 1 REFERENCES catalogue_activation(id),
        acceptance_id TEXT NOT NULL PRIMARY KEY,
        disposition TEXT NOT NULL,
        reason TEXT NOT NULL
    ) STRICT""")
    db.execute("""CREATE TABLE catalogue_association_batches (
        id TEXT PRIMARY KEY,
        digest TEXT NOT NULL,
        link_ids TEXT NOT NULL CHECK(json_valid(link_ids) AND json_type(link_ids)='array'),
        committed_at TEXT NOT NULL
    ) STRICT""")
    db.execute("""CREATE TABLE catalogue_association_evidence (
        link_id TEXT PRIMARY KEY REFERENCES ha_association_identities(id),
        batch_id TEXT NOT NULL REFERENCES catalogue_association_batches(id) DEFERRABLE INITIALLY DEFERRED,
        method TEXT NOT NULL CHECK(method IN ('manual','exact','derived')),
        evidence TEXT NOT NULL CHECK(json_valid(evidence) AND json_type(evidence)='object')
    ) STRICT""")
    db.execute("""CREATE TABLE catalogue_acceptance_events (
        revision INTEGER PRIMARY KEY CHECK(revision>0),
        id TEXT NOT NULL UNIQUE,
        result_id TEXT NOT NULL,
        comparison TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        material_digest TEXT NOT NULL,
        action TEXT NOT NULL CHECK(action IN ('accept','withdraw')),
        note TEXT,
        actor TEXT NOT NULL CHECK(length(trim(actor))>0),
        occurred_at TEXT NOT NULL
    ) STRICT""")
    for table in ("catalogue_migration_preparation", "catalogue_migration_reviews",
                  "catalogue_activation", "catalogue_activation_acceptances", "catalogue_association_batches",
                  "catalogue_association_evidence", "catalogue_acceptance_events"):
        for action in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER {table}_no_{action.lower()}
                BEFORE {action} ON {table}
                BEGIN SELECT RAISE(ABORT,'Migration evidence is immutable'); END""")


def use_v2_expected_anchors(db):
    """Allow multiple retained representations of a pair in the activated namespace."""
    def rebuild(table, transform, edit_trigger=None):
        original = db.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone()[0]
        triggers = [row[0] for row in db.execute(
            "SELECT sql FROM sqlite_schema WHERE type='trigger' AND tbl_name=? ORDER BY name", (table,),
        )]
        statement = transform(original)
        if statement == original:
            raise ValueError("The legacy Expected Entity layout is unavailable.")
        db.execute(f"CREATE TEMP TABLE legacy_activation_rows AS SELECT * FROM {table}")
        db.execute(f"DROP TABLE {table}")
        db.execute(statement)
        db.execute(f"INSERT INTO {table} SELECT * FROM legacy_activation_rows ORDER BY rowid")
        db.execute("DROP TABLE legacy_activation_rows")
        for trigger in triggers:
            db.execute(edit_trigger(trigger) if edit_trigger else trigger)

    table = "expected_entity_identities"
    rebuild(table, lambda sql: sql.replace("UNIQUE(asset_id,definition_id), UNIQUE(id,asset_id)", "UNIQUE(id,asset_id)"),
            lambda sql: sql.replace("id=NEW.id OR (asset_id=NEW.asset_id AND definition_id=NEW.definition_id)", "id=NEW.id"))
    db.execute("CREATE INDEX expected_entity_pair_history ON expected_entity_identities(asset_id,definition_id)")

    def activation_cause(sql):
        for event in ("created", "identifier_changed", "retired", "reactivated"):
            source = f"event_kind='{event}' AND cause IN ("
            sql = sql.replace(source, source + "'catalogue_activation','catalogue_intent',")
        return sql

    rebuild("expected_entity_events", activation_cause)
