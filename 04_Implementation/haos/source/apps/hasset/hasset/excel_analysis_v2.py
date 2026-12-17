"""Analysis v2 over a single reviewed target and observation snapshot."""

from collections import Counter, defaultdict
from datetime import UTC, datetime
import json

from .catalogue import ValidationError
from .database import read_snapshot, table_is_activated
from .excel_analysis import _observed_members, _text_rows, _utc, _yes_no
from .excel_analysis_v2_layout import HEADERS
from .excel_format import TARGET_FORMAT_VERSION, WorkbookError
from .excel_workbooks import write_workbook
from .ha_registers import export_observations
from .migration_intent import target_review_snapshot
from .staged_catalogue import retained_selection_rows
from .staged_reconciliation import _Comparison

_REFERENCE_SELECT = "SELECT id,code,display_name,description FROM "
_CATALOGUE = {
    "Manufacturers": """SELECT id,code,display_name,description,model_number_min,model_number_max FROM manufacturers""",
    "Device Classes": _REFERENCE_SELECT + "device_classes",
    "Model Attributes": """SELECT id,device_class_id,code,display_name,description,value_type,
        CASE is_required WHEN 1 THEN 'Yes' ELSE 'No' END,
        classification,display_order,numeric_unit,numeric_min,numeric_max
        FROM device_class_attribute_definitions""",
    "Model Attribute Choices": """SELECT id,attribute_definition_id,code,display_label,display_order
        FROM device_class_attribute_choices""",
    "Model Mask Components": """SELECT mask.device_class_id,mask.id,component.position,component.component_kind,
        component.attribute_definition_id,
        CASE component.separator_before WHEN '_' THEN 'Underscore' ELSE 'None' END,
        component.minimum_integer_width,component.boolean_true_code,component.boolean_false_code
        FROM device_class_model_mask_components component
        JOIN device_class_model_masks mask ON mask.id=component.mask_id""",
    "Asset Sequence Formats": """SELECT device_class_id,CASE separator WHEN '_' THEN 'Underscore' ELSE 'None' END,
        minimum_width FROM device_class_asset_sequence_formats""",
    "Models": """SELECT m.id,m.manufacturer_id,m.device_class_id,m.model_number,m.display_name,m.description,
        CASE s.concurrent WHEN 1 THEN 'Yes' WHEN 0 THEN 'No' END,m.generated_identifier
        FROM models m LEFT JOIN staged_models s ON s.model_id=m.id""",
    "Model Attribute Values": """SELECT v.model_id,v.attribute_definition_id,v.choice_id,
        coalesce(v.text_value,v.number_value,CASE v.boolean_value WHEN 1 THEN 'Yes' WHEN 0 THEN 'No' END,
        c.display_label) FROM model_attribute_values v
        LEFT JOIN device_class_attribute_choices c ON c.id=v.choice_id""",
    "Domains": _REFERENCE_SELECT + "domains",
    "Expected Entity Definitions": """SELECT id,model_id,domain_id,suffix,name,description,status
        FROM expected_entity_definitions""",
    "Group Classes": _REFERENCE_SELECT + "group_classes",
    "Group Controllers": _REFERENCE_SELECT + "controllers",
    "Intended Integrations": """SELECT id,code,name,domain,CASE active WHEN 1 THEN 'active' ELSE 'retired' END
        FROM staged_integrations""",
    "Model Integrations": "SELECT model_id,integration_id FROM staged_model_integrations",
    "Definition Integrations": "SELECT definition_id,model_id,integration_id FROM staged_definition_integrations",
    "Expected Groups": """SELECT g.id,g.group_class_id,g.controller_id,g.domain_id,c.code,r.code,d.code,
        g.technical_id,g.group_identifier,g.expected_entity_id,g.display_name,g.description,g.status
        FROM groups g JOIN group_classes c ON c.id=g.group_class_id JOIN controllers r ON r.id=g.controller_id
        JOIN domains d ON d.id=g.domain_id""",
}
_TYPES = {
    "asset": "Asset", "expected_entity": "Entity", "legacy_expectation": "Entity",
    "group": "Group", "definition": "Definition",
    "integration": "Intended Integration", "ha_integration": "Observed Integration",
    "ha_device": "Observed Device", "ha_entity": "Observed Entity", "ha_group": "Observed Group",
    "association": "Association", "requirement": "Requirement",
}
_DISPOSITIONS = (
    "current", "carried_forward", "suspended", "resolved", "materially_changed",
    "epoch_invalidated", "comparison_removed", "review_required",
)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _typed(reference):
    return (_TYPES.get(reference.kind, "Requirement"), reference.id) if reference else (None, None)


