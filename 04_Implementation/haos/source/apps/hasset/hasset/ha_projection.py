"""Collect only the approved Home Assistant registry and Group metadata."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
import re

from .ha_client import (
    BATCH_SIZE, CaptureError, member_ids, native_group, reported_member_ids, valid_domain, valid_entity_id,
)

_MAX_ROWS = 50_000
_MAX_TEXT = 8_192
_MISSING = object()
_JSON_TYPES = {
    type(None): "null", bool: "boolean", int: "integer", float: "number",
    str: "string", list: "array", dict: "object",
}


@dataclass(frozen=True)
class Projection:
    integrations: dict
    entries: dict
    devices: dict
    entities: dict
    areas: dict
    claims: dict
    groups: dict

    @property
    def counts(self):
        return {name: len(rows) for name, rows in vars(self).items()}

    @property
    def coverage(self):
        return {
            "registered_entities": len(self.entities),
            "source_only_claims": len(self.claims) - len(self.entities),
            "unresolved_devices": sum(
                row["entry_key"] is not None and row["entry_key"] not in self.entries
                or row["parent_device_key"] is not None and row["parent_device_key"] not in self.devices
                for row in self.devices.values()
            ),
            "unresolved_entities": sum(
                row["entry_key"] is not None and row["entry_key"] not in self.entries
                or row["device_key"] is not None and row["device_key"] not in self.devices
                for row in self.entities.values()
            ),
            "group_membership": {
                status: sum(row["coverage"] == status for row in self.groups.values())
                for status in ("direct", "expanded", "reported", "unavailable")
            },
        }


@dataclass(frozen=True)
class Capture:
    started_at: str
    finished_at: str
    projection: Projection


@dataclass(frozen=True)
class ProjectionDiagnostic:
    command: str
    field: str
    reason: str
    json_type: str


class ProjectionError(CaptureError):
    """A projection rejection described only by command and static schema labels."""

    def __init__(self, diagnostic, code):
        super().__init__(code)
        self.diagnostic = diagnostic


@dataclass(frozen=True)
class _Read:
    core: object
    command: str

    def error(self, field, value, reason, code="invalid_projection"):
        shape = "absent" if value is _MISSING else _JSON_TYPES.get(type(value), "unknown")
        return ProjectionError(ProjectionDiagnostic(self.command, field, reason, shape), code)

    def container(self, value, kind, field):
        if value is _MISSING:
            raise self.error(field, value, "missing")
        if not isinstance(value, kind):
            raise self.error(field, value, "null" if value is None else "wrong_type")
        if len(value) > _MAX_ROWS:
            raise self.error(field, value, "out_of_bounds")
        return value

    def checked(self, key, value, validator, *, nullable=False, allow_integer=False):
        if value is _MISSING:
            raise self.error(key, value, "missing")
        if value is None:
            if nullable:
                return value
            raise self.error(key, value, "null")
        if allow_integer and type(value) is int:
            return value
        if not isinstance(value, str):
            raise self.error(key, value, "wrong_type")
        if len(value) > _MAX_TEXT and validator in (None, _key):
            raise self.error(key, value, "out_of_bounds")
        if not (validator or _text)(value):
            raise self.error(key, value, "invalid_format")
        return value

    def field(self, row, key, validator=None, **options):
        return self.checked(key, row.get(key, _MISSING), validator, **options)

    def optional_text(self, row, fields):
        return {field: self.field(row, field, nullable=True) for field in fields}

    def indexed(self, field, projector, validator=None, **params):
        indexed = {}
        for raw in self.container(self.core.read(self.command, **params), list, "result"):
            record = self.container(raw, dict, "result[]")
            key = self.field(record, field, validator or _key)
            if key in indexed:
                raise self.error(field, key, "duplicate", "duplicate_registry_key")
            indexed[key] = projector(self, record)
        return indexed


def _text(value):
    return (
        isinstance(value, str)
        and len(value) <= _MAX_TEXT
        and "\x00" not in value
        and not any(0xD800 <= ord(character) <= 0xDFFF for character in value)
    )


def _key(value):
    return _text(value) and bool(value)


def _entry(read, row):
    return {
        "native_integration_key": read.field(row, "domain", valid_domain),
        "title": read.field(row, "title"),
    }


def _device(read, row):
    parent = read.field(row, "parent_device_id", _key, nullable=True)
    identifiers = []
    for identifier in read.container(row.get("identifiers", _MISSING), list, "identifiers"):
        if not isinstance(identifier, list):
            raise read.error("identifiers[]", identifier, "null" if identifier is None else "wrong_type")
        # Core HomeKit bridges also use a legacy three-component identifier.
        if len(identifier) not in (2, 3):
            raise read.error("identifiers[]", identifier, "invalid_format")
        identifiers.append(tuple(read.checked("identifiers[][]", part, _key) for part in identifier))
    if parent is not None and (row.get("manufacturer") is not None or row.get("model") is not None):
        raise read.error("result[]", row, "conflicting_child_metadata", "invalid_child_device")
    return {
        "entry_key": read.field(row, "config_entry_id", _key, nullable=True),
        "subentry_key": read.field(row, "config_subentry_id", _key, nullable=True),
        "parent_device_key": parent,
        "native_area_id": read.field(row, "area_id", _key, nullable=True),
        **read.optional_text(row, ("name", "name_by_user", "disabled_by")),
        "manufacturer": read.field(row, "manufacturer", nullable=True) if parent is None else None,
        "model": read.field(row, "model", nullable=True) if parent is None else None,
        "is_child": int(parent is not None),
        "identifiers": tuple(sorted(set(identifiers))),
        "is_service": row.get("entry_type") == "service" and any(
            identifier[0] in {"hue", "zha"} for identifier in identifiers
        ),
    }


def _check_children(read, devices):
    for key, row in devices.items():
        parent_key = row["parent_device_key"]
        if key == parent_key:
            raise read.error("parent_device_id", parent_key, "self_reference", "invalid_child_device")
        if (parent := devices.get(parent_key)) is not None and (
            parent["is_child"]
            or row["entry_key"] != parent["entry_key"]
            or row["subentry_key"] != parent["subentry_key"]
        ):
            raise read.error("parent_device_id", parent_key, "conflicting_parent", "invalid_child_device")


def _entity(read, row):
    return {
        "entity_id": read.field(row, "entity_id", valid_entity_id),
        "unique_id": read.field(row, "unique_id", _key, allow_integer=True),
        "platform": read.field(row, "platform", valid_domain),
        "entry_key": read.field(row, "config_entry_id", _key, nullable=True),
        "device_key": read.field(row, "device_id", _key, nullable=True),
        "native_area_id": read.field(row, "area_id", _key, nullable=True),
        **read.optional_text(row, ("original_name", "name", "disabled_by", "hidden_by")),
    }


def _entity_sources(core):
    read = _Read(core, "entity/source")
    sources = {}
    source_entries = {}
    for entity_id, source in read.container(core.read(read.command), dict, "result").items():
        read.checked("result.key", entity_id, valid_entity_id)
        source = read.container(source, dict, "result.entry")
        sources[entity_id] = read.field(source, "domain", valid_domain)
        if sources[entity_id] in {"hue", "zha"}:
            entry = source.get("config_entry")
            source_entries[entity_id] = entry if _key(entry) else None
    return sources, source_entries


def _manifest(read, row):
    if "name" not in row:
        return {"name": row["domain"], "name_available": 0}
    return {"name": read.field(row, "name", _key), "name_available": 1}


def _load_integrations(core, referenced):
    read = _Read(core, "manifest/list")
    observed = read.indexed("domain", _manifest, valid_domain)
    for batch in batched(sorted(referenced - observed.keys()), BATCH_SIZE):
        returned = read.indexed("domain", _manifest, valid_domain, integrations=batch)
        if unexpected := returned.keys() - set(batch):
            raise read.error("domain", next(iter(unexpected)), "unexpected")
        observed.update(returned)
    return {
        key: observed.get(key, {"name": key, "name_available": 0})
        for key in observed.keys() | referenced
    }


def _members(read, field, value):
    try:
        return member_ids(value)
    except CaptureError as error:
        if isinstance(value, list):
            invalid = next(item for item in value if not valid_entity_id(item))
            reason = "invalid_format" if isinstance(invalid, str) else "wrong_type"
            raise read.error(field + "[]", invalid, reason, error.code) from None
        reason = "missing" if value is _MISSING else "null" if value is None else "wrong_type"
        raise read.error(field, value, reason, error.code) from None


def _detail(core, by_entity_id, entities, sources, candidates):
    lock_members = {}
    reported = {}
    read = _Read(core, "config/entity_registry/get_entries")
    for batch in batched(sorted(by_entity_id.keys() | sources.keys()), BATCH_SIZE):
        details = read.container(core.read(read.command, entity_ids=batch), dict, "result")
        if details.keys() != set(batch):
            raise read.error("result", details, "unexpected_keys", "missing_registry_detail")
        for full_id in batch:
            registry_id = by_entity_id.get(full_id)
            detail = details[full_id]
            if registry_id is None:
                if detail is not None:
                    raise read.error("result.entry", detail, "unexpected", "registry_listing_omission")
                continue
            if detail is None:
                raise read.error("result.entry", detail, "null", "missing_registry_detail")
            detail = read.container(detail, dict, "result.entry")
            row = entities[registry_id]
            if read.field(detail, "id", _key) != registry_id or _entity(read, detail) != row:
                raise CaptureError("unstable_projection")
            row.update(read.optional_text(detail, ("device_class", "original_device_class")))
            if (candidate := candidates.get(full_id)) is not None:
                producer, _ = candidate
                if producer == "zha":
                    capabilities = detail.get("capabilities")
                    if isinstance(capabilities, dict):
                        capability = capabilities.get("group_entities", _MISSING)
                    else:
                        capability = _MISSING if capabilities is None else None
                    reported[full_id] = (candidate, capability)
                elif detail.get("translation_key") == "hue_grouped_light":
                    reported[full_id] = (candidate, _MISSING)
            if full_id.startswith("lock.") and row["platform"] == "group" and (
                sources.get(full_id) == "group" and row["disabled_by"] is None
            ):
                capabilities = detail.get("capabilities")
                if capabilities is not None and "group_entities" in read.container(capabilities, dict, "capabilities"):
                    lock_members[full_id] = _members(read, "capabilities.group_entities", capabilities["group_entities"])
    return lock_members, reported


def _registry_group_name(row):
    if row is not None:
        for key, source in (("name", "registry_name"), ("original_name", "registry_original_name")):
            if (name := row[key]) and name.strip():
                return name, source
    return None, "unavailable"


def _group_name_fields(registry_name, state=None):
    name, source = registry_name
    if name is None and state is not None and state.friendly_name is not None:
        name, source = state.friendly_name, "state_friendly_name"
    return {"effective_name": name, "name_source": source}


def _groups(core, entities, by_entity_id, sources, lock_members):
    known = by_entity_id.keys() | sources.keys()
    projected = {}
    read = _Read(core, "extract_from_target")
    for full_id in sorted(known):
        observed = entities.get(by_entity_id.get(full_id))
        source = sources.get(full_id)
        registry_group = observed is not None and native_group(full_id, observed["platform"])
        loaded_group = (
            native_group(full_id, source)
            and (observed is None or registry_group and observed["disabled_by"] is None)
        )
        if not (loaded_group or registry_group or full_id.startswith("group.")):
            continue
        name = _registry_group_name(observed if registry_group else None)
        if not loaded_group:
            projected[full_id] = {
                "coverage": "unavailable", "provenance": "native_source_unavailable", "members": (),
                **(_group_name_fields(name) if registry_group else {}),
            }
            continue
        if full_id in lock_members:
            # The current registry and source establish membership independently of the name read.
            state = core.group_members(full_id, name_only=True) if name[0] is None else None
            projected[full_id] = {
                "coverage": "direct", "provenance": "registry_group_entities",
                "members": lock_members[full_id], **_group_name_fields(name, state),
            }
            continue
        direct = core.group_members(full_id)
        if direct.members is not None:
            projected[full_id] = {
                "coverage": "direct", "provenance": direct.source, "members": direct.members,
                **_group_name_fields(name, direct),
            }
            continue
        members = ()
        if direct.source != "restored":
            result = read.container(core.read(
                read.command, target={"entity_id": full_id},
                expand_group=True, primary_entities_only=False,
            ), dict, "result")
            expanded = _members(read, "referenced_entities", result.get("referenced_entities", _MISSING))
            if expanded and full_id not in expanded and any(item in known for item in expanded):
                members = expanded
        projected[full_id] = {
            "coverage": "expanded" if members else "unavailable",
            "provenance": "extract_from_target" if members else direct.source,
            "members": members, **_group_name_fields(name, direct),
        }
    return projected


def _reported_candidate(full_id, row, device, entry, source, source_entry, identifier_counts):
    producer = row["platform"]
    if (
        source != producer or source_entry is None or source_entry != row["entry_key"]
        or entry is None or entry["native_integration_key"] != producer or row["disabled_by"] is not None
        or device is None or device["disabled_by"] is not None or not device["is_service"]
        or device["is_child"] or device["entry_key"] != source_entry
    ):
        return None
    identifiers = [item for item in device["identifiers"] if item[0] == producer]
    if len(identifiers) != 1 or len(identifiers[0]) != 2 or identifier_counts[source_entry, identifiers[0]] != 1:
        return None
    domain = full_id.partition(".")[0]
    model = device["model"]
    if producer == "hue" and domain == "light" and model in {"Room", "Zone"}:
        return producer, model.lower()
    if producer == "zha" and domain in {"light", "switch", "fan"} and (
        model == "Group" and device["manufacturer"] == "Zigbee"
    ):
        unique_id = row["unique_id"]
        prefix = f"{domain}_zha_group_0x"
        group_id = unique_id.removeprefix(prefix) if isinstance(unique_id, str) and unique_id.startswith(prefix) else ""
        if re.fullmatch(r"[0-9a-f]{4}", group_id) and identifiers[0][1] == f"{source_entry}_group_0x{group_id}":
            return producer, None
    return None


def _reported_group(core, full_id, row, producer, capability):
    name = _registry_group_name(row)
    state = None
    members = reported_member_ids(full_id, capability) if producer == "zha" else None
    if producer == "hue" or capability is _MISSING:
        provenance = "state_members_unavailable"
    else:
        provenance = "registry_group_entities" if members is not None else "registry_members_invalid"
    needs_members = producer == "hue" or capability is _MISSING
    if needs_members or name[0] is None:
        state = core.group_members(full_id)
        if needs_members or state.source in {"restored", "state_not_found"}:
            members, provenance = state.members, state.source
        elif members is not None and state.members_supplied and state.members != members:
            provenance = "state_members_invalid" if state.members is None else "state_registry_members_conflict"
            members = None
    return {
        "coverage": "reported" if members is not None else "unavailable",
        "producer": producer, "provenance": provenance, "members": members or (),
        **_group_name_fields(name, state),
    }


def _reported_candidates(by_entity_id, entities, devices, entries, sources, source_entries):
    counts = Counter(
        (device["entry_key"], identifier)
        for device in devices.values() for identifier in device["identifiers"]
        if identifier[0] in {"hue", "zha"}
    )
    candidates = {}
    for full_id in source_entries.keys() & by_entity_id.keys():
        row = entities[by_entity_id[full_id]]
        candidate = _reported_candidate(
            full_id, row, devices.get(row["device_key"]), entries.get(row["entry_key"]),
            sources[full_id], source_entries[full_id], counts,
        )
        if candidate is not None:
            candidates[full_id] = candidate
    return candidates


def collect_projection(core):
    entries = _Read(core, "config_entries/get").indexed("entry_id", _entry)
    device_read = _Read(core, "config/device_registry/list")
    devices = device_read.indexed("id", _device)
    _check_children(device_read, devices)
    entity_read = _Read(core, "config/entity_registry/list")
    entities = entity_read.indexed("id", _entity)
    by_entity_id = {}
    for key, row in entities.items():
        entity_id = row["entity_id"]
        if entity_id in by_entity_id:
            raise entity_read.error("entity_id", entity_id, "duplicate", "duplicate_entity_id")
        by_entity_id[entity_id] = key
    areas = _Read(core, "config/area_registry/list").indexed(
        "area_id", lambda read, row: read.field(row, "name")
    )
    sources, source_entries = _entity_sources(core)
    core.begin_pass(sources)
    candidates = _reported_candidates(by_entity_id, entities, devices, entries, sources, source_entries)
    lock_members, reported = _detail(core, by_entity_id, entities, sources, candidates)
    if reported:
        core.permit_reported_groups({full_id: candidate for full_id, (candidate, _) in reported.items()})
    integrations = _load_integrations(core, {
        *(row["native_integration_key"] for row in entries.values()),
        *(row["platform"] for row in entities.values()),
        *sources.values(),
    })
    claims = {
        full_id: (by_entity_id.get(full_id), sources.get(full_id))
        for full_id in by_entity_id.keys() | sources.keys()
    }
    groups = _groups(core, entities, by_entity_id, sources, lock_members)
    groups.update({
        full_id: _reported_group(core, full_id, entities[by_entity_id[full_id]], producer, capability)
        for full_id, ((producer, _), capability) in sorted(reported.items())
    })
    return Projection(integrations, entries, devices, entities, areas, claims, groups)


def collect_consistent(core):
    for _ in range(2):
        started = datetime.now(UTC).isoformat()
        try:
            first = collect_projection(core)
            second = collect_projection(core)
        except CaptureError as error:
            if error.code == "unstable_projection":
                continue
            raise
        if first == second:
            return Capture(started, datetime.now(UTC).isoformat(), second)
    raise CaptureError("unstable_projection")
