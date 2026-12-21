"""Local-only HTTP hops for browser regression testing; never use on HAOS."""

from contextlib import closing
from http.client import HTTPConnection
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import ssl
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from wsgiref.simple_server import WSGIRequestHandler, make_server

from hasset.database import initialize
from hasset.web import create_app

PREFIX = "/api/hassio_ingress/fixture"
SECOND_PREFIX = "/api/hassio_ingress/fixture-second"
initial_editor = "" if os.environ.get("ASTV_BASELINE") == "1" else "/new"
PRIVATE_NETWORKS = tuple(
    map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
)


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *_):
        pass


def proxy(port, environ, start, *, path=None, add=None, referrer_policy=None):
    headers = {
        name[5:].replace("_", "-").lower(): value
        for name, value in environ.items()
        if name.startswith("HTTP_")
    }
    headers.update(add or {})
    if environ.get("CONTENT_TYPE"):
        headers["content-type"] = environ["CONTENT_TYPE"]
    body = environ["wsgi.input"].read(int(environ.get("CONTENT_LENGTH") or 0))
    target = path or environ["PATH_INFO"]
    if environ["QUERY_STRING"]:
        target += "?" + environ["QUERY_STRING"]
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        connection.request(environ["REQUEST_METHOD"], target, body, headers)
        response = connection.getresponse()
        response_headers = [
            (name, value)
            for name, value in response.getheaders()
            if name.lower() not in {"connection", "transfer-encoding", "server", "date"}
        ]
        if referrer_policy:
            response_headers.append(("Referrer-Policy", referrer_policy))
        start(f"{response.status} {response.reason}", response_headers)
        return [response.read()]


def start_background(app):
    server = make_server("127.0.0.1", 0, app, handler_class=QuietHandler)
    Thread(target=server.serve_forever, daemon=True).start()
    return server


def seed_migration_decisions(path):
    from hasset.assets import AssetCatalogue
    from hasset.catalogue import Catalogue
    from hasset.database import connect
    from hasset.entities import EntityCatalogue
    from hasset.groups import GroupCatalogue
    from hasset.ha_associations import commit_association, preview_association
    from hasset.models import ModelCatalogue
    from hasset.reconciliation import findings_view
    from hasset.reconciliation_acceptances import action_preview, commit_action

    with connect(path) as db:
        model = db.execute("SELECT * FROM models").fetchone()
        domain = db.execute("SELECT id FROM domains WHERE code='light'").fetchone()[0]
        expected, asset = db.execute("""SELECT id,asset_id FROM expected_entities
            WHERE expected_entity_id='light.sensormaker1_001'""").fetchone()
        device = db.execute("SELECT id FROM ha_devices WHERE native_key='child'").fetchone()[0]
        entity = db.execute("SELECT id FROM ha_entities WHERE native_key='bulk-1'").fetchone()[0]
    assets = AssetCatalogue(path)
    assets.apply(asset, dict(action="edit", revision=assets.get(asset)["revision"],
                             display_name="Synthetic expected Device"))
    for kind, observation, target_kind, target in (
        ("devices", device, "asset", asset), ("entities", entity, "entity", expected),
    ):
        commit_association(preview_association(dict(kind=kind, action="create",
                           observation_id=observation, target_kind=target_kind, target_id=target), path), path)

    catalogue = Catalogue(path)
    group_class = catalogue.save_register("group_classes", dict(code="gr", display_name="Group"))
    controller = catalogue.save_register("controllers", dict(code="ct", display_name="Controller"))
    groups = GroupCatalogue(path)
    group = groups.commit(groups.preview(dict(kind="group", action="create", technical_id="migration",
                    group_class_id=group_class, controller_id=controller, domain_id=domain,
                    display_name="Synthetic migration Group")))
    groups.commit(groups.preview(dict(kind="membership", group_id=group,
                        revision=groups.get(group)["revision"], members=[f"asset_entity:{expected}"])))
    findings = findings_view({"expected_id": asset, "status": "all"}, path)["rows"]
    difference = next(row for row in findings if row.kind == "device_name")
    _, proof = action_preview("accept", difference.acceptance_key, path)
    commit_action(proof, note="Synthetic legacy naming acceptance", path=path)

    models = ModelCatalogue(path)
    flags = {}
    for index, (code, label, value) in enumerate((
        ("enabled", "Supports dimming", "1"), ("battery", "Battery powered", "0"), ("portable", "Portable", ""),
    )):
        field = catalogue.save_definition(model["device_class_id"], dict(
            code=code, display_name=label, display_order=str(index),
            value_type="boolean", classification="descriptive",
        ))
        flags[field] = value
    models.commit_preview(models.preview(dict(
        manufacturer_id=model["manufacturer_id"], device_class_id=model["device_class_id"],
        model_number=str(model["model_number"]), display_name=model["display_name"],
        revision=str(model["revision"]), attributes=flags,
    ), model_id=model["id"]))
    concurrent = models.commit_preview(models.preview(dict(manufacturer_id=model["manufacturer_id"],
        device_class_id=model["device_class_id"], model_number="2", display_name="Concurrent model", revision=None)))
    entities = EntityCatalogue(path)
    entities.commit(entities.preview(dict(kind="definition", model_id=concurrent, definition_id=None,
        action="create", domain_id=domain, suffix="", name="Concurrent entity")))
    assets.commit_preview(assets.preview(dict(event="created", model_id=concurrent, sequence="1")))


