"""Create, migrate and connect to the App-private HAsset database."""

from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
import errno
import hashlib
import os
import re
import sqlite3
import stat
from pathlib import Path

from .asset_schema import SCHEMA_4
from .entity_schema import SCHEMA_5
from .excel_receipts import create_receipt_schema
from .group_schema import rebuild_group_schema, verify_group_state
from .migration_schema import PREPARED_SCHEMA_VERSION, create_migration_schema, use_v2_expected_anchors

from .observation_schema import create_observation_schema, extend_group_observation_schema
from .reconciliation_schema import create_reconciliation_schema, extend_reconciliation_schema, verify_acceptance_roles

from .staged_schema import create_staged_catalogue_schema

DATABASE_PATH = Path("/data/hasset/hasset.sqlite3")
SCHEMA_VERSION = 11
METADATA_SCHEMA = (
    "CREATE TABLE app_metadata (key TEXT NOT NULL PRIMARY KEY, value TEXT NOT NULL)"
)
_SCHEMA_2_REGISTERS = ("manufacturers", "device_classes", "controllers", "group_classes")
REGISTER_TABLES = (*_SCHEMA_2_REGISTERS, "domains")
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
        for t in _SCHEMA_2_REGISTERS
    ],
    "CREATE TRIGGER definitions_immutable_identity BEFORE UPDATE OF id,device_class_id ON device_class_attribute_definitions BEGIN SELECT RAISE(ABORT,'immutable definition identity'); END",
    "CREATE TRIGGER choices_immutable_identity BEFORE UPDATE OF id,attribute_definition_id ON device_class_attribute_choices BEGIN SELECT RAISE(ABORT,'immutable choice identity'); END",
    """CREATE TRIGGER choices_require_choice_insert BEFORE INSERT ON device_class_attribute_choices WHEN (SELECT value_type FROM device_class_attribute_definitions WHERE id=NEW.attribute_definition_id)<>'choice' BEGIN SELECT RAISE(ABORT,'choice owner must be choice type'); END""",
    """CREATE TRIGGER choices_require_choice_update BEFORE UPDATE ON device_class_attribute_choices WHEN (SELECT value_type FROM device_class_attribute_definitions WHERE id=NEW.attribute_definition_id)<>'choice' BEGIN SELECT RAISE(ABORT,'choice owner must be choice type'); END""",
    """CREATE TRIGGER definition_choice_type_restrict BEFORE UPDATE OF value_type ON device_class_attribute_definitions WHEN OLD.value_type='choice' AND NEW.value_type<>'choice' AND EXISTS(SELECT 1 FROM device_class_attribute_choices WHERE attribute_definition_id=OLD.id) BEGIN SELECT RAISE(ABORT,'choice definition has choices'); END""",
]

