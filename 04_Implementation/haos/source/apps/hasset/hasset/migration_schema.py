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
    for table in ("catalogue_migration_preparation", "catalogue_migration_reviews"):
        for action in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER {table}_no_{action.lower()}
                BEFORE {action} ON {table}
                BEGIN SELECT RAISE(ABORT,'Migration evidence is immutable'); END""")
