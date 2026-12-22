"""Synthetic catalogue and observation for cross-page Bulk Association checks."""

from ha_registry_fixture import TaggedRegistry, _entity
from hasset.assets import AssetCatalogue
from hasset.catalogue import Catalogue
from hasset.database import connect
from hasset.entities import EntityCatalogue
from hasset.ha_projection import collect_consistent
from hasset.ha_refresh import begin_refresh, publish_refresh
from hasset.ha_registers import edit_scope
from hasset.models import ModelCatalogue


def seed_bulk_page_fixture(path, *, staged=False, catalogue_details=False):
    catalogue = Catalogue(path)
    models = ModelCatalogue(path)
    assets = AssetCatalogue(path)
    manufacturer = catalogue.save_register("manufacturers", {
        "code": "maker", "display_name": "Synthetic manufacturer",
        "model_number_min": "1", "model_number_max": "1000",
    })
    owner = catalogue.save_register("device_classes", {"code": "sensor", "display_name": "Synthetic sensor"})
    models.save_mask(owner, [{"component_kind": kind}
                            for kind in ("device_class_code", "manufacturer_code", "model_number")])
    model = models.commit_preview(models.preview({
        "manufacturer_id": manufacturer, "device_class_id": owner, "model_number": "1",
        "display_name": "Synthetic model", "revision": None,
    }))
    assets.commit_format(assets.preview_format(owner, {"separator": "_", "minimum_width": 3, "revision": 0}))
    domain = catalogue.save_register("domains", {"code": "light", "display_name": "Synthetic light"})
    entities = EntityCatalogue(path)
    entities.commit(entities.preview({
        "kind": "definition", "model_id": model, "definition_id": None, "action": "create",
        "domain_id": domain, "suffix": "", "name": "Synthetic entity",
    }))
    registry = TaggedRegistry()
    registry_entities = registry.rows["config/entity_registry/list"]
    if catalogue_details:
        registry_entities.extend([
            dict(_entity("catalogue-main", "light.browser_main", "bridge", device="child", entry="bridge"),
                 original_name=None),
            dict(_entity("catalogue-extra", "light.browser_extra", "bridge", device="child", entry="bridge"),
                 original_name="Synthetic auxiliary output with a deliberately wrapped descriptive label"),
        ])
    if staged:
        entries = registry.rows["config_entries/get"]
        entries.append({"entry_id": "bridge_annex", "domain": "bridge", "title": "Annex bridge"})
        devices = registry.rows["config/device_registry/list"]
        for native_key, entry in (("duplicate_main", "bridge"), ("duplicate_annex", "bridge_annex")):
            devices.append(dict(devices[0], id=native_key, config_entry_id=entry, name="Duplicate Device",
                                identifiers=[["bridge", native_key]]))
        registry_entities.append(_entity("domain_mismatch", "switch.domain_mismatch", "lights", entry="lighting"))
    for index in range(1, 105):
        asset = assets.commit_preview(assets.preview({
            "event": "created", "model_id": model, "sequence": str(index),
        }))
        if index < 104:
            identifier = "light." + assets.get(asset)["generated_identifier"]
            registry_entities.append(_entity(
                f"bulk-{index}", identifier, "lights", device={1: "child", 2: "parent"}.get(index), entry="lighting",
            ))
    registry_entities.append(_entity("bulk-manual", "light.manual_browser", "lights",
                                     device="child" if staged else None, entry="lighting"))
    attempt = begin_refresh(path)
    if not publish_refresh(attempt, collect_consistent(registry), registry.version, path):
        raise RuntimeError("Could not publish the synthetic Bulk Association observation.")
    with connect(path) as db:
        integrations = [tuple(row) for row in db.execute(
            """SELECT i.id,s.revision FROM ha_integrations i JOIN ha_integration_scope s ON s.id=i.id
               WHERE i.native_key IN ('lights','bridge')"""
        )]
        blocked = tuple(db.execute(
            """SELECT e.id,f.revision FROM ha_entities e JOIN ha_entity_exclusions f ON f.id=e.id
               WHERE e.native_key='bulk-4'"""
        ).fetchone())
    edit_scope("integrations", integrations, 1, path)
    edit_scope("entities", [blocked], 1, path)