def _finding_key(key):
    return _canonical((key.kind, str(key.epoch), key.scope, tuple(sorted({_typed(ref) for ref in key.endpoints}))))


def _coverage_key(kind, epoch, scope, identity):
    return _canonical((kind, str(epoch), scope, identity))


def _expected_rows(db, comparison, sections):
    expected = comparison.expected
    definitions = {row[0]: tuple(row[1:]) for row in db.execute(
        "SELECT d.id,d.domain_id,domain.code,d.name FROM expected_entity_definitions d JOIN domains domain ON domain.id=d.domain_id"
    )}
    target = {row["id"]: row["definition_id"] for row in db.execute(
        """SELECT id,definition_id FROM expected_entity_identities
           UNION ALL SELECT id,definition_id FROM staged_expected_entities"""
    )}
    groups = {row[0]: row for row in sections["Expected Groups"]}
    entities = {}
    for ref, item in expected.items():
        if ref.kind == "group":
            group = groups[ref.id]
            entities[(ref.kind, ref.id)] = ("Group", ref.id, None, None, None, group[3], group[6],
                                            item.identifier, group[10], item.state, None)
        elif ref.kind != "legacy_expectation":
            definition_id = target[ref.id]
            domain_id, code, name = definitions[definition_id]
            entities[("entity", ref.id)] = (
                "Entity", ref.id, item.owner.id, definition_id, item.integration.id if item.integration else None,
                domain_id, code, item.identifier, name, item.state,
                "Legacy intent requires explicit review." if item.state == "held" else None,
            )
    sections["Expected Entities"] = list(entities.values())
    retained = {asset for asset, _ in sections["Asset Integrations"]}
    sections["Expected Assets"] = [
        (*row, ("resolved" if row[0] in retained else "not_applicable") if row[-1] == "retired" else
         "not_applicable" if row[0] in comparison.empty else
         "unresolved" if row[0] in comparison.unresolved or row[0] not in comparison.selections else "resolved")
        for row in db.execute("""SELECT id,model_id,sequence,generated_identifier,display_name,serial_number,notes,status
                                 FROM physical_assets""")
    ]
    sections["Expected Group Members"] = []
    for row in db.execute("SELECT * FROM group_memberships"):
        kind = "group" if row["member_type"] == "group" else "entity"
        identity = row["member_group_id"] if kind == "group" else row["asset_entity_id"]
        member = entities.get((kind, identity))
        if member is None or row["owner_group_id"] not in groups:
            raise WorkbookError("analysis.join", "An expected Group member has no typed catalogue target.")
        sections["Expected Group Members"].append((
            row["id"], row["owner_group_id"], kind.title(), identity, member[7],
            _yes_no(groups[row["owner_group_id"]][-1] == "active" and member[-2] == "active"),
        ))


def _evidence_source(row, *, device):
    if row["entry_key"] is not None:
        return "entry" if row["entry_id"] else "unresolved"
    if row["integration_id"]:
        return "domain_only" if device else "platform"
    return "unavailable"


