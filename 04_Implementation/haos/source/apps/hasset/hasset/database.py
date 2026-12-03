"""Initialize the App-private SQLite database and read its persisted marker."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3

DATABASE_PATH = Path("/data/hasset/hasset.sqlite3")
SCHEMA_VERSION = 1
METADATA_SCHEMA = (
    "CREATE TABLE app_metadata (key TEXT NOT NULL PRIMARY KEY, value TEXT NOT NULL)"
)


class DatabaseError(RuntimeError):
    """A safe database diagnostic that excludes local data and paths."""


def initialize(path: Path = DATABASE_PATH) -> int:
    try:
        with closing(sqlite3.connect(path, isolation_level=None)) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA trusted_schema = OFF")
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, SCHEMA_VERSION):
                    raise DatabaseError("Unsupported database schema version")

                if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise DatabaseError("Database integrity check failed")
                if connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise DatabaseError("Unexpected database journal mode")

                objects = connection.execute(
                    "SELECT type, name, sql FROM sqlite_schema "
                    "WHERE name NOT GLOB 'sqlite_*' ORDER BY name"
                ).fetchall()
                if version == 0:
                    if objects:
                        raise DatabaseError("Unrecognised unversioned database")
                    connection.execute(METADATA_SCHEMA)
                    connection.execute(
                        "INSERT INTO app_metadata (key, value) VALUES (?, ?)",
                        ("initialized_at", datetime.now(UTC).isoformat()),
                    )
                    connection.execute("PRAGMA user_version = 1")
                else:
                    if objects != [("table", "app_metadata", METADATA_SCHEMA)]:
                        raise DatabaseError("Unexpected database layout")
                    _read_marker(connection)

    except sqlite3.Error:
        raise DatabaseError("Database could not be opened or migrated") from None
    return SCHEMA_VERSION


def read_initialized_at(path: Path = DATABASE_PATH) -> str:
    """Read the stored UTC timestamp without creating or writing to the database."""
    uri = path.absolute().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA trusted_schema = OFF")
            return _read_marker(connection)
    except sqlite3.Error:
        raise DatabaseError("Database initialization marker could not be read") from None


def _read_marker(connection: sqlite3.Connection) -> str:
    marker = connection.execute(
        "SELECT value FROM app_metadata WHERE key = 'initialized_at'"
    ).fetchone()
    if marker is None:
        raise DatabaseError("Database initialization marker is missing")
    try:
        if datetime.fromisoformat(marker[0]).utcoffset() != timedelta(0):
            raise ValueError
    except (TypeError, ValueError):
        raise DatabaseError("Invalid database initialization marker") from None
    return marker[0]
