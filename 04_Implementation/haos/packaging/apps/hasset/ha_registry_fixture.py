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
        return ReportedRegistry() if count == 1 else FailedCore()

    return factory


class FailedCore(TaggedRegistry):
    @contextmanager
    def session(self):
        raise CaptureError("timeout")
        yield self


ZHA_GROUP = "light.zha"
HUE_ROOM = "light.room"
HUE_ZONE = "light.zone"


class ReportedRegistry(TaggedRegistry):
    def __init__(self, version="2026.12.0"):
        super().__init__(version)
        self.state = {}
        self.capabilities = {}
        self.translation = {}
        for producer in ("hue", "zha"):
            self.rows["config_entries/get"].append({
                "entry_id": producer + "-entry", "domain": producer, "title": producer.upper(),
            })
            self.rows["config/device_registry/list"].append({
                "id": f"synthetic-{producer}-hub", "config_entry_id": f"{producer}-entry",
                "config_subentry_id": None, "parent_device_id": None, "via_device_id": None,
                "area_id": None, "name": f"Synthetic {producer} hub", "name_by_user": None, "disabled_by": None,
                "manufacturer": "Synthetic manufacturer", "model": "Bridge" if producer == "hue" else "Coordinator",
                "entry_type": None, "identifiers": [[producer, f"{producer}-hub"]],
            })
        for model in ("Room", "Zone"):
            identifier = f"light.{model.lower()}"
            self.add_group(identifier, "hue", model, f"hue-{model.lower()}")
            self.translation[identifier] = "hue_grouped_light"
            self.state[identifier] = self.reply(identifier, entity_id=["light.example", "light.example"],
                                                is_hue_group=True, hue_type=model.lower(), friendly_name="Shared name")
        for domain in ("light", "switch", "fan"):
            identifier = f"{domain}.zha"
            entity = self.add_group(identifier, "zha", "Group", "zha-entry_group_0x00ab")
            entity["unique_id"] = f"{domain}_zha_group_0x00ab"
            self.capabilities[identifier] = {"group_entities": []}
            self.state[identifier] = self.reply(identifier, group_entities=[], friendly_name="Group service name")

    def registry(self, identifier):
        return next(row for row in self.rows["config/entity_registry/list"] if row["entity_id"] == identifier)

    def add_group(self, identifier, producer, model, device_identifier):
        entry = producer + "-entry"
        device = f"synthetic-{device_identifier}"
        if not any(row["id"] == device for row in self.rows["config/device_registry/list"]):
            self.rows["config/device_registry/list"].append({
                "id": device, "config_entry_id": entry, "config_subentry_id": None, "parent_device_id": None,
                "via_device_id": f"synthetic-{producer}-hub",
                "area_id": None, "name": "Synthetic service", "name_by_user": None, "disabled_by": None,
                "manufacturer": "Zigbee" if producer == "zha" else "Hue fixture", "model": model,
                "entry_type": "service", "identifiers": [[producer, device_identifier]],
            })
        row = _entity(identifier, identifier, producer, device=device, entry=entry)
        row["original_name"] = None
        self.rows["config/entity_registry/list"].append(row)
        self.rows["entity/source"][identifier] = {"domain": producer}
        return row

    @staticmethod
    def reply(identifier, **attrs):
        return {
            "entity_id": identifier, "state": "operational-value",
            "attributes": {**attrs, "unrelated": "unprojected-private-field"},
        }

    def read(self, command, **params):
        result = super().read(command, **params)
        if command == "config/entity_registry/get_entries":
            for identifier, record in result.items():
                if record is not None and identifier in self.capabilities:
                    record["capabilities"] = deepcopy(self.capabilities[identifier])
                if record is not None and identifier in self.translation:
                    record["translation_key"] = self.translation[identifier]
        return result

    def begin_pass(self, sources):
        super().begin_pass(sources)
        self.reported = {}

    def permit_reported_groups(self, candidates):
        self.reported = candidates

    def group_members(self, identifier):
        if identifier not in self.reported:
            return super().group_members(identifier)
        self.gets.append(identifier)
        if self.state[identifier] is None:
            return GroupEvidence(None, "state_not_found")
        from hasset.ha_client import _reported_metadata

        return _reported_metadata(identifier, self.state[identifier], self.reported[identifier])
