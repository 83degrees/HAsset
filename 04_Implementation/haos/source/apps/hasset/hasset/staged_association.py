"""Plan and confirm joint associations against the target catalogue."""

from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
import json
from uuid import UUID, uuid4, uuid5

from .catalogue import ValidationError
from .database import connect, table_is_activated
from .ha_associations import create_association
from .ha_bulk_associations import _exact, _same_domain, canonical, uuid_text
from .staged_links import create_link_store, links_available, require_preview_copy
from .staged_reconciliation import _Comparison
from .staged_reconciliation_results import Reference


OPERATION = "staged-association-v2"
ACTIVE_OPERATION = "catalogue-association-v2"
KINDS = {"asset": "asset", "entity": "expected_entity", "group": "group"}


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _link_id(batch, pair):
    return str(uuid5(UUID(batch), ",".join(pair)))


def _changes(before, after, key):
    current = {key(row): row for row in before}
    proposed = {key(row): row for row in after}
    return tuple((current.get(identity), proposed.get(identity))
                 for identity in sorted(current.keys() | proposed.keys())
                 if current.get(identity) != proposed.get(identity))


class Workspace:
    """Use the same comparable endpoints and occupied slots as reconciliation."""

    def __init__(self, db):
        self.activated = table_is_activated(db)
        if not self.activated:
            require_preview_copy(db)
        self.db = db
        self.comparison = _Comparison(db)
        self.projection = self.comparison.project(db)
        self.observed = {row.endpoint: row for row in self.projection.observed}
        self.expected = self.comparison.expected
        self.assets = self.comparison.snapshot.assets
        self.occupied = {row.linked_target for row in self.projection.observed
                         if row.endpoint.kind == "ha_entity" and row.linked_target}
        self.confirmed_support = defaultdict(list)
        for actual in self.projection.observed:
            target = self.expected.get(actual.linked_target)
            if (target and target.owner.kind == "asset" and target.state == "active"
                    and actual.state == "comparable" and actual.device
                    and _same_domain(target.identifier, actual.identifier)):
                raw = self.comparison.entities[actual.endpoint.id]
                self.confirmed_support[actual.device.id].append(self._support(
                    target, actual, "Confirmed Entity link", raw["association_id"],
                ))

    def _support(self, target, actual, source, association=None):
        return dict(owner=target.owner.id, expected=target.endpoint.id, observed=actual.endpoint.id,
                    expected_identifier=target.identifier, observed_identifier=actual.identifier,
                    source=source, association=association, material=self._material(actual, target))

    def _material(self, actual, target):
        device = actual.endpoint.kind == "ha_device"
        records = self.comparison.devices if device else self.comparison.entities
        raw = records[actual.endpoint.id]
        expected = asdict(target) if target else None
        owner = self.assets.get(target.owner.id) if target and target.owner.kind == "asset" else None
        return _digest((dict(raw), expected, dict(owner) if owner is not None else None))

    def observed_candidates(self, kind):
        return (row for row in self.projection.observed if row.endpoint.kind == kind
                and row.state == "comparable" and row.linked_target is None)

    def expected_candidates(self, kind):
        if kind == "asset":
            return ((Reference("asset", row["id"]), row["generated_identifier"])
                    for row in self.assets.values() if row["status"] == "active")
        return ((row.endpoint, row.identifier) for row in self.expected.values()
                if row.endpoint.kind == KINDS[kind] and row.state == "active" and row.endpoint not in self.occupied)

    def _consider(self, pair):
        basis, kind, target_id, observed_id = pair
        asset = kind == "asset"
        actual = self.observed.get(Reference("ha_device" if asset else "ha_entity", observed_id))
        if actual is None or actual.state != "comparable" or actual.linked_target is not None:
            raise ValidationError("The observed endpoint is unavailable or already linked.")
        target_ref = Reference(KINDS[kind], target_id)
        target = self.expected.get(target_ref)
        if asset:
            owner = self.assets.get(target_id)
            if owner is None or owner["status"] != "active":
                raise ValidationError("The Asset is unavailable.")
            label = owner["generated_identifier"]
            target_state = dict(owner)
        else:
            if target is None or target.state != "active" or target_ref in self.occupied:
                raise ValidationError("The expected slot is unavailable or already linked.")
            if not _same_domain(target.identifier, actual.identifier):
                raise ValidationError("Choose endpoints in the same Entity domain.")
            label = target.identifier
            source = self.comparison.snapshot.expected[kind].get(target_id)
            target_state = dict(source) if source is not None else None
        exact = not asset and _exact(self.db, self.comparison.capture["generation"], label,
                                     self.comparison.entities[observed_id])
        if basis == "exact" and not exact:
            raise ValidationError("The exact identifier claim changed.")
        return dict(pair=pair, actual=actual, target=target, expected=label, exact=exact,
                    material=_digest((self._material(actual, target), target_state)), support=[])

    def inspect(self, values):
        pairs = canonical(values)
        manual = {pair[3] for pair in pairs if pair[:2] == ("manual", "asset")}
        candidates = [pair for pair in pairs if not (pair[0] == "derived" and pair[3] in manual)]
        removed = [pair for pair in pairs if pair not in candidates]
        observed_counts = Counter((pair[1] == "asset", pair[3]) for pair in candidates)
        expected_counts = Counter((pair[1], pair[2]) for pair in candidates if pair[1] != "asset")
        support = defaultdict(list, {key: list(rows) for key, rows in self.confirmed_support.items()})
        items, errors = [], []
        for pair in candidates:
            basis, kind, target, observed = pair
            try:
                if observed_counts[kind == "asset", observed] > 1 or expected_counts[kind, target] > 1:
                    raise ValidationError("Another selected pair claims this endpoint.")
                item = self._consider(pair)
            except ValidationError as error:
                errors.append((pair, str(error)))
                if basis == "derived":
                    removed.append(pair)
                continue
            items.append(item)
            actual = item["actual"]
            if kind == "entity" and actual.device:
                source = "Selected exact Entity" if item["exact"] else "Selected manual Entity"
                support[actual.device.id].append(self._support(item["target"], actual, source))

        proposals, conflicts = {}, {}
        for device, rows in sorted(support.items()):
            rows.sort(key=lambda row: (row["source"], row["observed"], row["expected"]))
            owners = {row["owner"] for row in rows}
            if len(owners) > 1:
                conflicts[device] = rows
            elif any(row["source"] != "Selected manual Entity" for row in rows):
                pair = ("derived", "asset", next(iter(owners)), device)
                try:
                    proposal = self._consider(pair)
                except ValidationError:
                    continue
                proposals[pair] = dict(proposal, support=rows)

        valid = []
        for item in items:
            pair = item["pair"]
            basis, kind, _, observed = pair
            if basis == "derived" and pair not in proposals:
                removed.append(pair)
                errors.append((pair, "Device suggestion cleared because its support is no longer unique or eligible."))
                continue
            if kind == "asset":
                item["support"] = support[observed]
            valid.append(item)
        return dict(items=valid, errors=errors, removed=removed, devices=tuple(proposals.values()), conflicts=conflicts)

    def exact_proposals(self):
        for result in self.projection.results:
            if result.key.kind == "suggested_match":
                expected, actual = result.key.endpoints
                kind = "group" if expected.kind == "group" else "entity"
                yield self._consider(("exact", kind, expected.id, actual.id))

    def prospective(self, items, batch):
        links = []
        for item in items:
            _, kind, target, observed = item["pair"]
            links.append(dict(id=_link_id(batch, item["pair"]), observed_id=observed,
                              target_kind=KINDS[kind], target_id=target))
        final = _Comparison(self.db, proposed_links=links).project(self.db)
        effects = {
            "findings": _changes(
                (row for row in self.projection.results if row.disposition != "coverage"),
                (row for row in final.results if row.disposition != "coverage"),
                lambda row: row.key,
            ),
            "acceptances": _changes(self.projection.acceptances, final.acceptances, lambda row: row.id),
            "coverage": _changes(self.projection.integrations, final.integrations,
                                 lambda row: (row.asset, row.integration)),
        }
        return final, effects

    def review_digest(self, items, effects):
        capture = asdict(self.projection.evidence)
        intent_version = self.db.execute("SELECT max(revision) FROM staged_commands").fetchone()[0]
        changes = {kind: [[asdict(row) if row else None for row in pair] for pair in pairs]
                   for kind, pairs in effects.items()}
        return _digest((capture, intent_version, [(row["pair"], row["material"], row["support"]) for row in items],
                        changes))

    def review(self, result, *, with_effects=False):
        if result["errors"] or result["removed"] or not result["items"]:
            raise ValidationError("Select eligible pairs and resolve selection changes before reviewing.")
        batch = str(uuid4())
        items = result["items"]
        _, effects = self.prospective(items, batch)
        proof = dict(operation=ACTIVE_OPERATION if self.activated else OPERATION, batch=batch,
                     pairs=[list(row["pair"]) for row in items],
                     digest=self.review_digest(items, effects))
        return (proof, effects) if with_effects else proof


