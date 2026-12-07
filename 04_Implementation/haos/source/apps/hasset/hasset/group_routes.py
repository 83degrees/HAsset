"""Authenticated register, Group and membership Ingress routes."""

from .register_ui import contextual_url_for as url_for

from .database import read_snapshot

from flask import abort, render_template, request
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .catalogue import REGISTER_LABELS, ValidationError
from .ha_catalogue_impact import catalogue_result, identifier_evidence_for_record
from .ha_registers import catalogue_links
from .ha_registration import commit_registration, pair_preview, registration_source, repreview_pair
from .groups import GroupCatalogue

_ACTIONS = {"create": "Add", "edit": "Edit", "retire": "Retire",
            "reactivate": "Reactivate", "delete": "Delete"}


def register_group_routes(app, path, page_context, completed, bind_preview, load_confirmation, render_register):
    groups = GroupCatalogue(path)
    signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-groups-v1")

    def screen(title, view, *, code=200, active="groups", **context):
        return render_template("groups.html", **page_context(title, active=active, view=view, **context)), code

    @app.get("/groups")
    def group_index():
        filters = {key: request.args[key] for key in (
            "status", "q", "sort", "direction", "page", "group_class_id", "controller_id", "domain_id",
        ) if key in request.args}
        filters.setdefault("status", "active")
        try:
            with read_snapshot(path) as db:
                rows, page, pages, filtered_count = groups.list_groups(filters, db=db, with_count=True)
                base_count = groups.list_groups({"status": "all"}, db=db, count_only=True)
            error = None
        except ValidationError as problem:
            filtered_count, base_count = 0, 0
            rows, page, pages, error = [], 1, 1, problem
        filters.pop("page", None)
        return screen("Groups", "index", rows=rows, page=page, pages=pages, filtered_count=filtered_count, base_count=base_count, filters=filters,
                      options=groups.options(), error=error, code=400 if error else 200)

    @app.get("/groups/<group_id>")
    def group_detail(group_id):
        group = groups.get(group_id)
        if group is None:
            abort(404)
        links = catalogue_links(path, "group", group_id, group["status"], group["expected_entity_id"])
        evidence = identifier_evidence_for_record(path, "group", group_id, group["expected_entity_id"])
        return screen(group["group_identifier"], "detail", group=group, links=links, evidence=evidence)

    def editor(group_id, action, *, values=None, error=None):
        group = groups.get(group_id) if group_id else None
        if group_id and group is None:
            if error:
                return screen("Group no longer available", "invalid", error=error, code=409)
            abort(404)
        if not error and group and (
            (action == "reactivate" and group["status"] != "retired") or
            (action in ("edit", "retire") and group["status"] != "active")
        ):
            abort(409, description="Choose an action available for the Group’s current status.")
        observation_id = (values or request.args).get("observation_id")
        observation = registration_source(path, "entities", observation_id)
        return screen(f"{_ACTIONS[action]} Group", "editor", group=group, action=action,
                      observation=observation,
                      options=groups.options(), values=values if values is not None else group or {},
                      error=error, code=409 if error else 200)

    @app.route("/groups/new", defaults={"group_id": None, "action": "create"}, methods=["GET", "POST"])
    @app.route("/groups/<group_id>/<action>", methods=["GET", "POST"])
    def group_editor(group_id, action):
        if action not in _ACTIONS or (action == "create") != (group_id is None):
            abort(404)
        if request.method == "GET":
            return editor(group_id, action)
        values = request.form.to_dict()
        try:
            command = dict(values, group_id=group_id, action=action)
            if values.get("observation_id"):
                preview = pair_preview(path, groups.preview(command), "group", values["observation_id"])
            else:
                preview = groups.save_group(command)
        except ValidationError as error:
            return editor(group_id, action, values=values, error=error)
        if preview is None:
            return completed("group_detail", "Group saved.", group_id=group_id)
        return review(preview)

    def membership_editor(group_id, *, selected=None, revision=None, error=None):
        group = groups.get(group_id)
        if group is None:
            if error:
                return screen("Group no longer available", "invalid", error=error, code=409)
            abort(404)
        if group["status"] != "active":
            return screen(group["group_identifier"], "detail", group=group, code=409,
                          error=error or "Reactivate this Group before editing its memberships.")
        if selected is None:
            selected = {
                f"{row['member_type']}:{row['asset_entity_id'] or row['member_group_id']}"
                for row in group["members"]
            }
        choices = groups.choices(group_id)
        source = request.form if request.endpoint == "group_membership" and request.method == "POST" else request.args
        filters = {key: source[key] for key in ("q", "status", "asset_id") if key in source}
        q = filters.get("q", "").strip().casefold()
        status = filters.get("status", "all")
        asset_id = filters.get("asset_id", "")
        assets = {row["asset_id"]: row["asset_identifier"] for row in choices if row["asset_id"]}
        visible = [
            row for row in choices if (status == "all" or row["status"] == status)
            and (not asset_id or row["member_type"] == "group" or row["asset_id"] == asset_id)
            and q in " ".join((row["identifier"], row["name"], row["asset_identifier"] or "")).casefold()
        ]
        selected = set(selected)
        visible_keys = {row["key"] for row in visible}
        outside_keys = selected - visible_keys
        outside = [row for row in choices if row["key"] in outside_keys]
        unavailable = sorted(selected - {row["key"] for row in choices})
        return screen("Edit direct members", "membership", group=group, choices=visible, selected=selected,
                      outside=outside, unavailable=unavailable,
                      revision=group["revision"] if revision is None else revision, assets=assets, filters=filters,
                      error=error, code=409 if error else 200)

    @app.route("/groups/<group_id>/membership", methods=["GET", "POST"])
    def group_membership(group_id):
        if request.method == "GET":
            return membership_editor(group_id)
        selected = request.form.getlist("members")
        revision = request.form.get("revision", "")
        if request.form.get("operation") == "filter":
            return membership_editor(group_id, selected=selected, revision=revision)
        try:
            preview = groups.preview(dict(kind="membership", group_id=group_id, revision=revision,
                                          members=selected))
        except ValidationError as error:
            return membership_editor(group_id, selected=selected, revision=revision, error=error)
        return review(preview)

    def review(preview, *, error=None):
        command = preview["command"]
        active = "groups"
        if command["kind"] == "membership":
            back = url_for("group_membership", group_id=command["group_id"])
            title = "Confirm direct memberships"
        elif command["kind"] == "reference":
            active = "settings"
            back = url_for("register", name=command["table"], edit=command["reference_id"])
            title = f"Confirm {REGISTER_LABELS[command['table']].lower()} code change"
        else:
            back = url_for("group_editor", group_id=command["group_id"], action=command["action"],
                           observation_id=preview.get("pair", {}).get("observation_id"))
            title = f"Confirm {_ACTIONS[command['action']].lower()} Group"
        return screen(title, "preview", preview=preview, command=command, back=back,
                      active=active, error=error, code=409 if error else 200,
                      token=signer.dumps(bind_preview(preview)))

    @app.post("/group-impact/confirm")
    def group_confirm():
        try:
            preview, expired = load_confirmation(signer)
        except BadSignature:
            return screen("Review the Group change again", "invalid", code=409,
                          error=ValidationError("The preview expired or belongs to another session."))
        command = preview["command"]
        kind = command["kind"]
        try:
            if expired:
                raise ValidationError("The preview expired. Review the recalculated change.")
            group_id = commit_registration(path, preview, groups.commit)
        except ValidationError as error:
            try:
                refreshed = groups.preview(command)
                repreview_pair(path, preview, refreshed)
            except ValidationError:
                if kind == "membership":
                    return membership_editor(command["group_id"], selected=command["members"],
                                             revision=command["revision"], error=error)
                if kind == "reference":
                    return render_register(command["table"], error=error, values=command["values"],
                                           status=409, edit_id=command["reference_id"])
                values = dict(command, observation_id=preview.get("pair", {}).get("observation_id"))
                return editor(command["group_id"], command["action"], values=values, error=error)
            return review(refreshed, error=error)
        if kind == "reference":
            return completed("register", catalogue_result("Reference saved.", preview.get("observation_evidence")), name=command["table"], edit=command["reference_id"])
        if kind == "group" and command["action"] == "delete":
            return completed("group_index", "Group deleted.")
        message = "Direct memberships saved." if kind == "membership" else "Group saved."
        return completed("group_detail", catalogue_result(message, preview.get("observation_evidence")), group_id=group_id)

    def preview_reference(table, reference_id, values):
        preview = groups.preview(dict(kind="reference", table=table, reference_id=reference_id, values=values))
        if preview["impact"]["changes"]:
            return review(preview)
        return None

    return preview_reference