def _observed_subentries(db, epoch, generation, entries, devices):
    # The Device registry supplies references, not a complete subentry roster.
    # A missing referring Device does not prove that its subentry disappeared.
    by_entry = {key: (presence, scope) for _, _, key, _, _, presence, scope, _ in entries}
    captured = dict(db.execute("SELECT id,capture_finished_at FROM ha_generations WHERE epoch=?", (epoch,)))
    last_seen = {}
    for device in devices:
        entry, subentry = device["entry_key"], device["subentry_key"]
        if entry is None or subentry is None:
            continue
        seen = device["last_generation_id"]
        identity = (entry, subentry)
        order = (seen == generation, captured[seen], seen)
        if identity not in last_seen or order > last_seen[identity]:
            last_seen[identity] = order
    for (entry, subentry), (seen_now, _, seen) in last_seen.items():
        parent_presence, scope = by_entry.get(entry, (None, "Unresolved parent entry"))
        if parent_presence == "missing":
            scope = "Parent entry absent from current capture"
        yield (epoch, seen, entry, subentry, "present" if seen_now else None, scope,
               "Device registry reference" if seen_now else "Last-seen Device registry reference")


def _observed_rows(db, comparison, sections):
    epoch, generation = comparison.capture["epoch"], comparison.snapshot.generation_id
    integrations = {row["id"]: row for row in export_observations(db, "integrations")}
    devices = {row["id"]: row for row in export_observations(db, "devices")}
    entities = {row["id"]: row for row in export_observations(db, "entities")}
    sections["Observed Integrations"] = [
        (epoch, row["last_generation_id"], row["id"], row["native_key"], row["name"],
         _yes_no(row["name_available"]), row["presence"].lower(), _yes_no(row["flag"]), row["scope_reason"])
        for row in integrations.values()
    ]
    sections["Observed Entries"] = [
        (epoch, row["last_generation_id"], row["native_key"], row["integration_id"], row["native_integration_key"],
         "present" if row["last_generation_id"] == generation else "missing",
         integrations[row["integration_id"]]["scope_reason"], "Registry entry")
        for row in db.execute("SELECT * FROM ha_config_entries WHERE epoch=?", (epoch,))
    ]
    sections["Observed Subentries"] = list(_observed_subentries(
        db, epoch, generation, sections["Observed Entries"], devices.values(),
    ))
    areas = {row["native_area_id"]: row for row in db.execute(
        "SELECT * FROM ha_areas WHERE generation_id=?", (generation,),
    )}
    sections["Observed Areas"] = [(epoch, generation, key, row["name"], "present", "Active epoch", "Registry snapshot")
                                   for key, row in areas.items()]
    sections["Observed Devices"] = [
        (epoch, row["last_generation_id"], row["id"], row["native_key"], row["integration_id"], row["integration_key"],
         row["entry_key"], row["subentry_key"], _evidence_source(row, device=True), row["display_name"],
         row["manufacturer"], row["model"], row["area_id"] if row["area_id"] in areas else None,
         row["presence"].lower(), row["scope_reason"], comparison.device_status[row["id"]][0])
        for row in devices.values()
    ]
    sections["Observed Entities"] = [
        (epoch, row["last_generation_id"], row["id"], row["native_key"], row["entity_id"], row["display_name"],
         row["integration_id"], row["integration_key"], row["platform"], row["entry_key"], None,
         _evidence_source(row, device=False), row["device_id"] if row["device_id"] in devices else None,
         row["device_key"], row["area_id"] if row["area_id"] in areas else None, row["disabled_by"], row["hidden_by"],
         row["presence"].lower(), row["scope_reason"], comparison.entity_status[row["id"]][0])
        for row in entities.values()
    ]
    sections["Observed Groups"] = [
        (epoch, generation, row["id"], row["observation_id"], row["entity_id"], row["provenance"],
         {"direct": "native_direct", "reported": "reported_projection"}.get(row["coverage"], "unsupported"),
         "present", entities[row["observation_id"]]["scope_reason"] if row["observation_id"] in entities else "Source-only",
         row["coverage"])
        for row in db.execute("SELECT * FROM ha_group_observations WHERE epoch=? AND generation_id=?", (epoch, generation))
    ]
    edges = db.execute("""SELECT m.*,g.generation_id,g.coverage FROM ha_group_members m
        JOIN ha_group_observations g ON g.id=m.group_id WHERE g.epoch=? AND g.generation_id=?""", (epoch, generation))
    sections["Observed Group Members"] = list(_observed_members(comparison.snapshot, edges))
    sections["Associations"] = []
    for records, states, field, typename in (
        (devices, comparison.device_status, "asset_id", "Device"), (entities, comparison.entity_status, "expected_uuid", "Entity"),
    ):
        for row in records.values():
            if not row["association_id"]:
                continue
            target_type = "Asset" if typename == "Device" else "Group" if row["group_id"] else "Entity"
            target_id = row["group_id"] if target_type == "Group" else row[field]
            state, reason = states[row["id"]]
            sections["Associations"].append((row["association_id"], typename, target_type, target_id,
                                             "Observed " + typename, row["id"], epoch, state, reason))
    return {("Observed Device", key) for key in devices} | {("Observed Entity", key) for key in entities}


