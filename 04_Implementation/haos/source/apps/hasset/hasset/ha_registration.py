"""Associate observations in the transaction of an existing registration workflow."""

from .asset_impact import snapshot_digest
from .catalogue import ValidationError
from .database import connect
from .ha_associations import AssociationPreviewChanged, apply_association, _plan
from .ha_catalogue_impact import observed_identifier_evidence
from .ha_refresh import capture_status
from .ha_registers import observed


def registration_source(path, kind, identifier):
    if not identifier:
        return None
    with connect(path) as db:
        from .database import table_is_activated

        if table_is_activated(db):
            return None
        row = observed(db, kind, identifier)
        return dict(row) if row else None


def _eligible(db, kind, identifier, expected):
    row = observed(db, kind, identifier)
    if row is None or row["scope_reason"] != "In scope":
        raise ValidationError("The observation must be present and in scope.")
    if row["association_id"]:
        raise ValidationError("An associated observation cannot be registered into another link.")
    if kind == "entities" and row["identifier"].partition(".")[0] != expected.partition(".")[0]:
        raise ValidationError("The resulting expected Domain must match the observed Entity.")
    status = capture_status(db)
    if status["generation"] is None:
        raise ValidationError("A successful observation in the current identity epoch is required.")
    material = {
        field: row[field] for field in ("id", "epoch", "identifier", "display_name", "flag_revision", "integration_id")
    }
    return {
        "observed": material, "freshness": status["freshness"],
        "generation": status["generation"]["id"], "captured_at": status["generation"]["capture_finished_at"],
    }


def pair_preview(path, preview, target_kind, identifier, *, asset_id=None):
    if not identifier:
        return preview
    from .database import table_is_activated

    with connect(path) as db:
        if table_is_activated(db):
            raise ValidationError("Review associations separately in the catalogue association workspace.")
    command = preview["command"]
    if target_kind == "asset" and command["event"] == "created":
        expected = preview["asset_changes"][0]["new"]
        observed_kind, evidence = "devices", preview["entity_plan"]["groups"]["observation_evidence"]
    elif target_kind == "group" and command["action"] == "create":
        result = preview["impact"]["changes"][0]["new"]
        expected = result["expected_entity_id"]
        observed_kind, evidence = "entities", preview["impact"]["observation_evidence"]
    elif target_kind == "entity" and command["action"] == "create":
        planned = [
            row for row in preview["entity_plan"]["changes"]
            if row["asset_id"] == asset_id and row["event"] == "created"
        ]
        if len(planned) != 1:
            raise ValidationError("Choose an active Physical Asset for this new definition.")
        expected = planned[0]["new"]
        observed_kind, evidence = "entities", preview["entity_plan"]["groups"]["observation_evidence"]
    else:
        raise ValidationError("Choose a new catalogue registration to pair with an observation.")

    with connect(path) as db:
        db.execute("BEGIN")
        view = _eligible(db, observed_kind, identifier, expected)
    pair = {
        "observation_id": identifier, "kind": observed_kind,
        "target_kind": target_kind, "identifier": expected, "asset_id": asset_id,
    }
    pair["digest"] = snapshot_digest(pair, view["observed"])
    pair["freshness"] = view["freshness"]
    pair["generation"] = view["generation"]
    preview["pair"] = pair
    preview["pair_view"] = view
    if evidence and observed_kind == "entities" and view["observed"]["identifier"] == expected:
        evidence["warnings"] = [warning for warning in evidence["warnings"] if warning["identifier"] != expected]
    return preview


def repreview_pair(path, old, updated):
    if (pair := old.get("pair")) is not None:
        return pair_preview(path, updated, pair["target_kind"], pair["observation_id"], asset_id=pair["asset_id"])
    return updated


def commit_registration(path, preview, catalogue_commit):
    if (pair := preview.get("pair")) is None:
        return catalogue_commit(preview)
    with connect(path, write=True) as db:
        from .database import table_is_activated

        if table_is_activated(db):
            raise AssociationPreviewChanged("Catalogue mode changed. Review associations in the catalogue workspace.")
        view = _eligible(db, pair["kind"], pair["observation_id"], pair["identifier"])
        command = {key: value for key, value in pair.items() if key not in ("digest", "freshness", "generation")}
        if snapshot_digest(command, view["observed"]) != pair["digest"]:
            raise AssociationPreviewChanged("The observation changed. Review the registration and link again.")
        if view["freshness"] == "stale" and pair["freshness"] != "stale":
            raise AssociationPreviewChanged("The observation is now stale. Review the warning before confirming.")

        saved = catalogue_commit(preview, db=db)
        target_kind = pair["target_kind"]
        target_id = saved
        if target_kind == "entity":
            row = db.execute(
                """SELECT e.id FROM expected_entities AS e
                   JOIN expected_entity_identities AS i ON i.id=e.id
                   WHERE e.asset_id=? AND i.definition_id=?""",
                (pair["asset_id"], saved),
            ).fetchone()
            if row is None:
                raise ValidationError("The selected Asset no longer produces this Expected Entity.")
            target_id = row["id"]
        link = _plan(db, {
            "kind": pair["kind"], "action": "create", "observation_id": pair["observation_id"],
            "target_kind": target_kind, "target_id": target_id,
        })
        if link["impact"]["target"]["identifier"] != pair["identifier"]:
            raise AssociationPreviewChanged("The resulting identifier changed. Review the registration again.")
        apply_association(db, dict(link, freshness=view["freshness"]))
        if target_kind in ("entity", "group"):
            evidence = observed_identifier_evidence(
                db, [("asset" if target_kind == "entity" else "group", target_id, pair["identifier"])],
            )
            originals = preview.get("observation_evidence")
            if originals and evidence:
                evidence["warnings"] += [
                    row for row in originals["warnings"] if row["identifier"] != pair["identifier"]
                ]
            preview["observation_evidence"] = evidence
    return saved
