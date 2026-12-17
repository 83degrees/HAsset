"""Plan and confirm staged catalogue commands against an isolated database copy.

There are no App routes to these commands. Confirmation changes only staged tables.
"""

from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
import json
import re
import sqlite3
from uuid import UUID, uuid4, uuid5

from .catalogue import DOMAIN_CODE, ValidationError
from .database import _catalogue_digest, connect, read_snapshot, table_is_activated
from .entity_impact import render_entity_id
from .ha_refresh import capture_status
from .ha_registers import reconciliation_observations


@dataclass(frozen=True)
class Integration:
    id: str
    code: str
    name: str
    domain: str
    active: bool = True


@dataclass(frozen=True)
class ModelIntent:
    id: str
    concurrent: bool
    integrations: tuple[str, ...]
    cells: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Selection:
    asset: str
    integrations: tuple[str, ...]


@dataclass(frozen=True)
class Survivor:
    asset: str
    definition: str
    entity: str
    integration: str
    reason: str | None = None


@dataclass(frozen=True)
class Entity:
    id: str
    asset: str
    definition: str
    integration: str | None
    concurrent: bool
    active: bool
    identifier: str

    @property
    def key(self):
        return self.asset, self.definition, self.integration if self.concurrent else None


@dataclass(frozen=True)
class Impact:
    before: Entity | None
    after: Entity
    association: tuple[str, str, str] | None
    memberships: tuple[str, ...]
    acceptances: tuple[str, ...]


@dataclass(frozen=True)
class LegacyExpectation:
    id: str
    asset: str
    definition: str
    identifier: str
    disposition: str
    reason: str | None
    target: Entity | None


@dataclass(frozen=True)
class Plan:
    command: str
    reason: str
    source: bytes
    integrations: tuple[Integration, ...]
    models: tuple[ModelIntent, ...]
    selections: tuple[Selection, ...]
    survivors: tuple[Survivor, ...]
    suggestions: tuple[Survivor, ...]
    unresolved_assets: tuple[str, ...]
    legacy_expectations: tuple[LegacyExpectation, ...]
    impacts: tuple[Impact, ...]


def _uuid(value):
    try:
        valid = str(UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        valid = False
    if not valid:
        raise ValidationError("Use a canonical UUID for every staged identity.")


def _unique_map(items, key, label):
    result = {key(item): item for item in items}
    if len(result) != len(items):
        raise ValidationError(f"Duplicate {label}.")
    return result


def _stage_rows(db):
    return {
        row["id"]: Entity(row["id"], row["asset_id"], row["definition_id"], row["integration_id"],
                          bool(row["concurrent"]), bool(row["active"]), row["identifier"])
        for row in db.execute("SELECT * FROM staged_expected_entities")
    }


def retained_selection_rows(db):
    """Return active selections and the latest history for retired Assets."""
    return db.execute("""SELECT asset_id,integration_id FROM staged_asset_selections
        UNION
        SELECT prior.asset_id,prior.integration_id
        FROM staged_retired_asset_selections prior
        JOIN physical_assets a ON a.id=prior.asset_id AND a.status='retired'
        JOIN staged_commands c ON c.id=prior.command_id
        WHERE NOT EXISTS (SELECT 1 FROM staged_asset_selections s WHERE s.asset_id=prior.asset_id)
          AND c.revision=(SELECT max(cmd.revision) FROM staged_retired_asset_selections prev
                         JOIN staged_commands cmd ON cmd.id=prev.command_id WHERE prev.asset_id=prior.asset_id)
        ORDER BY 1,2""")


def _source(db):
    tables = [row[0] for row in db.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name"
    )]
    return _catalogue_digest(db, tables)