def _available(kind, identity, references):
    return kind not in {"Observed Device", "Observed Entity"} or (kind, identity) in references


def _operand(value):
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        if len(value) == 2 and value[0] in {"uuid", "text", "domain", "evidence"}:
            return value[1]
        if len(value) == 1 and isinstance(value[0], str):
            return value[0]
        return _canonical(value)
    return value


def _finding_operands(result):
    operands, kind = result.operands, result.key.kind
    if kind == "naming":
        return [("Entity ID", _operand(operands[2]), _operand(operands[3]))]
    if kind == "missing_linked":
        return [("Presence", _operand(operands[2]), _operand(operands[3]))]
    if kind in {"unexpected", "integration_discrepancy"}:
        return [("Integration Domain", _operand(operands[0]), _operand(operands[1]))]
    if kind == "group_membership" and operands:
        return [("Direct Member", _canonical(operands), None)]
    return []


def _project_findings(db, projection, sections, observed, key_map, coverage):
    evidence = projection.evidence
    epoch = evidence.epoch
    freshness = "fresh" if evidence.freshness == "current" else evidence.freshness
    sections["Current Findings"] = []
    references = set()
    operands = []
    for result in projection.results:
        if result.key not in key_map:
            continue
        key = key_map[result.key]
        owner_type, owner = _typed(result.owner)
        sections["Current Findings"].append((
            key, result.key.kind, result.category, result.detail, result.classification, result.disposition.title(),
            epoch, evidence.generation, result.key.scope, coverage.get(result.key, result.reason), freshness,
            _utc(evidence.captured_at), result.reason, owner_type, owner,
        ))
        for role, group in (("endpoint", result.key.endpoints), ("context", result.related)):
            for ref in group:
                kind, identity = _typed(ref)
                if not _available(kind, identity, observed):
                    kind, identity = "Requirement", _canonical(("quarantined", kind, identity))
                references.add((key, "requirement" if kind == "Requirement" else role, kind, identity,
                                epoch if kind.startswith("Observed ") or kind == "Requirement" else None))
        operands.extend((key, name, expected, actual) for name, expected, actual in _finding_operands(result))
    sections["Finding References"] = list(references)
    sections["Finding Operands"] = operands
    acceptances = {row["id"]: row for row in db.execute("""
        SELECT a.*,coalesce(d.epoch,e.epoch,owner.epoch) AS association_epoch
        FROM reconciliation_acceptances a
        LEFT JOIN ha_device_associations dl ON dl.id=a.device_association_id
        LEFT JOIN ha_devices d ON d.id=dl.device_id
        LEFT JOIN ha_entity_associations el ON el.id=a.entity_association_id
        LEFT JOIN ha_entities e ON e.id=el.entity_id
        LEFT JOIN ha_entity_associations ol ON ol.id=a.owner_association_id
        LEFT JOIN ha_entities owner ON owner.id=ol.entity_id
    """)}
    if table_is_activated(db):
        acceptances.update({row["id"]: row for row in db.execute(
            "SELECT id,epoch AS association_epoch,note FROM catalogue_acceptance_events"
        )})
    dispositions = []
    for item in projection.acceptances:
        row = acceptances[item.id]
        reason = item.reason
        if item.disposition == "removed":
            disposition = ("epoch_invalidated" if "epoch changed" in reason else
                           "comparison_removed" if "conflicts require review" in reason else "materially_changed")
        else:
            disposition = {"retained": "carried_forward", "obsolete": "comparison_removed",
                           "review": "review_required", "resolved": "resolved",
                           "suspended": "suspended"}.get(
                               item.disposition, item.disposition if item.disposition in _DISPOSITIONS else "review_required",
                           )
        finding = key_map.get(item.result)
        dispositions.append((item.id, finding, row["association_epoch"], item.kind, disposition, reason,
                             row["note"] if finding and disposition in {"current", "carried_forward"} else None))
    sections["Acceptance Dispositions"] = dispositions
    totals = Counter(row[4] for row in dispositions)
    sections["Acceptance Counts"] = [(name, totals[name]) for name in _DISPOSITIONS]


