"""Serve the HAsset shell behind Home Assistant Ingress."""

from collections.abc import Callable
from pathlib import Path
import re

from flask import Flask, abort, render_template
from werkzeug.wrappers import Response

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
    def __init__(self, application: Callable) -> None:
        self.application = application

    def __call__(self, environ: dict, start_response: Callable):
        peer = environ.get("REMOTE_ADDR")
        user = environ.get("HTTP_X_REMOTE_USER_ID", "").strip()
        prefix = environ.get("HTTP_X_INGRESS_PATH", "")
        if peer != SUPERVISOR_PEER or not user or not INGRESS_PREFIX.fullmatch(prefix):
            return Response("Forbidden\n", status=403, mimetype="text/plain")(
                environ, start_response
            )
        environ["SCRIPT_NAME"] = prefix
        return self.application(environ, start_response)


def create_app(
    build: dict[str, str] | None = None, *, database_path: Path = DATABASE_PATH
) -> Flask:
    app = Flask(__name__)
    app.wsgi_app = Ingress(app.wsgi_app)
    identity = read_build() if build is None else build

    @app.after_request
    def set_headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self'; script-src 'self'; "
            "base-uri 'none'; frame-ancestors 'self'; form-action 'none'"
        )
        return response

    @app.get("/")
    @app.get("/<section>")
    def page(section="overview"):
        if section not in SECTIONS:
            abort(404)
        return render_template(
            "shell.html", sections=SECTIONS, active=section, title=SECTIONS[section]
        )

    @app.get("/diagnostics")
    def diagnostics():
        try:
            initialized_at = read_initialized_at(database_path)
        except DatabaseError:
            abort(503, description="Database diagnostics are unavailable.")
        return {**identity, "schema_version": SCHEMA_VERSION, "initialized_at": initialized_at}

    return app
