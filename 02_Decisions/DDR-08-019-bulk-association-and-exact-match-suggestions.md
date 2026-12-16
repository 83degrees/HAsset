# DDR-08-019 — Explicit bulk association and exact-match suggestions

## Status

`Superseded`

Superseded in the scope below by [DDR-08-022](DDR-08-022-two-way-reconciliation-and-joint-association.md) under [ASTV-416](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture).

For v2.0, this replaces the positive Device-evidence criteria and the review flow. Explicit confirmation, dependency handling and replay protection carry forward.

Owner is HAsset.

[Owner acceptance, 8 December 2026 at 17:43:21 UTC](https://linear.app/83degrees/issue/ASTV-406/define-hasset-v11-bulk-association-and-exact-match-suggestions#comment-12ce26b0-235f-4e81-8d30-837e32f21460) covers PR #49 review head `704a945714be1817d1d68b7c6a19acf64f8aa800` and review tree `29c84a63540efb6c28214c3bfbc24d3f08c818a9`.

## Decision

Provide two complementary paths in the Home Assistant Bulk Association workspace. Suggest eligible Expected Entity ↔ HA Entity pairs using exact full Entity ID equality and derive Device ↔ Physical Asset suggestions from selected exact pairs with known Asset ownership and actual Device attachment. Allow explicit manual selection for both kinds, including same-domain non-exact Entity pairs. Require one collective review and an explicit all-or-none commit of new associations.

Retain typed identities, cardinality, current observation eligibility, existing associations and their continuity and lifecycle semantics. Reuse schema 9, the signed Ingress confirmation model and current association audit and reconciliation. Keep proposals ephemeral and compute them locally using the last successful committed observation. The [architecture](../01_Architecture/HASSET_ARCHITECTURE.md#64-approved-v110-bulk-association-and-exact-match-suggestions-astv-406) defines generation, dependency, conflict and transaction behaviour.

## Context

On 8 December 2026 the owner agreed six decisions for the design of HAsset v1.1.0. The stable baseline is HAsset v1.0.0, commit `3996f5843aad72500ee420c8e44a0f29f1bf14a3`, schema 9. Individual links already require explicit confirmation against typed records. A catalogue can contain many exact Entity IDs alongside manual exceptions and several Devices per Asset. Choosing one link at a time repeats the same comparison and review, while trusting an identifier without the associated record and observation can attach the wrong endpoint after a rename, recreation or continuity break.

## Alternatives considered

- Treat matching IDs as permission to create links automatically. An identifier is comparison evidence and may be reused by a replacement identity. Explicit user review retains responsibility for the link.
- Infer Device ownership from a Device name, partial identifier or confidence score. Device names and Asset IDs can legitimately differ. Actual attachment and known expected Asset ownership provide traceable evidence.
- Derive Device links from every registry match or every selected pair. Unselected matches, manual non-exact choices and Group membership provide insufficient positive evidence. Limit suggestions to selected exact pairs and leave contested ownership to explicit resolution.
- Commit links independently through the individual routes. Independent commits can leave partial effects and evaluate final relationship and acceptance consequences at intermediate states.
- Persist a proposal queue or batch receipts. The writer can validate a bounded signed plan and record resulting links through the existing append-only audit. A separate store would add recovery and retention responsibilities.

## Rationale

Literal equality is simple to explain and test. Combining the expected ownership with the actual attached Device preserves the existing many-Device-per-Asset design and gives the reviewer evidence for every Device candidate. Manual choices cover genuine exceptions. Lock-time validation of the complete selection preserves existing constraints and makes association events and acceptance invalidation reflect the same committed state.

## Consequences and trade-offs

- A draft is ephemeral. The operator can recreate it from current data. A refreshed observation, changed dependency or newly stale capture can require review again under the rules in [§6.4.3–§6.4.4](../01_Architecture/HASSET_ARCHITECTURE.md#643-collective-review-and-confirmation-contract).
- An ambiguous or unsupported Device relationship may require a manual decision even when all Entity IDs are exact. An explicit Entity link may still reveal an identifier, Device consistency or direct membership finding.
- Schema 9 is sufficient because the atomic transaction writes existing typed link, identity and event rows and invokes current final-state checks. There is no new HA access or persisted proposal history.

### Owner-accepted defaults

| Choice | Accepted default |
| --- | --- |
| Positive Device evidence and dependency loss | One or more selected exact pairs with the same eligible Device and Asset. Explicitly selected exact pairs qualify. Existing or manual non-exact links supply no positive evidence. Clear a selected Device when support, unique ownership or eligibility is lost. |
| Conflicting ownership | Suppress suggestions for competing selected exact owners or contrary comparable existing or selected non-exact Entity links. Let the operator choose an eligible manual Device pair with the conflict visible. Existing Device links always retain their slot. |
| Observation changes | Preserve §6.2 material-change handling for new generations. Re-review a newly stale capture, a changed dependency or an expired eligible proof. An epoch break makes old endpoints ineligible. |
| Bounded review and replay | Cap review at 100 selected links, 50 rows per proposal/search page and 48 KiB of encoded proof. Reuse the ten-minute confirmation lifetime and retained association identities to prevent replay after successful commit. |

## Source Linear issue

[ASTV-406](https://linear.app/83degrees/issue/ASTV-406/define-hasset-v11-bulk-association-and-exact-match-suggestions)

## Supersedes

None. This extends individual association and retains the decisions in [DDR-08-015](DDR-08-015-home-assistant-registry-continuity.md), [DDR-08-016](DDR-08-016-current-reconciliation-findings-and-acceptances.md) and [DDR-08-018](DDR-08-018-v10-ui-and-common-interactions.md).
