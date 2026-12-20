"""Read-only navigation over the active catalogue and its existing inspection projection."""

from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import urlencode

from flask import url_for

from .staged_inspection import Inspection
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
    destination: str = ""

    def mark_ancestors(self):
        for child in self.children:
            child.mark_ancestors()
        self.discrepancy |= any(child.discrepancy for child in self.children)


def build_tree(workspace, *, model_id="", device_class_id="", manufacturer_id=""):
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
    assets_by_model = defaultdict(list)
    for asset in workspace.assets.values():
        assets_by_model[asset["model_id"]].append(asset)

    def association(asset, **scope):
        return url_for("staged_workspace", origin="asset", value=asset, **scope)

    def observed(item, asset):
        row = item.observation
        kind = "Device" if row.endpoint.kind == "ha_device" else "Entity"
        node = Node(f"{row.endpoint.kind}-{row.endpoint.id}", kind, row.display_name or row.identifier,
                    row.identifier, discrepancy=bool(evidence.intersection(row.results)))
        node.details.extend([
            ("Registry key", row.native_key), ("Integration", row.domain),
            ("Config entry", entry_names.get(row.entry_id) or row.entry_key),
            ("Observation", row.reason or row.state),
        ])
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
                ("Select Integrations", url_for("catalogue_active_intent", asset=identity)),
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
                    branch = observed(device.endpoint, identity)
                    branch.children.extend(observed(entity, identity) for entity in device.entities)
                    child.children.append(branch)
                child.children.extend(observed(entity, identity) for entity in entry.entities)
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
            expected.children.append(child)
        if expected.children:
            node.children.append(expected)
        return node

    roots = []
    for record in db.execute(
        "SELECT id,display_name,generated_identifier,device_class_id,manufacturer_id FROM models "
        "ORDER BY coalesce(nullif(display_name,''),generated_identifier) COLLATE NOCASE,id"
    ):
        identity = record["id"]
        if ((model_id and identity != model_id)
                or (device_class_id and record["device_class_id"] != device_class_id)
                or (manufacturer_id and record["manufacturer_id"] != manufacturer_id)):
            continue
        identifier = record["generated_identifier"]
        node = Node(f"model-{identity}", "Model", record["display_name"] or identifier, identifier,
                    destination=url_for("model_detail", model_id=identity))
        node.actions.extend([
            ("Edit", url_for("model_edit", model_id=identity)),
            ("Add Physical Asset", url_for("asset_new", model_id=identity)),
            ("Edit applicability and definitions", url_for("catalogue_active_intent", model=identity)),
        ])
        node.children.extend(asset_node(asset) for asset in sorted(
            assets_by_model[identity], key=lambda row: ((row["display_name"] or row["generated_identifier"]).casefold(),
                                                        row["id"])))
        node.mark_ancestors()
        roots.append(node)
    return roots


def selected_branch(nodes, key):
    for node in nodes:
        if node.key == key:
            return [node]
        branch = selected_branch(node.children, key)
        if branch:
            return [node, *branch]
    return []
