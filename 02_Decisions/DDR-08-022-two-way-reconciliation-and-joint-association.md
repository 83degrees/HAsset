# DDR-08-022 — Two-way reconciliation and joint association

## Status

`Accepted`

Owner: HAsset.

[ASTV-416 owner acceptance, 16 December 2026 at 16:47:05 UTC](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture) covers [PR #59](https://github.com/83degrees/HAsset/pull/59) review head `92aabeb136738240e8a9cc0d521d7407787c8f1d`.

## Decision

Derive current coverage and findings from typed confirmed links, local scope, intent and the last successful HA observation. Compare only the full Entity ID for naming. Keep Integration coverage, association and presence checks, and direct Group membership evidence. Let either a comparable confirmed Device or Entity association establish actual Integration representation from that endpoint’s own observed domain. Assess Entity completeness separately. Show a free eligible exact-ID candidate as one Unassociated suggested match across both directions. Keep one Missing category and distinguish a linked endpoint proven absent from no candidate in complete comparable in-scope coverage. Keep unresolved evidence visible without asserting absence. A retained confirmed link to an inactive representation can be Unexpected. An eligible extra unlinked Entity stays Unassociated and visible in reverse coverage, including beneath a Device linked to an Asset. Use a common context-filtered joint Device and Entity workspace with explicit widening and atomic confirmation. Offer Device suggestions on eligible existing confirmed Entity evidence and newly selected exact pairs. Keep read-only HA access, typed identities, epoch boundaries, visual evidence provenance and transaction-bound acceptance invalidation.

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

[ASTV-416](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture) records acceptance and completion. [ASTV-415](https://linear.app/83degrees/issue/ASTV-415/define-hasset-functional-and-ux-overhaul) records the functional baseline.

## Supersedes

Supersedes the comparison fields and the finding and count contract in [DDR-08-016](DDR-08-016-current-reconciliation-findings-and-acceptances.md) for v2.0. Typed comparison, current-only derivation and acceptance lifecycle carry forward. Supersedes the positive Device-evidence criteria and the review flow in [DDR-08-019](DDR-08-019-bulk-association-and-exact-match-suggestions.md). Explicit confirmation, dependency handling and replay protection carry forward. Supersedes only Group friendly-name comparison in [DDR-08-020](DDR-08-020-hue-zha-reported-group-membership.md). Its approved producer/read and membership evidence rules and observed name provenance for display carry forward. Extends [DDR-08-018](DDR-08-018-v10-ui-and-common-interactions.md) with the inspection and workspace flow. [DDR-08-015](DDR-08-015-home-assistant-registry-continuity.md) remains the continuity authority.
