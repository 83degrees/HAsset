"""Authenticated guided intent routes shared by migration and operational editing."""

from time import time
from uuid import uuid4

from flask import abort, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .active_catalogue_intent import confirm_active_intent, preview_active_intent, read_intent
from .catalogue import ValidationError
from .database import PREPARED_SCHEMA_VERSION, read_snapshot, table_is_activated
from .intent_editor import STEPS, edit_intent, editor_view
from .migration_intent import latest_migration_intent, preview_migration_intent, save_migration_intent
from .migration_review import _source_digest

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

    @app.route("/catalogue/intent", methods=["GET", "POST"])
    def catalogue_active_intent():
        return browse(False)

    @app.post("/catalogue/intent/confirm")
    def catalogue_active_intent_confirm():
        return confirm(False)
