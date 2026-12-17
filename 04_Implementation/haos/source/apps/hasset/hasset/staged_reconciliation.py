"""Two-way reconciliation preview over staged catalogue and retained HA evidence."""

from collections import defaultdict
from dataclasses import dataclass, replace
import json

from .database import read_snapshot
from .ha_registers import reconciliation_observations
from .reconciliation import Snapshot
from .reconciliation_membership import membership_findings
from .staged_catalogue import ModelIntent, Selection, _review_legacy_expectations, _stage_rows
from .staged_links import apply_staged_links, require_preview_copy
from .staged_reconciliation_acceptances import preview_acceptances
from .staged_reconciliation_results import (
    ActualCoverage, Evidence, ExpectedCoverage, IntegrationCoverage, Observation, Projection, Reference, Result, ResultKey,
)


@dataclass(frozen=True)
class _Expected:
    endpoint: Reference
    owner: Reference
    identifier: str
    state: str
    integration: Reference | None = None
    reason: str | None = None


def _entity_target(record):
    if record["group_id"] is not None:
        return Reference("group", record["group_id"])
    if record["expected_uuid"] is not None:
        return Reference("expected_entity", record["expected_uuid"])
    return None


def observation_status(row, capture, *, device=False):
    if row["epoch"] != capture["epoch"]:
        return "historical", "Previous identity epoch. Reassociation required."
    if capture["generation"] is None:
        return "unavailable", "No successful observation in the active epoch."
    if row["flag"] or not device and row["attached_device_excluded"]:
        return "excluded", "Endpoint or attached Device excluded."
    if row["integration_included"] == 0:
        return "excluded", "Integration not included."
    if row["presence"] == "Missing":
        attachment_unknown = (row["parent_device_key"] is not None and row["parent_device_id"] is None
                              if device else
                              row["device_key"] is not None and row["attached_device_excluded"] is None)
        if (row["integration_included"] is None or attachment_unknown
                or row["entry_key"] is not None and row["entry_id"] is None):
            return "unavailable", "Last-known same-epoch scope could not be resolved."
        return "missing", "Absent in the last successful capture, using last-resolved same-epoch scope."
    if row["scope_reason"] != "In scope" or row["unresolved_link"]:
        return "unavailable", (row["scope_reason"] if row["scope_reason"] != "In scope"
                               else "Registry relationship unresolved.")
    return "comparable", None


