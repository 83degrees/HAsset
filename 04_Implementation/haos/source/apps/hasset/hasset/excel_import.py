
"""Plan and apply the workbook's catalogue commands in a shared transaction."""

from collections import defaultdict
from dataclasses import asdict
import sqlite3

from .asset_impact import verify_impact
from .catalogue_audit import audit_attempt, catalogue_audit
from .catalogue import ValidationError
from .database import connect, table_is_activated
from .excel_allocations import AssetAllocation, plan_allocations
from .excel_commands import Command, parse_commands
from .excel_domain import LocatedValidation, WorkbookDomain
from .excel_format import CatalogueRow, Diagnostic, FORMAT_VERSION, TARGET_FORMAT_VERSION
from .excel_identities import IdentityResolver, UnresolvedReference
from .excel_target_intent import apply_workbook_intent, release_reassigned_selections, review_details, stored_intent
from .excel_transaction import ImportCounts, ImportPreviewChanged, confirm_import, fingerprint
from .group_schema import verify_group_state
from .reconciliation_revalidation import invalid_acceptances
from .staged_catalogue import _source
from .staged_reconciliation import _Comparison

_REGISTER_SHEETS = ("Manufacturers", "Device Classes", "Domains", "Group Classes", "Group Controllers")
_FLAGS = {"Create": "created", "Update": "updated", "Retire": "retired", "Reactivate": "reactivated"}
_SUMMARY_FIELDS = {
    "Models": "generated_identifier", "Physical Assets": "generated_identifier", "Groups": "group_identifier",
    "Expected Entity Definitions": "name",
}
_TABLES = {"Models": "models", "Physical Assets": "physical_assets", "Groups": "groups",
           "Expected Entity Definitions": "expected_entity_definitions"}
_TIMED = {"retired_at", "created_at", "allocated_at", "occurred_at", "replaced_at"}


class ImportDiagnostics(ValueError):
    def __init__(self, diagnostics):
        self.diagnostics = diagnostics
        super().__init__("Review the workbook diagnostics before confirming.")


def _sorted(commands):
    return sorted(commands, key=lambda row: (row.identity or "", row.operation, row.row))


def _field(command, name):
    mapped = {
        "model_id": "Model", "manufacturer_id": "Manufacturer", "device_class_id": "Device Class",
        "domain_id": "Domain", "group_class_id": "Group Class", "controller_id": "Controller",
        "is_required": "Required", "attribute_definition_id": "Attribute", "components": "Position",
        "members": "Member", "mask_uuid": "Mask UUID",
    }
    name = mapped.get(name, (name or "").replace("_", " ").title())
    return name if name in command.fields or name in command.clear or name in {"UUID", "Operation", "Sequence"} else ""


def _safe_impact(value):
    if isinstance(value, bytes):
        return {"hex": value.hex()}
    if isinstance(value, sqlite3.Row):
        value = dict(value)
    if isinstance(value, dict):
        return {key: _safe_impact(item) for key, item in value.items() if key not in _TIMED}
    if isinstance(value, (tuple, list)):
        return [_safe_impact(item) for item in value]
    return value


def _identity_changes(payload, result, section=None):
    """Collect reviewable identifier and lifecycle effects from domain previews."""
    if isinstance(payload, dict):
        prior, ensuing = payload.get("old"), payload.get("new")
        if isinstance(prior, dict) or isinstance(ensuing, dict):
            prior = prior or {}
            ensuing = ensuing or {}
            if "group_identifier" in prior or "group_identifier" in ensuing:
                key = payload.get("key")
                identity = prior.get("id") or ensuing.get("id") or key
                before, after = prior.get("expected_entity_id"), ensuing.get("expected_entity_id")
                old_state, new_state = prior.get("status"), ensuing.get("status")
                if identity and (before != after or old_state != new_state):
                    result.append(("Group", identity, before, after, old_state, new_state))
        elif "old" in payload and "new" in payload:
            status = payload.get("status")
            previous = payload.get("old_status", status if prior is not None else None)
            if prior != ensuing or previous != status:
                if payload.get("asset_id") and payload.get("definition_id"):
                    identity = payload.get("id") or (payload["asset_id"], payload["definition_id"])
                    result.append(("Expected Entity", identity, prior, ensuing, previous, status))
                elif section and payload.get("id"):
                    result.append((section, payload["id"], prior, ensuing, previous, status))
        for key, item in payload.items():
            scope = "Physical Asset" if key in {"assets", "asset_changes"} else section
            _identity_changes(item, result, scope)
    elif isinstance(payload, (tuple, list)):
        for item in payload:
            _identity_changes(item, result, section)


