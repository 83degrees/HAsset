"""Read-only navigation over the active catalogue and its existing inspection projection."""

from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import urlencode

from .register_ui import contextual_url_for as url_for

from .staged_inspection import Inspection, observed_name
from .staged_reconciliation_results import Reference


@dataclass
class Node:
    key: str
    kind: str
    name: str
    identifier: str = ""
    details: list = field(default_factory=list)
    actions: list = field(default_factory=list)
    children: list = field(default_factory=list)
    discrepancy: bool = False
    discrepancy_reason: str = ""
    destination: str = ""
    child_count: int = 0
    via: str = ""

    @property
    def child_capable(self):
        return self.kind not in {"Entity", "Expected Entity"}

    def mark_ancestors(self):
        for child in self.children:
            child.mark_ancestors()
        self.child_count = len(self.children)
        self.discrepancy |= any(child.discrepancy for child in self.children)


def build_tree(workspace, *, filters=None, selected=""):
    filters = filters or {}
    kind, _, identity = selected.partition("-")
    selected_model = identity if kind == "model" else None
    if kind == "asset" and identity in workspace.assets:
        selected_model = workspace.assets[identity]["model_id"]
    db = workspace.db
    inspection = Inspection(workspace.projection)
    evidence = {
        result.key for result in workspace.projection.results
        if result.classification == "discrepancy" and result.disposition == "outstanding"
    }
    affected = {
        result.owner for result in workspace.projection.results if result.key in evidence
    }
    integration_names = dict(db.execute("SELECT id,name FROM staged_integrations"))
    entry_names = dict(db.execute("SELECT id,title FROM ha_config_entries"))
    expected_names = dict(db.execute(
        "SELECT e.id,d.name FROM staged_expected_entities e "
        "JOIN expected_entity_definitions d ON d.id=e.definition_id"
    ))
    available = dict(workspace.expected_candidates("entity"))
    observed_domains = {row.identifier.partition(".")[0] for row in workspace.observed_candidates("ha_entity")}
    assets_by_model = defaultdict(list)
    for asset in workspace.assets.values():
        assets_by_model[asset["model_id"]].append(asset)

    def association(asset, **scope):
        return url_for("staged_workspace", origin="asset", value=asset, **scope)

    def observed(item, asset, via):
        row = item.observation
        kind = "Device" if row.endpoint.kind == "ha_device" else "Entity"
        name, name_source = observed_name(workspace, row)
        findings = [inspection.results[key] for key in row.results if key in evidence]
        if kind == "Entity" and workspace.projection.evidence.freshness == "current" and row.state == "comparable":
            findings.extend(result for key in row.results
                            if (result := inspection.results[key]).key.kind == "unassociated"
                            and result.disposition == "outstanding" and row.endpoint in result.key.endpoints)
        reason = " ".join(dict.fromkeys(result.reason for result in findings))
        node = Node(f"{row.endpoint.kind}-{row.endpoint.id}", kind,
                    name or ("Unnamed Device" if kind == "Device" else row.identifier), row.identifier,
                    discrepancy=bool(reason), discrepancy_reason=reason, via=via)
        node.destination = url_for("staged_assets", node=node.key, via=via)
        node.details.extend([
            ("Registry key", row.native_key), ("Integration", row.domain),
            ("Config entry", entry_names.get(row.entry_id) or row.entry_key),
            ("Observation", row.reason or row.state),
        ])
        if name_source:
            node.details.append(("Name source", name_source))
        if reason:
            node.details.append(("Outstanding finding", reason))
        if item.expected:
            node.details.extend([("Expected name", expected_names.get(item.expected.endpoint.id)),
                                 ("Expected ID", item.expected.identifier)])
        if item.naming:
            node.details.append(("Naming compliance", item.naming))
        if item.attachment:
            attached = inspection.observed.get(item.attachment)
            if attached:
                node.details.append(("Attached Device", attached.display_label))
                node.actions.append(("Inspect attached Device",
                                     url_for("staged_assets", node=f"ha_device-{item.attachment.id}")))
        if row.device_key and not row.device:
            node.details.append(("Unresolved Device", row.device_key))
        if row.linked_target:
            node.details.append(("Association", "Linked"))
            node.actions.append(("Manage association", url_for(
                "active_remove_association", kind="devices" if kind == "Device" else "entities",
                id=row.endpoint.id, asset=asset, node=node.key)))
        elif row.state == "comparable":
            node.details.append(("Association", "Unassociated"))
            node.actions.append(("Review association", association(asset, observed=node.key)))
        if kind == "Device":
            node.actions.append(("Associate existing Entity", association(asset, device=node.key)))
        return node

    def asset_node(asset):
        identity = asset["id"]
        reference = Reference("asset", identity)
        identifier = asset["generated_identifier"]
        node = Node(f"asset-{identity}", "Physical Asset", asset["display_name"] or identifier, identifier,
                    discrepancy=reference in affected, destination=url_for("asset_detail", asset_id=identity))
        if asset["status"] == "active":
            node.actions.extend([
                ("Edit", url_for("asset_action", asset_id=identity, action="edit")),
                ("Review associations", association(identity)),
            ])
        for integration in inspection.for_asset(reference):
            for entry in integration.entries:
                domain = integration.domain or ""
                entry_label = entry_names.get(entry.identity) or entry.key
                label = entry_label or domain or "Unresolved integration"
                entry_key = urlencode({"domain": domain, "entry": entry.identity or entry.key or ""})
                child = Node(f"integration-{identity}-{entry_key}", "Integration", label, domain)
                child.details.extend([("Integration", domain), ("Config entry", entry.key)])
                if integration.intended:
                    child.details.append(("Intended Integration", integration_names.get(integration.intended.id)))
                child.actions.append(("Associate existing Device or Entity",
                                      association(identity, domain=domain, entry=entry.key or "", entry_id=entry.identity or "", direct=1)))
                for device in entry.devices:
                    branch = observed(device.endpoint, identity, child.key)
                    branch.children.extend(observed(entity, identity, child.key) for entity in device.entities)
                    child.children.append(branch)
                child.children.extend(observed(entity, identity, child.key) for entity in entry.entities)
                node.children.append(child)
        expected = Node(f"expected-coverage-{identity}", "Expected coverage", "Expected-only")
        for item in inspection.expected_only(reference):
            coverage = item.coverage
            child = Node(f"expected-{coverage.endpoint.id}", "Expected Entity",
                         expected_names.get(coverage.endpoint.id) or coverage.identifier, coverage.identifier,
                         discrepancy=bool(evidence.intersection(coverage.results)))
            child.details.append(("Status", item.disposition))
            if coverage.integration:
                child.details.append(("Intended Integration", integration_names.get(coverage.integration.id)))
            child.details.extend(("Evidence", result.reason) for result in item.evidence)
            if coverage.endpoint in available and coverage.identifier.partition(".")[0] in observed_domains:
                child.actions.append(("Review association", association(identity, expected_entity=coverage.endpoint.id)))
            elif coverage.endpoint in available:
                child.details.append(("Association", "No eligible observed Entity in the same domain."))
            else:
                child.details.append(("Association", "This expected slot is unavailable or already linked."))
            expected.children.append(child)
        if expected.children:
            node.children.append(expected)
        return node

    model_groups = defaultdict(lambda: defaultdict(list))
    for record in db.execute(
        "SELECT id,display_name,generated_identifier,device_class_id,manufacturer_id FROM models "
        "ORDER BY coalesce(nullif(display_name,''),generated_identifier) COLLATE NOCASE,id"
    ):
        identity = record["id"]
        identifier = record["generated_identifier"]
        node = Node(f"model-{identity}", "Model", record["display_name"] or identifier, identifier,
                    destination=url_for("model_detail", model_id=identity))
        node.actions.extend([
            ("Edit", url_for("model_edit", model_id=identity)),
            ("Add Physical Asset", url_for("asset_new", model_id=identity)),
        ])
        node.children.extend(asset_node(asset) for asset in sorted(
            assets_by_model[identity], key=lambda row: ((row["display_name"] or row["generated_identifier"]).casefold(),
                                                        row["id"])))
        node.mark_ancestors()
        model_groups[record["device_class_id"]][record["manufacturer_id"]].append(node)

    manufacturers = {row["id"]: row for row in db.execute(
        "SELECT id,display_name,code FROM manufacturers ORDER BY display_name COLLATE NOCASE,id"
    )}
    roots = []
    for owner in db.execute("SELECT id,display_name,code FROM device_classes ORDER BY display_name COLLATE NOCASE,id"):
        class_id = owner["id"]
        node = Node(f"device_class-{class_id}", "Device Class", owner["display_name"], owner["code"],
                    destination=url_for("reference_detail", name="device_classes", record_id=class_id, catalogue=1,
                                        node=f"device_class-{class_id}"))
        node.actions.extend([
            ("Edit", url_for("reference_editor", name="device_classes", record_id=class_id, catalogue=1, node=node.key)),
            ("Add Model", url_for("model_new", device_class_id=class_id, node=node.key)),
        ])
        groups = model_groups[class_id]
        node.child_count = len(groups)
        for manufacturer_id, manufacturer in manufacturers.items():
            models = groups.get(manufacturer_id)
            if not models:
                continue
            key = f"manufacturer-{manufacturer_id}-{class_id}"
            child = Node(key, "Manufacturer", manufacturer["display_name"], manufacturer["code"],
                         destination=url_for("reference_detail", name="manufacturers", record_id=manufacturer_id, catalogue=1, node=key),
                         child_count=len(models), discrepancy=any(model.discrepancy for model in models))
            child.actions.extend([
                ("Edit", url_for("reference_editor", name="manufacturers", record_id=manufacturer_id, catalogue=1, node=key)),
                ("Add Model", url_for("model_new", device_class_id=class_id, manufacturer_id=manufacturer_id, node=key)),
            ])
            child.children = [
                model for model in models if model.key == f"model-{selected_model}" or all(
                    not filters.get(field) or filters[field] == value for field, value in
                    (("model_id", model.key.removeprefix("model-")), ("device_class_id", class_id),
                     ("manufacturer_id", manufacturer_id))
                )
            ]
            if child.children or key == selected:
                node.children.append(child)
        node.discrepancy = any(model.discrepancy for models in groups.values() for model in models)
        if node.children or node.key == selected or not filters:
            roots.append(node)
    return roots


def selected_branch(nodes, key, via=""):
    for node in nodes:
        if node.key == key and (not via or node.via == via):
            return [node]
        branch = selected_branch(node.children, key, via)
        if branch:
            return [node, *branch]
    return []
