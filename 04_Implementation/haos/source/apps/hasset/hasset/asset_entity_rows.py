"""Project the Asset's Entity match lines from existing reconciliation evidence."""

from collections import defaultdict
from dataclasses import dataclass, field

from .active_acceptance import _latest, result_identity
from .ha_bulk_associations import _same_domain
from .register_ui import contextual_url_for as url_for
from .staged_inspection import observed_name
from .staged_reconciliation_results import ExpectedCoverage, Observation, Reference, Result


_LINE_FINDINGS = {
    "naming", "missing_linked", "missing_no_candidate", "unexpected", "unassociated",
    "expected_unassociated", "suggested_match", "integration_discrepancy", "association_claim",
    "linked_unavailable", "unresolved_intent",
}


@dataclass
class EntityLine:
    key: str
    label: str
    expected: ExpectedCoverage | None
    actual: Observation | None
    association_id: str | None
    tone: str
    outcome: str
    findings: list[Result]
    suggested: bool
    name_source: str | None
    actions: list = field(default_factory=list)

    @property
    def actual_id(self):
        return self.actual.identifier if self.actual and self.actual.state != "missing" else None


def _outcome(freshness, expected, actual, confirmed, suggested, findings, suspended):
    if freshness != "current":
        if suspended:
            return "neutral", "Acceptance suspended. " + suspended
        return "neutral", "Observation is stale." if freshness == "stale" else "Current observation is unavailable."
    if expected and expected.state == "held":
        return "neutral", "Expected Entity intent remains unresolved."
    if suggested:
        return "review", "Suggested exact Entity ID. Association review is required."
    outstanding = [row for row in findings if row.disposition == "outstanding"]
    actionable = [row.reason for row in outstanding if row.classification == "discrepancy"]
    if actionable:
        return "difference", " ".join(dict.fromkeys(actionable))
    if any(row.disposition == "accepted" for row in findings):
        return "neutral", "Accepted difference."
    if confirmed and expected.state == "active" and actual.state == "comparable":
        if actual.identifier == expected.identifier:
            return "match", "Confirmed association. Full Entity IDs match."
    if outstanding:
        return "review", " ".join(dict.fromkeys(row.reason for row in outstanding))
    if actual and actual.reason:
        return "neutral", actual.reason
    return "neutral", next((row.reason for row in findings), "No comparable pair.")


def replacement_options(workspace, asset, line):
    """Existing reassign command, with the initiating Asset and one retained endpoint."""
    if (not line.association_id or workspace.projection.evidence.freshness != "current"
            or line.expected.state != "active" or workspace.assets[asset]["status"] != "active"):
        return (), ()
    observed = tuple(sorted(
        (row.identifier, row.endpoint.id) for row in workspace.observed_candidates("ha_entity")
        if _same_domain(line.expected.identifier, row.identifier)
    ))
    expected = tuple(sorted(
        (label, ref.id) for ref, label in workspace.expected_candidates("entity")
        if line.actual.state == "comparable" and workspace.expected[ref].owner == Reference("asset", asset)
        and _same_domain(label, line.actual.identifier)
    ))
    return observed, expected