SCHEMA_3 = [
    "ALTER TABLE device_class_attribute_definitions ADD COLUMN numeric_min TEXT",
    "ALTER TABLE device_class_attribute_definitions ADD COLUMN numeric_max TEXT",
    """CREATE TABLE device_class_model_masks (id TEXT NOT NULL PRIMARY KEY, device_class_id TEXT NOT NULL UNIQUE REFERENCES device_classes(id) ON UPDATE RESTRICT ON DELETE RESTRICT, revision INTEGER NOT NULL DEFAULT 1 CHECK(typeof(revision)='integer' AND revision>0))""",
    """CREATE TABLE device_class_model_mask_components (id TEXT NOT NULL PRIMARY KEY, mask_id TEXT NOT NULL REFERENCES device_class_model_masks(id) ON UPDATE RESTRICT ON DELETE RESTRICT, position INTEGER NOT NULL CHECK(typeof(position)='integer' AND position>=0), component_kind TEXT NOT NULL CHECK(component_kind IN ('device_class_code','manufacturer_code','model_number','attribute')), attribute_definition_id TEXT REFERENCES device_class_attribute_definitions(id) ON UPDATE RESTRICT ON DELETE RESTRICT, separator_before TEXT NOT NULL CHECK(separator_before IN ('','_')), minimum_integer_width INTEGER CHECK(minimum_integer_width IS NULL OR (typeof(minimum_integer_width)='integer' AND minimum_integer_width BETWEEN 1 AND 19)), boolean_true_code TEXT, boolean_false_code TEXT, UNIQUE(mask_id,position), CHECK((component_kind='attribute')=(attribute_definition_id IS NOT NULL)), CHECK((position=0 AND separator_before='') OR position>0), CHECK(boolean_true_code IS NULL OR (length(boolean_true_code)>0 AND boolean_true_code NOT GLOB '*[^a-z0-9]*')), CHECK(boolean_false_code IS NULL OR (length(boolean_false_code)>0 AND boolean_false_code NOT GLOB '*[^a-z0-9]*')), CHECK(boolean_true_code IS NULL OR boolean_false_code IS NULL OR boolean_true_code<>boolean_false_code))""",
    "CREATE UNIQUE INDEX mask_core_once ON device_class_model_mask_components(mask_id,component_kind) WHERE component_kind<>'attribute'",
    "CREATE UNIQUE INDEX mask_attribute_once ON device_class_model_mask_components(mask_id,attribute_definition_id) WHERE component_kind='attribute'",
    """CREATE TABLE models (id TEXT NOT NULL PRIMARY KEY, manufacturer_id TEXT NOT NULL REFERENCES manufacturers(id) ON UPDATE RESTRICT ON DELETE RESTRICT, device_class_id TEXT NOT NULL REFERENCES device_classes(id) ON UPDATE RESTRICT ON DELETE RESTRICT, model_number INTEGER NOT NULL CHECK(typeof(model_number)='integer'), display_name TEXT NOT NULL CHECK(length(trim(display_name))>0 AND display_name=trim(display_name)), description TEXT CHECK(description IS NULL OR (length(trim(description))>0 AND description=trim(description))), generated_identifier TEXT NOT NULL UNIQUE CHECK((length(generated_identifier)>0 AND length(generated_identifier)<=255 AND generated_identifier NOT GLOB '*[^a-z0-9_]*' AND substr(generated_identifier,1,1)<>'_') OR generated_identifier GLOB '__hasset_rekey__*'), revision INTEGER NOT NULL DEFAULT 1 CHECK(typeof(revision)='integer' AND revision>0), UNIQUE(manufacturer_id,model_number))""",
    """CREATE TABLE model_attribute_values (id TEXT NOT NULL PRIMARY KEY, model_id TEXT NOT NULL REFERENCES models(id) ON UPDATE RESTRICT ON DELETE RESTRICT, attribute_definition_id TEXT NOT NULL REFERENCES device_class_attribute_definitions(id) ON UPDATE RESTRICT ON DELETE RESTRICT, text_value TEXT, number_value TEXT, boolean_value INTEGER CHECK(boolean_value IS NULL OR (typeof(boolean_value)='integer' AND boolean_value IN (0,1))), choice_id TEXT REFERENCES device_class_attribute_choices(id) ON UPDATE RESTRICT ON DELETE RESTRICT, UNIQUE(model_id,attribute_definition_id), CHECK((text_value IS NOT NULL)+(number_value IS NOT NULL)+(boolean_value IS NOT NULL)+(choice_id IS NOT NULL)=1))""",
    """CREATE TABLE model_identifier_history (id TEXT NOT NULL PRIMARY KEY, model_id TEXT NOT NULL REFERENCES models(id) ON UPDATE RESTRICT ON DELETE RESTRICT, prior_identifier TEXT NOT NULL, replaced_at TEXT NOT NULL)""",
    "CREATE TRIGGER masks_immutable_identity BEFORE UPDATE OF id,device_class_id ON device_class_model_masks BEGIN SELECT RAISE(ABORT,'immutable mask identity'); END",
    "CREATE TRIGGER mask_components_immutable_identity BEFORE UPDATE OF id,mask_id ON device_class_model_mask_components BEGIN SELECT RAISE(ABORT,'immutable mask component identity'); END",
    "CREATE TRIGGER models_immutable_id BEFORE UPDATE OF id ON models BEGIN SELECT RAISE(ABORT,'immutable model id'); END",
    "CREATE TRIGGER values_immutable_identity BEFORE UPDATE OF id,model_id,attribute_definition_id ON model_attribute_values BEGIN SELECT RAISE(ABORT,'immutable model value identity'); END",
    """CREATE TRIGGER mask_attribute_valid_insert BEFORE INSERT ON device_class_model_mask_components WHEN NEW.component_kind='attribute' AND NOT EXISTS(SELECT 1 FROM device_class_model_masks m JOIN device_class_attribute_definitions d ON d.device_class_id=m.device_class_id WHERE m.id=NEW.mask_id AND d.id=NEW.attribute_definition_id AND d.classification='identifying') BEGIN SELECT RAISE(ABORT,'invalid mask attribute'); END""",
    """CREATE TRIGGER mask_attribute_valid_update BEFORE UPDATE ON device_class_model_mask_components WHEN NEW.component_kind='attribute' AND NOT EXISTS(SELECT 1 FROM device_class_model_masks m JOIN device_class_attribute_definitions d ON d.device_class_id=m.device_class_id WHERE m.id=NEW.mask_id AND d.id=NEW.attribute_definition_id AND d.classification='identifying') BEGIN SELECT RAISE(ABORT,'invalid mask attribute'); END""",
    """CREATE TRIGGER model_requires_complete_mask_insert BEFORE INSERT ON models WHEN (SELECT count(*) FROM device_class_model_masks m JOIN device_class_model_mask_components c ON c.mask_id=m.id WHERE m.device_class_id=NEW.device_class_id AND c.component_kind IN ('device_class_code','manufacturer_code','model_number'))<>3 BEGIN SELECT RAISE(ABORT,'model requires complete mask'); END""",
    """CREATE TRIGGER model_requires_complete_mask_update BEFORE UPDATE OF device_class_id ON models WHEN (SELECT count(*) FROM device_class_model_masks m JOIN device_class_model_mask_components c ON c.mask_id=m.id WHERE m.device_class_id=NEW.device_class_id AND c.component_kind IN ('device_class_code','manufacturer_code','model_number'))<>3 BEGIN SELECT RAISE(ABORT,'model requires complete mask'); END""",
    """CREATE TRIGGER model_number_in_range_insert BEFORE INSERT ON models WHEN NOT EXISTS(SELECT 1 FROM manufacturers WHERE id=NEW.manufacturer_id AND NEW.model_number BETWEEN model_number_min AND model_number_max) BEGIN SELECT RAISE(ABORT,'model number outside manufacturer range'); END""",
    """CREATE TRIGGER model_number_in_range_update BEFORE UPDATE OF manufacturer_id,model_number ON models WHEN NOT EXISTS(SELECT 1 FROM manufacturers WHERE id=NEW.manufacturer_id AND NEW.model_number BETWEEN model_number_min AND model_number_max) BEGIN SELECT RAISE(ABORT,'model number outside manufacturer range'); END""",
    """CREATE TRIGGER model_value_valid_insert BEFORE INSERT ON model_attribute_values WHEN NOT EXISTS(SELECT 1 FROM models m JOIN device_class_attribute_definitions d ON d.device_class_id=m.device_class_id WHERE m.id=NEW.model_id AND d.id=NEW.attribute_definition_id AND ((d.value_type='text' AND NEW.text_value IS NOT NULL) OR (d.value_type='number' AND NEW.number_value IS NOT NULL) OR (d.value_type='boolean' AND NEW.boolean_value IS NOT NULL) OR (d.value_type='choice' AND NEW.choice_id IS NOT NULL AND EXISTS(SELECT 1 FROM device_class_attribute_choices c WHERE c.id=NEW.choice_id AND c.attribute_definition_id=d.id)))) BEGIN SELECT RAISE(ABORT,'invalid model value ownership'); END""",
    """CREATE TRIGGER model_value_valid_update BEFORE UPDATE ON model_attribute_values WHEN NOT EXISTS(SELECT 1 FROM models m JOIN device_class_attribute_definitions d ON d.device_class_id=m.device_class_id WHERE m.id=NEW.model_id AND d.id=NEW.attribute_definition_id AND ((d.value_type='text' AND NEW.text_value IS NOT NULL) OR (d.value_type='number' AND NEW.number_value IS NOT NULL) OR (d.value_type='boolean' AND NEW.boolean_value IS NOT NULL) OR (d.value_type='choice' AND NEW.choice_id IS NOT NULL AND EXISTS(SELECT 1 FROM device_class_attribute_choices c WHERE c.id=NEW.choice_id AND c.attribute_definition_id=d.id)))) BEGIN SELECT RAISE(ABORT,'invalid model value ownership'); END""",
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
    db.execute("PRAGMA recursive_triggers=ON")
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


def _check_model_schema(db, version):
    query = "SELECT sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name"
    statements = (METADATA_SCHEMA, *SCHEMA_2, *SCHEMA_3)
    if version >= 4:
        statements += tuple(SCHEMA_4)
    if version >= 5:
        statements += tuple(SCHEMA_5)
    with closing(sqlite3.connect(":memory:")) as reference:
        for statement in statements:
            reference.execute(statement)
        if version >= 6:
            rebuild_group_schema(reference)
        if version >= 7:
            create_observation_schema(reference)
        if version >= 8:
            create_reconciliation_schema(reference)
        if version >= 9:
            create_receipt_schema(reference)
        if version >= 10:
            extend_group_observation_schema(reference)
            extend_reconciliation_schema(reference)
        if version >= 11:
            create_staged_catalogue_schema(reference)
        if version >= PREPARED_SCHEMA_VERSION:
            create_migration_schema(reference)
            if table_is_activated(db):
                use_v2_expected_anchors(reference)
        expected = [row[0] for row in reference.execute(query)]
    if [row[0] for row in db.execute(query)] != expected:
        raise DatabaseError(f"Unexpected schema {version} database layout")
    if db.execute("SELECT 1 FROM models WHERE generated_identifier GLOB '__hasset_rekey__*'").fetchone():
        raise DatabaseError("Unexpected reserved model identifier")
    if version >= 4 and db.execute(
        "SELECT 1 FROM physical_assets WHERE generated_identifier GLOB '__hasset_rekey__*'"
    ).fetchone():
        raise DatabaseError("Unexpected reserved physical asset identifier")
    if version >= 5 and db.execute(
        "SELECT 1 FROM expected_entities WHERE expected_entity_id GLOB '__hasset_rekey__*'"
    ).fetchone():
        raise DatabaseError("Unexpected reserved expected entity identifier")
    if version >= 6:
        verify_group_state(db)
    if version >= 8:
        verify_acceptance_roles(db)


def _migrate_one_to_two(db):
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


def _migrate_two_to_three(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 2:
        raise DatabaseError("Unexpected schema 2 database version")
    _check_schema_two(db)
    marker = _read_marker(db)
    with _startup_step("schema 3 creation"):
        for sql in SCHEMA_3:
            db.execute(sql)
    with _startup_step("schema 3 verification"):
        _check_model_schema(db, 3)
        _check_integrity(db)
        db.execute("PRAGMA user_version=3")
        if _read_marker(db) != marker:
            raise DatabaseError(
                "Database initialization marker changed during migration"
            )


def _migrate_three_to_four(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 3:
        raise DatabaseError("Unexpected schema 3 database version")
    _check_model_schema(db, 3)
    marker = _read_marker(db)
    with _startup_step("schema 4 creation"):
        for sql in SCHEMA_4:
            db.execute(sql)
    with _startup_step("schema 4 verification"):
        _check_model_schema(db, 4)
        _check_integrity(db)
        db.execute("PRAGMA user_version=4")
        if _read_marker(db) != marker:
            raise DatabaseError("Database initialization marker changed during migration")


def _migrate_four_to_five(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 4:
        raise DatabaseError("Unexpected schema 4 database version")
    _check_model_schema(db, 4)
    marker = _read_marker(db)
    with _startup_step("schema 5 creation"):
        for sql in SCHEMA_5:
            db.execute(sql)
    with _startup_step("schema 5 verification"):
        _check_model_schema(db, 5)
        _check_integrity(db)
        db.execute("PRAGMA user_version=5")
        if _read_marker(db) != marker:
            raise DatabaseError("Database initialization marker changed during migration")


def _migrate_five_to_six(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 5:
        raise DatabaseError("Unexpected schema 5 database version")
    _check_model_schema(db, 5)
    _check_integrity(db)
    marker = _read_marker(db)
    with _startup_step("schema 6 rebuild and backfill"):
        rebuild_group_schema(db)
    with _startup_step("schema 6 verification"):
        _check_model_schema(db, 6)
        _check_integrity(db)
        if _read_marker(db) != marker:
            raise DatabaseError("Database initialization marker changed during migration")
        db.execute("PRAGMA user_version=6")


def _catalogue_digest(db, table_names):
    digest = hashlib.sha256()
    for table in table_names:
        quoted_table = '"' + table.replace('"', '""') + '"'
        digest.update(table.encode() + b"\0")
        for row in db.execute(f"SELECT * FROM {quoted_table} ORDER BY rowid"):
            digest.update(repr(tuple(row)).encode() + b"\0")
    return digest.digest()


def _migrate_six_to_seven(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 6:
        raise DatabaseError("Unexpected schema 6 database version")
    _check_model_schema(db, 6)
    _check_integrity(db)
    marker = _read_marker(db)
    catalogue_tables = [
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' "
            "AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )
    ]
    before = _catalogue_digest(db, catalogue_tables)
    with _startup_step("schema 7 creation"):
        create_observation_schema(db)
    with _startup_step("schema 7 verification"):
        _check_model_schema(db, 7)
        _check_integrity(db)
        if [tuple(row) for row in db.execute("PRAGMA integrity_check")] != [("ok",)]:
            raise DatabaseError("Schema 7 failed integrity verification")
        if _catalogue_digest(db, catalogue_tables) != before or _read_marker(db) != marker:
            raise DatabaseError("Catalogue changed during schema 7 migration")
        if [tuple(row) for row in db.execute("SELECT * FROM ha_refresh_control")] != [
            (1, 1, None, None, None, None, 0, "initial")
        ]:
            raise DatabaseError("Unexpected initial Home Assistant refresh control")
        tables = db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' "
            "AND name GLOB 'ha_*' AND name<>'ha_refresh_control'"
        )
        for table, in tables:
            if db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
                raise DatabaseError("Unexpected observation in schema 7 migration")
        db.execute("PRAGMA user_version=7")


def _migrate_seven_to_eight(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 7:
        raise DatabaseError("Unexpected schema 7 database version")
    _check_model_schema(db, 7)
    _check_integrity(db)
    marker = _read_marker(db)
    existing_tables = [
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' "
            "AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )
    ]
    before = _catalogue_digest(db, existing_tables)
    with _startup_step("schema 8 creation"):
        create_reconciliation_schema(db)
    with _startup_step("schema 8 verification"):
        _check_model_schema(db, 8)
        _check_integrity(db)
        if [tuple(row) for row in db.execute("PRAGMA integrity_check")] != [("ok",)]:
            raise DatabaseError("Schema 8 failed integrity verification")
        if _catalogue_digest(db, existing_tables) != before or _read_marker(db) != marker:
            raise DatabaseError("Existing data changed during schema 8 migration")
        if db.execute("SELECT 1 FROM reconciliation_acceptances LIMIT 1").fetchone():
            raise DatabaseError("Unexpected acceptance in schema 8 migration")
        db.execute("PRAGMA user_version=8")


def _migrate_eight_to_nine(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 8:
        raise DatabaseError("Unexpected schema 8 database version")
    _check_model_schema(db, 8)
    _check_integrity(db)
    marker = _read_marker(db)
    existing_tables = [
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' "
            "AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )
    ]
    before = _catalogue_digest(db, existing_tables)
    with _startup_step("schema 9 creation"):
        create_receipt_schema(db)
    with _startup_step("schema 9 verification"):
        _check_model_schema(db, 9)
        _check_integrity(db)
        if [tuple(row) for row in db.execute("PRAGMA integrity_check")] != [("ok",)]:
            raise DatabaseError("Schema 9 failed integrity verification")
        if _catalogue_digest(db, existing_tables) != before or _read_marker(db) != marker:
            raise DatabaseError("Existing data changed during schema 9 migration")
        db.execute("PRAGMA user_version=9")


def _migrate_nine_to_ten(db):
    _check_model_schema(db, 9)
    _check_integrity(db)
    tables = {
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
        )
    }
    group_table = "ha_group_observations"
    old_columns = ",".join(row[1] for row in db.execute(f"PRAGMA table_info({group_table})"))
    unchanged_tables = sorted(tables - {group_table})
    before = _catalogue_digest(db, unchanged_tables)
    old_groups = list(db.execute(f"SELECT {old_columns} FROM {group_table} ORDER BY id"))
    with _startup_step("schema 10 creation"):
        extend_group_observation_schema(db)
        extend_reconciliation_schema(db)
    with _startup_step("schema 10 verification"):
        _check_model_schema(db, 10)
        _check_integrity(db)
        if [tuple(row) for row in db.execute("PRAGMA integrity_check")] != [("ok",)]:
            raise DatabaseError("Schema 10 failed integrity verification")
        if (
            _catalogue_digest(db, unchanged_tables) != before
            or list(db.execute(f"SELECT {old_columns} FROM {group_table} ORDER BY id")) != old_groups
        ):
            raise DatabaseError("Existing data changed during schema 10 migration")
        db.execute("PRAGMA user_version=10")


def _migrate_ten_to_eleven(db):
    _check_model_schema(db, 10)
    _check_integrity(db)
    tables = [
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )
    ]
    before = _catalogue_digest(db, tables)
    with _startup_step("schema 11 staging creation"):
        create_staged_catalogue_schema(db)
    with _startup_step("schema 11 verification"):
        _check_model_schema(db, 11)
        _check_integrity(db)
        if [tuple(row) for row in db.execute("PRAGMA integrity_check")] != [("ok",)]:
            raise DatabaseError("Schema 11 failed integrity verification")
        if _catalogue_digest(db, tables) != before:
            raise DatabaseError("Existing data changed during schema 11 migration")
        db.execute("PRAGMA user_version=11")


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
                if version not in range(SCHEMA_VERSION + 1) and version != PREPARED_SCHEMA_VERSION:
                    raise DatabaseError("Unsupported database schema version")
                # Existing Stable databases remain eligible for direct schema 10 preflight.
                preserve_schema_ten = version == 10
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
                    _migrate_one_to_two(db)
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                    # A concurrent startup may have completed the next migration.
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 2:
                    _migrate_two_to_three(db)
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 3:
                    _migrate_three_to_four(db)
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 4:
                    _migrate_four_to_five(db)
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 5:
                    _migrate_five_to_six(db)
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 6:
                    _migrate_six_to_seven(db)
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 7:
                    _migrate_seven_to_eight(db)
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 8:
                    _migrate_eight_to_nine(db)
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 9:
                    _migrate_nine_to_ten(db)
                    db.commit()
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 10 and not preserve_schema_ten:
                    _migrate_ten_to_eleven(db)
                    version = 11
                else:
                    _check_model_schema(db, version)
                    _read_marker(db)
                    if version == PREPARED_SCHEMA_VERSION:
                        verify_migration_preparation(db)
            with _startup_step("transaction commit"):
                db.commit()
        except Exception:
            try:
                db.rollback()
            except sqlite3.Error:
                # Closing the connection also rolls back any still-open transaction.
                pass
            raise
    return version


def verify_migration_preparation(db):
    record = db.execute("SELECT * FROM catalogue_migration_preparation WHERE id=1").fetchone()
    if record is None or record["initialized_at"] != _read_marker(db):
        raise DatabaseError("Migration preparation evidence does not match this database")
    return record


def table_is_activated(db):
    return bool(db.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name='catalogue_activation'"
    ).fetchone() and db.execute("SELECT 1 FROM catalogue_activation WHERE id=1").fetchone())


@contextmanager
def connect(path=DATABASE_PATH, *, write=False, revalidate=True):
    uri = path.absolute().as_uri() + ("?mode=rw" if write else "?mode=ro")
    db = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=30)
    _configure(db)
    try:
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db
        if write:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version >= 8:
                verify_acceptance_roles(db)
                if revalidate:
                    from .reconciliation_revalidation import revalidate_acceptances

                    revalidate_acceptances(db)
            if version >= 6:
                verify_group_state(db)
                _check_integrity(db)
            db.commit()
    except Exception:
        if write:
            db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def read_snapshot(path=DATABASE_PATH, *, db=None):
    """Use an existing transaction or open a standalone consistent snapshot."""
    if db is not None:
        yield db
        return
    with connect(path) as connection:
        connection.execute("BEGIN")
        yield connection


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
