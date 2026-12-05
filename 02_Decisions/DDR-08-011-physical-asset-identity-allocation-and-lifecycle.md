# DDR-08-011 — Physical asset identity, allocation and lifecycle

## Status

`Proposed`

## Decision

Give each physical asset an immutable HAsset UUID and one current model/sequence allocation. Keep every allocated model/sequence pair permanently reserved in a relational ledger, including after reassignment, sequence amendment or permitted deletion. Derive manufacturer, class, model identifier and attributes from the assigned model. Render the asset identifier using the model identifier and its device class's separately configured sequence format.

Extend the model identifier-impact planner to validate and apply current active asset identifier changes atomically with upstream changes. Retired assets retain their identifier and allocation. Their frozen identifiers occupy the same global current-asset namespace. Reactivation requires a fresh preview and uses the retained sequence under the current rules. A vacated identifier string can be reused while its prior occurrences remain traceable to the original asset UUID. Keep identifier history and lifecycle and assignment events as distinct evidence.

## Context

[DDR-08-001](DDR-08-001-stable-asset-identity-and-configurable-naming.md) establishes immutable internal identity, location-independent naming, retirement and sequence non-reuse. [DDR-08-006](DDR-08-006-reference-register-schema-and-extensible-model-attributes.md) and [DDR-08-009](DDR-08-009-device-class-model-masks-and-atomic-identifier-changes.md) establish relational reference and model ownership and the atomic preview boundary. The owner agreed the Physical Assets product decisions on 5 December 2026. The [proposed architecture](../01_Architecture/HASSET_ARCHITECTURE.md#43-physical-assets) defines the technical choices for review, including explicit class suffix setup, bounded rendering and the schema 4 migration.

## Alternatives considered

- Derive the next sequence from live assets or maintain only a counter. Live rows lose previous reservations, while a counter alone cannot distinguish a previously allocated low value from an available manual gap. An append-only allocation ledger supports both the high-water suggestion and exact availability checks.
- Recalculate retired identifiers as part of every rule change. Freezing the value preserves the retirement-time identifier and exposes any resulting namespace conflict explicitly before an active change commits.
- Reserve every historical identifier string permanently. This would unnecessarily prohibit valid current identifiers after upstream changes. A globally unique current identifier and UUID-keyed history preserve the distinction between reusable text and a permanent allocation.
- Apply model and asset updates in separate transactions. A single transaction preserves the relationship between the committed model identifiers, asset identifiers and history and can safely roll back both levels together.

## Rationale

The ledger makes the non-reuse rule durable even when a live row disappears or changes models. Freezing and reserving retired identifiers preserves identity at retirement while allowing active rules to evolve. A single planner and writer transaction let users approve the complete change and prevent partial updates when dependencies, uniqueness or freshness checks fail.

## Consequences / trade-offs

- Once a model has an allocation, restrictive references prevent its deletion. Permanent ledger rows and retained identity anchors grow with allocation and lifecycle activity.
- A frozen retired identifier can block a valid-looking active change. Reactivation can fail if the current-format value is held by another asset.
- The preview and confirmation path reads and validates both levels of dependency. Swaps and cycles require transaction-local rekeying with original-only history.
- Deletion remains restricted by dependent records and identifier history. Retained UUID, allocation and lifecycle evidence allow an eligible live row to be removed while preserving its reservations.
- This design increment concerns the asset catalogue and its local naming boundary. Expected entities, logical groups, Home Assistant association and discovery remain future work.

## Source Linear issue

[ASTV-388](https://linear.app/83degrees/issue/ASTV-388/define-hasset-physical-assets-register-sequence-allocation-and)

## Supersedes

`Not applicable`. This elaborates DDR-08-001's retirement and sequence rules and extends the DDR-08-009 planner without rewriting either accepted decision.