def _observation_warnings(value, warnings):
    if isinstance(value, dict):
        evidence = value.get("observation_evidence")
        if evidence:
            warnings.update((warning["identifier"], warning["kind"]) for warning in evidence["warnings"])
        for key, item in value.items():
            if key != "observation_evidence":
                _observation_warnings(item, warnings)
    elif isinstance(value, (tuple, list)):
        for item in value:
            _observation_warnings(item, warnings)


def _acceptance_rows(db):
    return {
        row["id"]: tuple(row) for row in db.execute(
            "SELECT id,kind,operands FROM reconciliation_acceptances ORDER BY id",
        )
    }


def _source_signature(rows):
    return sorted((row.worksheet, row.row, row.values) for row in rows)


def _planner(db, path, stage_id, rows, *, version=FORMAT_VERSION):
    with catalogue_audit(db):
        return _plan_commands(db, path, stage_id, rows, version=version)


def workbook_version(db):
    return TARGET_FORMAT_VERSION if table_is_activated(db) else FORMAT_VERSION


def _plan_commands(db, path, stage_id, rows, *, version):
    if workbook_version(db) != version:
        raise ImportDiagnostics([Diagnostic("catalogue.mode", "Catalogue mode changed. Review the current workbook format.")])
    active = version == TARGET_FORMAT_VERSION
    baseline = _source(db) if active else None
    before_target_acceptances = {
        row.id: row.disposition for row in _Comparison(db).project(db).acceptances
    } if active else {}
    commands, diagnostics = parse_commands(rows, version=version)
    if diagnostics:
        raise ImportDiagnostics(diagnostics)
    resolver = IdentityResolver(db, commands, stage_id)
    commands, diagnostics = resolver.bind(commands)
    if diagnostics:
        raise ImportDiagnostics(diagnostics)
    # Capture binding predicates before applying any work. Value choices can also
    # add baseline predicates lazily while resolving the submitted value.
    grouped = defaultdict(list)
    for command in commands:
        grouped[command.worksheet].append(command)
    starting_intent = stored_intent(db) if active else None
    plan_data, effect_rows, changed, raw_impacts = [], [], set(), []
    domain = WorkbookDomain(db, path, resolver, plan_data.append)
    before_acceptances = _acceptance_rows(db)
    counts = dict.fromkeys(("created", "updated", "retired", "reactivated", "added", "removed", "induced"), 0)

    def execute(command, writer, *args, related=()):
        before_index = len(plan_data)
        try:
            effective = writer(*args)
        except LocatedValidation as error:
            raise ImportDiagnostics([Diagnostic(
                "command.value", str(error), error.command.worksheet, error.command.row, error.field or "",
            )]) from None
        except (ValidationError, UnresolvedReference, sqlite3.IntegrityError) as error:
            affected = (command, *related)
            raise ImportDiagnostics([
                Diagnostic(
                    "command.invalid", "This proposed change cannot be applied under the catalogue rules. Check its fields and dependencies.",
                    item.worksheet, item.row, _field(item, getattr(error, "field", None)),
                ) for item in affected
            ]) from None
        if effective and command.worksheet != "Group Memberships" and not isinstance(effective, list):
            counts[_FLAGS[command.operation]] += 1
            changed.add(command.identity)
            after = domain.row(_TABLES[command.worksheet], command.identity) if command.worksheet in _TABLES else None
            summary = after[_SUMMARY_FIELDS[command.worksheet]] if after is not None else None
            effect_rows.append((command.worksheet, command.row, command.operation, summary))
        section = {"Models": "Model", "Manufacturers": "Model", "Device Classes": "Model",
                   "Model Attributes": "Model", "Model Attribute Choices": "Model",
                   "Model Mask Components": "Model"}.get(command.worksheet)
        for payload in plan_data[before_index:]:
            _identity_changes(_safe_impact(payload), raw_impacts, section)
        return effective

    member_commands = _sorted(grouped["Group Memberships"])
    groups = _sorted(grouped["Groups"])
    retiring_groups = [command for command in groups if command.operation == "Retire"]
    retiring = {command.identity for command in retiring_groups}
    inconsistent = [entry for entry in member_commands if entry.fields["Group"] in retiring]
    if inconsistent:
        raise ImportDiagnostics([Diagnostic(
            "membership.lifecycle", "A retiring Group cannot change its outgoing memberships in the same batch.",
            item.worksheet, item.row, "Group",
        ) for item in inconsistent])

    # Retirement preserves the baseline identifier. Remove an explicitly
    # retired owner's active role before calculating any induced rekey.
    if retiring_groups:
        for command in execute(retiring_groups[0], domain.group_batch, retiring_groups, related=tuple(retiring_groups[1:])):
            counts["retired"] += 1
            changed.add(command.identity)
            row = domain.row("groups", command.identity)
            effect_rows.append((command.worksheet, command.row, command.operation, row["group_identifier"]))
    for command in _sorted(grouped["Physical Assets"]):
        if command.operation == "Retire":
            execute(command, domain.asset, command, None)
    for command in _sorted(grouped["Expected Entity Definitions"]):
        if command.operation == "Retire":
            execute(command, domain.definition, command)

    for sheet in _REGISTER_SHEETS:
        for command in _sorted(grouped[sheet]):
            execute(command, domain.register, command)
    namespace_changes = [command for command in groups if command.operation in {"Update", "Reactivate"}]
    has_catalogue_rekeys = any(grouped[sheet] for sheet in (
        "Model Attributes", "Model Attribute Choices", "Model Mask Components", "Asset Sequence Formats",
        "Models", "Model Attribute Values", "Expected Entity Definitions", "Physical Assets",
    ))
    if active:
        has_catalogue_rekeys |= any(grouped[sheet] for sheet in (
            "Intended Integrations", "Model Integrations", "Definition Integrations",
            "Asset Integrations", "Identity Transitions",
        ))
    if namespace_changes and has_catalogue_rekeys:
        execute(namespace_changes[0], domain.release_group_namespace, namespace_changes)
    for sheet in ("Model Attributes", "Model Attribute Choices"):
        for command in _sorted(grouped[sheet]):
            execute(command, domain.attribute, command)

    masks = defaultdict(list)
    for command in grouped["Model Mask Components"]:
        masks[command.fields["Device Class"]].append(command)
    deferred_masks = []
    future_values = bool(grouped["Models"] or grouped["Model Attribute Values"])
    for _, mask in sorted(masks.items()):
        mask.sort(key=lambda row: row.fields["Position"])
        db.execute("SAVEPOINT excel_mask")
        previous_count = len(plan_data)
        try:
            with audit_attempt(db):
                execute(mask[0], domain.mask, mask, related=tuple(mask[1:]))
        except ImportDiagnostics:
            db.execute("ROLLBACK TO excel_mask")
            del plan_data[previous_count:]
            if not future_values:
                raise
            deferred_masks.append(mask)
        finally:
            db.execute("RELEASE excel_mask")
    formats = defaultdict(list)
    for command in grouped["Asset Sequence Formats"]:
        formats[command.fields["Device Class"]].append(command)
    for _, group in sorted(formats.items()):
        if len(group) > 1:
            raise ImportDiagnostics([
                Diagnostic("format.duplicate", "Supply one sequence format per Device Class.",
                           entry.worksheet, entry.row, "Device Class") for entry in group
            ])
        execute(group[0], domain.sequence_format, group[0])

    values = defaultdict(list)
    for command in grouped["Model Attribute Values"]:
        values[command.fields["Model"]].append(command)
    model_batch = [(command, _sorted(values.pop(command.identity, []))) for command in _sorted(grouped["Models"])]
    synthetic_models = set()
    for identity, children in sorted(values.items()):
        command = Command("Models", children[0].row, "Update", identity, None, {}, frozenset())
        model_batch.append((command, _sorted(children)))
        synthetic_models.add(identity)
    if model_batch:
        first = model_batch[0][0]
        related = [row for command, children in model_batch for row in (command, *children) if row is not first]
        for command in execute(first, domain.model_batch, model_batch, related=tuple(related)):
            counts[_FLAGS[command.operation]] += 1
            changed.add(command.identity)
            row = domain.row("models", command.identity)
            sheet = "Model Attribute Values" if command.identity in synthetic_models else "Models"
            effect_rows.append((sheet, command.row, command.operation, row["generated_identifier"]))
    for mask in deferred_masks:
        execute(mask[0], domain.mask, mask, related=tuple(mask[1:]))
    # Deferred class and mask changes may also affect a Model created in this batch.
    model_labels = {
        ("Model Attribute Values" if command.identity in synthetic_models else "Models", command.row):
        domain.row("models", command.identity)["generated_identifier"]
        for command, _ in model_batch
    }
    effect_rows = [(sheet, row, operation, model_labels.get((sheet, row), label))
                   for sheet, row, operation, label in effect_rows]
    if domain.required_after_values:
        pending = domain.required_after_values
        execute(pending[0], domain.require_attributes, related=tuple(pending[1:]))
    for command in _sorted(grouped["Expected Entity Definitions"]):
        if command.operation != "Retire":
            execute(command, domain.definition, command)

    assets = []
    for command in grouped["Physical Assets"]:
        if command.operation == "Create":
            assets.append(AssetAllocation(command, command.fields["Model"], command.fields.get("Sequence")))
        elif command.operation == "Update":
            current = domain.row("physical_assets", command.identity)
            owner = command.fields.get("Model", current["model_id"])
            sequence = command.fields.get("Sequence", current["sequence"])
            if (owner, sequence) != (current["model_id"], current["sequence"]):
                if "Sequence" not in command.fields:
                    raise ImportDiagnostics([Diagnostic(
                        "sequence.required", "Supply the exact unreserved destination sequence.",
                        command.worksheet, command.row, "Sequence",
                    )])
                assets.append(AssetAllocation(command, owner, sequence))
    sequences, ledger, errors = plan_allocations(db, assets)
    if errors:
        raise ImportDiagnostics(errors)
    plan_data.append(ledger)
    for command in _sorted(grouped["Physical Assets"]):
        if command.operation in {"Update", "Reactivate"}:
            if active:
                execute(command, release_reassigned_selections, db, command, grouped["Asset Integrations"])
            execute(command, domain.asset, command, sequences.get(command.row))
    creations = [command for command in _sorted(grouped["Physical Assets"]) if command.operation == "Create"]
    if creations:
        for command in execute(creations[0], domain.create_assets, creations, sequences, related=tuple(creations[1:])):
            counts["created"] += 1
            changed.add(command.identity)
            row = domain.row("physical_assets", command.identity)
            effect_rows.append((command.worksheet, command.row, "Create", row["generated_identifier"]))
    target_review = None
    if active:
        try:
            target, changes = apply_workbook_intent(db, grouped, stage_id, baseline, starting_intent)
        except (ValidationError, sqlite3.IntegrityError) as error:
            message = str(error) if isinstance(error, ValidationError) else "Final catalogue intent violates a required relationship."
            raise ImportDiagnostics([Diagnostic("intent.invalid", message)]) from None
        if target is not None:
            target_review = review_details(target)
            plan_data.extend((baseline.hex(), target_review))
            for item, label in changes:
                if item.operation in {"Add", "Remove"}:
                    counts["added" if item.operation == "Add" else "removed"] += 1
                elif item.identity not in changed:
                    counts[_FLAGS[item.operation]] += 1
                    changed.add(item.identity)
                effect_rows.append((item.worksheet, item.row, item.operation, label))
            for impact in target.impacts:
                before, after = impact.before, impact.after
                raw_impacts.append(("Entity", after.id, before.identifier if before else None, after.identifier,
                                    ("active" if before.active else "retired") if before else None,
                                    "active" if after.active else "retired"))
    current_groups = [command for command in groups if command.operation != "Retire"]
    if current_groups:
        for command in execute(current_groups[0], domain.group_batch, current_groups, related=tuple(current_groups[1:])):
            counts[_FLAGS[command.operation]] += 1
            changed.add(command.identity)
            row = domain.row("groups", command.identity)
            effect_rows.append((command.worksheet, command.row, command.operation, row["group_identifier"]))
    if member_commands:
        execute(member_commands[0], domain.memberships, member_commands, related=tuple(member_commands[1:]))
        for item in member_commands:
            counts["added" if item.operation == "Add" else "removed"] += 1
            group = domain.row("groups", item.fields["Group"])
            effect_rows.append((item.worksheet, item.row, item.operation, group["expected_entity_id"]))
    verify_impact(db)
    verify_group_state(db)
    current_acceptances = _acceptance_rows(db)
    if active:
        now = {row.id: row.disposition for row in _Comparison(db).project(db).acceptances}
        invalid = {key for key, value in before_target_acceptances.items() if value != now.get(key)}
    else:
        invalid = set(invalid_acceptances(db)) | (before_acceptances.keys() - current_acceptances.keys())
    acceptance_effect = [before_acceptances[key] for key in sorted(invalid) if key in before_acceptances]
    warnings = [Diagnostic(
        "acceptance.changed", f"The final catalogue invalidates {len(acceptance_effect)} existing acceptance(s).",
        severity="Warning",
    )] if acceptance_effect else []

    advisory = set()
    _observation_warnings(plan_data, advisory)
    if advisory:
        warnings.append(Diagnostic(
            "observation.claim", f"The current observation has opposing claims for {len(advisory)} proposed identifiers.",
            severity="Warning",
        ))

    effects = {}
    for kind, identity, old, new, old_status, status in raw_impacts:
        key = kind, identity
        if key in effects:
            old, old_status = effects[key][0], effects[key][2]
        effects[key] = (old, new, old_status, status)
    reviewed_effects = [
        (kind, identity, *states) for (kind, identity), states in sorted(effects.items(), key=lambda pair: repr(pair[0]))
        if states[0] != states[1] or states[2] != states[3]
    ]
    counts["induced"] = sum(effect[1] not in changed for effect in reviewed_effects)
    identity_inputs = sorted((item.worksheet, item.row, item.identity) for item in commands)
    review = {
        "counts": counts, "commands": sorted(effect_rows), "impacts": reviewed_effects,
        "warnings": [asdict(entry) for entry in warnings], "observation_advisories": sorted(advisory),
    }
    if target_review is not None:
        review["target_intent"] = target_review
    signature = fingerprint(
        _source_signature(rows), identity_inputs,
        _safe_impact([resolver.read_set(), plan_data, acceptance_effect]), review,
    )
    return review, signature


def preview_import(path, stage_id, rows, *, version=FORMAT_VERSION):
    """Calculate against current constraints without persisting the simulated writes."""
    with connect(path, write=True, revalidate=False) as db:
        db.execute("SAVEPOINT excel_preview")
        try:
            return _planner(db, path, stage_id, rows, version=version)
        finally:
            db.execute("ROLLBACK TO excel_preview")
            db.execute("RELEASE excel_preview")


def commit_stage(path, stage, ensure_available):
    rows = [CatalogueRow(**entry) for entry in stage.data["rows"]]
    version = stage.data.get("version", FORMAT_VERSION)

    def recalculate(db):
        try:
            # All candidate writes and the comparison occur under the same write
            # lock. A mismatch raises before any write can escape the transaction.
            return _planner(db, path, stage.identity, rows, version=version)
        except ImportDiagnostics:
            raise ImportPreviewChanged("The catalogue changed. Upload the workbook again to review a new preview.") from None

    return confirm_import(
        path, stage_id=stage.identity, filename=stage.data["filename"],
        reviewed_fingerprint=stage.data["fingerprint"], ensure_available=ensure_available,
        replan=recalculate, apply=lambda db, review: ImportCounts(**review["counts"]),
        version=version,
    )
