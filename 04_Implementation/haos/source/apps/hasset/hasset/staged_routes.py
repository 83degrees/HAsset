"""Authenticated inspection and joint association routes for the target catalogue."""

from dataclasses import asdict

from flask import abort, redirect, render_template, request, session
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .asset_entity_rows import entity_groups, replacement_options
from .assets import AssetCatalogue
from .catalogue import ValidationError
from .database import connect, read_snapshot
from .ha_bulk_associations import MAX_PROOF, PAGE_SIZE, _same_domain, canonical, selection, uuid_text
from .register_ui import contextual_url_for as url_for
from .staged_association import KINDS, Workspace, _digest, confirm
from .staged_inspection import Inspection
from .staged_links import require_preview_copy
from .staged_reconciliation_results import Reference
from .active_acceptance import acceptance_preview, confirm_acceptance
from .ha_associations import commit_association, preview_association


FINDING_LABELS = {"suggested_match": "Potential association", "association_claim": "Competing claim"}


def _page(rows, number):
    start = (number - 1) * PAGE_SIZE
    return rows[start:start + PAGE_SIZE], len(rows) > start + PAGE_SIZE


def _text(values, key, size=100):
    return values.get(key, "")[:size].strip()


def _number(values, key):
    return min(100000, max(1, values.get(key, 1, type=int)))


def _finding_key(result):
    return _digest(asdict(result.key))


def _proposal_page(workspace, state, result):
    context = Context(workspace, state)
    query = state["query"].casefold()
    proposals = [item for item in (*workspace.exact_proposals(), *result["devices"])
                 if context.proposal(item) and (query in item["expected"].casefold()
                                                   or query in item["actual"].display_label.casefold()
                                                   or query in item["actual"].identifier.casefold())]
    proposals.sort(key=lambda item: (item["expected"], item["pair"]))
    return _page(proposals, state["page"])


def _origin(args):
    name = _text(args, "origin") or "bulk"
    if name not in ("bulk", "asset", "integration", "reconciliation"):
        abort(400)
    expected_entity = _text(args, "expected_entity")
    if expected_entity:
        try:
            if name != "asset":
                raise ValueError
            uuid_text(expected_entity)
        except ValueError:
            abort(400, description="Choose an Expected Entity from an Asset.")
    return dict(name=name, value=_text(args, "value"), finding=_text(args, "finding", 64),
                expected_entity=expected_entity, expected_tab=name == "asset" and args.get("expected_tab") == "1",
                disposition=_text(args, "disposition"), category=_text(args, "category"),
                page=_number(args, "page"), display=_text(args, "display"), observed=_text(args, "observed"), asset=_text(args, "asset", 36),
                domain=_text(args, "domain") if "domain" in args else None, entry=_text(args, "entry"),
                entry_id=_text(args, "entry_id"), device=_text(args, "device"), direct=args.get("direct") == "1")


def _return_to(origin, *, confirmed=False):
    if origin["name"] == "asset":
        if origin.get("expected_tab"):
            return url_for("asset_detail", asset_id=origin["value"], tab="entities")
        if origin.get("expected_entity") and not confirmed:
            return url_for("staged_assets", node=f"expected-{origin['expected_entity']}")
        return url_for("staged_asset", asset=origin["value"])
    if origin["name"] == "integration":
        anchor = origin["observed"] or None
        if not origin["value"]:
            return url_for("staged_integration", unresolved=1, _anchor=anchor)
        return url_for("staged_integration", domain=origin["value"], _anchor=anchor)
    if origin["name"] == "reconciliation":
        return url_for("staged_findings", disposition=origin["disposition"], category=origin["category"],
                       asset=origin.get("asset"),
                       page=origin["page"], display=origin["display"])
    return url_for("staged_bulk")