def _targets(db, integrations, models, selections):
    assets = {row["id"]: row for row in db.execute("SELECT * FROM physical_assets")}
    definitions = {row["id"]: dict(row) for row in db.execute(
        """SELECT d.*, domain.code AS domain_code
            FROM expected_entity_definitions d JOIN domains domain ON domain.id=d.domain_id"""
    )}
    model_ids = {row[0] for row in db.execute("SELECT id FROM models")}
    active = {item.id for item in integrations.values() if item.active}
    for model in models.values():
        scope = set(model.integrations)
        if model.id not in model_ids or type(model.concurrent) is not bool:
            raise ValidationError("Model intent requires an existing Model and a concurrency setting.")
        if len(scope) != len(model.integrations) or not scope <= active:
            raise ValidationError("Model applicability requires distinct active Integrations.")
        if len(set(model.cells)) != len(model.cells):
            raise ValidationError("Duplicate definition applicability.")
        for definition, integration in model.cells:
            if (definition not in definitions or definitions[definition]["model_id"] != model.id
                    or integration not in scope):
                raise ValidationError("Definition applicability is outside its owning Model matrix.")

    targets = defaultdict(dict)
    unresolved = []
    for asset_id, selection in selections.items():
        asset = assets.get(asset_id)
        if asset is None or asset["model_id"] not in models:
            raise ValidationError("Asset selections require a configured Model.")
        if asset["status"] == "retired":
            previous = {row[0] for row in db.execute(
                """SELECT integration_id FROM staged_asset_selections WHERE asset_id=?
                    UNION ALL
                    SELECT h.integration_id FROM staged_retired_asset_selections h
                    JOIN staged_commands c ON c.id=h.command_id
                    WHERE h.asset_id=? AND NOT EXISTS(
                        SELECT 1 FROM staged_asset_selections s WHERE s.asset_id=h.asset_id
                    ) AND c.revision=(
                        SELECT max(other.revision) FROM staged_retired_asset_selections prior
                        JOIN staged_commands other ON other.id=prior.command_id
                        WHERE prior.asset_id=h.asset_id
                    )""", (asset_id, asset_id),
            )}
            if previous != set(selection.integrations):
                raise ValidationError("A retired Asset keeps its last selections as history.")
            continue
        model = models[asset["model_id"]]
        selected = set(selection.integrations)
        if (len(selected) != len(selection.integrations) or not selected <= set(model.integrations)
                or (not model.concurrent and len(selected) > 1)):
            raise ValidationError("Invalid Asset Integration selection for its Model.")
        for definition_id, integration_id in sorted(model.cells):
            definition = definitions[definition_id]
            if integration_id not in selected or definition["status"] != "active":
                continue
            if model.concurrent:
                suffix = "_".join(filter(None, (integrations[integration_id].code, definition["suffix"])))
                definition = dict(definition, suffix=suffix)
            name = render_entity_id(definition, asset)
            targets[(asset_id, definition_id)][integration_id] = (model.concurrent, name)
    for asset_id, asset in sorted(assets.items()):
        model = models.get(asset["model_id"])
        if (model is not None and asset["status"] == "active"
                and any(definitions[definition]["status"] == "active" for definition, _ in model.cells)
                and not (selections.get(asset_id) and selections[asset_id].integrations)):
            unresolved.append(asset_id)
    return targets, tuple(unresolved)


def _observations(db):
    linked = {}
    comparable = {}
    is_fresh = capture_status(db)["freshness"] == "current"
    for row in reconciliation_observations(db, "entities"):
        identity = row["expected_uuid"]
        if identity is None:
            continue
        linked[identity] = (row["association_id"], row["id"], row["identifier"])
        if is_fresh and row["presence"] == "Present" and row["scope_reason"] == "In scope":
            comparable[identity] = row["integration_key"]
    return linked, comparable


