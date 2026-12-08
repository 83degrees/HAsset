"""Authenticated Home Assistant Bulk Association workspace."""

from flask import abort, render_template, request
from itsdangerous import BadData, URLSafeTimedSerializer

from .catalogue import ValidationError
from .database import read_snapshot
from .ha_associations import AssociationPreviewChanged, _lookup_target
from .ha_bulk_associations import (
    MAX_PROOF, MAX_RAW_COMMANDS, PAGE_SIZE, build_proof, canonical, changed_pairs, commit_bulk,
    exact_page, inspect_selection, manual_page, selection, uuid_text, validate_proof,
)
from .ha_refresh import capture_status
from .ha_registers import observed

_TARGETS = {"entity": "Asset-derived Entity", "group": "Group-derived Entity", "asset": "Physical Asset"}
_VIEWS = ("exact", "devices", "expected", "observed")
_URL = "/home-assistant/bulk-association"


def _parse_pair(text):
    if len(text) > 90:
        raise ValueError("Invalid pair length.")
    return selection(text.split(":"))


def _submission():
    form = request.form
    if len(form) > 14 or any(len(form.getlist(key)) != 1 for key in form if key != "selected"):
        raise ValueError("Invalid form fields.")
    raw = form.getlist("selected")
    if len(raw) > MAX_RAW_COMMANDS:
        raise ValidationError("Too many submitted pairs. Form a smaller batch.")
    pairs = canonical([_parse_pair(value) for value in raw])
    query, view, target = form.get("q", ""), form.get("view", "exact"), form.get("target", "entity")
    context = form.get("generation", "")
    if len(query) > 128 or view not in _VIEWS or target not in _TARGETS or len(context) > 64:
        raise ValueError("Invalid search or paging context.")
    if form.get("target_context", target) != target:
        return dict(pairs=pairs, view="expected", target=target, manual={}, query="", page=1,
                    suggested=form.get("suggested") == "1", generation=context), "target"
    manual = {}
    for side in ("expected", "observed"):
        if value := form.get(side):
            manual[side] = uuid_text(value)
    page = form.get("page", "1")
    if not page.isascii() or not page.isdecimal() or len(page) > 6 or int(page) < 1:
        raise ValueError("Invalid page.")
    action = form.get("action", "")
    if len(action) > 100:
        raise ValueError("Invalid workspace action.")
    return dict(pairs=pairs, view=view, target=target, manual=manual, query=query, page=int(page),
                suggested=form.get("suggested") == "1", generation=context), action


def _context(capture):
    generation = capture["generation"]
    return f"{capture['epoch']}:{generation['id'] if generation else ''}"


def _initial():
    return dict(pairs=[], view="exact", target="entity", manual={}, query="", page=1, suggested=False)


def _manual_record(db, state, side):
    identifier = state["manual"].get(side)
    if not identifier:
        return None
    target = state["target"]
    if side == "observed":
        return observed(db, "devices" if target == "asset" else "entities", identifier)
    try:
        return _lookup_target(db, target, identifier)
    except ValidationError:
        return None