class Context:
    def __init__(self, workspace, state):
        self.workspace = workspace
        self.origin = state["origin"]
        self.wide = state["wide"] or self.origin["name"] == "bulk"
        self.reference = Reference("asset", self.origin["value"])
        self.expected_tab = self.origin.get("expected_tab", False)
        self.expected_entity = self.origin.get("expected_entity") or ""
        self.expected_ref = Reference(KINDS["entity"], self.expected_entity)
        self.finding = next((row for row in workspace.projection.results
                             if self.origin["finding"] and _finding_key(row) == self.origin["finding"]), None)

    def actual(self, row):
        if self.expected_tab or self.expected_entity:
            pinned = self.origin.get("observed") if self.expected_tab else None
            if row.endpoint.kind != "ha_entity" or (pinned and pinned != f"ha_entity-{row.endpoint.id}"):
                return False
            if not self.expected_entity:
                return bool(pinned)
            return (self.expected(self.expected_ref) and _same_domain(
                self.workspace.expected[self.expected_ref].identifier, row.identifier))
        if self.wide:
            return True
        if self.origin["name"] == "integration":
            endpoint = f"{row.endpoint.kind}-{row.endpoint.id}"
            return ((row.domain or "") == self.origin["value"]
                    and self.origin["observed"] in ("", endpoint))
        if self.origin["name"] == "reconciliation":
            return self.finding is not None and row.endpoint in self.finding.references
        endpoint = f"{row.endpoint.kind}-{row.endpoint.id}"
        if self.origin.get("observed"):
            return endpoint == self.origin["observed"]
        if self.origin.get("device"):
            return row.device is not None and self.origin["device"] == f"ha_device-{row.device.id}"
        if self.origin.get("domain") is not None:
            return ((row.domain or "") == self.origin["domain"] and (row.entry_key or "") == self.origin["entry"]
                    and (row.entry_id or "") == self.origin.get("entry_id", "")
                    and (not self.origin["direct"] or row.endpoint.kind == "ha_device" or not row.device_key))
        expected = self.workspace.expected.get(row.linked_target)
        return (row.linked_target == self.reference or row.device_asset == self.reference
                or expected is not None and expected.owner == self.reference)

    def expected(self, reference):
        if self.expected_tab:
            row = self.workspace.expected.get(reference)
            pinned = self.origin["observed"]
            if (reference.kind != KINDS["entity"] or row is None or row.owner != self.reference
                    or row.state != "active" or reference in self.workspace.occupied
                    or (self.expected_entity and reference != self.expected_ref)):
                return False
            if not pinned:
                return bool(self.expected_entity)
            kind, _, identity = pinned.partition("-")
            actual = self.workspace.observed.get(Reference(kind, identity))
            return (kind == "ha_entity" and actual is not None and actual.state == "comparable"
                    and actual.linked_target is None and _same_domain(row.identifier, actual.identifier))
        if self.expected_entity:
            row = self.workspace.expected.get(reference)
            return (reference == self.expected_ref and row is not None and row.owner == self.reference
                    and row.state == "active" and reference not in self.workspace.occupied)
        if self.wide:
            return True
        if self.origin["name"] == "reconciliation":
            return self.finding is not None and reference in self.finding.references
        row = self.workspace.expected.get(reference)
        if self.origin["name"] == "asset":
            return reference == self.reference or row is not None and row.owner == self.reference
        if reference.kind == "asset":
            return True
        return bool(row and row.integration and self.workspace.comparison.integrations.get(row.integration.id)
                    == self.origin["value"])

    def proposal(self, item):
        _, kind, target, _ = item["pair"]
        reference = Reference(KINDS[kind], target)
        if self.expected_tab or self.expected_entity:
            return self.expected(reference) and self.actual(item["actual"])
        if self.origin["name"] == "integration" and (kind == "asset" or self.origin["observed"]):
            return self.actual(item["actual"])
        return self.actual(item["actual"]) or self.expected(reference)

    def check_review(self, items):
        if self.expected_tab and not all(self.proposal(item) for item in items):
            raise ValidationError("Review only Entity pairs for the selected Asset match line.")


