"""Serve HAsset behind authenticated Home Assistant Ingress."""

from collections.abc import Callable
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import urlsplit
from flask import Flask, abort, redirect, render_template, request, session, url_for
from werkzeug.wrappers import Response
from .catalogue import Catalogue, REGISTER_LABELS, ValidationError
from .database import DATABASE_PATH, SCHEMA_VERSION, DatabaseError, read_initialized_at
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


def create_app(build=None, *, database_path: Path = DATABASE_PATH):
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
    store = Catalogue(database_path)

    def csrf_token():
        token = session.get("_csrf")
        if not token:
            token = secrets.token_urlsafe(32)
            session["_csrf"] = token
        return token

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def protect_writes():
        if request.method != "POST":
            return None
        supplied = request.form.get("_csrf", "")
        if (
            not supplied
            or not supplied.isascii()
            or not secrets.compare_digest(supplied, session.get("_csrf", ""))
        ):
            abort(403, description="The form expired. Reload the page and try again.")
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
            "default-src 'none'; style-src 'self'; script-src 'self'; base-uri 'none'; "
            "frame-ancestors 'self'; form-action 'self'"
        )
        return response

    def page_context(title, **extra):
        return {
            "sections": SECTIONS,
            "active": "settings",
            "title": title,
            "notice": session.pop("_status", None),
            **extra,
        }

    def completed(endpoint, message, **params):
        session["_status"] = message
        return redirect(url_for(endpoint, **params), code=303)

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

    def render_register(name, error=None, values=None, status=200):
        name = register_or_404(name)
        edit_id = (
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
        rows = store.list_register(
            name,
            request.args.get("q", ""),
            request.args.get("sort", "display_name"),
            request.args.get("direction", "asc"),
            request.args.get("field", "all"),
        )
        return (
            render_template(
                "settings.html",
                **page_context(
                    REGISTER_LABELS[name],
                    view="register",
                    register=name,
                    registers=REGISTER_LABELS,
                    rows=rows,
                    record=record,
                    values=values,
                    error=error,
                ),
            ),
            status,
        )

    @app.get("/")
    @app.get("/<section>")
    def page(section="overview"):
        if section not in SECTIONS:
            abort(404)
        if section == "settings":
            return render_template(
                "settings.html",
                **page_context("Settings", view="index", registers=REGISTER_LABELS),
            )
        return render_template(
            "shell.html", sections=SECTIONS, active=section, title=SECTIONS[section]
        )

    @app.get("/settings/<name>")
    def register(name):
        return render_register(name)

    @app.post("/settings/<name>/save")
    def save_register(name):
        register_or_404(name)
        try:
            store.save_register(name, request.form, request.form.get("id") or None)
        except ValidationError as error:
            return render_register(name, error=error, values=request.form, status=400)
        return completed("register", "Saved successfully.", name=name)

    @app.post("/settings/<name>/delete")
    def delete_register(name):
        register_or_404(name)
        record = store.get(name, request.form.get("id"))
        if not record:
            abort(409, description="Reload the register before deleting.")
        back = url_for("register", name=name)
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

    @app.post("/settings/device_classes/<owner>/attributes/save")
    def save_attribute(owner):
        try:
            store.save_definition(owner, request.form, request.form.get("id") or None)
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

    @app.get("/diagnostics")
    def diagnostics():
        try:
            marker = read_initialized_at(database_path)
        except DatabaseError:
            abort(503, description="Database diagnostics are unavailable.")
        return {**identity, "schema_version": SCHEMA_VERSION, "initialized_at": marker}

    return app
