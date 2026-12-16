# DDR-08-021 — Integration intent and persistent Expected Entity identity

## Status

`Proposed`

Owner: HAsset.

## Decision

Introduce a Model-owned integration applicability matrix and concurrency flag, and explicit Asset Integration selections. Keep integration intent in a separate register with stable UUID and user-defined naming code. Derive Expected Entity identity from Asset and definition for exclusive Models, and additionally from Integration for concurrent Models. Add the Integration code component only for concurrent Models. Preview and confirm a complete identity and name impact when keys change. Preserve old identity anchors, history, confirmed links and memberships through explicit transitions. Leave Group names and the shared namespace rules in force. Remove active Expected Location and retain the distinction between a logical expectation and actual HA Devices.

[Architecture §§15.1–15.2](../01_Architecture/HASSET_ARCHITECTURE.md#151-catalogue-and-evidence) defines scope resolution, key transition, lifecycle and reservation rules.

## Context

The current Expected Entity design gives each Asset–definition pair a UUID and inherits all active Model definitions. That model cannot express exclusive alternative integrations with a common definition and simultaneous representations on a different Model. HA registry domain, config entry and Device attachment identify observations at different levels and may disagree across a Device–Entity relationship.

## Alternatives considered

- Retain a pair key for every Model. Concurrent representations would compete for the same UUID.
- Always key by Integration and always add the code. An exclusive switch would create a different identity and identifier for a common definition.
- Map by config entry or infer applicability from HA discovery. Entry replacement and multiple entries would make catalogue intent depend on instance state, and incomplete evidence could remove expectations.

## Rationale

An explicit applicability matrix controls what the catalogue expects. The key shape reflects whether the same definition can have simultaneous representations. A stable reference identity and typed transition plan preserve the ability to explain changes across renaming, replacement and retirement. Keeping the name component independent of the HA domain lets users choose their technical naming code while resolving observation evidence from the registry.

## Consequences and trade-offs

Changing concurrency or applicability can affect many expected rows. Collisions and conflicting dependencies require operator decisions before commit. Existing registry links remain authoritative for identity and can now surface Integration discrepancies after an explicit intent change.

## Source Linear issue

[ASTV-416](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture) carries the proposal. [ASTV-415](https://linear.app/83degrees/issue/ASTV-415/define-hasset-functional-and-ux-overhaul) records the functional baseline.

## Proposed supersession

On acceptance, supersede the inheritance, pair-key and Entity name mask decision of [DDR-08-012](DDR-08-012-model-owned-expected-entities.md). Carry forward immutable UUIDs, persistent derived rows, atomic impact, frozen retirement and dependency-safe deletion. Amend the Expected Location portion of [DDR-08-011](DDR-08-011-physical-asset-identity-allocation-and-lifecycle.md) only. Its durable Asset identity and ledger continue. [DDR-08-013](DDR-08-013-groups-membership-and-shared-expected-entity-namespace.md) remains authoritative for Group names, typed membership and the shared namespace.
