# DDR-08-012 — Model-owned Expected Entity Definitions and inherited Expected Entities

## Status

`Superseded`

Superseded in the scope below by [DDR-08-021](DDR-08-021-integration-intent-and-expected-entity-identity.md) under [ASTV-416](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture).

For v2.0, this replaces automatic inheritance of all active definitions, the universal Asset/definition key and the Entity naming mask. Immutable UUIDs, persistent derived rows, atomic impact, frozen retirement and dependency-safe deletion carry forward.

## Decision

Models own Expected Entity Definitions. Each active asset inherits its Model's active definitions into persistent Expected Entities, identified by immutable asset/definition pairs and individual UUIDs. The user maintains a Domains reference register. Derive the complete entity identifier by combining the registered domain, the generated asset identifier and a fixed underscore plus suffix when provided. Use a single naming rule for all definitions. HAsset owns the expected catalogue and publishes no changes to Home Assistant.

Create, rekey and retire derived rows in the same impact transaction as their owning command. Freeze retired identifiers while their rows exist. On restoration or return to a previous Model, reconcile the same asset/definition pair under current rules and retain its entity UUID. Retirement reserves the definition combination until explicit restoration of the same definition. Eligible asset deletion removes generated entity rows and releases their current IDs while preserving immutable event history. Independent dependencies and existing asset identifier history still block deletion.

## Context

[DDR-08-001](DDR-08-001-stable-asset-identity-and-configurable-naming.md) establishes immutable identity, inherited naming and configurable model masks. [DDR-08-009](DDR-08-009-device-class-model-masks-and-atomic-identifier-changes.md) establishes the atomic impact planner. [DDR-08-011](DDR-08-011-physical-asset-identity-allocation-and-lifecycle.md) extends it to physical assets and preserves permanent sequence reservations. ASTV-389 completed the schema 4 implementation. The owner agreed the v0.5.0 design scope on 5 December 2026 and confirmed the deletion and definition restoration rules during design. The [accepted architecture](../01_Architecture/HASSET_ARCHITECTURE.md#44-expected-entity-definitions-and-expected-entities) specifies the schema, commands and migration.

## Alternatives considered

- Use primary and secondary entities or configurable masks per entity. One suffix rule expresses both suffixed and unsuffixed forms and allows the same unsuffixed object ID in distinct domains.
- Compute identifiers only when listing entities. Persistent UUIDs and append-only events support reconciliation and traceability across asset retirement, model reassignment and renames.
- Seed a fixed set of domains. A maintained register allows the catalogue to represent the relevant domain codes without importing assumptions about an instance's integrations.
- Discard identities and identifiers on retirement. Frozen IDs preserve the record and surface collisions explicitly. Keeping the definition UUID on restoration avoids an unrelated identity competing for its own prior strings.
- Block eligible asset deletion whenever it has generated rows. Removing the derived rows under the owner command keeps deletion available while retaining the evidence under durable anchors.

## Rationale

Model ownership makes one definition apply consistently to every active asset of that Model. Stable identity allows identifier text to change without losing provenance. The existing signed planner lets the user confirm the complete future catalogue and reject conflicting or stale actions atomically. Asset-level exceptions can be added later when a concrete integration difference needs them.

## Consequences / trade-offs

- Frozen retired IDs can block a Model move, restoration or rename. The preview identifies the exact holders and applies no partial change.
- Empty schema 5 migration preserves existing schema 4 data and requires explicit setup before any definitions or entities exist.
- Entities is a read-only catalogue register. Comparison with the last successful Home Assistant snapshot and asset-level exceptions are deferred. The read-only Home Assistant boundary continues under DDR-08-002.
- The schema retains entity and definition history independently of the current view. The asset allocation and existing asset deletion safeguards continue under DDR-08-011.

## Source Linear issue

[ASTV-390](https://linear.app/83degrees/issue/ASTV-390/define-hasset-expected-entity-definitions-domains-register-and)

## Supersedes

Supersedes [DDR-08-001](DDR-08-001-stable-asset-identity-and-configurable-naming.md)'s primary/secondary entity naming decision only. Its physical asset identity, configurable model naming, permanent sequence reservations, immutable IDs, and separate logical group identity carry forward. Extends DDR-08-011's asset-deletion design for generated children while retaining independent dependency checks and existing asset history.
