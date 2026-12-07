"""Preview and record operator-declared Home Assistant registry discontinuities."""

from dataclasses import dataclass
from datetime import UTC, datetime

from .database import DATABASE_PATH, DatabaseError, connect


class ContinuityPreviewChanged(Exception):
    """The continuity declaration needs a new preview."""


@dataclass(frozen=True)
class ContinuityImpact:
    epoch: int
    revision: int
    device_count: int
    entity_count: int
    link_count: int
    in_flight_attempt_id: str | None
    acceptance_ids: tuple[str, ...]


def _read_impact(db):
    row = db.execute(
        """SELECT c.epoch, c.observation_revision,
               (SELECT count(*) FROM ha_devices WHERE epoch=c.epoch),
               (SELECT count(*) FROM ha_entities WHERE epoch=c.epoch),
               (SELECT count(*) FROM ha_device_associations AS l
                   JOIN ha_devices AS d ON d.id=l.device_id WHERE d.epoch=c.epoch)
               + (SELECT count(*) FROM ha_entity_associations AS l
                   JOIN ha_entities AS e ON e.id=l.entity_id WHERE e.epoch=c.epoch),
               c.in_flight_attempt_id
           FROM ha_refresh_control AS c WHERE c.id=1"""
    ).fetchone()
    if row is None:
        raise DatabaseError("Missing Home Assistant refresh control")
    acceptance_ids = tuple(entry[0] for entry in db.execute("SELECT id FROM reconciliation_acceptances ORDER BY id"))
    return ContinuityImpact(*row, acceptance_ids)


def preview_break(path=DATABASE_PATH):
    """Describe the active observation epoch affected by a declaration."""
    with connect(path) as db:
        db.execute("BEGIN")
        return _read_impact(db)


def declare_break(preview, *, declared_by, path=DATABASE_PATH):
    """Apply a confirmed declaration from the authenticated operator workflow."""
    if not declared_by.strip():
        raise ValueError("A continuity declaration requires an operator")
    with connect(path, write=True) as db:
        current = _read_impact(db)
        if current != preview:
            raise ContinuityPreviewChanged("Home Assistant observations or links changed")
        epoch = current.epoch + 1
        now = datetime.now(UTC).isoformat()
        db.execute(
            "INSERT INTO ha_identity_epochs(id,declared_at,declared_by,previous_epoch) VALUES (?,?,?,?)",
            (epoch, now, declared_by, current.epoch),
        )
        if current.in_flight_attempt_id:
            result = db.execute(
                """UPDATE ha_refresh_attempts
                   SET result='abandoned', finished_at=?, failure_code='continuity_break'
                   WHERE id=? AND epoch=? AND result IS NULL""",
                (now, current.in_flight_attempt_id, current.epoch),
            )
            if result.rowcount != 1:
                raise DatabaseError("Invalid Home Assistant refresh attempt")
        db.execute(
            """UPDATE ha_refresh_control
               SET epoch=?, current_generation_id=NULL, in_flight_attempt_id=NULL, fence=NULL,
                   last_terminal_attempt_id=coalesce(?,last_terminal_attempt_id),
                   observation_revision=observation_revision+1, continuity='break_declared'
               WHERE id=1""",
            (epoch, current.in_flight_attempt_id),
        )
    return epoch