def _project_coverage(projection, sections, keys, observed):
    evidence = projection.evidence
    epoch = evidence.epoch
    coverage = []
    references = set()
    finding_states = defaultdict(set)

    def add(kind, identity, scope, state, *, asset=None, integration=None, actual=None,
            expected=None, observation=None, support=(), findings=(), reason=None):
        key = _coverage_key(kind, epoch, scope, identity)
        coverage.append((key, kind, epoch, evidence.generation, asset, integration, actual, *_typed(expected),
                         *_typed(observation), state, scope, reason))
        for ref in support:
            reference_type, reference_id = _typed(ref)
            if _available(reference_type, reference_id, observed):
                references.add((key, "support", reference_type, reference_id,
                                epoch if reference_type.startswith("Observed ") else None))
        for finding in findings:
            if finding in keys:
                references.add((key, "finding", "Finding", keys[finding], epoch))
                finding_states[finding].add(f"{kind}: {state}")

    for target in projection.expected:
        scope = "legacy reservation" if target.endpoint.kind == "legacy_expectation" else "catalogue"
        add("Expected Entity", _typed(target.endpoint), scope, target.state,
            asset=target.owner.id if target.owner.kind == "asset" else None,
            integration=target.integration.id if target.integration else None,
            expected=target.endpoint, findings=target.results,
            reason="Legacy intent requires explicit review." if target.state == "held" else None)
    for target in projection.integrations:
        add("Intended Integration", (target.asset.id, target.integration.id), "integration", target.state,
            asset=target.asset.id, integration=target.integration.id,
            support=(*target.endpoints, *target.expected), findings=target.results)
    for target in projection.actual_integrations:
        add("Actual Integration", (target.asset.id, target.domain), "integration", "represented",
            asset=target.asset.id, integration=target.integration.id if target.integration else None,
            actual=target.domain, support=target.endpoints)
    for item in projection.observed:
        kind, identity = _typed(item.endpoint)
        if item.epoch != epoch or not _available(kind, identity, observed):
            continue
        asset = item.linked_target if item.linked_target and item.linked_target.kind == "asset" else None
        add("Observed Endpoint", (kind, identity), "registry", item.state, asset=asset.id if asset else None,
            integration=item.intended_integration.id if item.intended_integration else None, actual=item.domain,
            observation=item.endpoint, findings=item.results, reason=item.reason)
    memberships = defaultdict(list)
    for result in projection.results:
        if result.owner and result.owner.kind == "group" and "membership" in result.key.scope:
            memberships[result.owner].append(result)
    for owner, results in memberships.items():
        state = "matched" if all(result.disposition == "coverage" for result in results) else "review"
        add("Group Membership", owner.id, "membership", state, expected=owner,
            findings=tuple(row.key for row in results), support=tuple(ref for row in results for ref in row.related))
    sections["Coverage"] = coverage
    sections["Coverage References"] = list(references)
    return {key: " | ".join(sorted(states)) for key, states in finding_states.items()}