def _intent(db, snapshot, plan=None, retirements=()):
    staged = _stage_rows(db)
    integrations = {row["id"]: row["domain"] for row in db.execute(
        "SELECT id,domain FROM staged_integrations WHERE active=1"
    )}
    scope = {row["native_key"]: row["included"] for row in db.execute("""
        SELECT i.native_key,s.included FROM ha_integrations i
        JOIN ha_integration_scope s ON s.id=i.id
        WHERE i.epoch=? AND i.last_generation_id=?""",
        (snapshot.capture["epoch"], snapshot.generation_id),
    )}
    selections = defaultdict(set)
    for row in db.execute("SELECT * FROM staged_asset_selections"):
        asset = snapshot.assets.get(row["asset_id"])
        if asset is not None and asset["status"] == "active" and asset["model_id"] == row["model_id"]:
            selections[row["asset_id"]].add(row["integration_id"])
    command = db.execute("SELECT intent FROM staged_commands ORDER BY revision DESC LIMIT 1").fetchone()
    explicit = {item["asset"] for item in json.loads(command["intent"])["selections"]} if command else set()
    cells = defaultdict(set)
    for row in db.execute("""
        SELECT cell.*,d.status FROM staged_definition_integrations cell
        JOIN expected_entity_definitions d ON d.id=cell.definition_id
    """):
        if row["status"] == "active":
            cells[row["model_id"]].add((row["definition_id"], row["integration_id"]))
    models = {row["model_id"]: ModelIntent(row["model_id"], bool(row["concurrent"]), (), tuple(sorted(cells[row["model_id"]])))
              for row in db.execute("SELECT * FROM staged_models")}
    if plan is not None:
        staged.update((impact.after.id, impact.after) for impact in plan.impacts)
        integrations = {row.id: row.domain for row in plan.integrations if row.active}
        selections = defaultdict(set, {
            row.asset: set(row.integrations) for row in plan.selections
            if row.asset in snapshot.assets and snapshot.assets[row.asset]["status"] == "active"
        })
        explicit = {row.asset for row in plan.selections}
        models = {row.id: row for row in plan.models}
        cells = defaultdict(set)
        active_definitions = {row[0] for row in db.execute("SELECT id FROM expected_entity_definitions WHERE status='active'")}
        for model in plan.models:
            cells[model.id].update(cell for cell in model.cells if cell[0] in active_definitions)
    legacy = {(row["asset_id"], row["definition_id"]): row for row in db.execute("""
        SELECT e.id, e.asset_id, anchor.definition_id, e.expected_entity_id,e.status,a.model_id
        FROM expected_entities e JOIN expected_entity_identities anchor ON anchor.id=e.id
        JOIN physical_assets a ON a.id=e.asset_id
    """)}
    active = {
        identity: row for identity, row in staged.items()
        if row.active and row.integration in selections.get(row.asset, ())
        and (row.definition, row.integration) in cells[snapshot.assets[row.asset]["model_id"]]
    }
    review = _review_legacy_expectations(
        legacy, active, models, {asset: Selection(asset, tuple(values)) for asset, values in selections.items()},
    )
    held = {row.id: row for row in review if row.disposition == "held" and row.id not in retirements}
    expected = []
    held_legacy = []
    for identity in staged.keys() | {row.id for row in review}:
        row = staged.get(identity)
        if identity in held:
            legacy_row = held[identity]
            if row is None or row.active:
                expected.append(_Expected(Reference("expected_entity", identity), Reference("asset", legacy_row.asset),
                                          legacy_row.identifier, "held", reason=legacy_row.reason))
                continue
            # The legacy reservation still needs disposition at activation.
            # The staged row independently records an explicit target retirement.
            held_legacy.append(_Expected(Reference("legacy_expectation", identity),
                                         Reference("asset", legacy_row.asset), legacy_row.identifier, "held",
                                         reason=legacy_row.reason))
        if row is not None:
            applicable = "active" if identity in active else "held" if row.active else "retired"
            expected.append(_Expected(Reference("expected_entity", identity), Reference("asset", row.asset),
                                      row.identifier, applicable, Reference("integration", row.integration),
                                      "Staged intent needs review." if applicable == "held" else None))
    for row in review:
        if (row.disposition == "retired" and row.id not in staged) or row.id in retirements:
            expected = [item for item in expected if item.endpoint.id != row.id] if row.id in staged else expected
            expected.append(_Expected(Reference("expected_entity", row.id), Reference("asset", row.asset),
                                      row.identifier, "retired", reason=row.reason))
    unresolved = {row.owner.id for row in expected if row.state == "held"}
    empty = set()
    for identity, asset in snapshot.assets.items():
        if asset["status"] != "active" or selections.get(identity):
            continue
        if identity in explicit and asset["model_id"] in models and not cells[asset["model_id"]]:
            empty.add(identity)
        else:
            unresolved.add(identity)
    expected.extend(held_legacy)
    for identity, group in snapshot.expected["group"].items():
        ref = Reference("group", identity)
        expected.append(_Expected(ref, ref, group["expected_entity_id"], group["status"]))
    return integrations, scope, selections, unresolved, empty, expected