def register_bulk_routes(app, path, page_context, completed, load_confirmation, sign_context):
    signer = URLSafeTimedSerializer(app.secret_key, salt="hasset-bulk-association-v1")

    def workspace(db, state, capture, *, error=None, review=False, status=None, prior_proof=None):
        result = inspect_selection(db, state["pairs"], capture)
        state = state | {"pairs": result["pairs"], "generation": _context(capture)}
        changed = changed_pairs(prior_proof, result["items"]) if prior_proof else set()
        view, page = state["view"], state["page"]
        token = None
        if review and not result["errors"] and not error:
            try:
                token = signer.dumps(sign_context(build_proof(result, capture)))
                if len(token) > MAX_PROOF:
                    token = None
                    raise ValidationError("This confirmation is too large. Form a smaller batch.")
            except ValidationError as failure:
                error = str(failure)
        rows, more = [], False
        manual = {}
        if token is None:
            if view == "exact" and state["suggested"]:
                rows, more = exact_page(db, capture, state["query"], page)
            elif view == "devices":
                start = (page - 1) * PAGE_SIZE
                proposals = result["proposals"]
                rows, more = proposals[start:start + PAGE_SIZE], len(proposals) > start + PAGE_SIZE
            elif view in ("expected", "observed"):
                rows, more = manual_page(db, capture, state["target"], view, state["query"], page)
                manual = {side: _manual_record(db, state, side) for side in ("expected", "observed")}
        errors = [(pair, reason, _manual_record(db, {"target": pair[1], "manual": {"expected": pair[2]}}, "expected"),
                   observed(db, "devices" if pair[1] == "asset" else "entities", pair[3]))
                  for pair, reason in result["errors"]]
        device_count = sum(pair[1] == "asset" for pair in state["pairs"])
        return render_template(
            "ha_bulk_association.html",
            **page_context("Review bulk associations" if token else "Bulk Association", active="ha-bulk",
                           state=state, capture=capture, targets=_TARGETS, result=result, rows=rows,
                           more=more, manual=manual, errors=errors, error=error, token=token, changed=changed,
                           device_count=device_count, entity_count=len(state["pairs"]) - device_count),
        ), status or (409 if error or errors else 200)

    @app.get(_URL)
    def ha_bulk_association():
        with read_snapshot(path) as db:
            return workspace(db, _initial(), capture_status(db))

    @app.post(_URL)
    def ha_bulk_edit():
        try:
            state, action = _submission()
        except ValueError:
            abort(400, description="Reload Bulk Association and select current records.")
        except ValidationError as error:
            with read_snapshot(path) as db:
                return workspace(db, _initial(), capture_status(db), error=str(error))

        with read_snapshot(path) as db:
            capture = capture_status(db)
            if state["generation"] != _context(capture):
                state["page"] = 1
                return workspace(db, state, capture,
                                 error="The observation changed. Search again and review the current selection.")
            try:
                if action == "suggest":
                    state.update(view="exact", page=1, query="", suggested=True)
                elif action == "manual":
                    state.update(view="expected", page=1, query="", manual={})
                elif action == "target":
                    state.update(view="expected", page=1, query="", manual={})
                elif action in _VIEWS:
                    state.update(view=action, page=1, query="")
                elif action == "next":
                    state["page"] = min(999999, state["page"] + 1)
                elif action == "previous":
                    state["page"] = max(1, state["page"] - 1)
                elif action == "search":
                    state["page"] = 1
                elif action.startswith("pick:") and state["view"] in ("expected", "observed"):
                    side = state["view"]
                    state["manual"][side] = uuid_text(action[5:])
                    state.update(view="observed" if side == "expected" else "expected", page=1, query="")
                elif action.startswith("remove:"):
                    pair = _parse_pair(action[7:])
                    state["pairs"] = [value for value in state["pairs"] if value != pair]
                elif action.startswith("add:"):
                    pair = _parse_pair(action[4:])
                    state["pairs"] = canonical([*state["pairs"], pair])
                elif action == "add-manual":
                    if not all(state["manual"].get(side) for side in ("expected", "observed")):
                        raise ValidationError("Choose both records for the manual pair.")
                    pair = ("manual", state["target"], state["manual"]["expected"], state["manual"]["observed"])
                    state["pairs"] = canonical([*state["pairs"], pair])
                    state["manual"] = {}
                elif action not in ("review", "edit"):
                    abort(400, description="Choose a Bulk Association action.")
            except ValueError:
                abort(400, description="The selected pair is invalid.")
            except ValidationError as error:
                return workspace(db, state, capture, error=str(error))
            return workspace(db, state, capture, review=action == "review")

    def bad_confirmation():
        with read_snapshot(path) as db:
            return workspace(db, _initial(), capture_status(db), status=400,
                             error="Open a new bulk review before confirming.")

    @app.post(_URL + "/confirm")
    def ha_bulk_confirm():
        raw = request.form.get("preview", "")
        if (set(request.form) != {"_csrf", "preview"} or any(len(request.form.getlist(key)) != 1 for key in request.form)
                or not raw.isascii() or not 1 <= len(raw) <= MAX_PROOF):
            return bad_confirmation()
        try:
            proof, expired = load_confirmation(signer)
            validate_proof(proof)
        except (BadData, KeyError, TypeError, ValueError, ValidationError):
            return bad_confirmation()
        try:
            if expired:
                raise AssociationPreviewChanged("The confirmation expired. Review the current selection again.")
            entities, devices = commit_bulk(proof, path)
        except AssociationPreviewChanged as error:
            with read_snapshot(path) as db:
                state = _initial() | {"pairs": proof["pairs"]}
                return workspace(db, state, capture_status(db), error=str(error), prior_proof=proof)
        return completed("ha_bulk_association", f"Saved {entities} Entity associations and {devices} Device associations.")