def _snapshot(comparison, evidence, version, app_version, normalized_filter, mode):
    capture = comparison.capture
    generation, terminal = capture["generation"], capture["terminal"]
    return (
        ("Exported At", _utc(datetime.now(UTC).isoformat())), ("App Version", app_version),
        ("Schema Version", version), ("Catalogue Mode", mode),
        ("Scope", "Authenticated HAsset instance and configured observation boundary"),
        ("Registry Epoch", capture["epoch"]), ("Observation Generation", comparison.snapshot.generation_id),
        ("Observation Captured At", _utc(generation["capture_finished_at"]) if generation else None),
        ("Last Refresh Status", "running" if capture["running"] else "expired" if capture["expired"]
         else terminal["result"] if terminal else None),
        ("Last Refresh At", _utc(terminal["finished_at"]) if terminal else None),
        ("Freshness", "fresh" if evidence.freshness == "current" else evidence.freshness),
        ("Freshness Reason", evidence.reason or ("No successful capture." if not generation else None)),
        ("Coverage", capture["coverage"]), ("Coverage Reason",
          "Provisional target review with held intent." if mode == "staged" else None),
        ("Finding Filter", normalized_filter),
    )


_PRIMARY = {
    "Model Mask Components": (1, 2), "Model Attribute Values": (0, 1),
    "Model Integrations": (0, 1), "Definition Integrations": (0, 2), "Asset Integrations": (0, 1),
    "Expected Entities": (0, 1), "Observed Integrations": (0, 2), "Observed Entries": (0, 2),
    "Observed Subentries": (0, 2, 3), "Observed Devices": (0, 2), "Observed Entities": (0, 2),
    "Observed Areas": (0, 2), "Observed Groups": (0, 2), "Observed Group Members": (0, 2, 3),
    "Coverage References": (0, 1, 2, 3, 4), "Finding References": (0, 1, 2, 3, 4),
    "Finding Operands": (0, 1),
}
_EXCEL_DATA_ROWS = 1_048_575


_CATALOGUE_JOINS = {
    "Model Attributes": {1: "Device Classes"},
    "Model Attribute Choices": {1: "Model Attributes"},
    "Model Mask Components": {0: "Device Classes", 4: "Model Attributes"},
    "Asset Sequence Formats": {0: "Device Classes"},
    "Models": {1: "Manufacturers", 2: "Device Classes"},
    "Model Attribute Values": {0: "Models", 1: "Model Attributes", 2: "Model Attribute Choices"},
    "Expected Entity Definitions": {1: "Models", 2: "Domains"},
    "Model Integrations": {0: "Models", 1: "Intended Integrations"},
    "Definition Integrations": {0: "Expected Entity Definitions", 1: "Models", 2: "Intended Integrations"},
    "Asset Integrations": {0: "Expected Assets", 1: "Intended Integrations"},
    "Expected Assets": {1: "Models"},
    "Expected Entities": {2: "Expected Assets", 3: "Expected Entity Definitions", 4: "Intended Integrations", 5: "Domains"},
    "Expected Groups": {1: "Group Classes", 2: "Group Controllers", 3: "Domains"},
    "Expected Group Members": {1: "Expected Groups"},
    "Coverage": {4: "Expected Assets", 5: "Intended Integrations"},
    "Coverage References": {0: "Coverage"},
    "Finding References": {0: "Current Findings"},
    "Finding Operands": {0: "Current Findings"},
    "Acceptance Dispositions": {1: "Current Findings"},
}
_OPTIONAL_JOINS = {
    "Model Mask Components": {4}, "Model Attribute Values": {2}, "Expected Entities": {2, 3, 4},
    "Coverage": {4, 5}, "Acceptance Dispositions": {1},
}


