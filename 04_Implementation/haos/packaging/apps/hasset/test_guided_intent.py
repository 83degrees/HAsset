"""Synthetic regression for rendered catalogue decisions and confirmation binding."""

import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from bulk_page_fixture import seed_bulk_page_fixture
from ingress_browser_fixture import seed_migration_decisions
from hasset.database import connect, initialize
from hasset.migration_review import prepare_migration, review_migration
from hasset.web import create_app


class GuidedIntentTests(TestCase):
    def test_migration_forms_bind_named_consequences_and_preserve_legacy_until_activation(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "synthetic.sqlite"
            initialize(path)
            seed_bulk_page_fixture(path)
            seed_migration_decisions(path)
            prepare_migration(path, command=str(uuid4()), source_digest=review_migration(path)["digest"],
                              prepared_by="synthetic")
            self.exercise_guide(path)

    def exercise_guide(self, path):
        base = "/settings/catalogue-migration"
        intent = base + "/intent"
        ingress = dict(headers={"X-Ingress-Path": "/api/hassio_ingress/synthetic", "X-Remote-User-ID": "synthetic"},
                       environ_overrides={"REMOTE_ADDR": "172.30.32.2"})
        client = create_app({}, database_path=path).test_client()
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
        post("preview", reason="Synthetic guided migration")
        for expected in ("Retired, ID reserved", "Synthetic migration Group", "Obsolete", "Recorded operands",
                         "Link retained on the same identity."):
            self.assertIn(expected, response.text)
        proof = token("preview")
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
