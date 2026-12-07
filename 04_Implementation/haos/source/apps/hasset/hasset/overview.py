"""Read the Overview projections in a single local database snapshot."""

from .assets import AssetCatalogue
from .database import read_snapshot
from .entities import EntityCatalogue
from .groups import GroupCatalogue
from .ha_registers import present_scope_counts
from .models import ModelCatalogue
from .reconciliation import findings_view


def overview(path):
    with read_snapshot(path) as db:
        catalogue = (
            ("Models", "model_index", ModelCatalogue(path).list_models({}, db=db, count_only=True)),
            ("Physical Assets", "asset_index", AssetCatalogue(path).list_assets({}, db=db, count_only=True)),
            ("Groups", "group_index", GroupCatalogue(path).list_groups({}, db=db, count_only=True)),
            ("Expected Entities", "entity_index", EntityCatalogue(path).list_entities({}, db=db, count_only=True)),
        )
        observed = [
            (kind, *present_scope_counts(db, kind))
            for kind in ("integrations", "devices", "entities")
        ]
        findings = findings_view({"status": "all"}, path, db=db)
    return {"catalogue": catalogue, "observed": observed, "findings": findings["counts"], "capture": findings["capture"]}