def _validate_joins(sections):
    single = {name: {row[0]: row for row in rows} for name, rows in sections.items()}
    typed_entities = {row[1]: row for row in sections["Expected Entities"] if row[0] == "Entity"}
    typed = {
        "Asset": single["Expected Assets"], "Entity": typed_entities, "Group": single["Expected Groups"],
        "Definition": single["Expected Entity Definitions"], "Intended Integration": single["Intended Integrations"],
        "Association": single["Associations"], "Finding": single["Current Findings"],
    }
    observed = {kind: {(row[0], row[2]) for row in sections[sheet]} for kind, sheet in {
        "Observed Integration": "Observed Integrations", "Observed Area": "Observed Areas",
        "Observed Device": "Observed Devices", "Observed Entity": "Observed Entities",
        "Observed Group": "Observed Groups",
    }.items()}

    def verify(sheet, condition):
        if not condition:
            raise WorkbookError("analysis.join", f"The {sheet} report contains a missing or wrong-type reference.")

    for name, joins in _CATALOGUE_JOINS.items():
        for row in sections[name]:
            for index, target in joins.items():
                value = row[index]
                verify(name, value in single[target] or value is None and index in _OPTIONAL_JOINS.get(name, ()))
    for row in sections["Expected Entities"]:
        if row[0] == "Group":
            group = single["Expected Groups"].get(row[1])
            verify("Expected Entities", group is not None and group[3] == row[5] and not any(row[2:5]))
        else:
            verify("Expected Entities", all(row[index] is not None for index in (2, 3, 5)))
    for row in sections["Expected Group Members"]:
        verify("Expected Group Members", row[2] in ("Entity", "Group") and row[3] in typed[row[2]])
    for name, axes in {
        "Observed Entries": ((3, "Observed Integration"),),
        "Observed Devices": ((4, "Observed Integration"), (12, "Observed Area")),
        "Observed Entities": ((6, "Observed Integration"), (12, "Observed Device"), (14, "Observed Area")),
        "Observed Groups": ((3, "Observed Entity"),),
        "Observed Group Members": ((2, "Observed Group"), (5, "Observed Entity")),
    }.items():
        for row in sections[name]:
            for column, target in axes:
                verify(name, row[column] is None or (row[0], row[column]) in observed[target])
    for name, spec in {
        "Associations": (2, 3, 4, 5, 6), "Coverage": (7, 8, 9, 10, 2),
    }.items():
        for row in sections[name]:
            expected_type, expected, observed_type, endpoint, epoch = (row[position] for position in spec)
            verify(name, (expected_type is None and expected is None) or expected in typed.get(expected_type, ()))
            verify(name, (observed_type is None and endpoint is None) or (epoch, endpoint) in observed.get(observed_type, ()))
    for name in ("Coverage References", "Finding References"):
        for _, _, kind, identity, epoch in sections[name]:
            verify(name, kind == "Requirement" or identity in typed.get(kind, ()) or
                   (epoch, identity) in observed.get(kind, ()))
    for row in sections["Current Findings"]:
        verify("Current Findings", row[-2:] == (None, None) or
               row[-2] in {"Asset", "Group"} and row[-1] in typed[row[-2]])

    matrix = set(sections["Model Integrations"])
    for definition, model, integration in sections["Definition Integrations"]:
        verify("Definition Integrations", model == single["Expected Entity Definitions"][definition][1]
               and (model, integration) in matrix)
    for asset, integration in sections["Asset Integrations"]:
        owner = single["Expected Assets"][asset]
        verify("Asset Integrations", owner[-2] == "retired" or (owner[1], integration) in matrix)
    for model, attribute, choice, _ in sections["Model Attribute Values"]:
        verify("Model Attribute Values", single["Models"][model][2] == single["Model Attributes"][attribute][1]
               and (choice is None or single["Model Attribute Choices"][choice][1] == attribute))
    masks = defaultdict(list)
    for owner, mask, position, kind, attribute, *_ in sections["Model Mask Components"]:
        verify("Model Mask Components", (attribute is None and kind != "attribute") or
               (attribute is not None and kind == "attribute" and single["Model Attributes"][attribute][1] == owner))
        masks[(owner, mask)].append(position)
    verify("Model Mask Components", len(masks) == len({owner for owner, _ in masks}) == len({mask for _, mask in masks})
           and all(sorted(items) == list(range(len(items))) for items in masks.values()))


