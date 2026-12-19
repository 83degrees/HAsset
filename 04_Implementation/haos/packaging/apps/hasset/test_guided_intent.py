"""Synthetic regression for rendered catalogue decisions and confirmation binding."""

import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from itsdangerous import TimestampSigner
from bulk_page_fixture import seed_bulk_page_fixture
from ingress_browser_fixture import seed_migration_decisions
from hasset.catalogue import Catalogue
from hasset.database import connect, initialize
from hasset.migration_review import prepare_migration, review_migration
from ingress_test_client import create_app


class GuidedIntentTests(TestCase):
    def test_guided_confirmation_fails_closed_and_restarts_on_a_fresh_review(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "synthetic.sqlite"
            initialize(path)
            prepare_migration(path, command=str(uuid4()), source_digest=review_migration(path)["digest"],
                              prepared_by="synthetic")
            self.now = 1_800_000_000
            with (patch.object(TimestampSigner, "get_timestamp", lambda _: self.now),
                  patch("hasset.intent_routes.time", lambda: self.now)):
                self.exercise_invalid_confirmations(path)

    def exercise_invalid_confirmations(self, path):
        base = "/settings/catalogue-migration"
        intent = base + "/intent"
        confirm = intent + "/confirm"
        prefix = "/api/hassio_ingress/synthetic"
        headers = {"X-Ingress-Path": prefix, "X-Remote-User-ID": "synthetic"}
        ingress = dict(headers=headers, base_url="https://fixture.invalid",
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        app = create_app({}, database_path=path)
        client = app.test_client()

        def fields(response, *names):
            self.assertEqual(response.status_code, 200)
            return {name: re.search(fr'name="{name}" value="([^"]+)"', response.text)[1] for name in names}

        def open_review():
            editor = client.get(intent, **ingress)
            return fields(editor, "_csrf", "draft")

        def preview(draft):
            response = client.post(intent, data=dict(draft, step="review", action="preview",
                                                     reason="Synthetic guard checks"), **ingress)
            return fields(response, "_csrf", "draft", "preview")

        def status(form, expected, **options):
            response = client.post(confirm, data=form, **(ingress | options))
            self.assertEqual(response.status_code, expected)
            with connect(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM catalogue_migration_reviews").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM catalogue_activation").fetchone()[0], 0)
            return response

        old_session = fields(client.get("/settings/controllers/new", **ingress), "_csrf")
        self.now += 899
        opened = open_review()
        self.assertEqual(opened["_csrf"], old_session["_csrf"])
        self.now += 2
        proof = preview(opened)
        status({key: proof[key] for key in ("draft", "preview")}, 403)
        status(dict(proof, _csrf="invalid"), 403)
        status(dict(proof, preview=proof["preview"] + "!"), 409)
        status(proof, 403, headers=headers | {"Origin": "https://other.invalid"})
        status(proof, 403, headers=headers | {"X-Remote-User-ID": "someone-else"})
        other = ingress | {"headers": headers | {"X-Ingress-Path": prefix + "-other"}}
        other_form = fields(client.get(intent, **other), "_csrf")
        status(proof | other_form, 409, **other)
        self.now += 601
        status(proof, 409)
        self.now += 300
        self.assertIn("Reopen the migration editor", status(proof, 403).text)
        status(proof | fields(client.get(intent, **ingress), "_csrf"), 409)

        draft = open_review()
        for increment in (600, 600, 599):
            self.now += increment
            draft = preview(draft)
        self.now += 2
        status(draft, 409)

        proof = preview(open_review())
        Catalogue(path).save_register("domains", {"code": "auditfixture", "display_name": "Synthetic change"})
        status(proof, 409)
        proof = preview(open_review())
        # A new App instance changing the in-memory signing key rejects the
        # old browser form while leaving the schema and saved state alone.
        app.wsgi_app = create_app({}, database_path=path).wsgi_app
        status(proof, 403)
        fresh = preview(open_review())
        self.assertEqual(client.post(confirm, data=fresh, **ingress).status_code, 303)
        with connect(path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 12)
            self.assertEqual(db.execute("SELECT count(*) FROM catalogue_migration_reviews").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM catalogue_activation").fetchone()[0], 0)

    def test_migration_forms_bind_named_consequences_and_preserve_legacy_until_activation(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "synthetic.sqlite"
            initialize(path)
            seed_bulk_page_fixture(path)
            seed_migration_decisions(path)
            prepare_migration(path, command=str(uuid4()), source_digest=review_migration(path)["digest"],
                              prepared_by="synthetic")
            self.now = 1_800_000_000
            with (patch.object(TimestampSigner, "get_timestamp", lambda _: self.now),
                  patch("hasset.intent_routes.time", lambda: self.now)):
                self.exercise_guide(path)

    def exercise_guide(self, path):
        base = "/settings/catalogue-migration"
        intent = base + "/intent"
        ingress = dict(headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        client = create_app({}, database_path=path).test_client()
        self.assertEqual(client.get(base, **ingress).status_code, 200)
        self.now += 241
        response = client.get(intent, **ingress)
        self.assertEqual(response.status_code, 200)

        def token(name):
            match = re.search(fr'name="{name}" value="([^"]*)"', response.text)
            self.assertIsNotNone(match, name)
            return match[1]

        def choose(label):
            match = re.search(r'<option value="([^"]*)"[^>]*>\s*' + re.escape(label), response.text)
            self.assertIsNotNone(match, label)
            return match[1]

        def post(action, *, step=None, focus="", endpoint=intent, status=200, **fields):
            nonlocal response
            draft = token("draft")
            response = client.post(endpoint, data=dict(_csrf=token("_csrf"), draft=draft, action=action,
                                   step=step or token("step"), focus=focus, **fields), **ingress)
            self.assertEqual(response.status_code, status, response.text[-2500:])
            return draft

        for code in ("lights", "bridge"):
            post("open", record="new")
            post("edit", focus="new", code=code, name=code.title(), domain=code, active="yes")
        lights, bridge = choose("Lights · lights"), choose("Bridge · bridge")
        post("step:models")
        with connect(path) as db:
            model = db.execute("SELECT id FROM models WHERE generated_identifier='sensormaker1'").fetchone()[0]
            definition = db.execute("SELECT id FROM expected_entity_definitions WHERE model_id=?", (model,)).fetchone()[0]
            concurrent = db.execute("SELECT id FROM models WHERE generated_identifier='sensormaker2'").fetchone()[0]
            concurrent_def = db.execute("SELECT id FROM expected_entity_definitions WHERE model_id=?", (concurrent,)).fetchone()[0]
        post("open", record=choose("sensormaker1"))
        post("edit", focus=model, concurrent="no", applicable=[lights, bridge])
        self.assertIn("Definition applicability matrix", response.text)
        self.assertIn('aria-label="Synthetic entity — Lights"', response.text)
        post("edit", focus=model, concurrent="no", applicable=[lights, bridge], cell=f"{definition}:{lights}")
        post("open", record=choose("sensormaker2"))
        post("edit", focus=concurrent, concurrent="yes", applicable=[lights, bridge])
        post("edit", focus=concurrent, concurrent="yes", applicable=[lights, bridge],
             cell=[f"{concurrent_def}:{lights}", f"{concurrent_def}:{bridge}"])
        post("step:assets")
        post("open", record=choose("sensormaker1 · All active Assets"))
        post("edit", focus=model, selected=lights, apply_model="yes")
        asset = choose("sensormaker1_001")
        post("open", record=asset)
        self.assertIn("Ambiguous confirmed evidence", response.text)
        self.assertIn('type="radio" name="selected"', response.text)
        post("edit", focus=asset, selected=bridge)
        concurrent_asset = choose("sensormaker2_001")
        post("open", record=concurrent_asset)
        self.assertIn('type="checkbox" name="selected"', response.text)
        post("edit", focus=concurrent_asset, selected=[lights, bridge])
        post("step:survivors")
        pair = choose("sensormaker2_001 · Concurrent entity")
        post("open", record=pair)
        survivor = re.search(r'<option value="([^"]+)"[^>]*>\s*light.sensormaker2_001\s*→ Lights', response.text)[1]
        post("edit", focus=pair, survivor=survivor, survivor_reason="Synthetic identity decision")
        post("step:retirements")
        held = choose("light.sensormaker1_001")
        post("open", record=held)
        post("edit", focus=held, approve="yes", retirement_reason="Synthetic review")
        post("step:review")
        self.now += 451
        post("preview", reason="Synthetic guided migration")
        for expected in ("Retired, ID reserved", "Synthetic migration Group", "Obsolete", "Recorded operands",
                         "Link retained on the same identity."):
            self.assertIn(expected, response.text)
        proof = token("preview")
        self.now += 217
        draft = post("confirm", endpoint=intent + "/confirm", status=303, preview=proof)
        response = client.get(intent, **ingress)
        post("step:retirements")
        self.assertIn("Retirement approved", response.text)
        refused = client.post(intent, data=dict(_csrf=token("_csrf"), draft=draft, action="step:assets"), **ingress)
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(client.get("/catalogue/assets", **ingress).status_code, 404)
        activation = client.get(base + "/activation-inventory?confirm=1", **ingress)
        self.assertEqual(activation.status_code, 200)
        self.assertIn("Confirm catalogue activation", activation.text)
        self.assertIn("Synthetic migration Group", activation.text)
        restarted = create_app({}, database_path=path).test_client()
        after = restarted.get(base + "/activation-inventory", **ingress)
        self.assertEqual(after.status_code, 200)
        self.assertIn("Saved catalogue intent review 1", after.text)
