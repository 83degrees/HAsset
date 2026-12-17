"""Apply version 2 workbook deltas to the common target impact planner."""

from collections import defaultdict
from dataclasses import asdict, replace

from .catalogue import ValidationError
from .migration_activation import apply_active_target_plan
from .staged_catalogue import Integration, ModelIntent, Selection, Survivor, _plan, retained_selection_rows

_RELATIONSHIPS = {
    "Model Integrations": "Model", "Definition Integrations": "Definition", "Asset Integrations": "Asset",
}


def stored_intent(db):
    integrations = {row[0]: Integration(*row[:4], bool(row[4])) for row in db.execute(
        "SELECT id,code,name,domain,active FROM staged_integrations",
    )}
    concurrency = {row[0]: bool(row[1]) for row in db.execute("SELECT model_id,concurrent FROM staged_models")}
    edges = {name: defaultdict(set) for name in _RELATIONSHIPS}
    for name, query in {
        "Model Integrations": "SELECT model_id,integration_id FROM staged_model_integrations",
        "Definition Integrations": "SELECT definition_id,integration_id FROM staged_definition_integrations",
    }.items():
        for owner, target in db.execute(query):
            edges[name][owner].add(target)
    for owner, target in retained_selection_rows(db):
        edges["Asset Integrations"][owner].add(target)
    return integrations, concurrency, edges


def _integration_changes(register, commands, summary):
    fields = {"Code": "code", "Display Name": "name", "HA Integration Domain": "domain"}
    for command in commands:
        identity = command.identity
        previous = register.get(identity)
        if command.operation == "Create":
            after = Integration(identity, *(command.fields[key] for key in fields))
        elif command.operation == "Update":
            after = replace(previous, **{fields[key]: value for key, value in command.fields.items()})
        else:
            active = command.operation == "Reactivate"
            if previous.active == active:
                raise ValidationError("The intended Integration is already in the requested lifecycle state.")
            after = replace(previous, active=active)
        register[identity] = after
        if previous != after:
            summary.append((command, after.code))


def _apply_relationships(edges, commands, summary):
    seen = set()
    for name, primary in _RELATIONSHIPS.items():
        for command in commands[name]:
            owner, integration = command.fields[primary], command.fields["Intended Integration"]
            key = (name, owner, integration)
            present = integration in edges[name][owner]
            if key in seen or present == (command.operation == "Add"):
                raise ValidationError("Add an unused relationship or remove the exact existing pair once.")
            if command.operation == "Add":
                edges[name][owner].add(integration)
            else:
                edges[name][owner].remove(integration)
            seen.add(key)
            summary.append((command, None))


def release_reassigned_selections(db, command, relationships):
    """Vacate only explicitly removed edges before a reviewed Asset model reassignment."""
    if command.operation != "Update" or "Model" not in command.fields:
        return
    prior = db.execute("SELECT model_id FROM physical_assets WHERE id=?", (command.identity,)).fetchone()
    if not prior or prior[0] == command.fields["Model"]:
        return
    released = {entry.fields["Intended Integration"] for entry in relationships
                if entry.operation == "Remove" and entry.fields["Asset"] == command.identity}
    selected = {row[0] for row in db.execute(
        "SELECT integration_id FROM staged_asset_selections WHERE asset_id=?", (command.identity,),
    )}
    if not selected <= released:
        raise ValidationError("Remove each old Asset Integration explicitly when reassigning its Model.")
    if selected:
        db.execute("DELETE FROM staged_asset_selections WHERE asset_id=?", (command.identity,))


def apply_workbook_intent(db, grouped, stage_id, baseline, starting_intent):
    """Materialize full final Model, definition and Asset intent before writing memberships."""
    register, concurrency, edges = starting_intent
    old_concurrency = dict(concurrency)
    summary = []
    _integration_changes(register, grouped["Intended Integrations"], summary)
    for row in grouped["Models"]:
        if (requested := row.fields.get("Concurrent Integrations")) is not None:
            concurrency[row.identity] = requested == "Yes"
            if row.identity in old_concurrency and concurrency[row.identity] != old_concurrency[row.identity]:
                summary.append((row, None))
    _apply_relationships(edges, grouped, summary)
    transitions = tuple(Survivor(
        row.fields["Asset"], row.fields["Definition"], row.fields["Expected Entity UUID"], row.fields["Target Integration"],
        row.fields["Reason"],
    ) for row in grouped["Identity Transitions"])
    if not summary and not transitions and old_concurrency == concurrency:
        return None, summary
    reasons = sorted({row.fields["Reason"] for row in grouped["Identity Transitions"]})
    definition_owners = dict(db.execute("SELECT id,model_id FROM expected_entity_definitions"))
    if any(integrations and model not in concurrency for model, integrations in edges["Model Integrations"].items()):
        raise ValidationError("Review the Model's concurrency before changing Integration applicability.")
    cells = defaultdict(list)
    for definition, integrations in edges["Definition Integrations"].items():
        owner = definition_owners.get(definition)
        if integrations and owner not in concurrency:
            raise ValidationError("Definition applicability requires its owning Model intent.")
        cells[owner].extend((definition, integration) for integration in integrations)
    models = tuple(ModelIntent(model, concurrent, tuple(sorted(edges["Model Integrations"][model])),
                              tuple(sorted(cells[model]))) for model, concurrent in sorted(concurrency.items()))
    selections = tuple(Selection(asset, tuple(sorted(integrations))) for asset, integrations
                       in sorted(edges["Asset Integrations"].items()))
    plan = _plan(db, stage_id, "Workbook import" + (": " + " / ".join(reasons) if reasons else ""),
                 tuple(register.values()), models, selections, transitions, migration_source=baseline)
    if plan.unresolved_assets:
        raise ValidationError("Supply explicit final Integration selections for Assets with applicable expected Entities.")
    apply_active_target_plan(db, plan)
    return plan, summary


def review_details(plan):
    return {
        "integrations": [asdict(row) for row in plan.integrations],
        "models": [asdict(row) for row in plan.models],
        "selections": [asdict(row) for row in plan.selections],
        "survivors": [asdict(row) for row in plan.survivors],
        "impacts": [asdict(row) for row in plan.impacts],
    }
