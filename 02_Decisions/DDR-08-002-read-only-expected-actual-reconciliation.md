# DDR-08-002 — Read-only expected/actual reconciliation

## Status

`Proposed`

## Decision

HAsset keeps its expected catalogue separate from a read-only snapshot of actual Home Assistant registry metadata. Reconciliation compares the two but never automatically changes either. HAsset never mutates Home Assistant; a user makes Home Assistant changes manually and then initiates a new refresh.

Refresh replaces the actual snapshot only after a coherent successful retrieval, records the last successful timestamp and recomputes discrepancies. Failure retains the last good snapshot and marks it stale/error. Discovery, association, reversible exclusions and validated bulk changes affect HAsset only.

## Context

The product must help a user understand and resolve catalogue differences without becoming an automation authority over the Home Assistant instance. Partial or failed retrieval must not be mistaken for real device/entity removal.

## Alternatives considered

`ASTV-377` records no evaluated alternatives. In particular, this DDR does not invent a rejected write-back or automatic-convergence design.

## Rationale

This record preserves the agreed durable read-only and user-decision boundary from `ASTV-377`. The source issue does not record comparative selection rationale, so no additional rationale is asserted here.

## Consequences / trade-offs

- Users retain control of both expected HAsset data and actual Home Assistant configuration.
- HAsset cannot automatically repair discrepancies or apply bulk changes to Home Assistant.
- Snapshot completeness, stale/error presentation and last-success evidence are correctness requirements.
- Actual registry history, HAsset expectation history and exclusions require owned persistent storage.
- The selected Home Assistant integration route must expose only the supported read operations needed by the architecture.

## Source Linear issue

`ASTV-377`

## Supersedes

`Not applicable`
