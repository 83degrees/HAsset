# DDR-08-022 — Two-way reconciliation and joint association

## Status

`Proposed`

Owner: HAsset.

## Decision

Derive current coverage and findings from typed confirmed links, local scope, intent and the last successful HA observation. Compare only the full Entity ID for naming. Keep Integration coverage, association and presence checks, and direct Group membership evidence. Pair free exact-ID claim candidates across both directions as one reviewable item. Distinguish missing coverage from unassociated evidence and conflicting ownership. Use a common context-filtered joint Device and Entity workspace with explicit widening and atomic confirmation. Offer Device suggestions on eligible existing confirmed Entity evidence and newly selected exact pairs. Keep read-only HA access, typed identities, epoch boundaries, visual evidence provenance and transaction-bound acceptance invalidation.

[Architecture §§15.3–15.4](../01_Architecture/HASSET_ARCHITECTURE.md#153-reconciliation-contract) defines finding, count, acceptance, evidence and interaction rules.

## Context

The existing worklist can show an unassociated exact match as an advisory competing claim. Current Device proposals rely on newly selected exact Entity pairs, which makes a later Device batch harder to discover. Descriptive Device and Group metadata may help identify a record but does not establish identity or name compliance in the owner’s new baseline.

## Alternatives considered

- Automatically link literal matches. The identifier claim can belong to a new registry identity or an occupied slot.
- Infer coverage from the Device’s Integration for every attached Entity. The Entity can legitimately come from a different Integration.
- Persist a replacement discrepancy register. Current-only projection already supports consistent and traceable worklist results. Persisting duplicates would add invalidation and reconciliation responsibilities.
- Keep separate Device and Entity journeys. The user would have to reconstruct shared evidence and dependencies across two confirmations.

## Rationale

Reasoning from immutable confirmed links and scoped observation avoids conflating registry claims with identity. One worklist item for a single finding and one review transaction make counts and dependencies intelligible. Existing confirmed Entity evidence makes repeat sessions useful without reopening accepted links.

## Consequences and trade-offs

Unresolved scope and inactive evidence remain visible. A matching name can coexist with an Integration or association discrepancy. A removed comparison loses its active acceptance under the migration disposition. The shared workspace must validate dependencies outside its presentation filter and recheck stale proofs under the writer lock.

## Source Linear issue

[ASTV-416](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture) carries the proposal. [ASTV-415](https://linear.app/83degrees/issue/ASTV-415/define-hasset-functional-and-ux-overhaul) records the functional baseline.

## Proposed supersession

On acceptance, supersede [DDR-08-016](DDR-08-016-current-reconciliation-findings-and-acceptances.md) for the comparison fields, finding and count contract, carrying forward typed comparison, current-only derivation and acceptance lifecycle. Supersede [DDR-08-019](DDR-08-019-bulk-association-and-exact-match-suggestions.md) for positive Device evidence and the joint review flow, carrying forward explicit confirmation, dependency handling and replay protection. Amend only Group friendly-name comparison in [DDR-08-020](DDR-08-020-hue-zha-reported-group-membership.md). Its approved read and membership projection remain. Extend [DDR-08-018](DDR-08-018-v10-ui-and-common-interactions.md) with the inspection and workspace flow. Retain [DDR-08-015](DDR-08-015-home-assistant-registry-continuity.md) as the continuity authority.
