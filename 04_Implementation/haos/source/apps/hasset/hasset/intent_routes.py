"""Authenticated guided intent routes shared by migration and operational editing."""

from time import time
from uuid import uuid4

from flask import abort, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.datastructures import MultiDict

from .active_catalogue_intent import confirm_active_intent, preview_active_intent, read_intent
from .catalogue import ValidationError
from .database import PREPARED_SCHEMA_VERSION, read_snapshot, table_is_activated
from .intent_editor import STEPS, edit_intent, editor_view
from .migration_intent import latest_migration_intent, preview_migration_intent, save_migration_intent
from .migration_review import _source_digest
from .register_ui import contextual_url_for

DRAFT_LIFETIME = 1800


def register_intent_routes(app, path, page_context, completed, load_confirmation, sign_context):
    draft_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-guided-intent-draft")
    review_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-guided-intent-review")

    def signed(signer, payload):
        app.jinja_env.globals["csrf_token"]()
        return signer.dumps(sign_context(payload))

    def read(signer, field="preview"):
        if field == "preview":
            payload, expired = load_confirmation(signer)
            if expired:
                raise BadSignature("expired review")
            return payload
        bound = signer.loads(request.form.get(field, ""), max_age=DRAFT_LIFETIME)
        if sign_context(bound["preview"]) != bound:
            raise BadSignature("binding mismatch")
        return bound["preview"]

    def read_draft(migration):
        draft = read(draft_signer, "draft")
        if draft["mode"] != migration:
            raise BadSignature("draft mode mismatch")
        if migration and not 0 <= time() - draft["opened_at"] <= DRAFT_LIFETIME:
            raise BadSignature("guided draft expired")
        return draft

    def browse(migration, *, error=None, code=200):
        endpoint = "catalogue_migration_intent" if migration else "catalogue_active_intent"
        if migration:
            with read_snapshot(path) as db:
                if db.execute("PRAGMA user_version").fetchone()[0] != PREPARED_SCHEMA_VERSION:
                    return redirect(url_for("catalogue_migration_review"), code=303)
                if table_is_activated(db):
                    return redirect(url_for("catalogue_active_intent"), code=303)
        saved = latest_migration_intent(path) if migration else read_intent(path)
        baseline = _source_digest(saved)
        draft = {"mode": migration, "baseline": baseline, "intent": saved, "reason": ""}
        if migration:
            draft["opened_at"] = time()
        step, focus = "integrations", ""
        for name, section in (("asset", "assets"), ("model", "models"), ("integration", "integrations")):
            if request.args.get(name):
                step, focus = section, request.args[name]
                break
        review, proof = None, None
        if request.method == "POST":
            try:
                draft = read_draft(migration)
            except BadSignature:
                abort(409, description="The draft expired. Reopen the editor to resume saved decisions.")
            if draft["baseline"] != baseline:
                abort(409, description="The saved decisions changed. Reopen the editor and review the latest intent.")
            step = request.form.get("step", "")
            focus = request.form.get("focus", "")[:100]
            action = request.form.get("action", "")
            if action.startswith("step:"):
                step, focus = action.removeprefix("step:"), ""
            if step not in STEPS or step == "retirements" and not migration:
                abort(400, description="Choose an available decision step.")
            if action == "open":
                focus = request.form.get("record", "")[:100]
            try:
                if action == "edit":
                    view = editor_view(path, draft["intent"], migration=migration, step=step, focus=focus)
                    focus = edit_intent(draft["intent"], view, request.form, migration=migration)
                elif action == "preview" and step == "review":
                    draft["reason"] = request.form.get("reason", "").strip()[:500]
                    command = str(uuid4())
                    preview = preview_migration_intent if migration else preview_active_intent
                    review, digest = preview(path, command=command, reason=draft["reason"], intent=draft["intent"])
                    if migration:
                        review = review["effects"]
                    proof = signed(review_signer, {"mode": migration, "command": command, "digest": digest,
                                                  "draft": _source_digest(draft)})
            except ValidationError as exc:
                error, code = str(exc), 422
            if migration and error is None and (
                action in {"open", "edit"} or action.startswith("step:") or proof is not None
            ):
                # Renew the unchanged CSRF session only after the write guard and
                # this bounded, session-bound migration draft have both passed.
                session.modified = True
        elif migration and request.method == "GET":
            # Opening the staged editor starts the draft with a full inactivity
            # window, even if the authenticated browser arrived with an old cookie.
            session.modified = True
        view = editor_view(path, draft["intent"], migration=migration, step=step, focus=focus)
        return render_template("guided_catalogue_intent.html", **page_context(
            "Review catalogue intent" if migration else "Catalogue Integration intent",
            active="settings" if migration else "models", migration=migration, endpoint=endpoint,
            editor=view, draft=signed(draft_signer, draft), reason=draft["reason"],
            proof=proof, review=review, error=error,
        )), code

    def confirm(migration):
        try:
            proof, draft = read(review_signer), read_draft(migration)
            if proof["mode"] != migration or proof["draft"] != _source_digest(draft):
                raise BadSignature("draft mismatch")
        except BadSignature:
            abort(409, description="This intent review expired or changed. Open a new preview.")
        args = {"command": proof["command"], "reason": draft["reason"], "intent": draft["intent"], "digest": proof["digest"]}
        try:
            if migration:
                revision = save_migration_intent(path, **args, reviewed_by=request.headers["X-Remote-User-ID"])
                return completed("catalogue_migration_intent", f"Catalogue intent review {revision} saved.")
            confirm_active_intent(path, **args)
        except ValidationError as error:
            abort(409, description=str(error))
        kind, _, identity = request.form.get("catalogue_node", "")[:64].partition("-")
        if kind in {"asset", "model"} and identity:
            return completed(f"{kind}_detail", "Catalogue intent saved.", **{f"{kind}_id": identity})
        return completed("catalogue_active_intent", "Catalogue intent saved.")

    @app.route("/settings/catalogue-migration/intent", methods=["GET", "POST"])
    def catalogue_migration_intent():
        return browse(True)

    @app.post("/settings/catalogue-migration/intent/confirm")
    def catalogue_migration_intent_confirm():
        return confirm(True)

    @app.route("/catalogue/<kind>/<identity>/integrations", methods=["GET", "POST"])
    def catalogue_record_integrations(kind, identity):
        if kind not in {"model", "asset"}:
            abort(404)
        with read_snapshot(path) as db:
            if not table_is_activated(db):
                abort(404)
        saved = read_intent(path)
        baseline = _source_digest(saved)
        draft = {"kind": kind, "identity": identity, "baseline": baseline, "intent": saved}
        step = "models" if kind == "model" else "assets"
        args = {f"{kind}_id": identity, "tab": "integrations"}

        def view_for(step, focus=identity):
            return editor_view(path, draft["intent"], migration=False, step=step, focus=focus)

        def screen(*, error=None, code=200, conflicts=(), transitions=None, review=None, proof=None):
            editor = view_for(step)
            record = (editor["models"] if kind == "model" else editor["assets"]).get(identity)
            if record is None:
                abort(404)
            return render_template("record_integrations.html", **page_context(
                record["display_name"] or record["generated_identifier"], active="models",
                view="detail", selection=f"{kind}-{identity}", kind=kind, identity=identity,
                editor=editor, record=record, draft=signed(draft_signer, draft),
                destination=contextual_url_for(f"{kind}_detail", **args), error=error,
                conflicts=conflicts, transitions=transitions or {}, review=review, proof=proof,
            )), code

        def save(command, digest):
            confirm_active_intent(path, command=command, reason="Edit record Integrations",
                                  intent=draft["intent"], digest=digest, baseline=baseline)
            return completed(f"{kind}_detail", "Integrations saved.", **args)

        if request.method == "GET":
            return screen()
        try:
            draft = read(draft_signer, "draft")
            if (draft.get("kind"), draft.get("identity"), draft.get("baseline")) != (kind, identity, baseline):
                raise BadSignature("record or baseline mismatch")
        except BadSignature:
            abort(409, description="This Integration draft expired or the saved settings changed. Reopen the record.")
        action = request.form.get("action")
        if action == "edit":
            return screen()
        if action == "confirm":
            try:
                proof = read(review_signer)
                if proof.get("draft") != _source_digest(draft):
                    raise BadSignature("record review mismatch")
                return save(proof["command"], proof["digest"])
            except BadSignature:
                abort(409, description="This Integration review expired. Review the current record again.")
            except ValidationError as error:
                return screen(error=str(error), code=409)

        try:
            editor = view_for(step)
            if action == "save":
                form = request.form.copy()
                form["concurrent"] = "yes" if form.get("concurrent") == "yes" else "no"
                # An empty selection is explicit in the scoped record form.
                form["no_selection"] = "yes"
                edit_intent(draft["intent"], editor, form, migration=False)
                draft["intent"]["survivors"] = []
            elif action == "choose_assets" and kind == "model":
                previous = set(draft.get("conflicts", ()))
                for asset in previous:
                    values = MultiDict({"selected": request.form.getlist(f"select:{asset}"), "no_selection": "yes"})
                    edit_intent(draft["intent"], view_for("assets", asset), values, migration=False)
            elif action == "choose_survivors":
                for key in draft.get("transitions", ()):
                    values = MultiDict({"survivor": request.form.get(f"survivor:{key}", ""),
                                        "survivor_reason": request.form.get(f"reason:{key}", "")})
                    if not values["survivor"]:
                        raise ValidationError("Choose how to retain each affected Entity identity.")
                    edit_intent(draft["intent"], view_for("survivors", key), values, migration=False)
            else:
                abort(400, description="Choose an available record editing action.")
            editor = view_for(step)
            model = editor["matrix"]
            valid = set(model["integrations"])
            requires_selection = any(editor["definitions"][definition]["status"] == "active"
                                     for definition, _ in model["cells"])
            conflicts = []
            if kind == "model":
                for asset, row in editor["assets"].items():
                    if row["model_id"] != identity:
                        continue
                    selection = editor["selections"].get(asset, ())
                    if (requires_selection and not selection or set(selection) - valid
                            or not model["concurrent"] and len(selection) > 1):
                        conflicts.append(asset)
            if conflicts:
                draft["conflicts"] = conflicts
                return screen(conflicts=conflicts)
            transition_view = view_for("survivors")
            selected = {f"{row['asset']}:{row['definition']}" for row in draft["intent"]["survivors"]}
            affected = {asset for asset, row in editor["assets"].items() if row["model_id"] == identity} if kind == "model" else {identity}
            transitions = {key: t for key, t in transition_view["transitions"].items()
                           if t["asset"] in affected and key not in selected}
            if transitions:
                draft["transitions"] = list(transitions)
                return screen(transitions=transitions)
            command = str(uuid4())
            review, digest = preview_active_intent(path, command=command, reason="Edit record Integrations",
                                                   intent=draft["intent"], baseline=baseline)
            consequences = review["consequences"]
            if any(consequences[key] for key in ("assets", "links", "memberships", "acceptances")):
                return screen(review=consequences, proof=signed(review_signer, {
                    "command": command, "digest": digest, "draft": _source_digest(draft),
                }))
            return save(command, digest)
        except ValidationError as error:
            return screen(error=str(error), code=422)

    @app.route("/catalogue/intent", methods=["GET", "POST"])
    def catalogue_active_intent():
        if request.method == "GET":
            for kind in ("model", "asset"):
                if identity := request.args.get(kind):
                    return redirect(contextual_url_for(f"{kind}_detail", **{f"{kind}_id": identity}, tab="integrations"), code=303)
        return browse(False)

    @app.post("/catalogue/intent/confirm")
    def catalogue_active_intent_confirm():
        return confirm(False)
