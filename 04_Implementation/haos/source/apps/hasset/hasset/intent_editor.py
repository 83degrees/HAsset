"""Build explicit catalogue decisions from the guided editor's named choices."""

from collections import defaultdict
from dataclasses import asdict, replace
from uuid import uuid4

from .catalogue import DOMAIN_CODE, ValidationError
from .database import read_snapshot
from .migration_intent import _parse_intent
from .migration_review import intent_evidence
from .staged_catalogue import _observations, _stage_rows, _targets, legacy_expectations, transition_options

STEPS = ("integrations", "models", "assets", "survivors", "retirements", "review")


def editor_view(path, intent, *, migration, step, focus=""):
    with read_snapshot(path) as db:
        models = {row["id"]: dict(row) for row in db.execute(
            "SELECT id,generated_identifier,display_name FROM models ORDER BY generated_identifier,id"
        )}
        definitions = {row["id"]: dict(row) for row in db.execute(
            "SELECT id,model_id,name,status FROM expected_entity_definitions ORDER BY name,id"
        )}
        assets = {row["id"]: dict(row) for row in db.execute(
            "SELECT id,model_id,generated_identifier,display_name FROM physical_assets WHERE status='active' "
            "ORDER BY generated_identifier,id"
        )}
        evidence = intent_evidence(db)
        expectations = {row["id"]: row for row in evidence["expectations"]}
        registered = {row["id"]: row for row in intent["integrations"]}
        matrices = {row["id"]: row for row in intent["models"]}
        selections = {row["asset"]: row["integrations"] for row in intent["selections"]}
        anchors = _stage_rows(db)
        transitions, problem = _survivors(db, intent, anchors, migration) if step == "survivors" else ({}, None)
    model_id = assets[focus]["model_id"] if step == "assets" and focus in assets else focus
    matrix = matrices.get(model_id, {"id": model_id, "concurrent": None, "integrations": [], "cells": []})
    options = {key: item for key, item in registered.items() if item["active"]}
    for key in matrix["integrations"]:
        if key in registered:
            options.setdefault(key, registered[key])
    selectable = {key: item for key, item in options.items() if key in matrix["integrations"] and item["active"]}
    chosen = {f"{row['asset']}:{row['definition']}": f"{row['entity']}:{row['integration']}" for row in intent["survivors"]}
    survivor_reasons = {f"{row['asset']}:{row['definition']}": row["reason"] for row in intent["survivors"]}
    held = {}
    for key, row in expectations.items():
        owner = matrices.get(row["model_id"], {})
        applicable = {(definition, integration) for definition, integration in owner.get("cells", ())}
        if row["status"] == "active" and not any((row["definition_id"], item) in applicable
                                                  for item in selections.get(row["asset_id"], ())):
            held[key] = row
    return {
        "step": step, "focus": focus, "model_id": model_id, "models": models,
        "definitions": definitions, "assets": assets, "evidence": evidence, "expectations": expectations,
        "matrix": matrix, "cells": {tuple(cell) for cell in matrix["cells"]},
        "registered": registered, "options": options, "selectable": selectable,
        "selections": selections, "selected": selections.get(focus, ()),
        "transitions": transitions, "chosen": chosen, "survivor_reasons": survivor_reasons, "anchors": anchors,
        "held": held, "retirements": intent.get("retirements", {}),
        "incomplete_models": sum(key not in matrices for key in models),
        "incomplete_assets": sum(key not in selections for key in assets),
        "problem": problem,
    }


def _survivors(db, intent, anchors, migration):
    integrations, models, selections, _, _ = _parse_intent(intent)
    integrations = {row.id: row for row in integrations}
    try:
        targets, _ = _targets(db, integrations, {row.id: row for row in models}, {row.asset: row for row in selections})
    except ValidationError as error:
        return {}, str(error)
    _, comparable = _observations(db)
    legacy = legacy_expectations(db) if migration else {}
    grouped = defaultdict(list)
    for row in anchors.values():
        grouped[row.asset, row.definition].append(row)
    decisions = {}
    for pair, requested in sorted(targets.items()):
        source = legacy.get(pair)
        if source is not None and source["status"] != "active":
            source = None
        transition, choices, suggestion = transition_options(pair, requested, grouped[pair], source, comparable, integrations)
        if transition:
            decisions[":".join(pair)] = {"kind": transition, "choices": choices, "suggestion": suggestion,
                                        "asset": pair[0], "definition": pair[1]}
    return decisions, None