def confirm(path, proof, *, check_scope=None):
    if not isinstance(proof, dict) or set(proof) != {"operation", "batch", "pairs", "digest"}:
        raise ValidationError("Invalid staged association review.")
    pairs = proof["pairs"]
    digest = proof["digest"]
    try:
        batch = uuid_text(proof["batch"])
        valid = (proof["operation"] in {OPERATION, ACTIVE_OPERATION} and isinstance(pairs, list) and bool(pairs)
                 and [list(pair) for pair in canonical(pairs)] == pairs and isinstance(digest, str)
                 and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest))
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise ValidationError("Invalid staged association review.")
    with connect(path, write=True, revalidate=False) as db:
        active = table_is_activated(db)
        if proof["operation"] != (ACTIVE_OPERATION if active else OPERATION):
            raise ValidationError("Catalogue mode changed. Review the associations again.")
        if not active:
            require_preview_copy(db)
        if active:
            prior = db.execute("SELECT digest,link_ids FROM catalogue_association_batches WHERE id=?", (batch,)).fetchone()
            if prior:
                identities = tuple(json.loads(prior["link_ids"]))
                if prior["digest"] != digest or set(identities) != {_link_id(batch, pair) for pair in pairs}:
                    raise ValidationError("The reviewed batch identity was already consumed.")
                return batch, identities
        if links_available(db):
            prior = db.execute("SELECT id,reviewed_digest FROM staged_association_creates WHERE batch=? ORDER BY id",
                               (batch,)).fetchall()
            if prior:
                if ({row["id"] for row in prior} != {_link_id(batch, pair) for pair in pairs}
                        or any(row["reviewed_digest"] != digest for row in prior)):
                    raise ValidationError("The reviewed batch identity was already consumed.")
                return batch, tuple(row["id"] for row in prior)
        workspace = Workspace(db)
        result = workspace.inspect(pairs)
        if result["errors"] or result["removed"]:
            raise ValidationError("The reviewed links or observation evidence changed. Review the current selection.")
        if check_scope is not None:
            check_scope(workspace, result["items"])
        final, effects = workspace.prospective(result["items"], batch)
        if workspace.review_digest(result["items"], effects) != digest:
            raise ValidationError("The reviewed links or observation evidence changed. Review the current selection.")
        if not active:
            create_link_store(db)
        evidence = workspace.projection.evidence
        captured = datetime.now(UTC).isoformat()
        identifiers = []
        for item in result["items"]:
            basis, kind, target, observed = item["pair"]
            identity = _link_id(batch, item["pair"])
            identifiers.append(identity)
            method = "exact" if item["exact"] else basis
            if active:
                _commit_active_link(db, item, identity, batch, method, evidence, captured)
                continue
            db.execute("""INSERT INTO staged_association_creates
                (id,batch,epoch,generation,observed_kind,observed_id,target_kind,target_id,method,
                 evidence,reviewed_digest,occurred_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
                    identity, batch, evidence.epoch, evidence.generation, item["actual"].endpoint.kind,
                    observed, KINDS[kind], target, method,
                    json.dumps(dict(material=item["material"], support=item["support"])), digest, captured,
                ))
        # Exercise final comparison and current acceptance disposition before
        # commit. The copy's legacy acceptance history remains available.
        if _Comparison(db).project(db) != final:
            raise ValidationError("The committed comparison would differ from the reviewed effects.")
        if active:
            db.execute("INSERT INTO catalogue_association_batches VALUES (?,?,?,?)",
                       (batch, digest, json.dumps(sorted(identifiers)), captured))
        return batch, tuple(sorted(identifiers))


def _commit_active_link(db, item, identity, batch, method, evidence, captured):
    _, kind, target, observed = item["pair"]
    command = {
        "kind": "devices" if KINDS[kind] == "asset" else "entities",
        "action": "create",
        "observation_id": observed,
        "target_kind": {"asset": "asset", "expected_entity": "entity", "group": "group"}[KINDS[kind]],
        "target_id": target,
    }
    material = {
        "epoch": evidence.epoch, "generation": evidence.generation, "freshness": evidence.freshness,
        "material": item["material"], "support": item["support"],
    }
    create_association(db, {"command": command, "evidence": material}, identity, captured)
    db.execute("INSERT INTO catalogue_association_evidence VALUES (?,?,?,?)",
               (identity, batch, method, json.dumps(material)))
