# DDR-08-021 — Integration intent and persistent Expected Entity identity

## Status

`Accepted`

Owner: HAsset.

[ASTV-416 owner acceptance, 16 December 2026 at 16:47:05 UTC](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture) covers [PR #59](https://github.com/83degrees/HAsset/pull/59) review head `92aabeb136738240e8a9cc0d521d7407787c8f1d`.

## Decision

Introduce a Model-owned integration applicability matrix and concurrency flag, and explicit Asset Integration selections. Keep integration intent in a separate register with stable UUID, a globally unique user-defined code of 1–64 lowercase ASCII letters or digits, and at most one active mapping per HA integration domain regardless of config-entry count. Derive Expected Entity identity from Asset and definition for exclusive Models, and additionally from Integration for concurrent Models. Add the Integration code component only for concurrent Models. Use comparable confirmed Entity association evidence to propose which supported representation keeps an existing UUID when enabling concurrency. Require explicit selection where that evidence is ambiguous, absent or inapplicable. Give newly created representations distinct UUIDs. Confirm the survivor when disabling concurrency, after previewing all identity, naming and dependency effects. Preserve old identity anchors, history, confirmed links and memberships through explicit transitions. Never clone or silently move a dependency. Leave Group names and the shared namespace rules in force. Remove active Expected Location and retain the distinction between a logical expectation and actual HA Devices.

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

[ASTV-416](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture) records acceptance and completion. [ASTV-415](https://linear.app/83degrees/issue/ASTV-415/define-hasset-functional-and-ux-overhaul) records the functional baseline.

## Supersedes

Supersedes the automatic inheritance, universal Asset/definition key and Entity naming mask in [DDR-08-012](DDR-08-012-model-owned-expected-entities.md) for v2.0. Immutable UUIDs, persistent derived rows, atomic impact, frozen retirement and dependency-safe deletion carry forward. The v2.0 design retires the Expected Location field of the earlier catalogue architecture. [DDR-08-011](DDR-08-011-physical-asset-identity-allocation-and-lifecycle.md) continues to govern durable Asset identity, sequence allocation and lifecycle. [DDR-08-013](DDR-08-013-groups-membership-and-shared-expected-entity-namespace.md) remains authoritative for Group names, typed membership and the shared namespace.