def transition_options(pair, requested, rows, source, comparable, integrations):
    exclusive = next((row.id for row in rows if not row.concurrent), None)
    concurrent = {row.integration: row.id for row in rows if row.concurrent}
    if next(iter(requested.values()))[0] and (exclusive or (source and not rows)):
        original = exclusive or source["id"]
        choices = tuple(Survivor(*pair, original, key) for key in sorted(set(requested) - concurrent.keys()))
        supported = [choice for choice in choices if integrations[choice.integration].domain == comparable.get(original)]
        return "split", choices, supported[0] if len(supported) == 1 else None
    if not next(iter(requested.values()))[0] and not exclusive and concurrent:
        choices = tuple(Survivor(*pair, identity, next(iter(requested))) for identity in sorted(concurrent.values()))
        return "contract", choices, None
    return None, (), None


def _choose_group(pair, requested, rows, source, approval, comparable, integrations, command, *, explicit):
    """Preserve existing anchors and return target rows plus a split suggestion, if supported."""
    pair_anchor = next((row for row in rows if not row.concurrent), None)
    concurrent_anchors = {row.integration: row for row in rows if row.concurrent}
    concurrent = next(iter(requested.values()))[0]
    transition, choices, suggestion = transition_options(pair, requested, rows, source, comparable, integrations)
    chosen = {}
    if transition == "split":
        original = pair_anchor.id if pair_anchor else source["id"]
        decision = approval if explicit else approval or suggestion
        if decision is None or not any((decision.entity, decision.integration) == (item.entity, item.integration) for item in choices):
            raise ValidationError(f"Select a valid representation for retained identity {original}.")
        chosen[decision.integration] = original
    elif transition == "contract":
        if approval is None or not any((approval.entity, approval.integration) == (item.entity, item.integration) for item in choices):
            raise ValidationError(f"Confirm the surviving identity for Asset {pair[0]}, definition {pair[1]}.")
        chosen[approval.integration] = approval.entity
    elif approval:
        raise ValidationError("Survivor selection does not match an identity transition.")

    result = []
    for integration, (_, name) in sorted(requested.items()):
        existing = concurrent_anchors.get(integration) if concurrent else pair_anchor
        identity = chosen.get(integration)
        if identity is None and existing:
            identity = existing.id
        if identity is None and source and not rows and not concurrent:
            identity = source["id"]
        if identity is None:
            identity = str(uuid5(UUID(command), ":".join((*pair, integration if concurrent else "exclusive"))))
        result.append(Entity(identity, *pair, integration, concurrent, True, name))
    return result, suggestion


def _review_legacy_expectations(legacy, final, models, selections):
    applicability = defaultdict(set)
    for model in models.values():
        for definition, integration in model.cells:
            applicability[model.id, definition].add(integration)

    review = []
    for (asset, definition), source in legacy.items():
        identity = source["id"]
        model_id = source["model_id"]
        target = final.get(identity)
        reason = None
        if source["status"] == "retired":
            disposition = "retired"
            reason = "Retired in the legacy catalogue."
        elif target is not None and target.active:
            disposition = "mapped"
        else:
            disposition = "held"
            applicable = applicability.get((model_id, definition))
            selection = selections.get(asset)
            if model_id not in models:
                reason = "Model intent is unconfigured."
            elif not applicable:
                reason = "Definition has no Integration applicability."
            elif selection is None or not selection.integrations:
                reason = "Asset has no Integration selection."
            elif applicable.isdisjoint(selection.integrations):
                reason = "Definition has no applicable cell for the selected Integrations."
            else:
                reason = "The target does not retain this legacy identity."
        review.append(LegacyExpectation(
            identity, asset, definition, source["expected_entity_id"], disposition, reason,
            target if disposition == "mapped" else None,
        ))
    return tuple(review)


def legacy_expectations(db):
    return {
        (row["asset_id"], row["definition_id"]): row for row in db.execute(
            """SELECT l.id,i.asset_id,i.definition_id,l.expected_entity_id,l.status,a.model_id
                FROM expected_entities l JOIN expected_entity_identities i ON i.id=l.id
                JOIN physical_assets a ON a.id=i.asset_id
                ORDER BY i.asset_id,i.definition_id"""
        )
    }