def register_staged_routes(app, path, page_context, completed, load_confirmation, sign_context, *, fixture=True):
    prefix = "/staged" if fixture else "/catalogue"
    signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-staged-workspace-v1")
    review_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-staged-review-v1")
    acceptance_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-v2-acceptance-v1")
    unlink_signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-v2-unlink-v1")
    catalogue = AssetCatalogue(path)

    def page(title, view, workspace, **context):
        integration_names = {row["id"]: row["name"] for row in workspace.db.execute(
            "SELECT id,name FROM staged_integrations"
        )}
        entry_names = {row["id"]: row["title"] for row in workspace.db.execute("SELECT id,title FROM ha_config_entries")}
        device_domains = {ref: row.domain for ref, row in workspace.observed.items() if ref.kind == "ha_device"}

        def label(reference):
            if reference in workspace.observed:
                return workspace.observed[reference].display_label
            if reference in workspace.expected:
                return workspace.expected[reference].identifier
            if reference.kind == "asset" and reference.id in workspace.assets:
                return workspace.assets[reference.id]["generated_identifier"]
            if reference.kind == "integration":
                return integration_names.get(reference.id, reference.id)
            return reference.id

        def observed_evidence(row):
            return [value for value in (
                row.domain or "Unresolved integration",
                entry_names.get(row.entry_id),
                f"Entry {row.entry_key}" if row.entry_key else "No config entry",
                f"Subentry {row.subentry_key}" if row.subentry_key else None,
                f"Registry key {row.native_key}",
            ) if value]

        def expected_evidence(ref):
            row = workspace.expected.get(ref)
            if row:
                owner = label(row.owner) if row.owner != ref else "Group"
                return [owner, label(row.integration) if row.integration else None]
            asset = workspace.assets.get(ref.id)
            return [asset["label"], asset["model"]] if asset else []

        origin = context.get("state", {}).get("origin", {})
        selected = None
        if not fixture and origin.get("name") == "asset":
            selected = f"expected-{origin['expected_entity']}" if origin.get("expected_entity") else f"asset-{origin['value']}"
        return render_template("staged_inspection.html", **page_context(
            title if fixture else title.removeprefix("Staged ").replace(" staged ", " "),
            active="ha-staged" if fixture else "reconciliation" if view == "findings" else "assets",
            view=view, evidence=workspace.projection.evidence, staged_fixture=fixture,
            label=label, entry_names=entry_names, device_domains=device_domains, finding_labels=FINDING_LABELS,
            finding_key=_finding_key, observed_evidence=observed_evidence, expected_evidence=expected_evidence,
            selection=selected,
            **context,
        ))

    @app.get(prefix + "/assets")
    def staged_assets():
        if not fixture:
            context = page_context("Catalogue", active="catalogue")
            return render_template("catalogue.html", **context)
        with read_snapshot(path) as db:
            workspace = Workspace(db)
            search = _text(request.args, "search") or _text(request.args, "q")
            model_id = _text(request.args, "model_id")
            number = _number(request.args, "page")
            rows = sorted(workspace.assets.values(), key=lambda row: row["generated_identifier"])
            rows, more = _page([row for row in rows if (not model_id or model_id == row["model_id"])
                                and search.casefold() in row["generated_identifier"].casefold()], number)
            return page("Staged Assets", "assets", workspace, rows=rows, search=search, number=number,
                        more=more, model_id=model_id)

    @app.get(prefix + "/assets/<uuid:asset>")
    def staged_asset(asset):
        if not fixture:
            return redirect(url_for("asset_detail", asset_id=asset), code=303)
        with read_snapshot(path) as db:
            workspace = Workspace(db)
            asset = str(asset)
            if asset not in workspace.assets:
                abort(404)
            reference = Reference("asset", asset)
            inspection = Inspection(workspace.projection)
            coverage = [row for row in workspace.projection.integrations if row.asset == reference]
            contexts = [row for row in workspace.projection.findings(reference=reference, limit=PAGE_SIZE).rows
                        if row.key.kind == "unresolved_intent"]
            return page(workspace.assets[asset]["generated_identifier"], "asset", workspace, asset=asset,
                        tree=inspection.for_asset(reference), expected=inspection.expected_only(reference),
                        coverage=coverage, contexts=contexts, actual=())

    @app.get(prefix + "/integrations")
    @app.get(prefix + "/integrations/<domain>")
    def staged_integration(domain=None):
        with read_snapshot(path) as db:
            workspace = Workspace(db)
            inspection = Inspection(workspace.projection)
            domains = sorted(set(workspace.comparison.integrations.values()) | {
                row.domain or "" for row in workspace.projection.observed
            })
            if domain is None and "unresolved" not in request.args:
                return page("Staged Integrations", "integrations", workspace, domains=domains)
            domain = domain or ""
            if domain not in domains:
                abort(404)
            coverage = [row for row in workspace.projection.integrations if row.domain == domain]
            actual = [row for row in workspace.projection.actual_integrations if row.domain == domain]
            return page(domain or "Unresolved integration", "integration", workspace, domain=domain,
                        tree=inspection.for_integration(domain or None), coverage=coverage, actual=actual)

    @app.get(prefix + "/reconciliation")
    def staged_findings():
        with read_snapshot(path) as db:
            workspace = Workspace(db)
            disposition = _text(request.args, "disposition")
            category = _text(request.args, "category")
            display = _text(request.args, "display")
            number = _number(request.args, "page")
            projection = workspace.projection
            asset = _text(request.args, "asset", 36)
            reference = Reference("asset", asset) if asset else None
            findings = projection.findings(reference=reference, dispositions=(disposition,) if disposition else (),
                                           categories=(category,) if category else (),
                                           offset=(number - 1) * PAGE_SIZE, limit=PAGE_SIZE)
            return page("Staged Reconciliation", "findings", workspace, findings=findings, disposition=disposition,
                        category=category, display=display, number=number, scoped_asset=asset,
                        categories=sorted({row.category for row in projection.results
                                                                            if row.disposition != "coverage"}),
                        more=findings.filtered_counts.total > number * PAGE_SIZE)

    @app.get(prefix + "/bulk")
    def staged_bulk():
        with read_snapshot(path) as db:
            return page("Staged Bulk Association", "bulk", Workspace(db))

    def bound(token_signer, payload):
        # Issue a CSRF cookie before binding any authenticated form state.
        app.jinja_env.globals["csrf_token"]()
        token = token_signer.dumps(sign_context(payload))
        if len(token) > MAX_PROOF:
            raise ValidationError("The reviewed plan is too large. Select a smaller batch.")
        return token

    def load(token_signer):
        token = request.form.get("preview", "")
        if not token or len(token) > MAX_PROOF:
            abort(409, description="Reload the association workspace and review the selection again.")
        try:
            return load_confirmation(token_signer)
        except BadSignature:
            abort(409, description="The review is invalid or belongs to another session.")

    def render_workspace(workspace, state, result, error=None):
        context = Context(workspace, state)
        proposals, more = _proposal_page(workspace, state, result)
        kind = state["kind"]
        observed_kind = "ha_device" if kind == "asset" else "ha_entity"
        observed_query = state["actual_query"].casefold()
        actual = [row for row in workspace.observed_candidates(observed_kind) if context.actual(row)
                  and any(observed_query in value.casefold() for value in
                          (row.display_label, row.native_key, row.domain or "", row.entry_key or ""))]
        actual, more_actual = _page(sorted(actual, key=lambda row: (row.display_label, row.endpoint)), state["actual_page"])
        targets = [(ref, label) for ref, label in workspace.expected_candidates(kind)
                   if context.expected(ref) and state["expected_query"].casefold() in label.casefold()]
        targets, more_targets = _page(sorted(targets, key=lambda row: (row[1], row[0])), state["expected_page"])
        picked_observed = workspace.observed.get(Reference(observed_kind, state["actual"]))
        picked_target = Reference(KINDS[kind], state["target"]) if state["target"] else None
        manual_feedback = None
        if state["actual"] and state["target"]:
            try:
                _check_manual(workspace, state, ("manual", kind, state["target"], state["actual"]))
            except ValidationError as problem:
                manual_feedback = str(problem)
        return page("Review associations", "workspace", workspace, state=state, result=result, proposals=proposals,
                    actual=actual, targets=targets, back=_return_to(state["origin"]), error=error,
                    more=more, more_actual=more_actual, more_targets=more_targets,
                    picked_observed=picked_observed, picked_target=picked_target, manual_feedback=manual_feedback,
                    selected={tuple(pair) for pair in state["pairs"]},
                    selected_items={item["pair"]: item for item in result["items"]},
                    draft=bound(signer, state), can_widen=state["origin"]["name"] != "bulk"
                    and not (context.expected_entity or state["origin"].get("expected_tab")))

    @app.route(prefix + "/associations", methods=("GET", "POST"))
    def staged_workspace():
        with read_snapshot(path) as db:
            workspace = Workspace(db)
            evidence = workspace.projection.evidence
            stamp = [evidence.epoch, evidence.generation]
            if request.method == "GET":
                state = dict(origin=_origin(request.args), wide=False, pairs=[], stamp=stamp, query="", page=1,
                             kind="entity" if request.args.get("device") else "asset",
                             actual_query="", expected_query="", actual_page=1, expected_page=1,
                             actual="", target="")
                context = Context(workspace, state)
                if context.expected_tab:
                    state["kind"] = "entity"
                if context.expected_entity:
                    if not context.expected(context.expected_ref):
                        abort(409, description="This Expected Entity is unavailable or already linked.")
                    state.update(kind="entity", target=context.expected_entity)
                    if not context.origin.get("expected_tab"):
                        return render_workspace(workspace, state, workspace.inspect([]))
                reference_kind, _, identity = state["origin"]["observed"].partition("-")
                endpoint = workspace.observed.get(Reference(reference_kind, identity))
                if endpoint and Context(workspace, state).actual(endpoint):
                    state.update(actual=identity, kind="entity" if reference_kind == "ha_entity" else "asset")
                return render_workspace(workspace, state, workspace.inspect([]))
            state, expired = load(signer)
            if expired:
                abort(409, description="The workspace expired. Reopen it from its initiating view.")
            action = request.form.get("action", "")
            error = None
            if state["stamp"] != stamp:
                state.update(stamp=stamp, page=1, actual_page=1, expected_page=1, actual="",
                             target=state["origin"].get("expected_entity") or "")
                error = "Observation changed. Check the refreshed endpoints and review again."
            else:
                try:
                    _edit_selection(workspace, state, action)
                except (ValidationError, ValueError) as problem:
                    error = str(problem)
            result = workspace.inspect(state["pairs"])
            if result["removed"]:
                state["pairs"] = [pair for pair in state["pairs"] if tuple(pair) not in result["removed"]]
                error = error or "A derived Device selection was cleared. Review the selection again."
            if action == "review" and not error and not result["errors"] and result["items"]:
                try:
                    Context(workspace, state).check_review(result["items"])
                except ValidationError as problem:
                    return render_workspace(workspace, state, result, str(problem))
                proof, effects = workspace.review(result, with_effects=True)
                return page("Confirm staged associations", "review", workspace, state=state, result=result,
                            back=_return_to(state["origin"]), draft=bound(signer, state), effects=effects,
                            proof=bound(review_signer, dict(operation="confirm-links", command=proof, state=state)))
            return render_workspace(workspace, state, result, error)

    @app.post(prefix + "/associations/confirm")
    def staged_confirm():
        reviewed, expired = load(review_signer)
        if reviewed.get("operation") != "confirm-links":
            abort(409, description="Review the association selection again.")
        state = reviewed["state"]
        if not expired:
            try:
                def check_scope(workspace, items):
                    Context(workspace, state).check_review(items)

                _, links = confirm(path, reviewed["command"], check_scope=check_scope)
            except ValidationError as error:
                problem = str(error)
            else:
                summary = "staged association" if fixture else "association"
                session["_status"] = f"Confirmed {len(links)} {summary}{'s' if len(links) != 1 else ''}."
                return redirect(_return_to(state["origin"], confirmed=True), code=303)
        else:
            problem = "The review expired. Review the current links before confirming."
        with read_snapshot(path) as db:
            workspace = Workspace(db)
            result = workspace.inspect(state["pairs"])
            state["pairs"] = [pair for pair in state["pairs"] if tuple(pair) not in result["removed"]]
            return render_workspace(workspace, state, result, problem), 409

    def staged_create_asset():
        domain = _text(request.args, "domain")
        with read_snapshot(path) as db:
            workspace = Workspace(db)
            command = error = None
            if request.method == "POST":
                try:
                    values = {key: request.form.get(key) for key in ("model_id", "sequence", "display_name", "serial_number", "notes")}
                    asset = catalogue.preview(dict(values, event="created"), db=db)
                    command = bound(review_signer, dict(operation="create-fixture-asset", domain=domain,
                                                        command=asset["command"], digest=asset["digest"]))
                except ValidationError as problem:
                    error = str(problem)
                else:
                    return page("Confirm staged Asset creation", "create_asset", workspace, asset=asset, proof=command)
            return page("Create staged Asset", "create_asset", workspace, models=catalogue.options()["models"],
                        domain=domain, error=error, asset=None)

    def staged_confirm_asset():
        reviewed, expired = load(review_signer)
        if expired or reviewed.get("operation") != "create-fixture-asset":
            abort(409, description="Review the Asset creation again.")
        try:
            with connect(path, write=True) as db:
                require_preview_copy(db)
                asset = catalogue.commit_preview(reviewed, db=db)
        except ValidationError as error:
            abort(409, description=str(error))
        return completed("staged_asset", "Staged Asset created. Associations require separate review.", asset=asset)

    if fixture:
        app.add_url_rule(prefix + "/assets/create", view_func=staged_create_asset, methods=("GET", "POST"))
        app.add_url_rule(prefix + "/assets/create/confirm", view_func=staged_confirm_asset, methods=("POST",))
    else:
        @app.route(prefix + "/acceptance", methods=("GET", "POST"))
        def active_acceptance():
            if request.method == "GET":
                action = _text(request.args, "action")
                try:
                    row, details = acceptance_preview(path, _text(request.args, "finding", 64), action)
                except ValidationError as error:
                    abort(409, description=str(error))
                return render_template("active_comparison_action.html", **page_context(
                    "Confirm comparison acceptance" if action == "accept" else "Confirm acceptance withdrawal",
                    active="reconciliation", row=row, action=action, proof=bound(acceptance_signer, details),
                ))
            proof, expired = load(acceptance_signer)
            if expired:
                abort(409, description="The comparison review expired. Open it again.")
            try:
                confirm_acceptance(path, proof, note=_text(request.form, "note", 1000) or None,
                                   actor=request.headers["X-Remote-User-ID"])
            except ValidationError as error:
                abort(409, description=str(error))
            return completed("staged_findings", "Comparison review saved.")

        @app.route(prefix + "/assets/<uuid:asset_id>/entities/<line_key>/<action>", methods=("GET", "POST"))
        def asset_entity_review(asset_id, line_key, action):
            if action not in {"association", "reconciliation", "change"}:
                abort(404)
            asset_id = str(asset_id)
            back = url_for("asset_detail", asset_id=asset_id, tab="entities")
            with read_snapshot(path) as db:
                workspace = Workspace(db)
                if asset_id not in workspace.assets:
                    abort(404)
                line = next((row for _, rows in entity_groups(workspace, asset_id, actions=False)
                             for row in rows if row.key == line_key), None)
                if line is None or (action != "reconciliation" and not line.association_id):
                    abort(404)
                options = replacement_options(workspace, asset_id, line) if action == "change" else ((), ())
                observed_at = workspace.projection.evidence.captured_at
                generation = workspace.projection.evidence.generation
                freshness = workspace.projection.evidence.freshness
            if action == "change" and not any(options):
                abort(409, description="No eligible replacement is currently available.")
            proof = None
            impact = None
            if request.method == "POST":
                if action != "change":
                    abort(405)
                if request.form.get("preview"):
                    reviewed, expired = load(unlink_signer)
                    if expired or reviewed.get("asset_entity_review") != [asset_id, line_key, line.association_id]:
                        abort(409, description="The reviewed association changed or expired. Review the change again.")
                    try:
                        commit_association(reviewed, path)
                    except ValidationError as error:
                        abort(409, description=str(error))
                    return completed("asset_detail", "Association changed.", asset_id=asset_id, tab="entities")

                choice_kind, _, identity = request.form.get("replacement", "").partition(":")
                observed, expected = line.actual.endpoint.id, line.expected.endpoint.id
                if choice_kind == "actual" and identity in {key for _, key in options[0]}:
                    observed = identity
                elif choice_kind == "expected" and identity in {key for _, key in options[1]}:
                    expected = identity
                else:
                    abort(400, description="Choose an eligible replacement from this Asset's review.")
                command = dict(kind="entities", action="reassign", observation_id=observed,
                               target_kind="entity", target_id=expected)
                try:
                    preview = preview_association(command, path)
                except ValidationError as error:
                    abort(409, description=str(error))
                impact = preview["impact"]
                observed_at = preview["evidence"]["captured_at"]
                generation = preview["evidence"]["generation"]
                freshness = preview["evidence"]["freshness"]
                if ([row["id"] for row in impact["removed"]] != [line.association_id]
                        or preview["evidence"]["freshness"] != "current"):
                    abort(409, description="The association or observation changed. Review the current links.")
                proof = bound(unlink_signer, dict(
                    command=preview["command"], digest=preview["digest"], freshness=preview["evidence"]["freshness"],
                    asset_entity_review=[asset_id, line_key, line.association_id],
                ))

            title = {"association": "Association details", "reconciliation": "Reconciliation details",
                     "change": "Change association"}[action]
            return render_template("asset_entity_review.html", **page_context(
                title, active="assets", selection=f"asset-{asset_id}", line=line,
                action=action, options=options, impact=impact, proof=proof, back=back,
                observed_at=observed_at, generation=generation, freshness=freshness,
            ))

        @app.route(prefix + "/associations/remove", methods=("GET", "POST"))
        def active_remove_association():
            if request.method == "GET":
                kind, identifier = _text(request.args, "kind"), _text(request.args, "id", 64)
                try:
                    preview = preview_association({
                        "kind": kind, "observation_id": identifier, "action": "remove",
                        "target_kind": None, "target_id": None,
                    }, path)
                except ValidationError as error:
                    abort(409, description=str(error))
                try:
                    origin_asset = uuid_text(request.args["asset"]) if request.args.get("asset") else None
                except ValueError:
                    abort(400, description="Choose a valid Asset.")
                expected_tab = request.args.get("expected_tab") == "1"
                if expected_tab:
                    link, = preview["impact"]["removed"]
                    if kind != "entities" or link["id"] != request.args.get("link") or link["target_kind"] != "entity":
                        abort(409, description="The selected Entity association changed.")
                    with read_snapshot(path) as db:
                        owner = db.execute("SELECT asset_id FROM expected_entity_identities WHERE id=?",
                                           (link["target_id"],)).fetchone()
                    if not owner or owner["asset_id"] != origin_asset:
                        abort(409, description="This Entity association belongs to another Asset.")
                proof = bound(unlink_signer, {"command": preview["command"], "digest": preview["digest"],
                                             "freshness": preview["evidence"]["freshness"] if preview["evidence"] else None,
                                             "asset": origin_asset, "expected_tab": expected_tab})
                return render_template("active_comparison_action.html", **page_context(
                    "Confirm association removal", active="reconciliation", association=preview["impact"], proof=proof,
                    selection=_text(request.args, "node", 150) if origin_asset else None,
                    back=url_for("asset_detail", asset_id=origin_asset, tab="entities" if expected_tab else None)
                    if origin_asset else url_for("staged_bulk"),
                ))
            proof, expired = load(unlink_signer)
            if expired:
                abort(409, description="The association review expired. Open it again.")
            if proof.get("command", {}).get("action") != "remove":
                abort(409, description="Review this removal again.")
            try:
                commit_association(proof, path)
            except ValidationError as error:
                abort(409, description=str(error))
            if proof.get("asset"):
                return completed("asset_detail", "Association removed.", asset_id=proof["asset"],
                                 tab="entities" if proof.get("expected_tab") else None)
            return completed("staged_bulk", "Association removed.")


