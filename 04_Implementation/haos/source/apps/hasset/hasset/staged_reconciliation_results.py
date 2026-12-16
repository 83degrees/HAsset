"""Structured results for the isolated v2 reconciliation read model."""

from collections import Counter
from dataclasses import dataclass


@dataclass(frozen=True, order=True)
class Reference:
    kind: str
    id: str


@dataclass(frozen=True, order=True)
class ResultKey:
    kind: str
    epoch: int
    scope: str
    endpoints: tuple[Reference, ...]


_CATEGORIES = {
    "naming": "Naming discrepancy",
    "missing_linked": "Missing",
    "missing_no_candidate": "Missing",
    "unexpected": "Unexpected",
    "unassociated": "Unassociated",
    "expected_unassociated": "Unassociated",
    "suggested_match": "Unassociated",
    "integration_discrepancy": "Integration discrepancy",
    "integration_gap": "Integration discrepancy",
    "association_claim": "Association discrepancy",
    "device_consistency": "Association discrepancy",
    "group_membership": "Group membership discrepancy",
    "matched": "Matched",
}
_DETAILS = {
    "missing_linked": "Missing linked representation",
    "missing_no_candidate": "Missing representation — no candidate observed",
    "suggested_match": "Suggested match",
    "integration_gap": "Coverage unconfirmed",
    "integration_unconfirmed": "Coverage unconfirmed",
}


@dataclass(frozen=True)
class Result:
    key: ResultKey
    classification: str
    disposition: str
    reason: str
    owner: Reference | None = None
    related: tuple[Reference, ...] = ()
    operands: tuple = ()
    acceptance_key: tuple = ()
    acceptance_id: str | None = None

    @property
    def category(self):
        return _CATEGORIES.get(self.key.kind, "Coverage context")

    @property
    def detail(self):
        return _DETAILS.get(self.key.kind)

    @property
    def references(self):
        return frozenset((*self.key.endpoints, *self.related, self.owner)) - {None}


@dataclass(frozen=True)
class Evidence:
    epoch: int
    generation: str | None
    captured_at: str | None
    freshness: str
    reason: str | None


@dataclass(frozen=True)
class Observation:
    endpoint: Reference
    identifier: str
    domain: str | None
    intended_integration: Reference | None
    native_key: str
    epoch: int
    entry_key: str | None
    entry_id: str | None
    subentry_key: str | None
    platform: str | None
    device_key: str | None
    device: Reference | None
    linked_target: Reference | None
    device_asset: Reference | None
    state: str
    reason: str | None
    results: tuple[ResultKey, ...]
    display_name: str | None = None

    @property
    def display_label(self):
        return (self.display_name or self.identifier) if self.endpoint.kind == "ha_device" else self.identifier


@dataclass(frozen=True)
class IntegrationCoverage:
    asset: Reference
    integration: Reference
    domain: str
    state: str
    endpoints: tuple[Reference, ...]
    expected: tuple[Reference, ...]
    comparable: tuple[Reference, ...]
    results: tuple[ResultKey, ...]


@dataclass(frozen=True)
class ActualCoverage:
    asset: Reference
    domain: str
    integration: Reference | None
    endpoints: tuple[Reference, ...]


@dataclass(frozen=True)
class ExpectedCoverage:
    endpoint: Reference
    owner: Reference
    integration: Reference | None
    identifier: str
    state: str
    results: tuple[ResultKey, ...]


@dataclass(frozen=True)
class Counts:
    total: int
    outstanding: int
    accepted: int
    context: int
    affected_owners: int
    unattributed_outstanding: int


def _counts(rows):
    dispositions = Counter(row.disposition for row in rows)
    outstanding = [row for row in rows if row.disposition == "outstanding"]
    return Counts(len(rows), dispositions["outstanding"], dispositions["accepted"],
                  dispositions["context"], len({row.owner for row in outstanding} - {None}),
                  sum(row.owner is None for row in outstanding))


@dataclass(frozen=True)
class FindingsPage:
    rows: tuple[Result, ...]
    global_counts: Counts
    filtered_counts: Counts


@dataclass(frozen=True)
class AcceptanceDisposition:
    id: str
    kind: str
    disposition: str
    reason: str
    result: ResultKey | None = None


@dataclass(frozen=True)
class Projection:
    evidence: Evidence
    results: tuple[Result, ...]
    observed: tuple[Observation, ...]
    expected: tuple[ExpectedCoverage, ...]
    integrations: tuple[IntegrationCoverage, ...]
    actual_integrations: tuple[ActualCoverage, ...]
    acceptances: tuple[AcceptanceDisposition, ...]

    @property
    def acceptance_counts(self):
        return dict(sorted(Counter(row.disposition for row in self.acceptances).items()))

    def findings(self, *, kinds=(), categories=(), dispositions=(), reference=None, offset=0, limit=30):
        if offset < 0 or limit < 1:
            raise ValueError("Use a nonnegative offset and a positive limit.")
        rows = tuple(row for row in self.results if row.disposition != "coverage")
        filtered = tuple(row for row in rows
                         if (not kinds or row.key.kind in kinds)
                         and (not categories or row.category in categories)
                         and (not dispositions or row.disposition in dispositions)
                         and (reference is None or reference in row.references))
        return FindingsPage(filtered[offset:offset + limit], _counts(rows), _counts(filtered))
