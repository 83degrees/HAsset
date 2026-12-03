"""Create, migrate and connect to the App-private HAsset database."""

from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3

DATABASE_PATH = Path("/data/hasset/hasset.sqlite3")
SCHEMA_VERSION = 2
METADATA_SCHEMA = (
    "CREATE TABLE app_metadata (key TEXT NOT NULL PRIMARY KEY, value TEXT NOT NULL)"
)
REGISTER_TABLES = ("manufacturers", "device_classes", "controllers", "group_classes")
COMMON = """id TEXT NOT NULL PRIMARY KEY, code TEXT NOT NULL UNIQUE CHECK(length(code)>0 AND code NOT GLOB '*[^a-z0-9]*'), display_name TEXT NOT NULL CHECK(length(trim(display_name))>0 AND display_name=trim(display_name)), description TEXT CHECK(description IS NULL OR (length(trim(description))>0 AND description=trim(description))), revision INTEGER NOT NULL DEFAULT 1 CHECK(typeof(revision)='integer' AND revision>0)"""
SCHEMA_2 = [
    f"CREATE TABLE manufacturers ({COMMON}, model_number_min INTEGER NOT NULL CHECK(typeof(model_number_min)='integer'), model_number_max INTEGER NOT NULL CHECK(typeof(model_number_max)='integer'), CHECK(model_number_min<=model_number_max))",
    f"CREATE TABLE device_classes ({COMMON})",
    f"CREATE TABLE controllers ({COMMON})",
    f"CREATE TABLE group_classes ({COMMON})",
    """CREATE TABLE device_class_attribute_definitions (id TEXT NOT NULL PRIMARY KEY, device_class_id TEXT NOT NULL REFERENCES device_classes(id) ON UPDATE RESTRICT ON DELETE RESTRICT, code TEXT NOT NULL CHECK(length(code)>0 AND code NOT GLOB '*[^a-z0-9]*'), display_name TEXT NOT NULL CHECK(length(trim(display_name))>0 AND display_name=trim(display_name)), description TEXT CHECK(description IS NULL OR (length(trim(description))>0 AND description=trim(description))), value_type TEXT NOT NULL CHECK(value_type IN ('text','number','boolean','choice')), is_required INTEGER NOT NULL CHECK(typeof(is_required)='integer' AND is_required IN (0,1)), classification TEXT NOT NULL CHECK(classification IN ('identifying','descriptive')), display_order INTEGER NOT NULL CHECK(typeof(display_order)='integer' AND display_order>=0), numeric_unit TEXT CHECK((value_type='number' AND (numeric_unit IS NULL OR (length(trim(numeric_unit))>0 AND numeric_unit=trim(numeric_unit)))) OR (value_type<>'number' AND numeric_unit IS NULL)), revision INTEGER NOT NULL DEFAULT 1 CHECK(typeof(revision)='integer' AND revision>0), UNIQUE(device_class_id,code), UNIQUE(device_class_id,display_order))""",
    """CREATE TABLE device_class_attribute_choices (id TEXT NOT NULL PRIMARY KEY, attribute_definition_id TEXT NOT NULL REFERENCES device_class_attribute_definitions(id) ON UPDATE RESTRICT ON DELETE RESTRICT, code TEXT NOT NULL CHECK(length(code)>0 AND code NOT GLOB '*[^a-z0-9]*'), display_label TEXT NOT NULL CHECK(length(trim(display_label))>0 AND display_label=trim(display_label)), display_order INTEGER NOT NULL CHECK(typeof(display_order)='integer' AND display_order>=0), revision INTEGER NOT NULL DEFAULT 1 CHECK(typeof(revision)='integer' AND revision>0), UNIQUE(attribute_definition_id,code), UNIQUE(attribute_definition_id,display_order))""",
    """CREATE TRIGGER manufacturers_no_overlap_insert BEFORE INSERT ON manufacturers WHEN EXISTS(SELECT 1 FROM manufacturers WHERE NEW.model_number_min<=model_number_max AND NEW.model_number_max>=model_number_min) BEGIN SELECT RAISE(ABORT,'manufacturer range overlaps'); END""",
    """CREATE TRIGGER manufacturers_no_overlap_update BEFORE UPDATE OF model_number_min,model_number_max ON manufacturers WHEN EXISTS(SELECT 1 FROM manufacturers WHERE id<>OLD.id AND NEW.model_number_min<=model_number_max AND NEW.model_number_max>=model_number_min) BEGIN SELECT RAISE(ABORT,'manufacturer range overlaps'); END""",
    *[
        f"CREATE TRIGGER {t}_immutable_id BEFORE UPDATE OF id ON {t} BEGIN SELECT RAISE(ABORT,'immutable id'); END"
        for t in REGISTER_TABLES
    ],
    "CREATE TRIGGER definitions_immutable_identity BEFORE UPDATE OF id,device_class_id ON device_class_attribute_definitions BEGIN SELECT RAISE(ABORT,'immutable definition identity'); END",
    "CREATE TRIGGER choices_immutable_identity BEFORE UPDATE OF id,attribute_definition_id ON device_class_attribute_choices BEGIN SELECT RAISE(ABORT,'immutable choice identity'); END",
    """CREATE TRIGGER choices_require_choice_insert BEFORE INSERT ON device_class_attribute_choices WHEN (SELECT value_type FROM device_class_attribute_definitions WHERE id=NEW.attribute_definition_id)<>'choice' BEGIN SELECT RAISE(ABORT,'choice owner must be choice type'); END""",
    """CREATE TRIGGER choices_require_choice_update BEFORE UPDATE ON device_class_attribute_choices WHEN (SELECT value_type FROM device_class_attribute_definitions WHERE id=NEW.attribute_definition_id)<>'choice' BEGIN SELECT RAISE(ABORT,'choice owner must be choice type'); END""",
    """CREATE TRIGGER definition_choice_type_restrict BEFORE UPDATE OF value_type ON device_class_attribute_definitions WHEN OLD.value_type='choice' AND NEW.value_type<>'choice' AND EXISTS(SELECT 1 FROM device_class_attribute_choices WHERE attribute_definition_id=OLD.id) BEGIN SELECT RAISE(ABORT,'choice definition has choices'); END""",
]


