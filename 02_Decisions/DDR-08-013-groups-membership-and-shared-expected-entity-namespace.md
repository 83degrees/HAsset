# DDR-08-013 — Groups, typed membership and a shared Expected Entity namespace

## Status

`Proposed`

## Decision

HAsset Groups are catalogue records independent of Models and Physical Assets. Each Group has an immutable UUID and derives its Group identifier from Group class code, Controller code, `_` and a manually entered technical ID. Its selected Domain and Group identifier derive one Group-sourced Expected Entity ID directly from the Group record. A Group-derived entity has no duplicate persisted entity aggregate or independent lifecycle; users manage it through the Group.

Reserve every current asset-derived and Group-derived full Expected Entity ID in one database-enforced registry. The registry has exactly one typed owner. Both directions of each reciprocal owner/registry foreign-key pair are `ON UPDATE NO ACTION ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED`; SQLite `RESTRICT` is not used for these pairs because it is immediate even on a deferred constraint and would prevent atomic staging. Active and retired owners retain reservations; an eligible deletion removes the live owner and its reservation atomically. Ordinary dependency foreign keys remain `ON UPDATE RESTRICT ON DELETE RESTRICT`. Identifier history remains audit rather than a reservation. Extend the signed final-state impact planner so Group-class, Controller and Domain code changes, Group edits and lifecycle commands validate both Group identifiers and the shared namespace, preview exact effects and commit reference data, identifiers, reservations, revisions and audit as one transaction. Require exact reciprocal owner/reservation equality and no staging value at commit.

A Group directly owns many-to-many memberships whose member is either an asset-derived Expected Entity or another Group, never a Physical Asset. Use one membership relation with an immutable membership UUID and explicit typed nullable foreign keys guarded by type, exactly-one-target, uniqueness and self-membership checks. Preserve memberships through endpoint retirement and derive activity from both endpoint lifecycles. A retired Group is read-only for its outgoing membership set and must be reactivated before adding or removing an outgoing edge, including removal needed for eligible deletion. An active owning Group may remove its incoming edge to a retired member without reactivating that member. Validate the complete retained nesting graph under the writer transaction and reject cycles even when an edge is inactive. Retain membership history under immutable anchors after explicit removal or eligible endpoint deletion.

Groups support create, edit, retire, reactivate and restricted delete. Retired identifiers and outgoing memberships are frozen until reactivation. A Group or asset-derived Expected Entity cannot be deleted while referenced by a current membership; a Group also cannot be deleted with outgoing memberships, identifier history or another restrictive dependency. A retired Group with outgoing memberships must be reactivated, have those memberships explicitly removed, and only then be deleted. Schema 6 migrates a populated schema 5 database atomically, backfills one shared reservation per current asset-derived Expected Entity, preserves all existing catalogue identity, revision, history and initialization data, and seeds no Groups.

The Entities register becomes a consolidated read-only inventory of both source types. Groups supplies the only mutation surface for Group-derived entities and provides atomic bulk membership management. Manufacturer, device-class, Model and Asset filters remain asset-source filters. This design adds no Home Assistant API access or write permission; capability-specific reconciliation remains later work.

## Context

[DDR-08-001](DDR-08-001-stable-asset-identity-and-configurable-naming.md) established separate logical-Group identity and anticipated many-to-many nesting. [DDR-08-012](DDR-08-012-model-owned-expected-entities.md) established persistent asset-derived Expected Entities, Domains and signed atomic identifier impact. ASTV-391 implemented schema 5. Without a shared reservation authority, a Group-derived ID could collide with an asset-derived ID, and an unconstrained polymorphic member UUID could not provide race-safe referential integrity. The [proposed architecture](../01_Architecture/HASSET_ARCHITECTURE.md#45-logical-groups) specifies lifecycle, relational constraints, queries, migration and recovery.

## Alternatives considered

- Persist a second entity aggregate for every Group. This duplicates identity and lifecycle state and permits the Group and its entity to diverge. Direct derivation keeps one source of truth.
- Give asset-derived and Group-derived IDs separate unique constraints and check collisions in application code. Concurrent or overlooked write paths could violate the common Home Assistant namespace. One typed registry makes it a database commit invariant.
- Store `member_type` plus an unconstrained member UUID. That cannot prove the target exists in the correct table. Explicit typed foreign keys preserve one logical register without sacrificing referential integrity.
- Flatten nested Groups or permit only combinations already known to Home Assistant. HAsset records the owner's expected catalogue; later reconciliation should report unsupported capability rather than discard or silently rewrite intent.
- Ignore retired edges during cycle checks. A hidden cycle could reappear solely through reactivation. Checking the retained graph keeps lifecycle changes deterministic.
- Cascade outgoing memberships on Group deletion, or let a retired Group remove them solely to qualify for deletion. Reactivation followed by explicit removal preserves the read-only retirement rule, user intent and auditable membership changes. Incoming removal remains an action of its active owning Group and does not mutate the retired member.
- Seed common Groups, Domains or memberships during migration. Empty new structures avoid deployment-specific assumptions; only existing schema 5 full IDs are deterministically backfilled.

## Rationale

One Group record and one shared namespace express the product model directly and make cross-source collisions race-safe. Typed relationships keep SQLite foreign keys authoritative, while immutable anchors retain provenance after eligible deletion. Retained-edge cycle validation and derived activity make retirement reversible without changing graph identity. Extending the existing signed planner preserves the established preview, stale-input and atomic rollback security boundary.

## Consequences / trade-offs

- Retired owners continue to reserve their current full IDs and inactive memberships still participate in cycle checks, so they can block otherwise valid creates, rekeys or nesting until the conflict is resolved explicitly.
- Reciprocal deferred `NO ACTION` foreign keys and transaction-local staging add migration and writer complexity; every successful writer must verify exact owner/reservation equality, the final registry, graph and absence of staging values before commit. Ordinary restrictive dependency FKs remain immediate.
- Group deletion requires explicit removal of incoming and outgoing memberships and remains unavailable after a Group identifier change has created identifier history. A retired Group with outgoing memberships incurs an additional reactivate-then-remove step; an active owner can remove an incoming edge without reactivating its retired member.
- The consolidated Entities query is a typed union with source-specific filters and navigation. It does not make Group-derived entities independently editable.
- Schema 6 is forward-only. Reverting after a successful upgrade requires the matching prior App image and cold schema 5 backup.
- Home Assistant group capability, discovery, association and reconciliation behaviour remains outside this decision.

## Source Linear issue

[ASTV-392](https://linear.app/83degrees/issue/ASTV-392/define-hasset-groups-register-membership-and-shared-expected-entity)

## Supersedes

On acceptance, supersedes [DDR-08-001](DDR-08-001-stable-asset-identity-and-configurable-naming.md)'s logical-Group identity and membership decision only. Its physical-asset identity, configurable Model naming, permanent sequence reservations and immutable-ID decisions continue through their later accepted refinements. Extends [DDR-08-012](DDR-08-012-model-owned-expected-entities.md) with Group-derived sources and a shared current-ID reservation while preserving Model-owned definitions and asset inheritance.