def _project(db, command, targets, current, integrations, survivors, models, selections, *, explicit):
    activated = table_is_activated(db)
    legacy = legacy_expectations(db) if not activated else {}
    groups = defaultdict(list)
    for row in current.values():
        groups[(row.asset, row.definition)].append(row)
    linked, comparable = _observations(db)
    registry_before = {
        row["id"]: Integration(row["id"], row["code"], row["name"], row["domain"], bool(row["active"]))
        for row in db.execute("SELECT * FROM staged_integrations")
    }
    changed_integrations = {
        item.id for item in integrations.values()
        if registry_before.get(item.id) != item
    }
    final = {identity: replace(row, active=False) for identity, row in current.items()}
    suggestions = []
    for pair, target in sorted(targets.items()):
        source = legacy.get(pair)
        rows, suggestion = _choose_group(
            pair, target, groups[pair], source if source and source["status"] == "active" else None,
            survivors.pop(pair, None), comparable, integrations, command, explicit=explicit,
        )
        if suggestion is not None:
            suggestions.append(suggestion)
        for row in rows:
            final[row.id] = row
    if survivors:
        raise ValidationError("Survivor selection refers to an unaffected identity.")

    legacy_review = _review_legacy_expectations(legacy, final, models, selections)
    mapped = {row.id for row in legacy_review if row.disposition == "mapped"}
    claims = {}
    for row in db.execute("SELECT * FROM expected_entity_identifiers"):
        if row["group_id"] is not None:
            claims[row["expected_entity_id"]] = ("group", row["group_id"])
        elif row["asset_entity_id"] not in mapped and (not activated or row["asset_entity_id"] not in current):
            claims[row["expected_entity_id"]] = ("entity", row["asset_entity_id"])
    anchors = set()
    for row in sorted(final.values(), key=lambda item: item.id):
        owner = ("entity", row.id)
        holder = claims.get(row.identifier)
        if holder is not None and holder != owner:
            if holder[0] == "group":
                label = db.execute("SELECT display_name FROM groups WHERE id=?", (holder[1],)).fetchone()
            else:
                held = final.get(holder[1])
                label = db.execute("SELECT generated_identifier FROM physical_assets WHERE id=?", (held.asset,)).fetchone() if held else db.execute(
                    """SELECT a.generated_identifier FROM expected_entity_identities i
                       JOIN physical_assets a ON a.id=i.asset_id WHERE i.id=?""", (holder[1],)).fetchone()
            asset = db.execute("SELECT generated_identifier FROM physical_assets WHERE id=?", (row.asset,)).fetchone()[0]
            reserved = f"{'Group' if holder[0] == 'group' else 'Asset'} {label[0]}" if label else "an existing identity"
            raise ValidationError(f"Identifier {row.identifier} is reserved by {reserved} ({holder[1]}); requested by Asset {asset} ({row.id}).")
        claims[row.identifier] = owner
        if row.key in anchors:
            raise ValidationError(f"Two staged identities would claim the same key for {row.id}.")
        anchors.add(row.key)

    impacts = []
    for identity, after in sorted(final.items()):
        before = current.get(identity)
        previous = legacy.get((after.asset, after.definition))
        if before is None and previous and previous["id"] == identity:
            before = Entity(identity, after.asset, after.definition, None, False,
                            previous["status"] == "active", previous["expected_entity_id"])
        if current.get(identity) == after and after.integration not in changed_integrations:
            continue
        memberships = tuple(row[0] for row in db.execute(
            "SELECT id FROM group_memberships WHERE asset_entity_id=? ORDER BY id", (identity,)
        ))
        association = linked.get(identity)
        acceptances = tuple(row[0] for row in db.execute(
            """SELECT a.id FROM reconciliation_acceptances a
                LEFT JOIN group_memberships m ON m.id=a.membership_id
                WHERE m.asset_entity_id=? OR a.entity_association_id=? OR a.member_association_id=?
                ORDER BY a.id""",
            (identity, association[0] if association else None, association[0] if association else None),
        ))
        impacts.append(Impact(before, after, association, memberships, acceptances))
    return tuple(impacts), tuple(suggestions), legacy_review


