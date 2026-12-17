"""Serve HAsset behind authenticated Home Assistant Ingress."""

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
import json
from pathlib import Path
from tempfile import gettempdir
import re
import secrets
import sqlite3
from urllib.parse import urlsplit
from uuid import uuid4
from flask import Flask, abort, g, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.wrappers import Response
from .active_catalogue_intent import confirm_active_intent, preview_active_intent, read_intent
from .asset_routes import register_asset_routes
from .entity_routes import register_entity_routes
from .excel_routes import register_excel_routes
from .group_routes import register_group_routes
from .catalogue import Catalogue, REGISTER_LABELS, ValidationError
from .database import DATABASE_PATH, DatabaseError, _read_marker, connect, read_snapshot, table_is_activated
from .ha_catalogue_impact import CatalogueResult, catalogue_result
from .ha_refresh import capture_status, recover_on_startup, start_manual_refresh
from .ha_routes import register_ha_routes
from .ha_bulk_routes import register_bulk_routes
from .migration_activation import activate_catalogue, preview_activation
from .migration_intent import activation_inventory, latest_migration_intent, preview_migration_intent, save_migration_intent
from .migration_review import prepare_migration, review_migration
from .models import ModelCatalogue, PAGE_SIZE
from .observation_continuity import ContinuityImpact, ContinuityPreviewChanged, declare_break, preview_break
from .overview import overview
from .register_ui import configure_register_ui
from .startup import read_build

SUPERVISOR_PEER = "172.30.32.2"
INGRESS_PREFIX = re.compile(r"/api/hassio_ingress/[A-Za-z0-9_-]{1,128}")
SECTIONS = {
    "overview": "Overview",
    "models": "Models",
    "assets": "Assets",
    "entities": "Entities",
    "groups": "Groups",
    "reconciliation": "Reconciliation",
    "home-assistant": "Home Assistant",
    "settings": "Settings",
}


class Ingress:
    def __init__(self, application: Callable):
        self.application = application

    def __call__(self, environ, start_response):
        if (
            environ.get("REMOTE_ADDR") != SUPERVISOR_PEER
            or not environ.get("HTTP_X_REMOTE_USER_ID", "").strip()
            or not INGRESS_PREFIX.fullmatch(environ.get("HTTP_X_INGRESS_PATH", ""))
        ):
            return Response("Forbidden\n", status=403, mimetype="text/plain")(
                environ, start_response
            )
        environ["SCRIPT_NAME"] = environ["HTTP_X_INGRESS_PATH"]
        return self.application(environ, start_response)


