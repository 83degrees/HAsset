# DDR-08-016 — Current expected/actual reconciliation and finding acceptance

## Status

`Superseded`

Superseded in the scope below by [DDR-08-022](DDR-08-022-two-way-reconciliation-and-joint-association.md) under [ASTV-416](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture).

For v2.0, this replaces the comparison fields and the finding and count contract. Typed comparison, current-only derivation and the acceptance lifecycle carry forward.

[Owner acceptance, 7 December 2026 at 09:56:33 UTC](https://linear.app/83degrees/issue/ASTV-396/define-hasset-expectedactual-reconciliation-and-current-finding#comment-e0446427-0715-44b3-ab9d-9e286135d172) covers PR #37 head `de003a3f055dbcc1216c065e59e4c36c0931e604`.

## Decision

Compare the active expected catalogue with the last successful supported observation of the active Home Assistant registry epoch. Use explicit typed associations for Device, Entity and direct Group membership comparisons. Keep Discovery distinct. Show differences and evidence gaps together, with their classification and capture context. An observed ID, name or membership string cannot establish an association. Compare nested Groups at each owner level using verified Direct coverage. An asset-derived Entity whose observed Device is linked to a different Physical Asset has a Device consistency discrepancy. Summarise outstanding findings and distinct affected catalogue records. Attribute Group membership findings to their owning Group, which shares its count identity with the Group-derived Expected Entity.

Calculate current findings on demand from a consistent read transaction. Persist only explicit acceptances of current intentional differences and their optional notes. Bind each acceptance to immutable typed endpoint and relationship identities and exact material comparison operands. Remove an acceptance transactionally on verified resolution or material change. Retain it through temporary suspension when no known material inputs change. A declared continuity break ends comparability with the previous epoch. Keep the last good observation after a failed refresh and label the results stale. Preserve existing catalogue, observation, association and other audit records.

The [approved architecture](../01_Architecture/HASSET_ARCHITECTURE.md#72-approved-v080-reconciliation-astv-396) specifies comparison eligibility, available fields, Group coverage, counts, acceptance and schema 8. The [owner review decisions](https://linear.app/83degrees/issue/ASTV-396/define-hasset-expectedactual-reconciliation-and-current-finding#comment-61815cee-8a26-4707-ae92-152f44a68165) confirm eligibility, descriptive equality, membership ambiguity handling, Device inconsistency classification, acceptance eligibility and summary measures. Final owner acceptance covers the revised design and exact affected-record attribution.

## Context

The v0.7 baseline in ASTV-395 established typed associations, manual observation and explicit continuity. Its exact source baseline is `910fadce754715f494a60ef3cae9e4c35cd0ff1c`, App tree `1e6f80da26c0864f4bc3901be36f172f848a789b`, schema 7. On 7 December 2026 the owner agreed the v0.8 comparison categories, evidence rules, current-only results and schema 8 acceptance design, revising the earlier history requirement. Existing expected UUIDs, catalogue constraints, current observed claims and the approved HA read boundary remain authoritative.

## Alternatives considered

- Persist historical results or a materialised current discrepancy register. That duplicates facts derived from snapshots and catalogue data and requires reconciliation between derived storage and its inputs. The revised owner decision removes the reconciliation-history requirement.
- Keep notes by mutable entity IDs or by refresh-scoped membership rows. The former can follow reused identifiers. The latter loses valid acceptances on an unchanged refresh. Stable typed links and comparison operands avoid both outcomes.
- Invalidate acceptances only when rendering results. That could revive an invalid acceptance after a change and reversal with no intervening page view.
- Compare expanded Group lists or assume unresolved IDs are unexpected. Those approaches cannot prove direct topology or membership identity.

## Rationale

User review needs the difference and the evidence that supports it. Current-only calculation keeps results aligned with the exact catalogue and observation used by a reader. Stable typed acceptance identity preserves intentional decisions across unrelated operations while transaction-bound invalidation prevents their reuse for a new relationship or a changed comparison.

## Consequences and trade-offs

The App cannot reconstruct old reconciliation screens or withdrawn notes. Existing audit and last-known observation detail can still explain individual catalogue or registry changes. Acceptance checks extend material write transactions and must be included in schema and concurrency validation. Unsupported fields, unresolved relationships and unavailable direct membership remain visible as coverage limits. Familiar manual catalogue workflows and the bounded manual HA observation route continue.

## Source Linear issue

[ASTV-396](https://linear.app/83degrees/issue/ASTV-396/define-hasset-expectedactual-reconciliation-and-current-finding)

## Supersedes

This decision supersedes [DDR-08-002](DDR-08-002-read-only-expected-actual-reconciliation.md). Its read-only boundary, separate expected and actual models, coherent atomic snapshot publication, last-success evidence, stale/error handling and local-only user changes carry forward here and in [DDR-08-015](DDR-08-015-home-assistant-registry-continuity.md). Replace its refresh-time discrepancy recomputation wording with derivation from current inputs on read and transaction-bound validation of current acceptances. Its actual registry history consequence continues through the schema 7 observation audit, retained identity/last-seen evidence and the existing HAsset expectation and exclusion storage. It does not imply retained reconciliation results. The corresponding architecture component, persistence and audit statements explicitly retire storage of calculated discrepancies and prior reconciliation results.
