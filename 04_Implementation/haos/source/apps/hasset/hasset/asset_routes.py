"""Ingress views for the Physical Assets register and sequence suffix editor."""

from flask import abort, render_template, request, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .assets import AssetCatalogue, DETAIL_FIELDS
from .catalogue import ValidationError
from .ha_catalogue_impact import catalogue_result
from .ha_registers import catalogue_links
from .ha_registration import commit_registration, pair_preview, registration_source, repreview_pair

ASSET_ACTIONS = {
    "edit": "Edit descriptive details",
    "model_reassigned": "Reassign model",
    "sequence_amended": "Amend sequence",
    "retire": "Retire asset",
    "reactivated": "Reactivate asset",
    "delete": "Delete asset",
}


def register_asset_routes(app, path, page_context, completed, bind_preview, load_confirmation):
    assets = AssetCatalogue(path)
    signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-asset-preview-v1")

    def screen(title, *, code=200, **context):
        return render_template(
            "assets.html", **page_context(title, active=context.pop("active", "assets"), **context),
        ), code

    def get_asset(asset_id):
        asset = assets.get(asset_id)
        if asset is None:
            abort(404)
        return asset

    @app.get("/assets")
    def asset_index():
        filters = request.args.to_dict()
        error = None
        try:
            rows, page, pages = assets.list_assets(filters)
        except ValidationError as exc:
            rows, page, pages, error = [], 1, 1, exc
        filters.pop("page", None)
        return screen("Physical Assets", view="index", rows=rows, page=page, pages=pages,
                      filters=filters, options=assets.options(), error=error, code=400 if error else 200)

    @app.get("/assets/<asset_id>")
    def asset_detail(asset_id):
        asset = get_asset(asset_id)
        links = catalogue_links(path, "asset", asset_id, asset["status"])
        return screen(asset["generated_identifier"], view="detail", asset=asset, links=links, actions=ASSET_ACTIONS)

    def editor(action, asset=None, values=None, error=None, code=200, suggest=False):
        title = ASSET_ACTIONS.get(action, "Add physical asset")
        values = values if values is not None else (asset or {})
        suggested = None
        if suggest and values.get("model_id"):
            suggested = assets.suggestion(values["model_id"])
        observation = registration_source(path, "devices", values.get("observation_id"))
        return screen(title, view="editor", code=code, action=action, asset=asset,
                      observation=observation,
                      values=values, options=assets.options(), fields=DETAIL_FIELDS,
                      error=error, show_suggestion=suggest, suggestion=suggested)

    @app.get("/assets/new")
    def asset_new():
        return editor("created", values={"observation_id": request.args.get("observation_id")})

    @app.get("/assets/<asset_id>/action/<action>")
    def asset_action(asset_id, action):
        asset = get_asset(asset_id)
        if action not in ASSET_ACTIONS:
            abort(404)
        if action != "delete" and (asset["status"] == "retired") != (action == "reactivated"):
            abort(409, description="Choose an action available for the asset’s current status.")
        values = dict(asset)
        if action == "model_reassigned":
            values.update(model_id="", sequence="")
        if action == "sequence_amended":
            values["sequence"] = ""
        return editor(action, asset, values, suggest=action == "sequence_amended")

    def review(preview, *, error=None, format_change=False):
        command = preview["command"]
        token = signer.dumps(bind_preview(preview))
        if format_change:
            back = url_for("asset_suffix", owner=command["device_class_id"])
        elif command["asset_id"]:
            action = {"retired": "retire", "deleted": "delete"}.get(command["event"], command["event"])
            back = url_for("asset_action", asset_id=command["asset_id"], action=action)
        else:
            back = url_for("asset_new", observation_id=preview.get("pair", {}).get("observation_id"))
        return screen("Confirm asset sequence suffix" if format_change else "Confirm asset change",
                      view="preview", active="settings" if format_change else "assets",
                      code=409 if error else 200, preview=preview, token=token, back=back,
                      command=command, error=error, format_change=format_change)

    @app.post("/assets/preview")
    def asset_preview():
        values = request.form.to_dict()
        asset_id = values.get("asset_id") or None
        asset = get_asset(asset_id) if asset_id else None
        if values.get("intent") == "suggest":
            if values.get("event") == "sequence_amended" and asset:
                values["model_id"] = asset["model_id"]
            return editor(values.get("event"), asset, values, suggest=True)
        try:
            preview = assets.preview(values, asset_id)
            pair_preview(path, preview, "asset", values.get("observation_id"))
        except ValidationError as error:
            return editor(values.get("event"), asset, values, error, 400)
        return review(preview)

    @app.post("/assets/<asset_id>/save")
    def asset_save(asset_id):
        action = request.form.get("action")
        if action not in ("edit", "retire", "delete"):
            abort(400)
        asset = get_asset(asset_id)
        try:
            if action in ("retire", "delete"):
                event = {"retire": "retired", "delete": "deleted"}[action]
                preview = assets.preview(dict(request.form, event=event), asset_id)
                if preview["entity_plan"]["changes"]:
                    return review(preview)
            assets.apply(asset_id, request.form)
        except ValidationError as error:
            return editor(action, asset, request.form, error, 409)
        if action == "delete":
            return completed("asset_index", "Asset deleted. Its allocation remains reserved.")
        return completed("asset_detail", "Asset retired." if action == "retire" else "Asset saved.",
                         asset_id=asset_id)

    def suffix_form(owner, values=None, error=None, code=200):
        device_class, existing = assets.format(owner)
        if device_class is None:
            abort(404)
        if values is None:
            values = dict(existing) if existing else {"revision": 0, "minimum_width": 1}
        return screen("Asset sequence suffix", view="suffix", active="settings", code=code,
                      owner=device_class, existing=existing, values=values, error=error)

    @app.get("/settings/device_classes/<owner>/asset-suffix")
    def asset_suffix(owner):
        return suffix_form(owner)

    @app.post("/settings/device_classes/<owner>/asset-suffix")
    def asset_suffix_preview(owner):
        try:
            preview = assets.preview_format(owner, request.form)
        except ValidationError as error:
            return suffix_form(owner, request.form, error, 400)
        return review(preview, format_change=True)

    @app.post("/assets/confirm")
    def asset_confirm():
        try:
            preview, expired = load_confirmation(signer)
        except BadSignature:
            return screen("Review the change again", view="invalid", code=409,
                          error=ValidationError("The preview has expired or belongs to another session."))
        command = preview["command"]
        format_change = "device_class_id" in command
        try:
            if expired:
                raise ValidationError("The preview expired. Review the recalculated change before confirming.")
            if format_change:
                assets.commit_format(preview)
                return completed("asset_suffix", catalogue_result("Asset sequence suffix saved.", preview.get("observation_evidence")),
                                 owner=command["device_class_id"])
            asset_id = commit_registration(path, preview, assets.commit_preview)
            if command["event"] == "deleted":
                return completed("asset_index", "Asset deleted. Its allocation and audit remain.")
            return completed("asset_detail", catalogue_result("Asset saved.", preview.get("observation_evidence")), asset_id=asset_id)
        except ValidationError as error:
            if format_change:
                owner = command["device_class_id"]
                try:
                    refreshed = assets.preview_format(owner, command)
                except ValidationError:
                    return suffix_form(owner, command, error, 409)
                return review(refreshed, error=error, format_change=True)
            asset_id = command["asset_id"]
            try:
                refreshed = assets.preview(command, asset_id, new_id=command["new_id"])
                repreview_pair(path, preview, refreshed)
            except ValidationError:
                asset = assets.get(asset_id) if asset_id else None
                if asset_id and not asset:
                    return screen("Asset unavailable", view="invalid", error=error, code=409)
                action = {"retired": "retire", "deleted": "delete"}.get(command["event"], command["event"])
                return editor(action, asset, dict(command, observation_id=preview.get("pair", {}).get("observation_id")), error, 409)
            return review(refreshed, error=error)
