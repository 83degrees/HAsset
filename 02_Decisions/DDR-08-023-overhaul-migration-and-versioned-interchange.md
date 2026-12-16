# DDR-08-023 — Overhaul migration and versioned interchange

## Status

`Accepted`

Owner: HAsset.

[ASTV-416 owner acceptance, 16 December 2026 at 16:47:05 UTC](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture) covers [PR #59](https://github.com/83degrees/HAsset/pull/59) review head `92aabeb136738240e8a9cc0d521d7407787c8f1d`.

## Decision

Stage compatible migration and derive suggestions from confirmed same-epoch associations while preserving existing records, identifiers and links. Review ambiguity, naming effects and dependencies explicitly. Allow atomic activation only after every live unresolved legacy expectation is mapped, approved for retirement or corrected. Stable uses the completed catalogue. Pair the pre-upgrade HAsset-only cold backup with the prior candidate for recovery. Keep HA Entity IDs unchanged. Version Catalogue and Analysis formats for the changed relational model. Translate legacy Catalogue only through explicit reviewed conversion and preserve the existing typed UUID, ledger, final-state validation, atomic import and receipt rules.

[Architecture §§15.5–15.6](../01_Architecture/HASSET_ARCHITECTURE.md#155-migration-interchange-and-recovery) defines evidence, activation and validation.

## Context

Changing expected keys, removing active Location and retiring comparison types affects the persisted catalogue, acceptance data and Excel interoperability. The current database can contain complete or partial links. Registry evidence is insufficient to establish Model capabilities or safely redistribute historical identities.

## Alternatives considered

- Infer all selections at schema upgrade. Missing or conflicting evidence would force an unreviewed choice or silently discard expectations.
- Change the current workbook columns in place. Old clients and users could misread required relationships or treat omission as deletion.
- Release successive partially activated Stable slices. An older client or rollback could encounter data without a reliable compatible interpretation.

## Rationale

Staging protects the existing catalogue while preparing an auditable future state. Separately reviewed data conversion and stable activation create clear recovery boundaries. The existing transaction and ledger controls remain applicable to every imported identity or relationship.

## Consequences and trade-offs

Unresolved intent extends review time and holds activation. A pre-upgrade cold backup is required for rollback to old binaries. Workbooks cannot be used as a database or HA registry backup. Cross-environment selective transfer and preparation of representative private data remain under ASTV-403.

## Source Linear issue

[ASTV-416](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture) records acceptance and completion. [ASTV-415](https://linear.app/83degrees/issue/ASTV-415/define-hasset-functional-and-ux-overhaul) records the functional baseline.

## Supersedes

Supersedes the catalogue shape and workbook format scope in [DDR-08-017](DDR-08-017-versioned-excel-interchange-and-atomic-import.md) for v2.0. Separate profiles, typed UUIDs, atomic validation and receipts carry forward. Existing HAsset-only recovery and deployment identity controls continue.
