"""Review and confirm v2 catalogue intent against the current operational model."""

from collections import defaultdict
from dataclasses import asdict

from .catalogue import ValidationError
from .database import connect, read_snapshot, table_is_activated
from .excel_target_intent import review_details, stored_intent
from .intent_consequences import catalogue_consequences
from .migration_activation import apply_active_target_plan
from .migration_intent import _parse_intent
from .migration_review import _source_digest
from .staged_catalogue import _plan, _source
from .staged_reconciliation import _Comparison


def read_intent(path):
    with read_snapshot(path) as db:
        return _read_intent(db)


def _read_intent(db):
    integrations, concurrency, edges = stored_intent(db)
    owners = dict(db.execute("SELECT id,model_id FROM expected_entity_definitions"))
    cells = defaultdict(list)
    for definition, applicable in edges["Definition Integrations"].items():
        cells[owners[definition]].extend((definition, integration) for integration in sorted(applicable))
    return {
        "integrations": [asdict(item) for _, item in sorted(integrations.items())],
        "models": [{"id": model, "concurrent": flag, "integrations": sorted(edges["Model Integrations"][model]),
                    "cells": sorted(cells[model])} for model, flag in sorted(concurrency.items())],
        "selections": [{"asset": asset, "integrations": sorted(integrations)}
                       for asset, integrations in sorted(edges["Asset Integrations"].items())],
        "survivors": [],
    }


def _preview(db, command, reason, intent, baseline):
    if not table_is_activated(db):
        raise ValidationError("Activate the catalogue before editing operational intent.")
    if baseline is not None and _source_digest(_read_intent(db)) != baseline:
        raise ValidationError("The saved Integration settings changed. Reopen the record.")
    integrations, models, selections, survivors, retirements = _parse_intent(intent)
    if retirements:
        raise ValidationError("Review an operational retirement through the affected Asset, Definition or Integration.")
    result = _plan(db, command, reason, integrations, models, selections, survivors, migration_source=_source(db))
    if result.unresolved_assets:
        raise ValidationError("Supply explicit Integration selections for Assets with applicable Expected Entities.")
    details = review_details(result)
    details["consequences"] = catalogue_consequences(db, result)
    digest = _source_digest({"baseline": result.source.hex(), "reason": reason, "target": details})
    return result, details, digest


def preview_active_intent(path, *, command, reason, intent, baseline=None):
    with read_snapshot(path) as db:
        _, details, digest = _preview(db, command, reason, intent, baseline)
        return details, digest


def confirm_active_intent(path, *, command, reason, intent, digest, baseline=None):
    with connect(path, write=True, revalidate=False) as db:
        result, _, current = _preview(db, command, reason, intent, baseline)
        if digest != current:
            raise ValidationError("The catalogue changed. Review the current operational impact again.")
        apply_active_target_plan(db, result)
        _Comparison(db).project(db)