def entity_groups(workspace, asset, *, actions=True):
    owner = Reference("asset", asset)
    db = workspace.db
    projection = workspace.projection
    integrations = dict(db.execute("SELECT id,name FROM staged_integrations"))
    domains = dict(db.execute("SELECT native_key,name FROM ha_integrations WHERE epoch=?", (projection.evidence.epoch,)))
    expected_names = dict(db.execute(
        "SELECT e.id,d.name FROM staged_expected_entities e "
        "JOIN expected_entity_definitions d ON d.id=e.definition_id WHERE e.asset_id=?",
        (asset,),
    ))
    entities = {ref: row for ref, row in workspace.observed.items() if ref.kind == "ha_entity"}
    links = {row.linked_target: row for row in entities.values() if row.linked_target}
    results = {row.key: row for row in projection.results}
    suspended = {row.id: row.reason for row in projection.acceptances if row.disposition == "suspended"}
    suspended_results = {key: suspended[row["id"]] for key, row in _latest(db).items()
                         if row["id"] in suspended} if suspended else {}
    suggestions = {
        row.key.endpoints[0]: entities[row.key.endpoints[1]]
        for row in projection.results
        if row.key.kind == "suggested_match" and row.disposition == "outstanding"
        and row.owner == owner and row.key.endpoints[1] in entities
    }
    used = set()
    groups = defaultdict(list)
    expected_candidates = dict(workspace.expected_candidates("entity")) if actions else {}
    observed_candidates = tuple(workspace.observed_candidates("ha_entity")) if actions else ()

    def add(expected=None, actual=None, *, suggested=False):
        key = f"expected-{expected.endpoint.id}" if expected else f"actual-{actual.endpoint.id}"
        association = (workspace.comparison.entities[actual.endpoint.id]["association_id"]
                       if expected and actual and actual.linked_target == expected.endpoint else None)
        keys = dict.fromkeys((*expected.results, *actual.results) if expected and actual
                            else expected.results if expected else actual.results)
        refs = {row.endpoint for row in (expected, actual) if row}
        findings = [results[key] for key in keys
                    if key.kind in _LINE_FINDINGS and refs.intersection(key.endpoints)]
        suspension = next((suspended_results[result_identity(row.key)] for row in findings
                           if suspended_results and result_identity(row.key) in suspended_results), None)
        tone, outcome = _outcome(projection.evidence.freshness, expected, actual, association, suggested,
                                 findings, suspension)
        label, source = observed_name(workspace, actual) if actual else (None, None)
        if not label:
            label = actual.identifier if actual else expected_names.get(expected.endpoint.id, expected.identifier)
        line = EntityLine(key, label, expected, actual, association, tone, outcome, findings, suggested, source)
        if actions:
            def review(action):
                return url_for("asset_entity_review", asset_id=asset, line_key=key, action=action)

            if association:
                line.actions.append(("View association details", review("association")))
                observed_options, expected_options = replacement_options(workspace, asset, line)
                if observed_options or expected_options:
                    line.actions.append(("Change association", review("change")))
                line.actions.append(("Remove association", url_for(
                    "active_remove_association", kind="entities", id=actual.endpoint.id, asset=asset,
                    node=f"asset-{asset}", expected_tab=1, link=association)))
            elif projection.evidence.freshness == "current" and workspace.assets[asset]["status"] == "active":
                scope = dict(origin="asset", value=asset, expected_tab=1)
                if expected and expected.endpoint in expected_candidates:
                    eligible = any(_same_domain(expected.identifier, row.identifier)
                                   and (not actual or row.endpoint == actual.endpoint) for row in observed_candidates)
                    if eligible:
                        scope["expected_entity"] = expected.endpoint.id
                        if actual:
                            scope["observed"] = f"ha_entity-{actual.endpoint.id}"
                        line.actions.append(("Create association", url_for("staged_workspace", **scope)))
                elif not expected and actual in observed_candidates and any(
                    workspace.expected[ref].owner == owner and _same_domain(label, actual.identifier)
                    for ref, label in expected_candidates.items()
                ):
                    line.actions.append(("Create association", url_for(
                        "staged_workspace", observed=f"ha_entity-{actual.endpoint.id}", **scope)))
            line.actions.append(("View reconciliation details", review("reconciliation")))
        domain = actual.domain if actual else None
        integration = expected.integration if expected and expected.integration else workspace.comparison.domain_mapping.get(domain)
        label = (integrations.get(integration.id) if integration else domains.get(domain) or domain)
        identity = ("intended", integration.id) if integration else ("actual", domain or "")
        groups[label or "Integration unavailable", identity].append(line)

    for expected in projection.expected:
        if expected.owner != owner:
            continue
        linked = links.get(expected.endpoint)
        if expected.state == "retired" and not linked:
            continue
        suggested = suggestions.get(expected.endpoint) if not linked else None
        actual = linked or suggested
        if actual:
            used.add(actual.endpoint)
        add(expected, actual, suggested=suggested is not None)
    for row in entities.values():
        if row.device_asset == owner and row.linked_target is None and row.endpoint not in used:
            add(actual=row)
    return [(name, sorted(lines, key=lambda line: (line.label.casefold(), line.key)))
            for (name, _), lines in sorted(groups.items())]