def main(mode, scheme, cert, key, browser_host="127.0.0.1"):
    address = IPv4Address(browser_host)
    if browser_host != "127.0.0.1" and not any(
        address in net for net in PRIVATE_NETWORKS
    ):
        raise ValueError(
            "Browser host must be loopback or a local RFC 1918 IPv4 address"
        )
    with TemporaryDirectory() as directory:
        db = Path(directory) / "synthetic.sqlite3"
        initialize(db)
        staged = os.environ.get("ASTV_STAGED_CASE") == "1"
        migration = os.environ.get("ASTV_MIGRATION_CASE") == "1"
        if staged or migration or os.environ.get("ASTV_BULK_PAGE_CASE") == "1":
            from bulk_page_fixture import seed_bulk_page_fixture

            seed_bulk_page_fixture(db, staged=staged, catalogue_details=migration)
        elif os.environ.get("ASTV_BASELINE") != "1":
            from hasset.catalogue import Catalogue
            from hasset import ha_refresh
            from ha_registry_fixture import browser_core_factory

            ha_refresh.CoreReads = browser_core_factory()
            from hasset.models import ModelCatalogue

            catalogue = Catalogue(db)
            catalogue.save_register("manufacturers", {
                "code": "test", "display_name": "Browser fixture",
                "model_number_min": "-100", "model_number_max": "100",
            })
            device_class = catalogue.save_register(
                "device_classes", {"code": "class", "display_name": "Browser class"}
            )
            catalogue.save_definition(device_class, {
                "code": "switch", "display_name": "Fixture switch", "display_order": "0",
                "value_type": "boolean", "classification": "descriptive", "is_required": "1",
            })
            ModelCatalogue(db).save_mask(device_class, [
                {"component_kind": kind}
                for kind in ("device_class_code", "manufacturer_code", "model_number")
            ])
        if staged:
            from uuid import uuid4

            from hasset.database import connect
            from hasset.staged_catalogue import Integration, ModelIntent, Selection, confirm, create_preview_copy, preview

            copy = db.with_name("staged.sqlite3")
            create_preview_copy(db, copy)
            db = copy
            with connect(db) as reader:
                model = reader.execute("SELECT id FROM models").fetchone()[0]
                definition = reader.execute("SELECT id FROM expected_entity_definitions").fetchone()[0]
                assets = [row[0] for row in reader.execute("SELECT id FROM physical_assets")]
            lights = Integration(str(uuid4()), "lights", "Synthetic lights", "lights")
            confirm(db, preview(db, reason="Catalogue-scale Ingress fixture", integrations=(lights,),
                                models=(ModelIntent(model, False, (lights.id,), ((definition, lights.id),)),),
                                selections=tuple(Selection(asset, (lights.id,)) for asset in assets)))
        if migration:
            seed_migration_decisions(db)
            from itsdangerous import TimestampSigner
            from hasset import intent_routes

            # Advance only synthetic application time, never the browser's
            # cookie handling or the authentication/confirmation code.
            elapsed = 0
            fixture_time = 1_800_000_000
            TimestampSigner.get_timestamp = lambda _: fixture_time + elapsed
            intent_routes.time = lambda: fixture_time + elapsed
            other_db = db.with_name("second.sqlite3")
            initialize(other_db)
            second_app = create_app({}, database_path=other_db)
        app = create_app({}, database_path=db, staged_fixture=staged)
        first_page = ("/staged/assets" if staged else "/settings/catalogue-migration" if migration
                      else f"/settings/controllers{initial_editor}")

        def backend(environ, start):
            # Model a connection from Supervisor; the fixture never sends HA requests.
            environ["REMOTE_ADDR"] = "172.30.32.2"
            if migration and environ["HTTP_X_INGRESS_PATH"] == SECOND_PREFIX:
                return second_app(environ, start)
            return app(environ, start)

        with start_background(backend) as app_server:

            def supervisor(environ, start):
                # Supervisor preserves the headers relevant to this check and
                # supplies authenticated identity after its session check.
                return proxy(
                    app_server.server_port,
                    environ,
                    start,
                    add={"x-remote-user-id": "synthetic-user"},
                )

            with start_background(supervisor) as supervisor_server:

                def core(environ, start):
                    nonlocal elapsed
                    if environ["REMOTE_ADDR"] != browser_host:
                        start("403 Forbidden", [])
                        return [b""]
                    path = environ["PATH_INFO"]
                    if path == "/":
                        start("200 OK", [("Content-Type", "text/html")])
                        return [
                            f'<iframe title="HAsset" src="{PREFIX}{first_page}"></iframe>'.encode()
                        ]
                    if migration and path == "/second":
                        start("200 OK", [("Content-Type", "text/html")])
                        return [f'<iframe title="HAsset" src="{SECOND_PREFIX}/settings/controllers/new"></iframe>'.encode()]
                    if migration and path.startswith("/fixture-clock/"):
                        elapsed = int(path.rsplit("/", 1)[-1])
                        start("204 No Content", [])
                        return [b""]
                    prefix = SECOND_PREFIX if migration and path.startswith(SECOND_PREFIX + "/") else PREFIX
                    if not path.startswith(prefix + "/"):
                        start("404 Not Found", [])
                        return [b""]
                    host = environ["HTTP_HOST"]
                    headers = {
                        "x-ingress-path": prefix,
                        "x-forwarded-host": environ.get("HTTP_X_FORWARDED_HOST")
                        or host,
                        "x-forwarded-proto": environ.get("HTTP_X_FORWARDED_PROTO")
                        or scheme,
                    }
                    # Model an upstream reverse proxy that rewrites Host before
                    # Core. This is a test case, not a claim about Nabu Casa.
                    if mode == "rewritten-host":
                        headers["host"] = "core.fixture.invalid"
                    origin = f"{scheme}://{host}"
                    supplied_origin = environ.get("HTTP_ORIGIN")
                    supplied_referrer = environ.get("HTTP_REFERER")
                    cookie_sent = any(
                        entry.strip().startswith(("hasset_ingress=", "hasset_settings="))
                        for entry in environ.get("HTTP_COOKIE", "").split(";")
                    )
                    origin_class = ("same-origin" if supplied_origin == origin else
                                    "null" if supplied_origin == "null" else "unexpected")
                    referrer_class = ("none" if not supplied_referrer else
                                      "origin" if supplied_referrer == origin + "/" else
                                      "ingress" if supplied_referrer.startswith(origin + prefix + "/") else "other")

                    def fixture_evidence(status, response_headers):
                        # Record the actual outer hop without trusting browser
                        # protocol metadata or exposing cookie contents.
                        if (environ["REQUEST_METHOD"] == "POST"
                                and not path.endswith("/editor-identifier")):
                            print(json.dumps({
                                "path": path[len(prefix):],
                                "status": int(status.partition(" ")[0]),
                                "session_cookie": cookie_sent,
                                "origin": origin_class,
                                "referrer": referrer_class,
                            }), flush=True)
                        return start(status, response_headers)

                    return proxy(
                        supervisor_server.server_port,
                        environ,
                        fixture_evidence,
                        path=path[len(prefix) :],
                        add=headers,
                        referrer_policy={
                            "origin-only": "origin",
                            "core-policy": "no-referrer",
                        }.get(mode),
                    )

                with make_server(
                    browser_host, 0, core, handler_class=QuietHandler
                ) as server:
                    if scheme == "https":
                        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                        context.load_cert_chain(cert, key)
                        server.socket = context.wrap_socket(
                            server.socket, server_side=True
                        )
                    print(server.server_port, flush=True)
                    server.serve_forever()


if __name__ == "__main__":
    main(*sys.argv[1:])
