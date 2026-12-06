"""Association dependencies and non-blocking observed identifier evidence."""

from dataclasses import dataclass

from .catalogue import ValidationError
from .database import connect

_TARGET_COLUMNS = {"asset": "expected_entity_id", "group": "group_id"}


def association_dependency(db, kind, identifier, final_identifier, *, enforce_domain=True):
    column = _TARGET_COLUMNS[kind]
    linked = db.execute(
        f"""SELECT l.id,l.revision,e.id AS observation_id,e.entity_id
            FROM ha_entity_associations AS l JOIN ha_entities AS e ON e.id=l.entity_id
            WHERE l.{column}=?""", (identifier,)
    ).fetchone()
    if linked is None:
        return None
    if final_identifier is None:
        raise ValidationError("Disassociate the observed HA Entity before deleting this record.")
    if enforce_domain and linked["entity_id"].partition(".")[0] != final_identifier.partition(".")[0]:
        raise ValidationError(
            f"Disassociate the HA Entity {linked['entity_id']} before changing the expected Domain."
        )
    return {
        "association_id": linked["id"], "revision": linked["revision"],
        "observation_id": linked["observation_id"],
        "domain": linked["entity_id"].partition(".")[0],
    }


def observed_identifier_evidence(db, candidates, *, paired=None):
    """Use only claims from the current committed observation. This never blocks a write."""
    if not candidates:
        return None
    state = db.execute(
        """SELECT g.id,g.capture_finished_at,t.result
           FROM ha_refresh_control AS c
           LEFT JOIN ha_generations AS g ON g.id=c.current_generation_id
           LEFT JOIN ha_refresh_attempts AS t ON t.id=c.last_terminal_attempt_id
           WHERE c.id=1"""
    ).fetchone()
    if state is None or state["id"] is None:
        return {"generation": None, "captured_at": None, "freshness": None, "warnings": []}
    warnings = []
    for kind, identity, identifier in sorted(set(candidates), key=lambda item: (item[2], item[0], item[1] or "")):
        column = _TARGET_COLUMNS[kind]
        row = db.execute(
            f"""SELECT claim.entity_id,claim.observation_id,claim.source_domain,l.{column} AS owner
                FROM ha_entity_claims AS claim
                LEFT JOIN ha_entity_associations AS l ON l.entity_id=claim.observation_id
                WHERE claim.generation_id=? AND claim.entity_id=?""",
            (state["id"], identifier),
        ).fetchone()
        if row is None or identity is not None and row["owner"] == identity:
            continue
        if paired and paired.get((kind, identity, identifier)) == row["observation_id"] and row["observation_id"]:
            continue
        warnings.append({
            "identifier": identifier, "kind": "Registry" if row["observation_id"] else "Source only",
            "source_domain": row["source_domain"],
        })
    return {
        "generation": state["id"], "captured_at": state["capture_finished_at"],
        "freshness": "current" if state["result"] == "success" else "stale", "warnings": warnings,
    }


@dataclass(frozen=True)
class CatalogueResult:
    message: str
    evidence: dict


def identifier_evidence_for_record(path, kind, identifier, full_identifier):
    with connect(path) as db:
        db.execute("BEGIN")
        return observed_identifier_evidence(db, [(kind, identifier, full_identifier)])


def catalogue_result(message, evidence):
    if evidence is None:
        return message
    if evidence["generation"] is None:
        return message + " Actual identifier coverage is unavailable."
    if evidence["warnings"]:
        return CatalogueResult(message, evidence)
    return f"{message} No opposing identifier claim in the {evidence['freshness']} capture at {evidence['captured_at']}."