def _plan(db, command, reason, integrations, models, selections, survivors, *, migration_source=None):
    if migration_source is None and not db.execute("SELECT 1 FROM staged_preview_copy").fetchone():
        raise ValidationError("Create an isolated database copy for staged catalogue preview.")
    _uuid(command)
    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError("Supply a reason for the staged command.")
    integrations = tuple(sorted(integrations, key=lambda item: item.id))
    models = tuple(sorted(models, key=lambda item: item.id))
    selections = tuple(sorted(selections, key=lambda item: item.asset))
    survivors = tuple(sorted(survivors, key=lambda item: (item.asset, item.definition)))
    registry = _unique_map(integrations, lambda item: item.id, "Integration identity")
    _unique_map(integrations, lambda item: item.code, "Integration code")
    _unique_map([item for item in integrations if item.active], lambda item: item.domain, "active HA domain")
    for item in integrations:
        _uuid(item.id)
        if (not re.fullmatch(r"[a-z0-9]{1,64}", item.code) or not item.name.strip()
                or item.name != item.name.strip() or "\0" in item.name
                or len(item.domain) > 64 or not DOMAIN_CODE.fullmatch(item.domain)
                or type(item.active) is not bool):
            raise ValidationError("Invalid Integration code, name, active status or canonical HA domain.")
    if not {row[0] for row in db.execute("SELECT id FROM staged_integrations")} <= registry.keys():
        raise ValidationError("Retire an Integration explicitly instead of removing its identity.")
    if db.execute("SELECT 1 FROM staged_commands WHERE id=?", (command,)).fetchone():
        raise ValidationError("This staged command has already been applied.")
    current = _stage_rows(db)
    model_intent = _unique_map(models, lambda item: item.id, "Model intent")
    asset_selections = _unique_map(selections, lambda item: item.asset, "Asset selection")
    targets, unresolved = _targets(db, registry, model_intent, asset_selections)
    impacts, suggestions, legacy_review = _project(
        db, command, targets, current, registry,
        _unique_map(survivors, lambda item: (item.asset, item.definition), "survivor decision"),
        model_intent, asset_selections, explicit=migration_source is not None,
    )
    unresolved_assets = set(unresolved) | {row.asset for row in legacy_review if row.disposition == "held"}
    source = _source(db) if migration_source is None else migration_source
    return Plan(command, reason, source, integrations, models, selections, survivors,
                suggestions, tuple(sorted(unresolved_assets)), legacy_review, impacts)


def create_preview_copy(source, destination):
    """Create a new isolated copy of a synthetic database, leaving the source read-only."""
    with destination.open("xb"):
        pass
    try:
        with connect(source) as original, closing(sqlite3.connect(destination)) as copy, copy:
            original.backup(copy)
            copy.execute("INSERT OR IGNORE INTO staged_preview_copy VALUES(1)")
    except Exception:
        destination.unlink()
        raise


def preview(path, *, reason, integrations, models, selections, survivors=()):
    """Preview a complete replacement of staged intent against an isolated copy."""
    with read_snapshot(path) as db:
        return _plan(db, str(uuid4()), reason, integrations, models, selections, survivors)


