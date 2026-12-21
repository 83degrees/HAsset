"""Ingress UI for Model definition review and read-only Expected Entities."""

from .register_ui import contextual_url_for as url_for

from .database import read_snapshot

from flask import abort, render_template, request
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .catalogue import Catalogue, ValidationError
from .ha_catalogue_impact import catalogue_result, identifier_evidence_for_record
from .ha_registers import catalogue_links
from .ha_registration import commit_registration, pair_preview, registration_source, repreview_pair
from .entities import EntityCatalogue
from .models import ModelCatalogue

_ACTIONS = {"create": "Add", "edit": "Edit", "retire": "Retire", "restore": "Restore"}


def register_entity_routes(app, path, page_context, completed, bind_preview, load_confirmation, render_register):
    catalogue = EntityCatalogue(path)
    models = ModelCatalogue(path)
    domains = Catalogue(path)
    signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-expected-entities-v1")

    def screen(title, view, *, active="entities", code=200, **context):
        return render_template(
            "entities.html", **page_context(title, active=active, view=view, **context),
        ), code

    @app.get("/entities")
    def entity_index():
        filters = request.args.to_dict()
        filters.setdefault("status", "active")
        try:
            with read_snapshot(path) as db:
                rows, page, pages, filtered_count = catalogue.list_entities(filters, db=db, with_count=True)
                base_count = catalogue.list_entities({"status": "all"}, db=db, count_only=True)
        except ValidationError as error:
            return screen("Expected Entities", "index", filtered_count=0, base_count=0, filters=filters, rows=[], page=1,
                          pages=1, options=catalogue.options(), error=error, code=400)
        filters.pop("page", None)
        return screen("Expected Entities", "index", filtered_count=filtered_count, base_count=base_count, filters=filters, rows=rows, page=page,
                      pages=pages, options=catalogue.options())

    @app.get("/entities/<entity_id>")
    def entity_detail(entity_id):
        row = catalogue.get(entity_id)
        if row is None:
            abort(404)
        links = catalogue_links(path, "entity", entity_id, row["status"], row["expected_entity_id"])
        evidence = identifier_evidence_for_record(path, "asset", entity_id, row["expected_entity_id"])
        return screen(row["expected_entity_id"], "detail", entity=row, links=links, evidence=evidence)

    def editor(model_id, action, definition_id=None, *, values=None, error=None):
        model, _, _ = models.get(model_id)
        if not model or action not in _ACTIONS or (action == "create") != (definition_id is None):
            abort(404)
        definition = next((row for row in catalogue.definitions(model_id) if row["id"] == definition_id), None)
        if definition_id and not definition:
            abort(404)
        if definition and (definition["status"] == "retired") != (action == "restore"):
            if error is None:
                abort(409, description="Choose an action available for the definition’s current status.")
        source = values if values is not None else request.args
        observation = registration_source(path, "entities", source.get("observation_id"))
        return screen(f"{_ACTIONS[action]} Expected Entity Definition", "editor", active="models",
                      observation=observation, pairing_asset=source.get("pairing_asset"),
                      code=409 if error else 200, model=model, definition=definition, action=action,
                      values=values if values is not None else dict(definition or {}),
                      domains=domains.list_register("domains"), error=error)

    @app.route("/models/<model_id>/entity-definitions/new", defaults={"definition_id": None, "action": "create"}, methods=["GET", "POST"])
    @app.route("/models/<model_id>/entity-definitions/<definition_id>/<action>", methods=["GET", "POST"])
    def entity_definition(model_id, definition_id, action):
        if request.method == "GET":
            return editor(model_id, action, definition_id)
        values = request.form.to_dict()
        command = dict(values, kind="definition", model_id=model_id, definition_id=definition_id,
                       action=action)
        try:
            if values.get("observation_id"):
                preview = pair_preview(path, catalogue.preview(command), "entity", values["observation_id"],
                                       asset_id=values.get("pairing_asset"))
            else:
                preview = catalogue.save_definition(command)
        except ValidationError as error:
            return editor(model_id, action, definition_id, values=values, error=error)
        if preview is not None:
            return review(preview)
        return completed("model_detail", "Expected Entity Definition saved.", model_id=model_id, tab="entities")

    def review(preview, *, error=None):
        command = preview["command"]
        if command["kind"] == "domain":
            back = url_for("register", name="domains", edit=command["domain_id"])
            active, label = "settings", "Confirm Domain code change"
        else:
            back = url_for("entity_definition", model_id=command["model_id"],
                           definition_id=command["definition_id"], action=command["action"],
                           observation_id=preview.get("pair", {}).get("observation_id"),
                           pairing_asset=preview.get("pair", {}).get("asset_id"))
            active = "models"
            label = f"Confirm {_ACTIONS[command['action']].lower()} for Expected Entity Definition"
        return screen(label, "preview", active=active, code=409 if error else 200,
                      preview=preview, command=command, back=back, error=error,
                      token=signer.dumps(bind_preview(preview)))

    @app.post("/entity-impact/confirm")
    def entity_confirm():
        try:
            preview, expired = load_confirmation(signer)
        except BadSignature:
            return screen("Review the change again", "invalid", active="models", code=409,
                          error=ValidationError("The preview expired or belongs to another session."))
        command = preview["command"]
        try:
            if expired:
                raise ValidationError("The preview expired. Review the recalculated change.")
            commit_registration(path, preview, catalogue.commit)
        except ValidationError as error:
            try:
                refreshed = catalogue.preview(command)
                repreview_pair(path, preview, refreshed)
            except ValidationError:
                if command["kind"] == "definition":
                    return editor(command["model_id"], command["action"], command["definition_id"],
                                  values=dict(command, observation_id=preview.get("pair", {}).get("observation_id"),
                                              pairing_asset=preview.get("pair", {}).get("asset_id")), error=error)
                if domains.get("domains", command["domain_id"]):
                    return render_register("domains", error=error, values=command["values"],
                                           status=409, edit_id=command["domain_id"])
                return screen("Review the Domain change again", "invalid", active="settings", code=409,
                              error=error, back=url_for("register", name="domains"))
            if refreshed["entity_plan"] is None:
                return editor(command["model_id"], command["action"], command["definition_id"],
                              values=command, error=error)
            return review(refreshed, error=error)
        if command["kind"] == "domain":
            return completed("register", catalogue_result("Domain saved.", preview.get("observation_evidence")), name="domains", edit=command["domain_id"])
        return completed("model_detail", catalogue_result("Expected Entity Definition saved.", preview.get("observation_evidence")), model_id=command["model_id"], tab="entities")

    def preview_domain(domain_id, values):
        preview = catalogue.preview({"kind": "domain", "domain_id": domain_id, "values": values})
        if preview["entity_plan"]["definitions"] or preview["entity_plan"]["groups"]["changes"]:
            return review(preview)
        return None

    return catalogue, preview_domain