class _Comparison:
    def __init__(self, db, *, proposed_links=(), intent_plan=None, retirements=()):
        self.snapshot = Snapshot(db)
        self.capture = self.snapshot.capture
        (self.integrations, self.scope, self.selections, self.unresolved,
         self.empty, expectations) = _intent(db, self.snapshot, intent_plan, retirements)
        self.expected = {row.endpoint: row for row in expectations}
        self.domain_mapping = {domain: Reference("integration", key) for key, domain in self.integrations.items()}
        self.devices = {row["id"]: row for row in reconciliation_observations(db, "devices")}
        self.entities = self.snapshot.observed
        apply_staged_links(db, self.snapshot, self.devices, self.entities, proposed_links)
        self.device_status = {key: observation_status(row, self.capture, device=True) for key, row in self.devices.items()}
        self.entity_status = {key: observation_status(row, self.capture) for key, row in self.entities.items()}
        self.links = {key: _entity_target(row) for key, row in self.entities.items()}
        self.results = {}
        self.result_refs = defaultdict(set)
        self.actual = defaultdict(set)
        self.coverage_context = defaultdict(set)
        self.paired_claims = set()
        self.device_conflicts = defaultdict(set)
        self.proposed_devices = set()
        self.unavailable_device_conflicts = defaultdict(set)
        self.entity_gaps = defaultdict(set)
        self.expected_by_selection = defaultdict(list)
        self.comparable_expected = set()
        self.unresolved_inventory = set()
        for rows, states in ((self.devices, self.device_status), (self.entities, self.entity_status)):
            for key, row in rows.items():
                if row["presence"] == "Present" and states[key][0] == "unavailable":
                    self.unresolved_inventory.add(row["integration_key"])

    def add(self, kind, endpoints, reason, *, owner=None, related=(), scope="registry",
            classification="discrepancy", disposition="outstanding", operands=(), acceptance_key=()):
        key = ResultKey(kind, self.capture["epoch"], scope, tuple(endpoints))
        result = Result(key, classification, disposition, reason, owner, tuple(sorted(set(related))),
                        operands, acceptance_key)
        self.results[key] = result
        for ref in result.references:
            self.result_refs[ref].add(key)
        return key

    def context(self, kind, endpoints, reason, **fields):
        return self.add(kind, endpoints, reason, classification="incomplete", disposition="context", **fields)

    def matched(self, endpoints, reason, **fields):
        return self.add("matched", endpoints, reason, classification="matched", disposition="coverage", **fields)

    def _inventory_complete(self, integration):
        domain = self.integrations.get(integration.id) if integration else None
        return (self.capture["generation"] is not None and domain is not None and self.scope.get(domain) == 1
                and None not in self.unresolved_inventory and domain not in self.unresolved_inventory)

    def _actual_coverage(self, owner, row, endpoint, state):
        domain = row["integration_key"]
        if state == "comparable":
            self.actual[owner.id, domain].add(endpoint)
            if domain not in self.domain_mapping:
                self.context("integration_unmapped", (owner, endpoint),
                             "Observed domain has no intended Integration mapping.", owner=owner)
        elif state in ("unavailable", "excluded", "historical"):
            self.coverage_context[owner.id, domain].add(endpoint)

    def _presence(self, target, actual, row, state, reason, owner, related=()):
        if state == "missing":
            device = actual.kind == "ha_device"
            link = row["association_id"]
            self.add("missing_linked", (target, actual), reason, owner=owner, related=related,
                     operands=(("uuid", target.id), ("uuid", actual.id), ("present",), ("missing",)),
                     acceptance_key=(("device_missing", link, None) if device else ("entity_missing", None, link))
                     + (None, None, None, None))
        else:
            self.context("linked_unavailable", (target, actual), reason, owner=owner, related=related)

    def _devices(self):
        for identity, row in self.devices.items():
            ref = Reference("ha_device", identity)
            state, reason = self.device_status[identity]
            if row["asset_id"] is None:
                if state == "comparable" and ref not in self.proposed_devices:
                    self.add("unassociated", (ref,), "Device has no confirmed association.",
                             classification="incomplete")
                continue
            owner = Reference("asset", row["asset_id"])
            if self.snapshot.assets[owner.id]["status"] != "active":
                self.context("linked_unavailable", (owner, ref), "Owning Asset is retired.", owner=owner)
                continue
            self._actual_coverage(owner, row, ref, state)
            if state != "comparable":
                self._presence(owner, ref, row, state, reason, owner)

    def _claim(self, expected, linked, related):
        claim = self.snapshot.claims.get(expected.identifier)
        if claim is None or linked is not None and claim["observation_id"] == linked["id"]:
            return False
        identity = claim["observation_id"]
        holder = self.entities.get(identity)
        if holder is None or holder["entity_id"] != expected.identifier:
            self.context("identifier_unresolved", (expected.endpoint, Reference("entity_id", expected.identifier)),
                         "Exact identifier is recorded without a comparable registry identity.",
                         owner=expected.owner, related=related)
            return True
        ref = Reference("ha_entity", identity)
        state, reason = self.entity_status[identity]
        competing = self.links[identity]
        if state != "comparable":
            self.context("identifier_unresolved", (expected.endpoint, ref), reason, owner=expected.owner,
                         related=(*related, *((competing,) if competing else ())))
        elif linked is not None or competing is not None:
            refs = list(related)
            if linked is not None:
                refs.append(Reference("ha_entity", linked["id"]))
            if competing is not None:
                refs.extend((competing, self.expected[competing].owner))
            reason = "Exact identifier is held on a different association or the expected slot is occupied."
            if competing is not None and self.expected[competing].state != "active":
                reason += " The competing catalogue holder is " + self.expected[competing].state + "."
            if linked is not None and self.entity_status[linked["id"]][0] != "comparable":
                reason += " The retained expected-side link is currently ineligible."
            key = self.add("association_claim", (expected.endpoint, ref), reason,
                           owner=expected.owner, related=refs)
            self._entity_gap(expected, key)
            self.paired_claims.add(identity)
        else:
            self.paired_claims.add(identity)
            key = self.add("suggested_match", (expected.endpoint, ref), "Eligible exact Entity ID with both slots free.",
                           classification="incomplete", owner=expected.owner, related=related)
            self._entity_gap(expected, key)
        return True

    def _entity_gap(self, expected, key):
        if expected.integration is not None:
            self.entity_gaps[expected.owner.id, expected.integration.id].add(key)

    def _entity_pair(self, expected, row, related):
        ref = Reference("ha_entity", row["id"])
        ends = (expected.endpoint, ref)
        state, reason = self.entity_status[row["id"]]
        if expected.identifier.partition(".")[0] != row["entity_id"].partition(".")[0]:
            state, reason = "unavailable", "Expected and observed Entity domains are incompatible."
        if expected.state == "retired":
            if (state == "comparable" and expected.integration is not None
                    and expected.owner.id not in self.unresolved
                    and self.snapshot.assets[expected.owner.id]["status"] == "active"):
                self._actual_coverage(expected.owner, row, ref, state)
                self.add("unexpected", ends, "Confirmed Entity represents an inactive catalogue cell.",
                         owner=expected.owner, related=related,
                         operands=(("domain", self.integrations.get(expected.integration.id)),
                                   ("domain", row["integration_key"])))
            else:
                self.context("linked_unavailable", ends, reason or "Retired expectation has unresolved ownership.",
                             owner=expected.owner, related=related)
            return
        if expected.state == "active" and expected.owner.kind == "asset":
            self._actual_coverage(expected.owner, row, ref, state)
        if state != "comparable":
            self._presence(expected.endpoint, ref, row, state, reason, expected.owner, related)
            key = ResultKey("missing_linked", self.capture["epoch"], "registry", ends)
            if key in self.results:
                self._entity_gap(expected, key)
            return
        self.comparable_expected.add(expected.endpoint)
        name_matches = expected.identifier == row["entity_id"]
        if not name_matches:
            self.add("naming", ends, "Confirmed full Entity IDs differ.", owner=expected.owner, related=related,
                     operands=(("uuid", expected.endpoint.id), ("uuid", ref.id),
                               ("text", expected.identifier), ("text", row["entity_id"])),
                     acceptance_key=("entity_id", None, row["association_id"], None, None, None, None))
        intended = self.integrations.get(expected.integration.id) if expected.integration else None
        actual = row["integration_key"]
        integration_matches = intended is None or intended == actual
        if not integration_matches:
            key = self.add("integration_discrepancy", ends, "Confirmed Entity belongs to another HA domain.",
                           owner=expected.owner, related=related,
                           operands=(("domain", intended), ("domain", actual)))
            self._entity_gap(expected, key)
        consistent = self._device_consistency(expected, row, ref)
        if expected.state == "active" and name_matches and integration_matches and consistent:
            self.matched(ends, "Confirmed Entity comparisons match.", owner=expected.owner, related=related)

    def _device_consistency(self, expected, row, ref):
        if expected.owner.kind != "asset" or expected.state != "active" or row["device_id"] is None:
            return True
        identity = row["device_id"]
        device = Reference("ha_device", identity)
        if row["device_asset_id"] == expected.owner.id:
            return True
        state, _ = self.device_status[identity]
        if state != "comparable":
            self.unavailable_device_conflicts[device, expected.owner].update((ref, expected.endpoint))
        else:
            self.proposed_devices.add(device)
            self.device_conflicts[device, expected.owner].update((ref, expected.endpoint,
                                                                 Reference("association", row["association_id"])))
        return False

    def _entities(self):
        confirmed = {target: self.entities[key] for key, target in self.links.items() if target is not None}
        for expected in self.expected.values():
            target = expected.endpoint
            linked = confirmed.get(target)
            related = (expected.integration,) if expected.integration else ()
            if expected.state == "held":
                self.context("held_expectation", (target,), expected.reason, owner=expected.owner,
                             related=(*related, Reference("expected_entity", target.id))
                             if target.kind == "legacy_expectation" else related)
                if linked is not None:
                    if self.entity_status[linked["id"]][0] == "comparable":
                        self._entity_pair(expected, linked, ())
                continue
            if expected.state == "active" and expected.integration:
                self.expected_by_selection[expected.owner.id, expected.integration.id].append(target)
            if linked is not None:
                self._entity_pair(expected, linked, related)
            if expected.state != "active":
                continue
            if self._claim(expected, linked, related) or linked is not None:
                continue
            if self._inventory_complete(expected.integration):
                key = self.add("missing_no_candidate", (target,), "No candidate observed in comparable inventory.",
                               owner=expected.owner, related=related)
                self._entity_gap(expected, key)
            else:
                self.context("expected_unassociated", (target,), "No comparable inventory for this expectation.",
                             owner=expected.owner, related=related)

        for identity, row in self.entities.items():
            if self.links[identity] is not None or identity in self.paired_claims:
                continue
            state, _ = self.entity_status[identity]
            if state != "comparable":
                continue
            related = [Reference("ha_device", row["device_id"])] if row["device_id"] else []
            if row["device_asset_id"]:
                related.append(Reference("asset", row["device_asset_id"]))
            self.add("unassociated", (Reference("ha_entity", identity),), "Entity has no confirmed association.",
                     classification="incomplete", related=related)
        for (device, owner), support in self.unavailable_device_conflicts.items():
            self.context("device_consistency_unavailable", (device, owner), self.device_status[device.id][1],
                         owner=owner, related=support)
        for (device, owner), support in self.device_conflicts.items():
            holder = self.devices[device.id]["asset_id"]
            if holder is not None:
                support.add(Reference("asset", holder))
            self.add("device_consistency", (device, owner),
                     "Attached Device belongs to a different Asset." if holder else "Attached Device has no Asset link.",
                     owner=owner, related=support)

    def _integrations(self):
        coverage = []
        for asset, values in sorted(self.selections.items()):
            owner = Reference("asset", asset)
            for identity in sorted(values):
                integration = Reference("integration", identity)
                domain = self.integrations[identity]
                ends = (owner, integration)
                endpoints = tuple(sorted(self.actual[asset, domain]))
                expected = tuple(sorted(self.expected_by_selection[asset, identity]))
                comparable = tuple(ref for ref in expected if ref in self.comparable_expected)
                keys = set(self.entity_gaps[asset, identity])
                unresolved = self.coverage_context[asset, domain] | self.coverage_context[asset, None]
                if endpoints:
                    state = "represented"
                    keys.add(self.matched(ends, "Confirmed Device or Entity evidence represents this Integration.",
                                          scope="integration", owner=owner, related=endpoints))
                elif self.capture["generation"] is None:
                    state = "unavailable"
                    keys.add(self.context("integration_unavailable", ends, "No successful capture in the active epoch.",
                                          scope="integration", owner=owner))
                else:
                    state = "unconfirmed"
                    complete = self._inventory_complete(integration) and not unresolved and asset not in self.unresolved
                    explained = bool(expected) and all(self.result_refs[ref] & keys for ref in expected)
                    if complete and not explained:
                        keys.add(self.add("integration_gap", ends, "No confirmed in-scope representation.",
                                          owner=owner, scope="integration", classification="incomplete"))
                    elif not complete:
                        keys.add(self.context("integration_unconfirmed", ends, "Intent or comparable inventory is incomplete.",
                                              owner=owner, scope="integration", related=unresolved))
                coverage.append(IntegrationCoverage(owner, integration, domain, state, endpoints, expected,
                                                    comparable, tuple(sorted(keys))))
        return tuple(coverage)

    def _membership(self, db):
        # Membership identities are still the immutable legacy anchors. Apply the
        # target lifecycle to mapped members while preserving held legacy checks.
        for identity, source in self.snapshot.expected["entity"].items():
            expected = self.expected.get(Reference("expected_entity", identity))
            if expected is not None and expected.state != "held":
                self.snapshot.expected["entity"][identity] = dict(
                    source, expected_entity_id=expected.identifier, label=expected.identifier,
                    status=expected.state,
                )
        # A new staged Entity UUID can be the target of an observed member
        # link even though Group membership still uses legacy catalogue anchors.
        for reference, expected in self.expected.items():
            if reference.kind == "expected_entity" and reference.id not in self.snapshot.expected["entity"]:
                self.snapshot.expected["entity"][reference.id] = {
                    "expected_entity_id": expected.identifier, "label": expected.identifier, "status": expected.state,
                }
        owners = {row["observation_id"]: row for row in db.execute("""
            SELECT g.* FROM ha_group_observations g JOIN ha_entity_claims c USING (generation_id,epoch,entity_id)
            WHERE g.generation_id=? AND g.epoch=? AND g.observation_id=c.observation_id
        """, (self.snapshot.generation_id, self.capture["epoch"]))}
        edges = {edge["id"]: edge for edge in db.execute("SELECT * FROM group_memberships")}
        for row in membership_findings(self.snapshot, db):
            owner = Reference("group", row.expected_id)
            actual = self.snapshot.entity_links.get(("group", owner.id))
            evidence = owners.get(actual["id"]) if actual is not None else None
            scope = "direct_membership"
            if evidence is not None and evidence["producer"] is not None:
                scope = "reported_membership/" + evidence["producer"]
            ends = [owner]
            if actual is not None:
                ends.append(Reference("ha_entity", actual["id"]))
            related = []
            if row.detail_id:
                edge = edges.get(row.detail_id)
                if edge is not None:
                    ends.append(Reference("membership", row.detail_id))
                    related.append(Reference("expected_entity", edge["asset_entity_id"]) if edge["asset_entity_id"]
                                   else Reference("group", edge["member_group_id"]))
                elif row.observed_id is None:
                    ends.append(Reference("entity_id", row.detail_id))
            if row.observed_id and (actual is None or actual["id"] != row.observed_id):
                ends.append(Reference("ha_entity", row.observed_id))
            reason = row.reason or "Comparable direct membership matches."
            operands = (*row.operands, ("evidence", evidence["provenance"])) if evidence is not None else row.operands
            if row.status == "matched":
                self.matched(ends, reason, owner=owner, scope=scope, operands=operands, related=related)
            elif row.kind:
                self.add("group_membership", ends, reason, owner=owner, scope=scope, operands=operands, related=related,
                         acceptance_key=row.acceptance_key)
            else:
                self.context("group_membership_unavailable", ends, reason, owner=owner, scope=scope, operands=operands, related=related)

    def _observation(self, kind, row, status, target):
        endpoint = Reference(kind, row["id"])
        domain = row["integration_key"]
        device_id = row["device_id"] if kind == "ha_entity" else None
        device_asset = row["device_asset_id"] if kind == "ha_entity" else None
        return Observation(
            endpoint, row["identifier"], domain, self.domain_mapping.get(domain), row["native_key"], row["epoch"],
            row["entry_key"], row["entry_id"], row["subentry_key"] if kind == "ha_device" else None,
            row["platform"] if kind == "ha_entity" else None, row["device_key"] if kind == "ha_entity" else None,
            Reference("ha_device", device_id) if device_id else None, target,
            Reference("asset", device_asset) if device_asset else None, *status,
            tuple(sorted(self.result_refs[endpoint])), row["display_name"],
        )

    def project(self, db):
        self._entities()
        self._devices()
        self._membership(db)
        for asset in sorted(self.unresolved):
            owner = Reference("asset", asset)
            self.context("unresolved_intent", (owner,), "Asset intent or held legacy expectations need review.",
                         owner=owner, scope="integration")
        for asset in sorted(self.empty - self.unresolved):
            owner = Reference("asset", asset)
            self.matched((owner,), "Explicitly configured with no expected representations.",
                         owner=owner, scope="integration")
        integrations = self._integrations()
        acceptances = preview_acceptances(db, self)
        from .active_acceptance import apply_active_acceptances

        active_acceptances = apply_active_acceptances(db, self)
        acceptances = tuple(
            replace(item, disposition="comparison_removed", reason="The legacy acceptance was withdrawn.", result=None)
            if item.result and item.disposition == "retained" and self.results[item.result].acceptance_id != item.id
            else item for item in acceptances
        )
        captured = self.capture["generation"]
        terminal = self.capture["terminal"]
        reason = ("Refresh attempt expired." if self.capture["expired"] else
                  terminal["failure_summary"] or terminal["failure_code"]
                  if terminal is not None and terminal["result"] != "success" else None)
        evidence = Evidence(self.capture["epoch"], self.snapshot.generation_id,
                            captured["capture_finished_at"] if captured is not None else None,
                            self.capture["freshness"] or "unavailable", reason)
        observed = [self._observation("ha_device", row, self.device_status[key],
                                     Reference("asset", row["asset_id"]) if row["asset_id"] else None)
                    for key, row in self.devices.items()]
        observed.extend(self._observation("ha_entity", row, self.entity_status[key], self.links[key])
                        for key, row in self.entities.items())
        expected = [ExpectedCoverage(ref, row.owner, row.integration, row.identifier, row.state,
                                     tuple(sorted(self.result_refs[ref])))
                    for ref, row in sorted(self.expected.items())]
        actual = tuple(ActualCoverage(Reference("asset", asset), domain, self.domain_mapping.get(domain),
                                      tuple(sorted(endpoints)))
                       for (asset, domain), endpoints in sorted(self.actual.items()) if endpoints)
        return Projection(evidence, tuple(self.results[key] for key in sorted(self.results)),
                          tuple(sorted(observed, key=lambda row: row.endpoint)), tuple(expected),
                          integrations, actual, (*acceptances, *active_acceptances))


def preview_reconciliation(path):
    """Read an explicitly staged fixture copy in a single read-only transaction."""
    with read_snapshot(path) as db:
        require_preview_copy(db)
        return _Comparison(db).project(db)