def _save_intent(db, plan):
    db.execute(
        """INSERT INTO staged_retired_asset_selections
            SELECT ?,s.asset_id,s.integration_id FROM staged_asset_selections s
            JOIN physical_assets a ON a.id=s.asset_id WHERE a.status='retired'""",
        (plan.command,),
    )
    for table in ("staged_asset_selections", "staged_definition_integrations", "staged_definitions",
                  "staged_model_integrations", "staged_models"):
        db.execute(f"DELETE FROM {table}")
    reserved = {item.code for item in plan.integrations}
    for identity, in db.execute("SELECT id FROM staged_integrations ORDER BY id").fetchall():
        temporary = uuid4().hex
        while temporary in reserved:
            temporary = uuid4().hex
        reserved.add(temporary)
        db.execute("UPDATE staged_integrations SET code=?,active=0 WHERE id=?", (temporary, identity))
    db.executemany(
        """INSERT INTO staged_integrations(id,code,name,domain,active) VALUES(?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET code=excluded.code,name=excluded.name,
                domain=excluded.domain,active=excluded.active""",
        ((item.id, item.code, item.name, item.domain, item.active) for item in plan.integrations),
    )
    models = {item.id: item for item in plan.models}
    for model in plan.models:
        db.execute("INSERT INTO staged_models VALUES(?,?)", (model.id, model.concurrent))
        db.executemany("INSERT INTO staged_model_integrations(model_id,integration_id) VALUES(?,?)",
                       ((model.id, integration) for integration in model.integrations))
        db.executemany("INSERT INTO staged_definitions VALUES(?,?)",
                       ((definition, model.id) for definition in sorted({cell[0] for cell in model.cells})))
        db.executemany("INSERT INTO staged_definition_integrations VALUES(?,?,?)",
                       ((definition, model.id, integration) for definition, integration in model.cells))
    for selection in plan.selections:
        asset = db.execute("SELECT model_id,status FROM physical_assets WHERE id=?", (selection.asset,)).fetchone()
        if asset["status"] == "active":
            model = models[asset["model_id"]]
            db.executemany("INSERT INTO staged_asset_selections VALUES(?,?,?,?)",
                           ((selection.asset, model.id, integration, model.concurrent)
                            for integration in selection.integrations))


def _save_entities(db, plan):
    for impact in plan.impacts:
        db.execute("UPDATE staged_expected_entities SET identifier=? WHERE id=?",
                   (f"__hasset_staged_rekey__{impact.after.id}", impact.after.id))
    for impact in plan.impacts:
        row = impact.after
        db.execute(
            """INSERT INTO staged_expected_entities(id,asset_id,definition_id,integration_id,concurrent,active,identifier)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET integration_id=excluded.integration_id,
                    concurrent=excluded.concurrent,active=excluded.active,identifier=excluded.identifier""",
            (row.id, row.asset, row.definition, row.integration, row.concurrent, row.active, row.identifier),
        )
        db.execute("INSERT INTO staged_identity_events VALUES(?,?,?,?)", (
            plan.command, row.id, json.dumps(asdict(impact.before)) if impact.before else None,
            json.dumps(asdict(row)),
        ))


def materialize_target(db, plan):
    db.execute(
        """INSERT INTO staged_commands
            SELECT ?,coalesce(max(revision),0)+1,?,?,? FROM staged_commands""",
        (plan.command, plan.reason, json.dumps({
            "integrations": [asdict(item) for item in plan.integrations],
            "models": [asdict(item) for item in plan.models],
            "selections": [asdict(item) for item in plan.selections],
            "survivors": [asdict(item) for item in plan.survivors],
            "unresolved_assets": plan.unresolved_assets,
            "legacy_expectations": [asdict(item) for item in plan.legacy_expectations],
        }), datetime.now(UTC).isoformat()),
    )
    _save_intent(db, plan)
    _save_entities(db, plan)


def confirm(path, plan):
    """Recompute under the writer lock and atomically apply an exact preview."""
    try:
        with connect(path, write=True, revalidate=False) as db:
            if _source(db) != plan.source:
                raise ValidationError("Staged preview is stale. Create a fresh preview before confirming.")
            fresh = _plan(db, plan.command, plan.reason, plan.integrations, plan.models,
                          plan.selections, plan.survivors)
            if fresh != plan:
                raise ValidationError("Staged impact has changed. Review a fresh preview.")
            materialize_target(db, plan)
    except sqlite3.IntegrityError as error:
        raise ValidationError("Staged command violates catalogue integrity.") from error
