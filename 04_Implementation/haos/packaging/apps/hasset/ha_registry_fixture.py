"""Synthetic registry replies drawn from the Core 2026.11/12 contract."""

from contextlib import contextmanager
from copy import deepcopy

from hasset.ha_client import CaptureError, GroupEvidence


def _entity(native, full_id, source, *, device=None, entry=None, disabled=None):
    return {
        "id": native, "entity_id": full_id, "unique_id": native + "-unique", "platform": source,
        "device_id": device, "config_entry_id": entry, "area_id": None,
        "name": None, "original_name": full_id, "disabled_by": disabled, "hidden_by": None,
        "options": {"sensitive": "discard this synthetic field"},
    }


class TaggedRegistry:
    def __init__(self, version="2026.12.0"):
        self.version = version
        self.rows = {
            "config_entries/get": [
                {"entry_id": "lighting", "domain": "lights", "title": "Lighting", "ignored": "discard"},
                {"entry_id": "bridge", "domain": "bridge", "title": "Bridge"},
            ],
            "config/device_registry/list": [
                {"id": "parent", "config_entry_id": "bridge", "config_subentry_id": None,
                 "parent_device_id": None, "name": "Parent", "name_by_user": None, "disabled_by": None,
                 "manufacturer": None, "model": None, "area_id": "landing", "identifiers": [["bridge", "p"]]},
                {"id": "child", "config_entry_id": "bridge", "config_subentry_id": None,
                 "parent_device_id": "parent", "name": None, "name_by_user": "Child",
                 "disabled_by": None, "area_id": None, "identifiers": [["bridge", "c"]]},
            ],
            "config/entity_registry/list": [
                _entity("e1", "light.example", "lights", device="child", entry="lighting"),
                _entity("e2", "light.disabled", "lights", disabled="user"),
                _entity("e3", "lock.group_lock", "group"),
                _entity("e4", "group.house", "group"),
            ],
            "config/area_registry/list": [{"area_id": "landing", "name": "Landing"}],
            "entity/source": {
                "light.example": {"domain": "lights"},
                "light.source_only": {"domain": "lights"},
                "lock.group_lock": {"domain": "group"},
                "group.house": {"domain": "group"},
                "group.expanded": {"domain": "group"},
                "light.expanded": {"domain": "group"},
                "group.unknown": {"domain": "other"},
            },
        }
        self.rest = {
            "group.house": GroupEvidence(("group.expanded", "light.unknown"), "state_entity_id"),
            "group.expanded": GroupEvidence(None, "state_not_found"),
            "light.expanded": GroupEvidence(None, "state_members_unavailable"),
        }
        self.expansion = {
            "group.expanded": ["light.example"],
            "light.expanded": ["light.example", "light.unresolved"],
        }
        self.gets = []

    @contextmanager
    def session(self):
        yield self

    def read(self, command, **params):
        if command in self.rows:
            return deepcopy(self.rows[command])
        if command == "manifest/list":
            domains = params.get("integrations", ("lights", "bridge", "group"))
            return [{"domain": key, "name": key.title()} for key in domains if key != "other"]
        if command == "config/entity_registry/get_entries":
            registry = {row["entity_id"]: row for row in self.rows["config/entity_registry/list"]}
            return {
                key: dict(registry[key], device_class=None, original_device_class=None,
                          capabilities={"group_entities": []} if key == "lock.group_lock" else None)
                if key in registry else None
                for key in params["entity_ids"]
            }
        if command == "extract_from_target":
            return {"referenced_entities": self.expansion.get(params["target"]["entity_id"], [])}
        raise AssertionError(command)

    def begin_pass(self, sources):
        self.sources = sources

    def group_members(self, identifier):
        assert self.sources[identifier] == "group"
        self.gets.append(identifier)
        return self.rest[identifier]


def homekit_registry(version):
    """Include the bridge identifier shape emitted by both supported Core tags."""
    core = TaggedRegistry(version)
    core.rows["config_entries/get"].append({
        "entry_id": "synthetic-homekit-entry", "domain": "homekit", "title": "Synthetic HomeKit Bridge",
    })
    devices = core.rows["config/device_registry/list"]
    legacy = ["homekit", "synthetic-homekit-entry", "synthetic-bridge-serial"]
    devices.append(dict(
        devices[0], id="synthetic-homekit-device", config_entry_id="synthetic-homekit-entry",
        name="Synthetic HomeKit Bridge", identifiers=[legacy, ["bridge", "synthetic-pair"], legacy.copy()],
    ))
    return core


def browser_core_factory():
    count = 0

    def factory():
        nonlocal count
        count += 1
        return TaggedRegistry() if count == 1 else FailedCore()

    return factory


class FailedCore(TaggedRegistry):
    @contextmanager
    def session(self):
        raise CaptureError("timeout")
        yield self
