"""Home Assistant register, scope and association routes behind Ingress."""

from flask import abort, render_template, request
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .catalogue import ValidationError
from .database import connect
from .ha_associations import AssociationPreviewChanged, commit_association, preview_association, target_options
from .ha_refresh import capture_status
from .ha_registers import (
    edit_scope, list_observed, observation_details, observation_history, observed,
    observed_filter_suggestions, observed_filters,
)

_LABELS = {"integrations": "HA Integrations", "devices": "HA Devices", "entities": "HA Entities"}


def register_ha_routes(app, path, page_context, completed, load_confirmation, sign_context):
    signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-home-assistant-confirmation-v1")

    def screen(title, status=200, **context):
        return render_template(
            "ha_register.html",
            **page_context(title, active="ha-" + context["kind"], registers=_LABELS, **context),
        ), status

    def kind_or_404(kind):
        if kind not in _LABELS:
            abort(404)
        return kind

    def list_view(kind, error=None):
        structured = observed_filters(kind)
        keys = ("q", "preset", "scope", "sort", "direction", "integration_id", *structured)
        filters = {key: request.args[key] for key in keys if request.args.get(key)}
        with connect(path) as db:
            db.execute("BEGIN")
            rows, page, pages, total = list_observed(db, kind, filters | {"page": request.args.get("page")})
            base = filters.get("preset", "current")
            base_count = list_observed(db, kind, {"preset": "current" if base == "discovery" else base}, count_only=True)
            suggestions = observed_filter_suggestions(db, kind)
            capture = capture_status(db)
        return screen(
            _LABELS[kind], 409 if error else 200,
            kind=kind, rows=rows, page=page, pages=pages, total=total, base_count=base_count, filters=filters,
            structured=structured, suggestions=suggestions, capture=capture, error=error,
        )

    @app.get("/home-assistant/<kind>")
    def ha_register(kind):
        return list_view(kind_or_404(kind))

    def detail(kind, identifier, error=None):
        with connect(path) as db:
            db.execute("BEGIN")
            row = observed(db, kind, identifier)
            if row is None:
                abort(404)
            extra = observation_details(db, kind, row)
            history = observation_history(db, kind, identifier)
            q = request.args.get("target_q", "")
            targets = target_options(db, kind, q) if (
                kind != "integrations" and row["scope_reason"] == "In scope"
            ) else ()
            registration_assets = target_options(db, "devices", q) if (
                kind == "entities" and row["scope_reason"] == "In scope" and not row["association_id"]
            ) else ()
            capture = capture_status(db)
        return screen(
            _LABELS[kind], 409 if error else 200,
            kind=kind, row=row, targets=targets, registration_assets=registration_assets, capture=capture, error=error,
            target_q=q, observation_events=history, **extra,
        )

    @app.get("/home-assistant/<kind>/<identifier>")
    def ha_detail(kind, identifier):
        return detail(kind_or_404(kind), identifier)

    @app.post("/home-assistant/<kind>/scope")
    def ha_scope_preview(kind):
        kind_or_404(kind)
        try:
            selected = [entry.rsplit(":", 1) for entry in request.form.getlist("selected")]
            selected = [(identifier, int(revision)) for identifier, revision in selected]
            flag = int(request.form["flag"])
            if not selected or len(selected) > 30 or flag not in (0, 1):
                raise ValueError()
            with connect(path) as db:
                db.execute("BEGIN")
                considered = [observed(db, kind, identifier) for identifier, _ in selected]
                if any(
                    row is None or row["presence"] == "Historical" or row["flag_revision"] != revision
                    for (_, revision), row in zip(selected, considered, strict=True)
                ):
                    raise ValueError()
        except (ValueError, KeyError):
            return list_view(kind, "Select current rows and a valid scope action.")
        payload = {"kind": kind, "selected": selected, "flag": flag}
        return screen(
            "Review scope changes", kind=kind, scope_review=considered, scope_flag=flag,
            proof=signer.dumps(sign_context({"operation": "scope", **payload})),
        )

    @app.post("/home-assistant/<kind>/scope/confirm")
    def ha_scope_confirm(kind):
        kind_or_404(kind)
        try:
            values, expired = load_confirmation(signer)
            if values.get("operation") != "scope" or values.get("kind") != kind:
                raise BadSignature("scope confirmation mismatch")
        except BadSignature:
            abort(400, description="Open a new scope review before confirming.")
        if expired:
            return list_view(kind, "The scope confirmation expired. Review the selection again.")
        try:
            changed, (devices, entities) = edit_scope(kind, values["selected"], values["flag"], path)
        except ValidationError as error:
            return list_view(kind, str(error))
        return completed(
            "ha_register",
            f"Changed {changed} rows. In-scope device count {devices:+d}, entity count {entities:+d}.",
            kind=kind,
        )

    def association_review(plan, error=None):
        command = plan["command"]
        evidence = plan["evidence"]
        proof = signer.dumps(sign_context({
            "operation": "association", "command": command, "digest": plan["digest"],
            "freshness": evidence["freshness"] if evidence else None, "evidence": evidence,
        }))
        return screen(
            "Review association", 409 if error else 200,
            kind=command["kind"], association_review=plan, error=error, proof=proof,
        )

    @app.post("/home-assistant/<kind>/<identifier>/association")
    def ha_association_preview(kind, identifier):
        kind_or_404(kind)
        action = request.form.get("action")
        source, _, target = request.form.get("target", "").partition(":")
        command = {
            "kind": kind, "observation_id": identifier, "action": action,
            "target_kind": None if action == "remove" else source,
            "target_id": None if action == "remove" else target,
        }
        try:
            return association_review(preview_association(command, path))
        except ValidationError as error:
            return detail(kind, identifier, str(error))

    @app.post("/home-assistant/<kind>/<identifier>/association/confirm")
    def ha_association_confirm(kind, identifier):
        kind_or_404(kind)
        try:
            plan, expired = load_confirmation(signer)
            command = plan.get("command", {})
            if plan.get("operation") != "association" or command.get("kind") != kind or (
                command.get("observation_id") != identifier
            ):
                raise BadSignature("association confirmation mismatch")
        except BadSignature:
            abort(400, description="Open a new association review before confirming.")
        try:
            if expired:
                raise AssociationPreviewChanged("The confirmation expired. Review the current association.")
            commit_association(plan, path)
        except AssociationPreviewChanged as error:
            try:
                return association_review(preview_association(command, path), str(error))
            except ValidationError as reason:
                return detail(kind, identifier, str(reason))
        except ValidationError as error:
            return detail(kind, identifier, str(error))
        return completed("ha_detail", "Association updated.", kind=kind, identifier=identifier)
