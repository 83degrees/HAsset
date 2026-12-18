"""Synthetic regressions for Group commands, membership and shared identities."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from html.parser import HTMLParser
import re
import sqlite3
import unittest
from unittest.mock import patch

from hasset.catalogue import ValidationError
from hasset.database import connect
from hasset.entity_impact import finish_entities, plan_entities, stage_entities, verify_entities
from hasset.group_impact import GROUP_ROWS, render_group, stage_groups
from hasset.groups import GroupCatalogue
from ingress_test_client import create_app
import test_entities


class MembershipForm(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.fields = {}
        self.members = {}
        self.feed(markup)

    def handle_starttag(self, tag, attributes):
        values = dict(attributes)
        if tag != "input" or not values.get("name"):
            return
        if values["name"] == "members":
            self.members[values["value"]] = "checked" in values
        else:
            self.fields[values["name"]] = values.get("value", "")


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_entities.EntityTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.groups = GroupCatalogue(self.fixture.path)
        self.domain = self.fixture.domain("light")
        self.group_class = self.ref("group_classes", "gr")
        self.controller = self.ref("controllers", "mh")

    def ref(self, table, code):
        return self.fixture.catalogue.save_register(table, dict(code=code, display_name=code))

    def form(self, technical_id="bedrm", **changes):
        return dict(dict(kind="group", action="create", technical_id=technical_id,
                         group_class_id=self.group_class, controller_id=self.controller,
                         domain_id=self.domain, display_name="Bedroom"), **changes)

    def create(self, technical_id="bedrm", **changes):
        return self.groups.commit(self.groups.preview(self.form(technical_id, **changes)))

    def preview(self, group_id, action, **fields):
        row = self.groups.get(group_id)
        return self.groups.preview(dict(row, group_id=group_id, action=action, **fields))

    def membership(self, group_id, *keys):
        row = self.groups.get(group_id)
        return self.groups.preview(dict(kind="membership", group_id=group_id,
                                        revision=row["revision"], members=keys))

    def ref_preview(self, table, key, code):
        ref = self.fixture.catalogue.get(table, key)
        values = dict(dict(ref), code=code)
        if table == "domains":
            return self.fixture.entities.preview(dict(kind="domain", domain_id=key, values=values))
        return self.groups.preview(dict(kind="reference", table=table, reference_id=key, values=values))

    def test_identifier_grammar_frozen_history_and_reference_dependencies(self):
        for bad in ("", "_initial", "last_", "Upper", " a", "dot.id", "９", "a" * 256):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.create(bad)
        longest = self.create("x" * (255 - len("light.grmh_")))
        self.assertEqual(len(self.groups.get(longest)["expected_entity_id"]), 255)
        with self.assertRaisesRegex(ValidationError, "255 characters"):
            self.create("x" * (256 - len("light.grmh_")))
        self.groups.commit(self.preview(longest, "delete"))
        group = self.create()
        self.assertEqual(self.groups.get(group)["expected_entity_id"], "light.grmh_bedrm")
        different_domain = self.fixture.domain("switch")
        with self.assertRaisesRegex(ValidationError, "Group identifier"):
            self.create(domain_id=different_domain)
        self.groups.commit(self.preview(group, "retire"))
        self.groups.commit(self.ref_preview("controllers", self.controller, "hv"))
        domain_preview = self.ref_preview("domains", self.domain, "lamp")
        self.fixture.entities.commit(domain_preview)
        self.assertEqual(self.groups.get(group)["expected_entity_id"], "light.grmh_bedrm")
        self.assertEqual(self.groups.list_groups({"status": "retired"})[0][0]["id"], group)
        for table, key in (("domains", self.domain), ("controllers", self.controller),
                           ("group_classes", self.group_class)):
            row = self.fixture.catalogue.get(table, key)
            with self.assertRaisesRegex(ValidationError, "dependencies"):
                self.fixture.catalogue.delete_register(table, key, row["revision"])
        self.groups.commit(self.preview(group, "reactivate"))
        current = self.groups.get(group)
        self.assertEqual(current["expected_entity_id"], "lamp.grhv_bedrm")
        self.assertEqual(len(current["history"]), 1)
        with self.assertRaisesRegex(ValidationError, "identifier history"):
            self.preview(group, "delete")

    def test_collision_in_both_directions_and_frozen_holder_release(self):
        self.fixture.definition(self.domain)
        class_id = self.ref("group_classes", "sensor")
        controller = self.ref("controllers", "maker1")
        first = self.create("001", group_class_id=class_id, controller_id=controller)
        self.groups.commit(self.preview(first, "retire"))
        with self.assertRaisesRegex(ValidationError, "Asset-derived .*Group-derived"):
            self.fixture.fixture.create()
        self.groups.commit(self.preview(first, "delete"))
        asset_id = self.fixture.fixture.create()
        with self.assertRaisesRegex(ValidationError, "Asset-derived .*Group-derived"):
            self.create("001", group_class_id=class_id, controller_id=controller)
        self.fixture.action(asset_id, "retired")
        with self.assertRaisesRegex(ValidationError, "retired"):
            self.create("001", group_class_id=class_id, controller_id=controller)
        audit = self.fixture.sql("SELECT event_kind FROM group_events WHERE group_id=? ORDER BY event_revision",
                                 (first,))
        self.assertEqual(audit, [("created",), ("retired",), ("deleted",)])

    def test_memberships_keep_identity_across_lifecycle_and_reject_inactive_cycle(self):
        self.fixture.definition(self.domain)
        asset = self.fixture.fixture.create()
        entity = self.fixture.rows()[0]["id"]
        first, second, third = (self.create(code) for code in ("first", "second", "third"))
        self.groups.commit(self.membership(first, f"group:{second}", f"asset_entity:{entity}"))
        self.groups.commit(self.membership(second, f"group:{third}", f"asset_entity:{entity}"))
        member_ids = {item["id"] for item in self.groups.get(first)["members"]}
        stale = self.membership(first)
        self.groups.commit(self.preview(first, "retire"))
        with self.assertRaisesRegex(ValidationError, "Reload"):
            self.groups.commit(stale)
        with self.assertRaisesRegex(ValidationError, "Reactivate"):
            self.membership(first)
        with self.assertRaisesRegex(ValidationError, "Reactivate"):
            self.preview(first, "delete")
        with self.assertRaisesRegex(ValidationError, "cycle"):
            self.membership(third, f"group:{first}")
        with self.assertRaisesRegex(ValidationError, "itself"):
            self.membership(third, f"group:{third}")
        with self.assertRaisesRegex(ValidationError, "only once"):
            self.membership(third, f"group:{first}", f"group:{first}")
        with self.assertRaisesRegex(ValidationError, "no longer available"):
            self.membership(third, f"asset_entity:{asset}")
        with self.assertRaisesRegex(ValidationError, "dependencies"):
            self.fixture.action(asset, "deleted")
        self.fixture.action(asset, "retired")
        self.groups.commit(self.preview(first, "reactivate"))
        self.assertEqual({item["id"] for item in self.groups.get(first)["members"]}, member_ids)
        self.assertEqual(next(row for row in self.groups.get(first)["members"]
                              if row["asset_entity_id"] == entity)["member_status"], "retired")
        rows, _, _ = self.groups.list_groups({})
        found = next(row for row in rows if row["id"] == first)
        self.assertEqual((found["active_members"], found["total_members"]), (1, 2))
        self.groups.commit(self.preview(second, "retire"))
        self.groups.commit(self.membership(first))
        self.assertEqual(self.groups.get(second)["status"], "retired")
        self.assertEqual(self.groups.get(second)["containing"], [])
        with self.assertRaisesRegex(ValidationError, "Reactivate"):
            self.preview(second, "delete")
        self.groups.commit(self.preview(second, "reactivate"))
        self.groups.commit(self.membership(second))
        self.fixture.action(asset, "deleted")
        self.groups.commit(self.preview(first, "delete"))
        self.assertEqual(self.fixture.sql(
            "SELECT count(*) FROM group_membership_events WHERE owner_group_id=?", (first,),
        ), [(4,)])

    def test_domain_rekeys_both_owner_types_rolls_back_late_failure_and_rejects_stale(self):
        self.fixture.definition(self.domain)
        self.fixture.fixture.create()
        group = self.create()
        preview = self.ref_preview("domains", self.domain, "lamp")
        snapshots = lambda: self.fixture.sql("SELECT * FROM expected_entity_identifiers ORDER BY expected_entity_id")
        before = snapshots()
        with patch("hasset.entity_impact.finish_groups", side_effect=RuntimeError("late fail")):
            with self.assertRaisesRegex(RuntimeError, "late fail"):
                self.fixture.entities.commit(preview)
        self.assertEqual(snapshots(), before)
        self.fixture.entities.commit(preview)
        self.assertTrue(all(row[0].startswith("lamp.") for row in snapshots()))
        self.assertEqual(self.groups.get(group)["revision"], 2)
        with self.assertRaises(ValidationError):
            self.fixture.entities.commit(preview)
        group_preview = self.ref_preview("group_classes", self.group_class, "gl")
        with patch("hasset.groups.stage_groups", side_effect=self.fail_after_stage):
            with self.assertRaisesRegex(RuntimeError, "staging failed"):
                self.groups.commit(group_preview)
        self.assertEqual(self.groups.get(group)["expected_entity_id"], "lamp.grmh_bedrm")
        self.groups.commit(group_preview)
        self.assertEqual(self.groups.get(group)["expected_entity_id"], "lamp.glmh_bedrm")

    @staticmethod
    def fail_after_stage(db, plan):
        stage_groups(db, plan)
        raise RuntimeError("staging failed")

    def test_competing_creates_and_result_digest(self):
        offer = self.groups.preview(self.form())
        with self.assertRaisesRegex(ValidationError, "stale"):
            self.groups.commit(dict(offer, digest="changed"))

        def use_offer(_):
            try:
                return self.groups.commit(offer)
            except ValidationError:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(bool(item) for item in executor.map(use_offer, range(2))), 1)

    def test_staged_final_state_allows_cross_source_swap(self):
        definition = self.fixture.definition(self.domain)
        self.fixture.fixture.create()
        group = self.create(
            "001_new", group_class_id=self.ref("group_classes", "sensor"),
            controller_id=self.ref("controllers", "maker1"),
        )
        old_group_id = self.groups.get(group)["expected_entity_id"]
        old_asset_id = self.fixture.rows(source_type="asset")[0]["expected_entity_id"]
        with connect(self.fixture.path, write=True) as db:
            old = dict(db.execute(GROUP_ROWS + " WHERE g.id=?", (group,)).fetchone())
            proposed = render_group(dict(old, technical_id="001"))
            plan = plan_entities(
                db, definition=dict(definition, suffix="new"),
                group_change={"key": group, "old": old, "new": proposed, "event": "edited", "cause": "edit"},
            )
            stage_entities(db, plan)
            db.execute("UPDATE expected_entity_definitions SET suffix='new',revision=revision+1 WHERE id=?",
                       (definition["id"],))
            finish_entities(db, plan, now=datetime.now(UTC).isoformat())
            verify_entities(db)
        self.assertEqual(self.groups.get(group)["expected_entity_id"], old_asset_id)
        self.assertEqual(self.fixture.rows(source_type="asset")[0]["expected_entity_id"], old_group_id)
        self.assertEqual(self.groups.get(group)["history"][0]["prior_expected_entity_id"], old_group_id)

    def test_restrict_cannot_substitute_for_deferred_reciprocal_no_action(self):
        with sqlite3.connect(":memory:", isolation_level=None) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("CREATE TABLE reservation (identifier TEXT PRIMARY KEY)")
            db.execute("""CREATE TABLE owner (identifier TEXT REFERENCES reservation(identifier)
                          ON UPDATE RESTRICT DEFERRABLE INITIALLY DEFERRED)""")
            db.execute("INSERT INTO reservation VALUES ('light.fixture')")
            db.execute("INSERT INTO owner VALUES ('light.fixture')")
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE reservation SET identifier='light.staged'")
            db.rollback()

    def test_membership_draft_survives_successive_filters_and_requires_confirmation(self):
        owner = self.create("owner")
        saved = f"group:{self.create('saved')}"
        first = f"group:{self.create('first')}"
        second = f"group:{self.create('second')}"
        self.groups.commit(self.membership(owner, saved))
        revision = self.groups.get(owner)["revision"]
        app = create_app({}, database_path=self.fixture.path)
        base = "https://fixture.test"
        headers = {"X-Remote-User-Id": "fixture-user", "X-Ingress-Path": "/api/hassio_ingress/groupsfixture"}
        environ = {"REMOTE_ADDR": "172.30.32.2"}
        path = f"/groups/{owner}/membership"

        with app.test_client() as client:
            def call(method, url=path, **kwargs):
                return client.open(url, method=method, base_url=base, headers=headers,
                                   environ_overrides=environ, **kwargs)

            def post(form, operation, search, changes=None):
                selected = dict(form.members, **(changes or {}))
                response = call("POST", data={
                    "_csrf": form.fields["_csrf"], "revision": form.fields["revision"],
                    "operation": operation, "q": search,
                    "members": [key for key, checked in selected.items() if checked],
                })
                self.assertEqual(response.status_code, 200)
                return response.text

            initial = MembershipForm(call("GET").text)
            self.assertTrue(initial.members[saved])
            self.assertEqual(call("POST", data={"operation": "filter"}).status_code, 403)
            filtered = MembershipForm(post(initial, "filter", "second", {saved: False, first: True}))
            self.assertNotIn(saved, filtered.members)
            self.assertEqual(filtered.members, {second: False, first: True})
            empty_markup = post(filtered, "filter", "nothing-matches", {second: True})
            self.assertIn("No available members match these filters.", empty_markup)
            self.assertIn("2 selected outside these filters", empty_markup)
            empty = MembershipForm(empty_markup)
            self.assertEqual(empty.members, {first: True, second: True})
            visible = MembershipForm(post(empty, "filter", "saved"))
            self.assertEqual(visible.members, {saved: False, first: True, second: True})
            self.assertEqual(visible.fields["revision"], str(revision))
            self.assertEqual(self.groups.get(owner)["revision"], revision)
            self.assertEqual(len(self.groups.get(owner)["members"]), 1)

            preview = post(visible, "", "saved")
            self.assertIn("2 add · 1 remove", preview)
            self.assertEqual(len(self.groups.get(owner)["members"]), 1)
            confirmation = MembershipForm(preview)
            result = call("POST", "/group-impact/confirm", data=confirmation.fields)
            self.assertEqual(result.status_code, 303)
            group = self.groups.get(owner)
            self.assertEqual(group["revision"], revision + 1)
            self.assertEqual({f"group:{row['member_group_id']}" for row in group["members"]}, {first, second})
            self.assertEqual([event["event_kind"] for event in group["membership_history"]].count("removed"), 1)
            stale = call("POST", data={
                "_csrf": visible.fields["_csrf"], "revision": visible.fields["revision"],
                "members": [first, second],
            })
            self.assertEqual(stale.status_code, 409)
            self.assertIn("changed in another session", stale.text)

    def test_union_filters_order_pagination_and_ingress_forms(self):
        self.fixture.definition(self.domain)
        asset_id = self.fixture.fixture.create()
        group = self.create()
        for i in range(26):
            self.create(f"bedrm{i:02d}")
        all_rows, page, pages = self.fixture.entities.list_entities({"q": "BEDRM", "page": 2})
        self.assertEqual((len(all_rows), page, pages), (2, 2, 2))
        self.assertEqual({row["source_type"] for row in self.fixture.entities.list_entities({"sort": "source_type"})[0]},
                         {"asset", "group"})
        self.assertEqual(len(self.fixture.rows(source_type="group", asset_id=asset_id)), 0)
        self.assertEqual(len(self.fixture.rows(asset_id=asset_id)), 1)
        entity = self.fixture.rows(asset_id=asset_id)[0]["id"]
        self.groups.commit(self.membership(group, f"asset_entity:{entity}"))

        app = create_app({}, database_path=self.fixture.path)
        prefix = "/api/hassio_ingress/groupsfixture"
        base = "https://fixture.test"
        headers = {"X-Remote-User-Id": "fixture-user", "X-Ingress-Path": prefix}
        environ = {"REMOTE_ADDR": "172.30.32.2"}
        with app.test_client() as client:
            def call(method, path, **kwargs):
                return client.open(path, method=method, base_url=base, headers=headers,
                                   environ_overrides=environ, **kwargs)

            register = call("GET", "/entities?source_type=group")
            self.assertIn(f"{prefix}/groups/{group}", register.text)
            self.assertNotIn(f"{prefix}/entities/{entity}", register.text)
            detail = call("GET", f"/entities/{entity}")
            self.assertIn(f"{prefix}/groups/{group}", detail.text)
            editor = call("GET", "/groups/new")
            self.assertEqual(editor.status_code, 200)
            self.assertLess(editor.text.index('content="same-origin"'), editor.text.index("<script"))
            token = re.search(r'name="_csrf" value="([^"]+)"', editor.text)[1]
            form = dict(self.form("from_ingress"), _csrf=token)
            self.assertEqual(call("POST", "/groups/new", data=dict(form, _csrf="")).status_code, 403)
            preview = call("POST", "/groups/new", data=form)
            self.assertEqual(preview.status_code, 200)
            self.assertIn("light.grmh_from_ingress", preview.text)
            self.assertEqual(self.groups.list_groups({"q": "from_ingress"})[0], [])
            artifact = re.search(r'name="preview" value="([^"]+)"', preview.text)[1]
            self.assertEqual(call("POST", "/group-impact/confirm", data={
                "_csrf": token, "preview": artifact,
            }).status_code, 303)
            self.assertEqual(len(self.groups.list_groups({"q": "from_ingress"})[0]), 1)


if __name__ == "__main__":
    unittest.main()