def _check_manual(workspace, state, pair):
    item = workspace._consider(pair)
    context = Context(workspace, state)
    if not (context.actual(item["actual"]) and context.expected(Reference(KINDS[pair[1]], pair[2]))):
        raise ValidationError("Review only Entity pairs for the selected Asset match line." if context.expected_tab
                              else "Widen the scope before adding this pair.")
    for selected in state["pairs"]:
        if tuple(selected[1:]) == pair[1:] and selected[0] != "derived":
            raise ValidationError("This pair is already selected.")
        if pair[1] != "asset" and (pair[1:3] == tuple(selected[1:3]) or
                                   selected[1] != "asset" and pair[3] == selected[3]):
            raise ValidationError("Another selected pair claims an endpoint.")
        if pair[1] == selected[1] == "asset" and pair[3] == selected[3] and selected[0] == "manual":
            raise ValidationError("Another manual pair already claims this Device.")


def _edit_selection(workspace, state, action):
    form = request.form
    command, _, value = action.partition(":")
    expected_entity = state["origin"].get("expected_entity")
    expected_tab = state["origin"].get("expected_tab")
    if ((expected_entity or expected_tab)
            and (command in {"widen", "narrow"} or (expected_entity and command == "target" and value != expected_entity)
                 or (command == "search" and form.get("kind") != "entity"))):
        raise ValidationError("This review is scoped to the selected Asset match line." if expected_tab
                              else "This review is scoped to the selected Expected Entity.")
    if command in ("widen", "narrow"):
        state.update(wide=command == "widen", page=1, actual_page=1, expected_page=1)
    elif command == "search":
        kind = form.get("kind", "")
        if kind not in KINDS:
            raise ValidationError("Choose a supported pair type.")
        if kind != state["kind"]:
            state.update(actual="", target="")
        state.update(query=_text(form, "query"), kind=kind, actual_query=_text(form, "actual_query"),
                     expected_query=_text(form, "expected_query"), page=1, actual_page=1, expected_page=1)
    elif command in ("page", "actual_page", "expected_page"):
        state[command] = min(100000, max(1, int(value)))
    elif command in ("actual", "target"):
        identity = uuid_text(value)
        if expected_tab:
            context = Context(workspace, state)
            if command == "actual":
                row = workspace.observed.get(Reference("ha_entity", identity))
                eligible = (row is not None and row.state == "comparable" and row.linked_target is None
                            and context.actual(row))
            else:
                eligible = context.expected(Reference(KINDS["entity"], identity))
            if not eligible:
                raise ValidationError("Choose an eligible endpoint for the selected Asset match line.")
        state[command] = identity
    elif command in ("apply_page", "select_page"):
        page, _ = _proposal_page(workspace, state, workspace.inspect(state["pairs"]))
        visible = {item["pair"] for item in page}
        values = form.getlist("proposal")
        if len(values) > PAGE_SIZE:
            raise ValidationError("Only proposals on the displayed page can be selected.")
        requested = {selection(value.split(",")) for value in values}
        if not requested <= visible:
            raise ValidationError("The displayed proposals changed. Review the current page.")
        wanted = visible if command == "select_page" else requested
        retained = [pair for pair in state["pairs"] if tuple(pair) not in visible]
        selected = canonical([*retained, *wanted])
        state["pairs"] = selected
    elif command == "remove":
        pair = selection(value.split(","))
        state["pairs"] = [row for row in state["pairs"] if tuple(row) != pair]
    elif command == "manual":
        pair = selection(("manual", state["kind"], state["target"], state["actual"]))
        _check_manual(workspace, state, pair)
        state["pairs"] = canonical([*state["pairs"], pair])