class DatabaseError(RuntimeError):
    pass


def _configure(db):
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.row_factory = sqlite3.Row
    db.create_function("casefold", 1, str.casefold, deterministic=True)


def _schema_one_is_exact(db):
    rows = db.execute(
        "SELECT type,name,sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' ORDER BY name"
    ).fetchall()
    return [tuple(r) for r in rows] == [("table", "app_metadata", METADATA_SCHEMA)]


def _check_integrity(db):
    if [tuple(row) for row in db.execute("PRAGMA quick_check")] != [("ok",)]:
        raise DatabaseError("Database integrity check failed")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise DatabaseError("Database foreign-key validation failed")


def _check_schema_two(db):
    expected = sorted([METADATA_SCHEMA, *SCHEMA_2])
    actual = sorted(
        row[0]
        for row in db.execute(
            "SELECT sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'"
        )
    )
    if actual != expected:
        raise DatabaseError("Unexpected schema 2 database layout")


def _migrate(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 1 or not _schema_one_is_exact(
        db
    ):
        raise DatabaseError("Unexpected schema 1 database layout")
    marker = _read_marker(db)
    for sql in SCHEMA_2:
        db.execute(sql)
    _check_schema_two(db)
    _check_integrity(db)
    db.execute("PRAGMA user_version=2")
    if _read_marker(db) != marker:
        raise DatabaseError("Database initialization marker changed during migration")


def initialize(path=DATABASE_PATH):
    try:
        with closing(sqlite3.connect(path, isolation_level=None, timeout=30)) as db:
            _configure(db)
            db.execute("BEGIN IMMEDIATE")
            try:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1, 2):
                    raise DatabaseError("Unsupported database schema version")
                _check_integrity(db)
                if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise DatabaseError("Unexpected database journal mode")
                if version == 0:
                    if db.execute(
                        "SELECT name FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'"
                    ).fetchall():
                        raise DatabaseError("Unrecognised unversioned database")
                    db.execute(METADATA_SCHEMA)
                    db.execute(
                        "INSERT INTO app_metadata VALUES (?,?)",
                        ("initialized_at", datetime.now(UTC).isoformat()),
                    )
                    db.execute("PRAGMA user_version=1")
                    version = 1
                if version == 1:
                    _migrate(db)
                else:
                    _check_schema_two(db)
                    _read_marker(db)
                db.commit()
            except Exception:
                db.rollback()
                raise
    except DatabaseError:
        raise
    except sqlite3.Error:
        raise DatabaseError("Database could not be opened or migrated") from None
    return SCHEMA_VERSION


@contextmanager
def connect(path=DATABASE_PATH, *, write=False):
    uri = path.absolute().as_uri() + ("?mode=rw" if write else "?mode=ro")
    db = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=30)
    _configure(db)
    try:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        if write:
            db.commit()
    except Exception:
        if write:
            db.rollback()
        raise
    finally:
        db.close()


def read_initialized_at(path=DATABASE_PATH):
    try:
        with connect(path) as db:
            return _read_marker(db)
    except sqlite3.Error:
        raise DatabaseError(
            "Database initialization marker could not be read"
        ) from None


def _read_marker(db):
    row = db.execute(
        "SELECT value FROM app_metadata WHERE key='initialized_at'"
    ).fetchone()
    if row is None:
        raise DatabaseError("Database initialization marker is missing")
    try:
        if datetime.fromisoformat(row[0]).utcoffset() != timedelta(0):
            raise ValueError
    except (TypeError, ValueError):
        raise DatabaseError("Invalid database initialization marker") from None
    return row[0]