def edit_intent(intent, view, form, *, migration):
    step, focus = view["step"], view["focus"]
    if step == "integrations":
        code, name, domain = (form.get(field, "").strip() for field in ("code", "name", "domain"))
        if not (code and len(code) <= 64 and code.isascii() and code.isalnum() and code == code.lower()
                and name and "\0" not in name and len(domain) <= 64 and DOMAIN_CODE.fullmatch(domain)):
            raise ValidationError("Enter a name, lowercase alphanumeric code and canonical HA Integration domain.")
        identity = str(uuid4()) if focus == "new" else focus
        if focus != "new" and focus not in view["registered"]:
            raise ValidationError("Choose an Intended Integration from the register.")
        active = form.get("active") == "yes"
        others = [row for row in intent["integrations"] if row["id"] != identity]
        if any(row["code"] == code or active and row["active"] and row["domain"] == domain for row in others):
            raise ValidationError("The code or active HA domain is already assigned to another Intended Integration.")
        intent["integrations"] = others + [dict(id=identity, code=code, name=name, domain=domain, active=active)]
        return identity
    if step == "models":
        if focus not in view["models"] or form.get("concurrent") not in ("yes", "no"):
            raise ValidationError("Choose a Model and explicitly set concurrency.")
        applicable = sorted(set(form.getlist("applicable")))
        cells = sorted(set(form.getlist("cell")))
        valid_cells = {f"{key}:{item}" for key, row in view["definitions"].items()
                       if row["model_id"] == focus for item in applicable}
        if any(key not in view["options"] or not view["options"][key]["active"] for key in applicable) or set(cells) - valid_cells:
            raise ValidationError("Every matrix cell needs a selected, active Model Integration. Clear the conflicting cells.")
        intent["models"] = [row for row in intent["models"] if row["id"] != focus] + [
            dict(id=focus, concurrent=form["concurrent"] == "yes", integrations=applicable,
                 cells=[cell.split(":") for cell in cells]),
        ]
    elif step == "assets":
        chosen = sorted({item for item in form.getlist("selected") if item})
        if view["matrix"]["concurrent"] is None or set(chosen) - view["selectable"].keys() or (
                not view["matrix"]["concurrent"] and len(chosen) > 1):
            raise ValidationError("Choose eligible Integrations for the configured Model and its concurrency.")
        if not chosen and form.get("no_selection") != "yes":
            raise ValidationError("Choose an Integration or explicitly record an empty selection.")
        if focus in view["assets"]:
            affected = {focus}
        elif focus in view["models"] and form.get("apply_model") == "yes":
            affected = {key for key, row in view["assets"].items() if row["model_id"] == focus}
        else:
            raise ValidationError("Choose an Asset or confirm the selection for all Assets of the selected Model.")
        intent["selections"] = [row for row in intent["selections"] if row["asset"] not in affected]
        intent["selections"].extend(dict(asset=key, integrations=chosen) for key in sorted(affected))
    elif step == "survivors":
        value = form.get("survivor", "")
        candidates = view["transitions"].get(focus, {}).get("choices", ())
        choice = next((row for row in candidates if f"{row.entity}:{row.integration}" == value), None)
        reason = form.get("survivor_reason", "").strip()
        if value and (not choice or not reason):
            raise ValidationError("Choose an eligible surviving identity and enter a reason.")
        intent["survivors"] = [row for row in intent["survivors"] if f"{row['asset']}:{row['definition']}" != focus]
        if choice:
            intent["survivors"].append(asdict(replace(choice, reason=reason)))
    elif step == "retirements" and migration:
        reason = form.get("retirement_reason", "").strip()
        if form.get("approve") == "yes":
            if focus not in view["held"] or not reason:
                raise ValidationError("Choose a held legacy expectation and give a reason for retirement.")
            intent.setdefault("retirements", {})[focus] = reason
        else:
            intent.setdefault("retirements", {}).pop(focus, None)
    else:
        raise ValidationError("Choose a decision to edit.")
    return focus
