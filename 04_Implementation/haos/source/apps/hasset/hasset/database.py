"""Create, migrate and connect to the App-private HAsset database."""

from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
import errno
import os
import re
import sqlite3
import stat
from pathlib import Path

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
    """A diagnostic safe to include in App startup logs."""


def prepare_database_file(path: Path = DATABASE_PATH) -> None:
    """Restore owner write access to the App's own file before SQLite opens it."""
    try:
        if os.statvfs(path.parent).f_flag & os.ST_RDONLY:
            raise DatabaseError("Database directory is on a read-only filesystem")
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            # SQLite creates a new database on first start under umask 077.
            return
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise DatabaseError("Database must be a regular file with one link")
            if info.st_uid != os.geteuid():
                raise DatabaseError("Database is not owned by the App user")
            if not info.st_mode & stat.S_IWUSR:
                os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        finally:
            os.close(fd)
        # SQLite's default open can fall back to a read-only handle.
        writable = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        os.close(writable)
    except OSError as error:
        category = errno.errorcode.get(error.errno, "UNKNOWN")
        raise DatabaseError(f"Database file preflight failed ({category})") from None


@contextmanager
def _startup_step(stage):
    try:
        yield
    except sqlite3.Error as error:
        # SQLite messages can contain filenames, SQL or data. Log only its code.
        category = getattr(error, "sqlite_errorname", "")
        if not isinstance(category, str) or not re.fullmatch(
            r"SQLITE_[A-Z0-9_]+", category
        ):
            category = "SQLITE_UNKNOWN"
        raise DatabaseError(f"SQLite failure during {stage} ({category})") from None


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
    with _startup_step("schema 2 creation"):
        for sql in SCHEMA_2:
            db.execute(sql)
    with _startup_step("schema 2 verification"):
        _check_schema_two(db)
        _check_integrity(db)
        db.execute("PRAGMA user_version=2")
        if _read_marker(db) != marker:
            raise DatabaseError(
                "Database initialization marker changed during migration"
            )


def initialize(path=DATABASE_PATH):
    with _startup_step("database open"):
        connection = sqlite3.connect(path, isolation_level=None, timeout=30)
    with closing(connection) as db:
        with _startup_step("connection setup"):
            _configure(db)
        with _startup_step("write transaction start"):
            db.execute("BEGIN IMMEDIATE")
        try:
            with _startup_step("existing database inspection"):
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1, 2):
                    raise DatabaseError("Unsupported database schema version")
                _check_integrity(db)
                if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise DatabaseError("Unexpected database journal mode")
            if version == 0:
                with _startup_step("schema 1 bootstrap"):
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
            with _startup_step("migration source verification"):
                if version == 1:
                    _migrate(db)
                else:
                    _check_schema_two(db)
                    _read_marker(db)
            with _startup_step("transaction commit"):
                db.commit()
        except Exception:
            try:
                db.rollback()
            except sqlite3.Error:
                # Closing the connection also rolls back any still-open transaction.
                pass
            raise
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