def _worksheets(sections):
    inventory, data = [], []
    for logical, header in HEADERS.items():
        if logical in {"Workbook Information", "Snapshot", "Sheet Inventory"}:
            continue
        primary = _PRIMARY.get(logical, (0,))
        keys = set()

        def key(row):
            values = tuple(row[index] for index in primary)
            if values in keys:
                raise WorkbookError("analysis.duplicate", f"The {logical} report contains a duplicate typed key.")
            keys.add(values)
            return tuple((value is not None, value) for value in values)

        rows = sorted(sections[logical], key=key)
        for part, start in enumerate(range(0, max(1, len(rows)), _EXCEL_DATA_ROWS), 1):
            physical = logical if part == 1 else f"{logical[:22]}~{part:08d}"
            group = rows[start:start + _EXCEL_DATA_ROWS]
            inventory.append((logical, physical, part, len(group)))
            data.append((physical, header, _text_rows(group)))
    return [("Snapshot", HEADERS["Snapshot"], _text_rows(sections["Snapshot"])),
            ("Sheet Inventory", HEADERS["Sheet Inventory"], _text_rows(inventory)), *data]


def _count_row(name, counts):
    return (name, counts.outstanding, counts.accepted, counts.context, counts.total,
            counts.affected_owners, counts.unattributed_outstanding)


def export_staging_analysis(path, app_version, filters=None):
    return _export_target_analysis(path, app_version, filters, mode="staged")


def export_active_analysis(path, app_version, filters=None):
    return _export_target_analysis(path, app_version, filters, mode="activated")


def _export_target_analysis(path, app_version, filters, *, mode):
    filters = {key: tuple(sorted(set(values))) for key, values in (filters or {}).items() if values}
    if filters.keys() - {"kinds", "categories", "dispositions"}:
        raise WorkbookError("analysis.filter", "Unknown finding filter.")
    try:
        snapshot = read_snapshot if mode == "activated" else target_review_snapshot
        with snapshot(path) as db:
            if table_is_activated(db) != (mode == "activated"):
                raise WorkbookError("catalogue.mode", "Catalogue mode changed. Open the current Analysis profile.")
            model = _Comparison(db)
            projected = model.project(db)
            sections = {name: [] for name in HEADERS}
            sections.update({name: [tuple(row) for row in db.execute(query)] for name, query in _CATALOGUE.items()})
            sections["Asset Integrations"] = [tuple(row) for row in retained_selection_rows(db)]
            _expected_rows(db, model, sections)
            observed = _observed_rows(db, model, sections)
            keys = {row.key: _finding_key(row.key) for row in projected.results if row.disposition != "coverage"}
            coverage = _project_coverage(projected, sections, keys, observed)
            _project_findings(db, projected, sections, observed, keys, coverage)
            counts = projected.findings(**filters)
            sections["Finding Counts"] = [_count_row("Global", counts.global_counts)]
            if filters:
                sections["Finding Counts"].append(_count_row("Filtered", counts.filtered_counts))
            sections["Snapshot"] = _snapshot(model, projected.evidence, db.execute("PRAGMA user_version").fetchone()[0], app_version,
                                             _canonical(dict(sorted(filters.items()))) if filters else None, mode)
            _validate_joins(sections)
            return write_workbook("Analysis", _worksheets(sections), version=TARGET_FORMAT_VERSION)
    except ValidationError as error:
        raise WorkbookError("analysis.review", str(error)) from None