def create_app(build=None, *, database_path: Path = DATABASE_PATH, staged_fixture=False):
    if staged_fixture and build is None:
        raise ValueError("Staged views require an explicit fixture build.")
    app = Flask(__name__)
    app.wsgi_app = Ingress(app.wsgi_app)
    app.secret_key = secrets.token_bytes(32)
    app.config.update(
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_NAME="hasset_settings",
        MAX_CONTENT_LENGTH=128 * 1024,
        PERMANENT_SESSION_LIFETIME=900,
    )
    identity = read_build() if build is None else build
    if build is None:
        recover_on_startup(database_path)
    store = Catalogue(database_path)
    models = ModelCatalogue(database_path)
    preview_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-model-preview-v1")
    mask_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-mask-preview-v1")
    reference_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-reference-preview-v1")

    continuity_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-continuity-v1")
    reconciliation_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-reconciliation-v1")
    migration_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-migration-preparation-v1")
    intent_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-migration-intent-v1")
    activation_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-catalogue-activation-v1")
    active_intent_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-active-intent-v1")

    def csrf_token():
        token = session.get("_csrf")
        if not token:
            token = secrets.token_urlsafe(32)
            session["_csrf"] = token
        return token

    def load_confirmation(signer):
        token = request.form.get("preview", "")
        expired = False
        try:
            bound = signer.loads(token, max_age=600)
        except SignatureExpired:
            expired = True
            bound = signer.loads(token)
        if bound.get("user") != request.headers.get("X-Remote-User-ID") or bound.get("csrf") != session.get("_csrf"):
            raise BadSignature("binding mismatch")
        return bound["preview"], expired

    app.jinja_env.globals["csrf_token"] = csrf_token

    def check_csrf():
        supplied = request.form.get("_csrf", "")
        if (
            not supplied
            or not supplied.isascii()
            or not secrets.compare_digest(supplied, session.get("_csrf", ""))
        ):
            abort(403, description="The form expired. Reload the page and try again.")
    def check_origin():
        for header in ("Origin", "Referer"):
            value = request.headers.get(header)
            if value:
                try:
                    parsed = urlsplit(value)
                except ValueError:
                    abort(403, description="The request origin is not allowed.")
                if (
                    parsed.scheme not in ("http", "https")
                    or parsed.netloc.lower() != request.host.lower()
                    or (
                        header == "Origin"
                        and (parsed.path or parsed.query or parsed.fragment)
                    )
                    or (
                        header == "Referer"
                        and not parsed.path.startswith(request.script_root + "/")
                    )
                ):
                    abort(403, description="The request origin is not allowed.")

    def active_catalogue():
        if "catalogue_active" not in g:
            with read_snapshot(database_path) as db:
                g.catalogue_active = table_is_activated(db)
        return g.catalogue_active

    @app.before_request
    def route_catalogue_mode():
        if request.path.startswith("/catalogue/"):
            if not active_catalogue():
                abort(404)
            return
        if request.path in {"/reconciliation", "/assets", "/home-assistant/bulk-association"}:
            if request.method == "GET" and active_catalogue():
                endpoint = {"/reconciliation": "staged_findings", "/assets": "staged_assets"}.get(request.path, "staged_bulk")
                filters = {key: request.args[key] for key in ("q", "search", "model_id", "category", "disposition",
                                                              "page", "display") if key in request.args}
                return redirect(url_for(endpoint, **filters), code=303)
        if request.method == "POST" and (
            request.path.startswith("/reconciliation/")
            or request.path.startswith("/home-assistant/") and "/association" in request.path
            or request.path.startswith("/home-assistant/bulk-association")
        ) and active_catalogue():
            abort(409, description="Review this action in the unified catalogue association workspace.")

    @app.before_request
    def protect_writes():
        if request.method != "POST":
            return
        check_origin()
        # Upload takes a parser reservation and sets its request-specific size
        # limit before Flask reads its multipart CSRF field.
        if request.endpoint not in {"excel_upload", "excel_convert"}:
            check_csrf()

    @app.errorhandler(DatabaseError)
    @app.errorhandler(sqlite3.Error)
    def database_failure(error):
        reference = secrets.token_hex(8)
        app.logger.error(
            "Database operation failed (%s): %s",
            reference,
            getattr(error, "sqlite_errorname", type(error).__name__),
        )
        return (
            f"Could not complete the database operation. Try again or report reference {reference}.",
            503,
        )

    @app.after_request
    def headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; "
            "frame-ancestors 'self'; form-action 'self'"
        )
        return response

    @app.template_filter("display_time")
    def display_time(value):
        try:
            moment = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return value
        if moment.tzinfo is None:
            return value
        return moment.astimezone(UTC).strftime("%d %b %Y, %H:%M UTC")

    def page_context(title, active="settings", **extra):
        return {
            "sections": SECTIONS,
            "active": active,
            "title": title,
            "catalogue_active": active_catalogue(),
            "notice": session.pop("_status", None),
            **extra,
        }

    record_url = configure_register_ui(app, REGISTER_LABELS)

    def completed(endpoint, message, **params):
        if isinstance(message, CatalogueResult):
            return render_template(
                "ha_catalogue_result.html",
                **page_context("Catalogue change saved", message=message, destination=url_for(endpoint, **params)),
            )
        session["_status"] = message
        return redirect(record_url(endpoint, **params), code=303)

    def sign_context(preview):
        return {
            "preview": preview,
            "user": request.headers.get("X-Remote-User-ID"),
            "csrf": session.get("_csrf"),
        }

    def bind_preview(preview):
        return sign_context({key: preview[key] for key in ("command", "digest", "pair") if key in preview})

    register_ha_routes(app, database_path, page_context, completed, load_confirmation, sign_context)
    register_bulk_routes(app, database_path, page_context, completed, load_confirmation, sign_context)
    from .staged_routes import register_staged_routes
    if staged_fixture:
        from .staged_links import require_preview_copy

        with read_snapshot(database_path) as db:
            require_preview_copy(db)
    register_staged_routes(app, database_path, page_context, completed, load_confirmation, sign_context,
                           fixture=staged_fixture)
    register_asset_routes(app, database_path, page_context, completed, bind_preview, load_confirmation)
    stage_path = (
        Path(gettempdir()) / "hasset-excel-staging" if build is None else database_path.parent / "excel-stages"
    )
    register_excel_routes(app, database_path, page_context, identity.get("version"), stage_path, check_csrf, check_origin)

    def show_migration_review(error=None):
        review = review_migration(database_path)
        page_size = 50
        total = len(review["expectations"])
        last_page = max(1, (total + page_size - 1) // page_size)
        page_number = min(last_page, max(1, request.args.get("page", 1, type=int)))
        offset = (page_number - 1) * page_size
        proof = None
        if request.args.get("prepare") == "1" and review["preparation"] is None:
            csrf_token()
            proof = migration_signer.dumps(sign_context({"command": str(uuid4()), "digest": review["digest"]}))
        return render_template(
            "catalogue_migration.html",
            **page_context("Catalogue migration preflight", review=review, total=total, page=page_number,
                           pages=last_page, rows=review["expectations"][offset:offset + page_size],
                           proof=proof, error=error),
        ), 409 if error else 200

    @app.get("/settings/catalogue-migration")
    def catalogue_migration_review():
        return show_migration_review()

    @app.post("/settings/catalogue-migration/prepare")
    def catalogue_migration_prepare():
        try:
            proof, expired = load_confirmation(migration_signer)
        except BadSignature:
            abort(400, description="Open a new migration preflight before confirming.")
        if expired or request.form.get("backup_verified") != "yes":
            return show_migration_review("Review the current inventory and confirm the matching cold backup.")
        try:
            prepare_migration(database_path, command=proof["command"], source_digest=proof["digest"],
                              prepared_by=request.headers["X-Remote-User-ID"])
        except ValidationError as error:
            return show_migration_review(str(error))
        return completed("catalogue_migration_review", "Migration preparation saved. Catalogue mode is staged.")

    def show_migration_intent(*, document=None, reason="", review=None, proof=None, error=None):
        if document is None:
            document = json.dumps(latest_migration_intent(database_path), indent=2, sort_keys=True)
        return render_template(
            "catalogue_migration_intent.html",
            **page_context("Review catalogue intent", document=document, reason=reason, review=review,
                           proof=proof, error=error),
        ), 422 if error else 200

    @app.route("/settings/catalogue-migration/intent", methods=["GET", "POST"])
    def catalogue_migration_intent():
        if request.method == "GET":
            if not review_migration(database_path)["preparation"]:
                return redirect(url_for("catalogue_migration_review"), code=303)
            return show_migration_intent()
        document, reason = request.form.get("intent", ""), request.form.get("reason", "").strip()
        try:
            intent = json.loads(document)
            command = str(uuid4())
            review, digest = preview_migration_intent(database_path, command=command, reason=reason, intent=intent)
        except (ValidationError, ValueError, RecursionError) as error:
            problem = str(error) if isinstance(error, ValidationError) else "Check the structure of the intent document."
            return show_migration_intent(document=document, reason=reason, error=problem)
        proof = intent_signer.dumps(sign_context({"command": command, "digest": digest}))
        return show_migration_intent(document=document, reason=reason, review=review, proof=proof)

    @app.post("/settings/catalogue-migration/intent/confirm")
    def catalogue_migration_intent_confirm():
        document, reason = request.form.get("intent", ""), request.form.get("reason", "").strip()
        try:
            proof, expired = load_confirmation(intent_signer)
        except BadSignature:
            abort(400, description="Open a new intent preview before confirming.")
        if expired:
            return show_migration_intent(document=document, reason=reason, error="The review expired. Preview it again.")
        try:
            revision = save_migration_intent(database_path, **proof, reason=reason, intent=json.loads(document),
                                             reviewed_by=request.headers["X-Remote-User-ID"])
        except (ValidationError, ValueError, RecursionError) as error:
            problem = str(error) if isinstance(error, ValidationError) else "Check the structure of the intent document."
            return show_migration_intent(document=document, reason=reason, error=problem)
        return completed("catalogue_migration_intent", f"Catalogue intent review {revision} saved.")

    @app.get("/settings/catalogue-migration/activation-inventory")
    def catalogue_migration_activation_inventory():
        if active_catalogue():
            return redirect(url_for("staged_assets"), code=303)
        try:
            inventory = activation_inventory(database_path)
        except ValidationError as error:
            return show_migration_intent(error=str(error))
        per_page = 50
        total = len(inventory["inventory"])
        pages = max(1, (total + per_page - 1) // per_page)
        page_number = min(pages, max(1, request.args.get("page", 1, type=int)))
        start = (page_number - 1) * per_page
        proof = None
        if request.args.get("confirm") == "1" and not inventory["counts"]["held"]:
            try:
                reviewed = preview_activation(database_path)
            except ValidationError as error:
                return show_migration_intent(error=str(error))
            csrf_token()
            proof = activation_signer.dumps(sign_context({"command": reviewed["command"], "digest": reviewed["digest"]}))
        return render_template(
            "catalogue_activation_inventory.html",
            **page_context("Activation inventory", inventory=inventory, page=page_number, pages=pages,
                           rows=inventory["inventory"][start:start + per_page], proof=proof),
        )

    @app.post("/settings/catalogue-migration/activate")
    def catalogue_migration_activate():
        try:
            proof, expired = load_confirmation(activation_signer)
        except BadSignature:
            abort(400, description="Open a new activation review.")
        if expired or request.form.get("confirm_activation") != "yes":
            return show_migration_intent(error="Review the activation inventory and explicitly confirm the change.")
        try:
            activate_catalogue(database_path, **proof, actor=request.headers["X-Remote-User-ID"])
        except ValidationError as error:
            return show_migration_intent(error=str(error))
        return completed("staged_assets", "Catalogue v2 is active.")

    @app.route("/catalogue/intent", methods=["GET", "POST"])
    def catalogue_active_intent():
        intent = read_intent(database_path)
        reason = request.form.get("reason", "").strip()
        model, asset, integration = (request.values.get(key, "") for key in ("model", "asset", "integration"))
        fields = {}
        choices = {row["id"]: row for row in intent["integrations"] if row["active"]}
        if asset or model:
            with read_snapshot(database_path) as db:
                if asset:
                    owner = db.execute("SELECT * FROM physical_assets WHERE id=? AND status='active'", (asset,)).fetchone()
                    if owner is None:
                        abort(404)
                    model = owner["model_id"]
                    fields["asset"] = dict(owner)
                owner = db.execute("SELECT id,generated_identifier FROM models WHERE id=?", (model,)).fetchone()
                if owner is None:
                    abort(404)
                fields["model"] = dict(owner)
                fields["definitions"] = db.execute(
                    "SELECT id,name,status FROM expected_entity_definitions WHERE model_id=? ORDER BY name,id", (model,),
                ).fetchall()
            model_intent = next((row for row in intent["models"] if row["id"] == model), {
                "id": model, "concurrent": None, "integrations": [], "cells": [],
            })
            fields["matrix"] = model_intent
            fields["choices"] = choices if not asset else {
                key: row for key, row in choices.items() if key in model_intent["integrations"]
            }
            fields["selected"] = next((row["integrations"] for row in intent["selections"] if row["asset"] == asset), ())
        if integration:
            fields["integration"] = next((row for row in intent["integrations"] if row["id"] == integration), None)
            if fields["integration"] is None and integration != "new":
                abort(404)
        details, proof, error = None, None, None
        document = json.dumps(intent, indent=2, sort_keys=True)
        if request.method == "POST":
            if asset:
                selected = [value for value in request.form.getlist("selected") if value]
                intent["selections"] = [row for row in intent["selections"] if row["asset"] != asset]
                intent["selections"].append({"asset": asset, "integrations": selected})
                fields["selected"] = selected
            elif model:
                concurrent = request.form.get("concurrent")
                if concurrent not in {"yes", "no"}:
                    abort(400, description="Select the Model's concurrency.")
                proposal = {
                    "id": model, "concurrent": concurrent == "yes",
                    "integrations": request.form.getlist("applicable"),
                    "cells": [value.split(":", 1) for value in request.form.getlist("cell")],
                }
                intent["models"] = [row for row in intent["models"] if row["id"] != model] + [proposal]
                fields["matrix"] = proposal
            elif integration:
                proposed = {
                    "id": str(uuid4()) if integration == "new" else integration,
                    "code": request.form.get("code", ""), "name": request.form.get("name", ""),
                    "domain": request.form.get("domain", ""), "active": request.form.get("active") == "yes",
                }
                intent["integrations"] = [row for row in intent["integrations"] if row["id"] != integration] + [proposed]
                fields["integration"] = proposed
            else:
                document = request.form.get("intent", "")
            if fields:
                document = json.dumps(intent, indent=2, sort_keys=True)
            try:
                command = str(uuid4())
                details, digest = preview_active_intent(database_path, command=command, reason=reason,
                                                        intent=json.loads(document))
                proof = active_intent_signer.dumps(sign_context({"command": command, "digest": digest}))
            except (ValidationError, ValueError, RecursionError) as exc:
                error = str(exc) if isinstance(exc, ValidationError) else "Check the structure of the intent document."
        return render_template(
            "active_catalogue_intent.html",
            **page_context("Catalogue Integration intent", active="models", document=document, reason=reason,
                           details=details, proof=proof, error=error, fields=fields,
                           integrations=intent["integrations"], integration=integration,
                           selected_cells={tuple(cell) for cell in fields.get("matrix", {}).get("cells", ())}),
        ), 422 if error else 200

    @app.post("/catalogue/intent/confirm")
    def catalogue_active_intent_confirm():
        try:
            proof, expired = load_confirmation(active_intent_signer)
        except BadSignature:
            abort(400, description="Open a new operational intent review.")
        if expired:
            abort(409, description="Review this catalogue change again.")
        try:
            confirm_active_intent(database_path, **proof, reason=request.form.get("reason", "").strip(),
                                  intent=json.loads(request.form.get("intent", "")))
        except (ValidationError, ValueError, RecursionError):
            abort(409, description="The catalogue changed. Review the current operational impact again.")
        return completed("catalogue_active_intent", "Catalogue intent saved.")
    def confirmation(label, back, *, error=None):
        return render_template(
            "settings.html",
            **page_context(
                "Confirm deletion", view="confirm", label=label, back=back, error=error
            ),
        ), (409 if error else 200)

    def register_or_404(name):
        if name not in REGISTER_LABELS:
            abort(404)
        return name

    def render_register(name, error=None, values=None, status=200, *, edit_id=None):
        name = register_or_404(name)
        edit_id = edit_id or (
            request.args.get("edit")
            if request.method == "GET"
            else request.form.get("id")
        )
        record = store.get(name, edit_id) if edit_id else None
        if edit_id and record is None:
            abort(404)
        # Redisplay the submitted fields and their original revision together.
        if values is None:
            values = dict(record) if record else {}
        editor = edit_id or error is not None or request.endpoint == "reference_editor"
        rows, total, base_count, page_number, pages = [], 0, 0, 1, 1
        if not editor:
            rows = store.list_register(
                name, request.args.get("q", ""), request.args.get("sort", "display_name"),
                request.args.get("direction", "asc"), request.args.get("field", "all"),
            )
            total = len(rows)
            base_count = len(store.list_register(name))
            pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            requested = request.args.get("page", 1, type=int)
            page_number = max(1, min(pages, requested))
            rows = rows[(page_number - 1) * PAGE_SIZE:page_number * PAGE_SIZE]
        return (
            render_template(
                "settings.html",
                **page_context(
                    REGISTER_LABELS[name],
                    view="reference_editor" if editor else "register",
                    register=name,
                    total=total,
                    base_count=base_count,
                    page=page_number,
                    pages=pages,
                    registers=REGISTER_LABELS,
                    rows=rows,
                    record=record,
                    values=values,
                    error=error,
                ),
            ),
            status,
        )

    entities, preview_domain = register_entity_routes(
        app, database_path, page_context, completed, bind_preview, load_confirmation, render_register,
    )
    preview_group_reference = register_group_routes(
        app, database_path, page_context, completed, bind_preview, load_confirmation, render_register,
    )

    def show_continuity_impact(error=None):
        impact = preview_break(database_path)
        proof = continuity_signer.dumps({
            "preview": asdict(impact),
            "user": request.headers.get("X-Remote-User-ID"),
            "csrf": csrf_token(),
        })
        return render_template(
            "home_assistant.html",
            **page_context(
                "Review continuity break", active="home-assistant", impact=impact,
                preview=proof, error=error,
            ),
        ), 409 if error else 200

    @app.post("/home-assistant/refresh")
    def refresh_home_assistant():
        message = (
            "Home Assistant refresh started." if start_manual_refresh(database_path)
            else "A Home Assistant refresh is already running or could not start."
        )
        if request.form.get("return_to") == "overview":
            return completed("page", message)
        return completed("page", message, section="home-assistant")

    @app.get("/home-assistant/continuity")
    def continuity_preview():
        return show_continuity_impact()

    @app.post("/home-assistant/continuity")
    def continuity_confirm():
        try:
            payload, expired = load_confirmation(continuity_signer)
        except BadSignature:
            abort(400, description="Open a new continuity preview before confirming.")
        if expired:
            return show_continuity_impact("The confirmation expired. Review the current impact.")
        try:
            declare_break(
                ContinuityImpact(**{**payload, "acceptance_ids": tuple(payload["acceptance_ids"])}),
                declared_by=request.headers["X-Remote-User-ID"],
                path=database_path,
            )
        except ContinuityPreviewChanged:
            return show_continuity_impact("The impact changed. Review it before confirming.")
        return completed("page", "Home Assistant continuity break recorded.", section="home-assistant")

    @app.get("/reconciliation")
    def reconciliation_index():
        from .reconciliation import findings_view

        return render_template(
            "reconciliation.html",
            **page_context("Reconciliation", active="reconciliation", view=findings_view(request.args, database_path)),
        )

    def show_reconciliation_action(action, key, error=None):
        from .reconciliation_acceptances import FindingChanged, action_preview

        try:
            row, proof = action_preview(action, key, database_path)
        except FindingChanged as changed:
            return render_template(
                "reconciliation_action.html",
                **page_context("Reconciliation changed", active="reconciliation", error=str(changed)),
            ), 409
        csrf_token()
        token = reconciliation_signer.dumps(sign_context(proof))
        return render_template(
            "reconciliation_action.html",
            **page_context(
                "Confirm acceptance" if action == "accept" else "Confirm withdrawal",
                active="reconciliation", row=row, proof=proof, token=token, error=error,
            ),
        ), 409 if error else 200

    @app.post("/reconciliation/preview")
    def reconciliation_preview():
        try:
            key = json.loads(request.form.get("key", ""))
        except ValueError:
            abort(400, description="Reload the findings before reviewing this action.")
        return show_reconciliation_action(request.form.get("action"), key)

    @app.post("/reconciliation/confirm")
    def reconciliation_confirm():
        from .reconciliation_acceptances import FindingChanged, commit_action

        try:
            proof, expired = load_confirmation(reconciliation_signer)
        except BadSignature:
            abort(400, description="Open a new reconciliation preview before confirming.")
        if expired:
            return show_reconciliation_action(
                proof["action"], proof["key"], "The confirmation expired. Review the current evidence.",
            )
        try:
            changed = commit_action(
                proof, note=request.form.get("note"), confirm_stale=request.form.get("confirm_stale") == "yes",
                path=database_path,
            )
        except FindingChanged as error:
            return show_reconciliation_action(proof["action"], proof["key"], str(error))
        accepting = proof["action"] == "accept"
        message = "Difference accepted." if accepting else "Acceptance withdrawn."
        if not changed:
            message = "The action was already completed."
        return completed(
            "reconciliation_index", message, status="accepted" if accepting else "open", classification=None, page=None,
        )

    @app.get("/")
    @app.get("/<section>")
    def page(section="overview"):
        if section not in SECTIONS:
            abort(404)
        if section == "overview" and active_catalogue():
            return redirect(url_for("staged_findings"), code=303)
        if section == "entities":
            return redirect(url_for("entity_index"))
        if section == "groups":
            return redirect(url_for("group_index"))
        if section == "home-assistant":
            with connect(database_path) as db:
                db.execute("BEGIN")
                capture = capture_status(db)
            return render_template(
                "home_assistant.html",
                **page_context("Home Assistant", active=section, capture=capture),
            )
        if section == "settings":
            return render_template(
                "settings.html",
                **page_context("Settings", view="index", registers=REGISTER_LABELS),
            )
        if section == "overview":
            return render_template(
                "overview.html",
                **page_context("Overview", active=section, summary=overview(database_path)),
            )
        return render_template(
            "shell.html", sections=SECTIONS, active=section, title=SECTIONS[section]
        )

    @app.get("/settings/<name>")
    def register(name):
        return render_register(name)

    @app.get("/settings/<name>/new", defaults={"record_id": None})
    @app.get("/settings/<name>/<record_id>/edit")
    def reference_editor(name, record_id):
        return render_register(name, edit_id=record_id)

    @app.get("/settings/<name>/<record_id>")
    def reference_detail(name, record_id):
        name = register_or_404(name)
        record = store.get(name, record_id)
        if record is None:
            abort(404)
        return render_template(
            "settings.html",
            **page_context(record["display_name"], view="reference_detail", register=name, record=record),
        )

    @app.post("/settings/<name>/save")
    def save_register(name):
        register_or_404(name)
        try:
            if name in ("manufacturers", "device_classes") and request.form.get("id"):
                current = store.get(name, request.form["id"])
                technical = ("code", "model_number_min", "model_number_max") if name == "manufacturers" else ("code",)
                if current and any(str(current[key]) != request.form.get(key, "").strip() for key in technical):
                    response = reference_preview(name, name)
                    if response:
                        return response
            if name == "domains" and request.form.get("id"):
                current = store.get(name, request.form["id"])
                if current and current["code"] != request.form.get("code"):
                    response = preview_domain(current["id"], request.form)
                    if response:
                        return response
            if name in ("controllers", "group_classes") and request.form.get("id"):
                current = store.get(name, request.form["id"])
                if current and current["code"] != request.form.get("code", "").strip():
                    response = preview_group_reference(name, current["id"], request.form)
                    if response:
                        return response
            store.save_register(name, request.form, request.form.get("id") or None)
        except ValidationError as error:
            return render_register(name, error=error, values=request.form, status=400)
        return completed("register", "Saved successfully.", name=name)

    def reference_preview(kind, owner):
        fields = (
            ("code", "display_label", "display_order", "revision") if kind == "choice" else
            ("code", "display_name", "description", "value_type", "is_required", "classification",
             "display_order", "numeric_unit", "numeric_min", "numeric_max", "revision") if kind == "definition" else
            ("code", "display_name", "description", "model_number_min", "model_number_max", "revision")
        )
        preview = models.preview_reference({
            "kind": kind, "owner": owner, "id": request.form["id"],
            "values": {key: request.form.get(key, "").strip() for key in fields},
        })
        if preview["changes"]:
            return render_reference_confirmation(preview)

    def render_reference_confirmation(preview, error=None):
        bound = bind_preview(preview)
        command = preview["command"]
        if command["kind"] == "choice":
            back = url_for("choices", owner=command["owner"], edit=command["id"])
        elif command["kind"] == "definition":
            back = url_for("attributes", owner=command["owner"], edit=command["id"])
        else:
            back = url_for("register", name=command["kind"], edit=command["id"])
        return render_template(
            "mask.html",
            **page_context("Confirm reference change", view="reference_preview", preview=preview,
                           token=reference_signer.dumps(bound), error=error, back=back),
        ), (409 if error else 200)

    @app.post("/settings/reference-impact/confirm")
    def confirm_reference():
        try:
            preview, expired = load_confirmation(reference_signer)
        except BadSignature:
            abort(409, description="The preview expired or belongs to another session. Review it again.")
        command = preview["command"]
        try:
            if expired:
                raise ValidationError("The preview expired. Review the recalculated changes before confirming.")
            count = models.commit_reference(preview)
        except ValidationError as error:
            try:
                refreshed = models.preview_reference(command)
            except ValidationError:
                abort(409, description=str(error))
            return render_reference_confirmation(refreshed, error)
        message = f"Reference saved. {count} model identifiers changed."
        if command["kind"] == "choice":
            return completed("choices", message, owner=command["owner"])
        if command["kind"] == "definition":
            return completed("attributes", message, owner=command["owner"])
        return completed("register", message, name=command["kind"])

    @app.post("/settings/<name>/delete")
    def delete_register(name):
        register_or_404(name)
        record = store.get(name, request.form.get("id"))
        if not record:
            abort(409, description="Reload the register before deleting.")
        back = record_url("register", name=name)
        if request.form.get("confirm") != "yes":
            return confirmation(record["display_name"], back)
        try:
            store.delete_register(
                name, request.form.get("id"), request.form.get("revision")
            )
        except ValidationError as error:
            return confirmation(record["display_name"], back, error=error)
        return completed("register", "Deleted successfully.", name=name)

    def render_attributes(owner, error=None, values=None, status=200):
        device = store.get("device_classes", owner)
        if not device:
            abort(404)
        edit = (
            request.args.get("edit")
            if request.method == "GET"
            else request.form.get("id")
        )
        record = store.get_definition(edit) if edit else None
        if edit and (not record or record["device_class_id"] != owner):
            abort(404)
        if values is None:
            values = dict(record) if record else {}
        return (
            render_template(
                "settings.html",
                **page_context(
                    f'{device["display_name"]} attributes',
                    view="attributes",
                    registers=REGISTER_LABELS,
                    owner=device,
                    rows=store.definitions(owner),
                    record=record,
                    values=values,
                    error=error,
                ),
            ),
            status,
        )

    @app.get("/settings/device_classes/<owner>/attributes")
    def attributes(owner):
        return render_attributes(owner)

    def model_form_values(model, stored):
        values = dict(model) if model else {}
        attributes = {}
        for definition_id, row in stored.items():
            attributes[definition_id] = next(
                row[column]
                for column in ("text_value", "number_value", "boolean_value", "choice_id")
                if row[column] is not None
            )
        values["attributes"] = attributes
        return values

    def render_model_form(model_id=None, error=None, values=None, status=200):
        model, stored, history = models.get(model_id) if model_id else (None, {}, [])
        if model_id and not model:
            abort(404)
        if values is None:
            values = model_form_values(model, stored)
        device_class_id = values.get("device_class_id") or request.args.get("device_class_id")
        definitions, choices, mask_ids = (
            models.form_schema(device_class_id) if device_class_id else ([], {}, set())
        )
        return (
            render_template(
                "models.html",
                **page_context(
                    "Edit model" if model else "Add model",
                    active="models",
                    view="form",
                    model=model,
                    values=values,
                    history=history,
                    options=models.options(),
                    definitions=definitions,
                    choices=choices,
                    mask_ids=mask_ids,
                    error=error,
                ),
            ),
            status,
        )

    @app.get("/models")
    def model_index():
        pagination = {key: value for key, value in request.args.items() if key != "page"}
        selected_class = request.args.get("device_class_id")
        definitions, choices, _ = models.form_schema(selected_class) if selected_class else ([], {}, set())
        try:
            with read_snapshot(database_path) as db:
                rows, total, page_number = models.list_models(request.args, request.args.get("page", 1), db=db)
                base_count = models.list_models({}, db=db, count_only=True)
        except ValidationError as error:
            rows, total, page_number, base_count = [], 0, 1, 0
            status = 400
            problem = error
        else:
            status = 200
            problem = None
        return render_template(
            "models.html",
            **page_context(
                "Models", active="models", view="index", rows=rows, total=total, base_count=base_count,
                page=page_number, page_size=PAGE_SIZE, pagination=pagination,
                options=models.options(), definitions=definitions, choices=choices, error=problem,
            ),
        ), status

    @app.get("/models/new")
    def model_new():
        return render_model_form()

    @app.get("/models/<model_id>")
    def model_detail(model_id):
        model, stored, history = models.get(model_id)
        if not model:
            abort(404)
        definitions, choices, mask_ids = models.form_schema(model["device_class_id"])
        return render_template(
            "models.html",
            **page_context(model["generated_identifier"], active="models", view="detail", model=model, stored=stored, history=history, definitions=definitions, choices=choices, mask_ids=mask_ids, entity_definitions=entities.definitions(model_id)),
        )

    @app.get("/models/<model_id>/edit")
    def model_edit(model_id):
        return render_model_form(model_id)

    def submitted_model():
        attributes = {}
        for key, value in request.form.items():
            if key.startswith("value_"):
                attributes[key[6:]] = value
        return {
            "manufacturer_id": request.form.get("manufacturer_id"),
            "device_class_id": request.form.get("device_class_id"),
            "model_number": request.form.get("model_number"),
            "display_name": request.form.get("display_name"),
            "description": request.form.get("description"),
            "revision": request.form.get("revision"),
            "attributes": attributes,
        }

    @app.get("/models/editor-fields")
    def model_editor_schema():
        device_class = request.args.get("device_class_id", "")
        if len(device_class) > 64:
            abort(400)
        definitions, choices, mask_ids = models.form_schema(device_class) if device_class else ([], {}, set())
        return {
            "fields": render_template(
                "model_fields.html", definitions=definitions, choices=choices, mask_ids=mask_ids, values={},
            )
        }

    @app.post("/models/editor-identifier")
    def model_editor_identifier():
        values = submitted_model()
        try:
            return {"identifier": models.editor_identifier(values)}
        except ValidationError as error:
            return {"message": str(error)}, 422

    @app.post("/models/preview")
    def model_preview():
        model_id = request.form.get("id") or None
        values = submitted_model()
        if request.form.get("action") == "load_fields":
            return render_model_form(model_id, values=values)
        try:
            preview = models.preview(values, model_id)
            change = preview["changes"][0]
            if model_id and change["old"] == change["new"]:
                models.commit_preview(preview)
                return completed("model_detail", catalogue_result("Model saved.", preview.get("observation_evidence")), model_id=model_id)
        except ValidationError as error:
            return render_model_form(model_id, error, values, 400)
        return render_model_preview(preview)

    def render_model_preview(preview, error=None):
        bound = bind_preview(preview)
        token = preview_signer.dumps(bound)
        return render_template(
            "models.html",
            **page_context("Confirm model", active="models", view="preview", preview=preview, token=token, error=error),
        ), (409 if error else 200)

    @app.post("/models/confirm")
    def model_confirm():
        try:
            preview, expired = load_confirmation(preview_signer)
        except BadSignature:
            abort(409, description="The preview expired or belongs to another session. Review it again.")
        try:
            if expired:
                raise ValidationError("The preview expired. Review the recalculated changes before confirming.")
            model_id = models.commit_preview(preview)
        except ValidationError as error:
            command = preview["command"]
            model_id = command["model_id"]
            values = models.form_from_command(command)
            try:
                refreshed = models.preview(values, model_id)
            except ValidationError:
                return render_model_form(model_id, error, values, 409)
            return render_model_preview(refreshed, error)
        return completed("model_detail", catalogue_result("Model saved.", preview.get("observation_evidence")), model_id=model_id)

    @app.post("/models/<model_id>/delete")
    def model_delete(model_id):
        model, _, _ = models.get(model_id)
        if not model:
            abort(409, description="Reload the Models register before deleting.")
        revision = request.form.get("revision")
        if request.form.get("confirm") != "yes":
            return render_template("models.html", **page_context("Confirm deletion", active="models", view="delete", model=model, revision=revision, error=None))
        try:
            models.delete(model_id, request.form.get("revision"))
        except ValidationError as error:
            return render_template("models.html", **page_context("Confirm deletion", active="models", view="delete", model=model, revision=revision, error=error)), 409
        return completed("model_index", "Model deleted.")

    def submitted_components():
        fields = ["position", "component_kind", "attribute_definition_id", "separator_before", "minimum_integer_width", "boolean_true_code", "boolean_false_code"]
        columns = {field: request.form.getlist(field) for field in fields}
        count = len(columns["component_kind"])
        rows = [{field: (columns[field][index] if index < len(columns[field]) else "") for field in fields} for index in range(count)]
        rows = [row for row in rows if row["component_kind"]]
        try:
            positions = [int(row["position"]) for row in rows]
            if any(position < 0 for position in positions) or len(set(positions)) != len(positions):
                raise ValueError
            rows = [row for _, row in sorted(zip(positions, rows))]
        except ValueError:
            raise ValidationError("Enter a distinct nonnegative whole-number position for every component.", "components") from None
        return rows

    def render_mask(owner, error=None, submitted=None, status=200, sample=None):
        device = store.get("device_classes", owner)
        if not device:
            abort(404)
        header, components = models.mask(owner)
        definitions = [row for row in store.definitions(owner) if row["classification"] == "identifying"]
        return render_template(
            "mask.html",
            **page_context(
                f'{device["display_name"]} model mask', view="mask", owner=device,
                revision=request.form.get("revision", "") if request.method == "POST" else (header["revision"] if header else ""),
                components=submitted if submitted is not None else components,
                definitions=definitions, error=error, sample=sample,
            ),
        ), status

    @app.get("/settings/device_classes/<owner>/mask")
    def model_mask(owner):
        return render_mask(owner)

    @app.post("/settings/device_classes/<owner>/mask")
    def save_model_mask(owner):
        try:
            components = submitted_components()
            if request.form.get("action") == "sample":
                return render_mask(owner, submitted=components, sample=models.sample_mask(owner, components))
            revision = request.form.get("revision") or None
            preview = models.preview_mask(owner, components, revision)
            if preview["changes"]:
                return render_mask_confirmation(preview)
            models.save_mask(owner, components, revision)
        except ValidationError as error:
            return render_mask(owner, error, locals().get("components", []), 400)
        return completed("model_mask", "Model mask saved.", owner=owner)

    def render_mask_confirmation(preview, error=None):
        bound = bind_preview(preview)
        return render_template(
            "mask.html",
            **page_context("Confirm model mask", view="mask_preview", preview=preview,
                           token=mask_signer.dumps(bound), error=error,
                           back=url_for("model_mask", owner=preview["command"]["device_class_id"])),
        ), (409 if error else 200)

    @app.post("/settings/model-mask/confirm")
    def confirm_model_mask():
        try:
            preview, expired = load_confirmation(mask_signer)
        except BadSignature:
            abort(409, description="The mask preview expired or belongs to another session. Review it again.")
        command = preview["command"]
        try:
            if expired:
                raise ValidationError("The preview expired. Review the recalculated changes before confirming.")
            count = models.commit_mask_preview(preview)
        except ValidationError as error:
            try:
                refreshed = models.preview_mask(command["device_class_id"], command["components"], command["revision"])
            except ValidationError:
                abort(409, description=str(error))
            return render_mask_confirmation(refreshed, error)
        session["_status"] = f"Model mask saved; {count} identifier{'s' if count != 1 else ''} changed."
        return redirect(url_for("model_mask", owner=command["device_class_id"]), code=303)

    @app.post("/settings/device_classes/<owner>/attributes/save")
    def save_attribute(owner):
        try:
            record_id = request.form.get("id") or None
            current = store.get_definition(record_id) if record_id else None
            technical = ("value_type", "classification", "numeric_min", "numeric_max", "is_required")
            if current and any(
                str(current[key] if current[key] is not None else "") !=
                request.form.get(key, "0" if key == "is_required" else "").strip()
                for key in technical
            ):
                response = reference_preview("definition", owner)
                if response:
                    return response
            store.save_definition(owner, request.form, record_id)
        except ValidationError as error:
            return render_attributes(owner, error, request.form, 400)
        return completed("attributes", "Attribute saved.", owner=owner)

    @app.post("/settings/device_classes/<owner>/attributes/delete")
    def delete_attribute(owner):
        record = store.get_definition(request.form.get("id"))
        if not record or record["device_class_id"] != owner:
            abort(409, description="Reload the attributes before deleting.")
        back = url_for("attributes", owner=owner)
        if request.form.get("confirm") != "yes":
            return confirmation(record["display_name"], back)
        try:
            store.delete_definition(
                owner, request.form.get("id"), request.form.get("revision")
            )
        except ValidationError as error:
            return confirmation(record["display_name"], back, error=error)
        return completed("attributes", "Attribute deleted.", owner=owner)

    def render_choices(owner, error=None, values=None, status=200):
        definition = store.get_definition(owner)
        if not definition or definition["value_type"] != "choice":
            abort(404)
        edit = (
            request.args.get("edit")
            if request.method == "GET"
            else request.form.get("id")
        )
        record = None
        if edit:
            record = next(
                (row for row in store.choices(owner) if row["id"] == edit), None
            )
            if not record:
                abort(404)
        if values is None:
            values = dict(record) if record else {}
        return (
            render_template(
                "settings.html",
                **page_context(
                    f'{definition["display_name"]} choices',
                    view="choices",
                    registers=REGISTER_LABELS,
                    owner=definition,
                    rows=store.choices(owner),
                    record=record,
                    values=values,
                    error=error,
                ),
            ),
            status,
        )

    @app.get("/settings/attributes/<owner>/choices")
    def choices(owner):
        return render_choices(owner)

    @app.post("/settings/attributes/<owner>/choices/save")
    def save_choice(owner):
        try:
            if request.form.get("id"):
                current = next((row for row in store.choices(owner) if row["id"] == request.form["id"]), None)
                if current and current["code"] != request.form.get("code", "").strip():
                    response = reference_preview("choice", owner)
                    if response:
                        return response
            store.save_choice(owner, request.form, request.form.get("id") or None)
        except ValidationError as error:
            return render_choices(owner, error, request.form, 400)
        return completed("choices", "Choice saved.", owner=owner)

    @app.post("/settings/attributes/<owner>/choices/delete")
    def delete_choice(owner):
        record = next(
            (
                row
                for row in store.choices(owner)
                if row["id"] == request.form.get("id")
            ),
            None,
        )
        if not record:
            abort(409, description="Reload the choices before deleting.")
        back = url_for("choices", owner=owner)
        if request.form.get("confirm") != "yes":
            return confirmation(record["display_label"], back)
        try:
            store.delete_choice(
                owner, request.form.get("id"), request.form.get("revision")
            )
        except ValidationError as error:
            return confirmation(record["display_label"], back, error=error)
        return completed("choices", "Choice deleted.", owner=owner)

    @app.get("/settings/diagnostics")
    def settings_diagnostics():
        with read_snapshot(database_path) as db:
            capture = capture_status(db)
        return render_template(
            "diagnostics.html", **page_context("Diagnostics", capture=capture),
        )

    @app.get("/diagnostics")
    def diagnostics():
        try:
            with read_snapshot(database_path) as db:
                schema = db.execute("PRAGMA user_version").fetchone()[0]
                marker = _read_marker(db)
        except (DatabaseError, sqlite3.Error):
            abort(503, description="Database diagnostics are unavailable.")
        return {**identity, "schema_version": schema, "initialized_at": marker}

    return app
