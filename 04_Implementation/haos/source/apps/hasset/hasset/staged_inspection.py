"""Inspection views of the isolated staged reconciliation projection."""

from collections import defaultdict
from dataclasses import dataclass

from .staged_reconciliation_results import ExpectedCoverage, Observation, Reference, Result


@dataclass(frozen=True)
class Endpoint:
    observation: Observation
    expected: ExpectedCoverage | None
    naming: str | None
    attachment: Reference | None
    attachment_only: bool


@dataclass(frozen=True)
class Device:
    endpoint: Endpoint
    entities: tuple[Endpoint, ...]


@dataclass(frozen=True)
class Entry:
    key: str | None
    identity: str | None
    devices: tuple[Device, ...]
    entities: tuple[Endpoint, ...]


@dataclass(frozen=True)
class ObservedIntegration:
    domain: str | None
    intended: Reference | None
    entries: tuple[Entry, ...]


@dataclass(frozen=True)
class Expectation:
    coverage: ExpectedCoverage
    disposition: str
    evidence: tuple[Result, ...]


def observed_name(workspace, row):
    """Use the retained observed name or the resolved Device's descriptive label."""
    name = row.display_name if row.display_name != row.identifier else None
    entity = workspace.comparison.entities.get(row.endpoint.id) if row.endpoint.kind == "ha_entity" else None
    if entity is not None and (entity["name"] or entity["original_name"]):
        return row.display_name, None
    if entity is not None and not name and row.device:
        device = workspace.observed.get(row.device)
        if device and device.display_name and device.display_name != device.identifier:
            return device.display_name, "Observed Device"
    return name, None


class Inspection:
    """Use one projection for the Asset, Integration and finding views."""

    def __init__(self, projection):
        self.projection = projection
        self.observed = {row.endpoint: row for row in projection.observed}
        self.expected = {row.endpoint: row for row in projection.expected}
        self.results = {row.key: row for row in projection.results}
        self.linked = {row.linked_target: row for row in projection.observed if row.linked_target}
        self.asset_rows = defaultdict(list)
        self.asset_expected = defaultdict(list)
        self.domain_rows = defaultdict(list)
        for row in projection.expected:
            self.asset_expected[row.owner].append(row)
        for row in projection.observed:
            self.domain_rows[row.domain].append(row)
            expected = self.expected.get(row.linked_target)
            owner = expected.owner if expected else row.linked_target
            if owner is None:
                owner = row.device_asset
            if owner and owner.kind == "asset":
                self.asset_rows[owner].append(row)

    def for_asset(self, asset):
        return self._tree(self.asset_rows.get(asset, ()))

    def for_integration(self, domain):
        return self._tree(self.domain_rows.get(domain, ()))

    def expected_only(self, asset):
        rows = sorted(self.asset_expected.get(asset, ()), key=lambda row: (row.integration is None,
                      row.integration.id if row.integration else "", row.endpoint))
        for row in rows:
            if row.state == "retired":
                continue
            linked = self.linked.get(row.endpoint)
            if row.state == "active" and linked and linked.state == "comparable":
                if not any(key.kind in ("linked_unavailable", "integration_discrepancy") for key in row.results):
                    continue
            if row.state == "held":
                disposition = "Unresolved intent"
            elif any(key.kind in ("missing_linked", "missing_no_candidate") for key in row.results):
                disposition = "Absent"
            elif any(key.kind in ("suggested_match", "association_claim") for key in row.results):
                disposition = "Unassociated"
            elif any(key.kind == "integration_discrepancy" for key in row.results):
                disposition = "Unavailable in intended Integration"
            else:
                disposition = "Unavailable"
            yield Expectation(row, disposition, tuple(self.results[key] for key in row.results))

    def _endpoint(self, row, *, nested=False):
        expected = self.expected.get(row.linked_target)
        naming = None
        if expected and row.state == "comparable":
            if any(key.kind == "naming" and expected.endpoint in key.endpoints for key in row.results):
                naming = "IDs differ"
            elif expected.identifier == row.identifier:
                naming = "ID matches"
        return Endpoint(row, expected, naming, None if nested else row.device,
                        row.linked_target is None and row.device_asset is not None)

    def _tree(self, rows):
        domains = defaultdict(lambda: defaultdict(list))
        children = defaultdict(list)
        devices = {row.endpoint: row for row in rows if row.endpoint.kind == "ha_device"}
        for row in rows:
            bucket = (row.domain, row.entry_key, row.entry_id)
            device = devices.get(row.device)
            if device and bucket == (device.domain, device.entry_key, device.entry_id):
                children[device.endpoint].append(self._endpoint(row, nested=True))
            else:
                domains[row.domain][row.entry_key, row.entry_id].append(row)

        for domain, entries in sorted(domains.items(), key=lambda item: (item[0] is None, item[0] or "")):
            groups = []
            intended = None
            for (key, identity), records in sorted(entries.items(), key=lambda item: tuple(x or "" for x in item[0])):
                device_rows, entities = [], []
                for row in sorted(records, key=lambda row: (row.identifier, row.endpoint)):
                    intended = row.intended_integration or intended
                    endpoint = self._endpoint(row)
                    if row.endpoint.kind == "ha_device":
                        attached = sorted(children[row.endpoint], key=lambda child: (child.observation.identifier,
                                                                                   child.observation.endpoint))
                        device_rows.append(Device(endpoint, tuple(attached)))
                    else:
                        entities.append(endpoint)
                groups.append(Entry(key, identity, tuple(device_rows), tuple(entities)))
            yield ObservedIntegration(domain, intended, tuple(groups))
