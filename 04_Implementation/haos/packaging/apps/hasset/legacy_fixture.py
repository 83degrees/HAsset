"""Build older synthetic migration fixtures from a current catalogue database."""


def drop_empty_observation_tables(db):
    """Remove empty reconciliation and observation data from a disposable copy."""
    if db.execute("SELECT 1 FROM reconciliation_acceptances LIMIT 1").fetchone():
        raise AssertionError("Legacy test fixture has reconciliation acceptances")
    db.execute("DROP TABLE reconciliation_acceptances")
    tables = db.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name GLOB 'ha_*'"
    ).fetchall()
    for name, in tables:
        allowed = 1 if name == "ha_refresh_control" else 0
        if db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] != allowed:
            raise AssertionError("Legacy test fixture has observation data")
    for name, in tables:
        db.execute(f'DROP TABLE "{name}"')
