"""Collect only the approved Home Assistant registry and Group metadata."""

from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched

from .ha_client import BATCH_SIZE, CaptureError, member_ids, native_group, valid_domain, valid_entity_id

_MAX_ROWS = 50_000
_MAX_TEXT = 8_192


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
                for status in ("direct", "expanded", "unavailable")
            },
        }


@dataclass(frozen=True)
class Capture:
    started_at: str
    finished_at: str
    projection: Projection


def _mapping(value):
    if not isinstance(value, dict) or len(value) > _MAX_ROWS:
        raise CaptureError("invalid_projection")
    return value


def _sequence(value):
    if not isinstance(value, list) or len(value) > _MAX_ROWS:
        raise CaptureError("invalid_projection")
    return value


def _text(value):
    return (
        isinstance(value, str)
        and len(value) <= _MAX_TEXT
        and "\x00" not in value
        and not any(0xD800 <= ord(character) <= 0xDFFF for character in value)
    )


def _key(value):
    return _text(value) and bool(value)


def _field(row, key, validator=_text, *, nullable=False):
    if key in row:
        value = row[key]
        if (value is None and nullable) or validator(value):
            return value
    raise CaptureError("invalid_projection")


def _optional_text(row, fields):
    return {field: _field(row, field, nullable=True) for field in fields}


def _indexed(payload, field, projector, validator=_key):
    indexed = {}
    for raw in _sequence(payload):
        record = _mapping(raw)
        key = _field(record, field, validator)
        if key in indexed:
            raise CaptureError("duplicate_registry_key")
        indexed[key] = projector(record)
    return indexed


def _entry(row):
    return {
        "native_integration_key": _field(row, "domain", valid_domain),
        "title": _field(row, "title"),
    }


def _device(row):
    parent = _field(row, "parent_device_id", _key, nullable=True)
    identifiers = []
    for pair in _sequence(row.get("identifiers")):
        if not isinstance(pair, list) or len(pair) != 2 or not all(_key(part) for part in pair):
            raise CaptureError("invalid_projection")
        identifiers.append(tuple(pair))
    if parent is not None and (row.get("manufacturer") is not None or row.get("model") is not None):
        raise CaptureError("invalid_child_device")
    return {
        "entry_key": _field(row, "config_entry_id", _key, nullable=True),
        "subentry_key": _field(row, "config_subentry_id", _key, nullable=True),
        "parent_device_key": parent,
        "native_area_id": _field(row, "area_id", _key, nullable=True),
        **_optional_text(row, ("name", "name_by_user", "disabled_by")),
        "manufacturer": _field(row, "manufacturer", nullable=True) if parent is None else None,
        "model": _field(row, "model", nullable=True) if parent is None else None,
        "is_child": int(parent is not None),
        "identifiers": tuple(sorted(set(identifiers))),
    }


def _check_children(devices):
    for key, row in devices.items():
        parent_key = row["parent_device_key"]
        if key == parent_key:
            raise CaptureError("invalid_child_device")
        if (parent := devices.get(parent_key)) is not None and (
            parent["is_child"]
            or row["entry_key"] != parent["entry_key"]
            or row["subentry_key"] != parent["subentry_key"]
        ):
            raise CaptureError("invalid_child_device")


def _entity(row):
    return {
        "entity_id": _field(row, "entity_id", valid_entity_id),
        "unique_id": _field(row, "unique_id", _key),
        "platform": _field(row, "platform", valid_domain),
        "entry_key": _field(row, "config_entry_id", _key, nullable=True),
        "device_key": _field(row, "device_id", _key, nullable=True),
        "native_area_id": _field(row, "area_id", _key, nullable=True),
        **_optional_text(row, ("original_name", "name", "disabled_by", "hidden_by")),
    }


def _entity_sources(payload):
    return {
        entity_id: _field(_mapping(source), "domain", valid_domain)
        for entity_id, source in _mapping(payload).items()
        if _checked_id(entity_id)
    }


