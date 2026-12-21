"""Register URLs are reconstructed from allowed endpoints and bounded parameters."""

import re

from flask import current_app, g, request, url_for
from itsdangerous import BadData, URLSafeSerializer


_REGISTER_PATHS = {
    "model_index": (), "asset_index": (), "group_index": (), "entity_index": (),
    "reconciliation_index": (), "ha_register": ("kind",), "register": ("name",), "staged_assets": (),
}
_ARGUMENTS = {
    "q", "sort", "direction", "page", "status", "scope", "preset", "category", "classification",
    "field", "manufacturer_id", "device_class_id", "model_number_exact", "model_number_min",
    "model_number_max", "model_id", "asset_id", "group_class_id", "controller_id", "domain_id",
    "source_type", "domain", "integration", "integration_id", "area", "association", "disabled", "hidden", "unresolved",
    "expected_kind", "expected_id", "observed_id",
}
_RECORD_PATHS = {
    "model_new", "model_detail", "model_edit", "model_preview", "model_confirm", "model_delete",
    "asset_new", "asset_detail", "asset_action", "asset_preview", "asset_save", "asset_confirm",
    "group_detail", "group_editor", "group_membership", "group_confirm",
    "entity_detail", "entity_definition", "entity_confirm",
    "ha_detail", "ha_association_preview", "ha_association_confirm", "ha_scope_preview", "ha_scope_confirm",
    "reference_detail", "reference_editor", "save_register", "delete_register", "confirm_reference",
    "reconciliation_preview", "reconciliation_confirm", "attributes", "choices", "model_mask", "asset_suffix",
}
_CATALOGUE_FILTERS = {"model_id", "device_class_id", "manufacturer_id"}
_CATALOGUE_PATHS = {"staged_assets", "staged_asset", "staged_workspace", "staged_confirm",
                    "catalogue_active_intent", "catalogue_active_intent_confirm", "active_remove_association",
                    "asset_entity_review", "catalogue_record_integrations"}
_DYNAMIC_FILTER = re.compile(r"filter_[0-9a-f-]{36}_(?:exact|min|max)")
_HA_KINDS = ("integrations", "devices", "entities")


def _filters(args):
    return {
        key: value
        for key, value in args.items()
        if isinstance(value, str) and len(value) <= 255
        and (key in _ARGUMENTS or _DYNAMIC_FILTER.fullmatch(key))
    }


def configure_register_ui(app, reference_names):
    signer = URLSafeSerializer(app.secret_key, salt="hasset-register-context-v1")

    def register_route(endpoint, values):
        paths = _REGISTER_PATHS.get(endpoint)
        if paths is None:
            return None
        if endpoint == "ha_register" and values.get("kind") not in _HA_KINDS:
            return None
        if endpoint == "register" and values.get("name") not in reference_names:
            return None
        return {key: values[key] for key in paths}

    def source_context():
        if "hasset_register_context" not in g:
            g.hasset_register_context = read_context()
        return g.hasset_register_context

    def read_context():
        token = request.args.get("return_context", "")
        if token and len(token) <= 4096:
            try:
                endpoint, path, query = signer.loads(token)
                if register_route(endpoint, path) is not None and isinstance(query, dict):
                    return token, endpoint, path, _filters(query)
            except (BadData, TypeError, ValueError, AttributeError):
                pass
        path = register_route(request.endpoint, request.view_args or {})
        if path is not None and request.method == "GET":
            query = _filters(request.args)
            if request.endpoint == "staged_assets":
                query = {key: value for key, value in query.items() if key in _CATALOGUE_FILTERS}
            if query:
                token = signer.dumps((request.endpoint, path, query))
                if len(token) <= 4096:
                    return token, request.endpoint, path, query
        return "", None, {}, {}

    def record_url(endpoint, **values):
        token, origin, path, query = source_context()
        if token and (endpoint in _RECORD_PATHS or origin == "staged_assets" and endpoint in _CATALOGUE_PATHS):
            values.setdefault("return_context", token)
        elif token and endpoint == origin and all(values.get(key) == value for key, value in path.items()):
            overrides = {key: value for key, value in values.items() if key not in path}
            if set(overrides) <= _ARGUMENTS:
                merged = query | overrides
                return url_for(endpoint, **path, **{key: value for key, value in merged.items() if value is not None})
        return url_for(endpoint, **values)

    def catalogue_filters():
        _, origin, _, query = source_context()
        if origin == "staged_assets":
            return query
        return {}

    def register_query(clear=False, **changes):
        path = register_route(request.endpoint, request.view_args or {})
        if path is None:
            return url_for("page")
        query = _filters(request.args)
        if clear:
            query = {key: value for key, value in query.items() if key in ("q", "expected_kind", "expected_id", "observed_id")}
        query.update(changes)
        return url_for(request.endpoint, **path, **{key: value for key, value in query.items() if value is not None})

    @app.context_processor
    def register_actions():
        return {"url_for": record_url, "register_query": register_query, "return_context": source_context()[0]}

    app.extensions['hasset_record_url'] = record_url
    return record_url, catalogue_filters



def contextual_url_for(endpoint, **values):
    make_url = current_app.extensions.get("hasset_record_url", url_for)
    return make_url(endpoint, **values)