def _checked_id(entity_id):
    if not valid_entity_id(entity_id):
        raise CaptureError("invalid_projection")
    return True


def _manifest(row):
    if "name" not in row:
        return {"name": row["domain"], "name_available": 0}
    return {"name": _field(row, "name", _key), "name_available": 1}


def _load_integrations(core, referenced):
    def manifests(**kwargs):
        return _indexed(core.read("manifest/list", **kwargs), "domain", _manifest, valid_domain)

    observed = manifests()
    for batch in batched(sorted(referenced - observed.keys()), BATCH_SIZE):
        returned = manifests(integrations=batch)
        if returned.keys() - set(batch):
            raise CaptureError("invalid_projection")
        observed.update(returned)
    return {
        key: observed.get(key, {"name": key, "name_available": 0})
        for key in observed.keys() | referenced
    }


def _detail(core, by_entity_id, entities, sources):
    lock_members = {}
    for batch in batched(sorted(by_entity_id.keys() | sources.keys()), BATCH_SIZE):
        details = _mapping(core.read("config/entity_registry/get_entries", entity_ids=batch))
        if details.keys() != set(batch):
            raise CaptureError("missing_registry_detail")
        for full_id in batch:
            registry_id = by_entity_id.get(full_id)
            detail = details[full_id]
            if registry_id is None:
                if detail is not None:
                    raise CaptureError("registry_listing_omission")
                continue
            if detail is None:
                raise CaptureError("missing_registry_detail")
            detail = _mapping(detail)
            row = entities[registry_id]
            if _field(detail, "id", _key) != registry_id or _entity(detail) != row:
                raise CaptureError("unstable_projection")
            row.update(_optional_text(detail, ("device_class", "original_device_class")))
            if full_id.startswith("lock.") and row["platform"] == "group" and (
                sources.get(full_id) == "group" and row["disabled_by"] is None
            ):
                capabilities = detail.get("capabilities")
                if capabilities is not None and "group_entities" in _mapping(capabilities):
                    lock_members[full_id] = member_ids(capabilities["group_entities"])
    return lock_members


def _groups(core, entities, by_entity_id, sources, lock_members):
    known = by_entity_id.keys() | sources.keys()
    projected = {}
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
        if not loaded_group:
            projected[full_id] = {
                "coverage": "unavailable", "provenance": "native_source_unavailable", "members": (),
            }
            continue
        if full_id in lock_members:
            projected[full_id] = {
                "coverage": "direct", "provenance": "registry_group_entities",
                "members": lock_members[full_id],
            }
            continue
        direct = core.group_members(full_id)
        if direct.members is not None:
            projected[full_id] = {
                "coverage": "direct", "provenance": direct.source, "members": direct.members,
            }
            continue
        members = ()
        if source == "group" and full_id.startswith("group.") and direct.source != "restored":
            result = _mapping(core.read(
                "extract_from_target", target={"entity_id": full_id},
                expand_group=True, primary_entities_only=False,
            ))
            expanded = member_ids(result.get("referenced_entities"))
            if expanded and full_id not in expanded and all(item in known for item in expanded):
                members = expanded
        projected[full_id] = {
            "coverage": "expanded" if members else "unavailable",
            "provenance": "extract_from_target" if members else direct.source,
            "members": members,
        }
    return projected


def collect_projection(core):
    entries = _indexed(core.read("config_entries/get"), "entry_id", _entry)
    devices = _indexed(core.read("config/device_registry/list"), "id", _device)
    _check_children(devices)
    entities = _indexed(core.read("config/entity_registry/list"), "id", _entity)
    by_entity_id = {row["entity_id"]: key for key, row in entities.items()}
    if len(by_entity_id) != len(entities):
        raise CaptureError("duplicate_entity_id")
    areas = _indexed(
        core.read("config/area_registry/list"), "area_id", lambda row: _field(row, "name")
    )
    sources = _entity_sources(core.read("entity/source"))
    core.begin_pass(sources)
    lock_members = _detail(core, by_entity_id, entities, sources)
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
