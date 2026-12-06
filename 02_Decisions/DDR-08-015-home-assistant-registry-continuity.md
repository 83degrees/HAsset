# DDR-08-015 — Home Assistant registry continuity and observation identity

## Status

`Accepted`

[Owner acceptance, 6 December 2026](https://linear.app/83degrees/issue/ASTV-395/implement-hasset-ha-discovery-integration-scoping-and-catalogue#comment-ed0183c4-3e17-4995-af3d-6c1e00c76cd3).

## Decision

Keep Home Assistant observation separate from the expected catalogue. Manually capture the approved read-only registry and Group projections and publish a coherent generation in one transaction. Preserve the last successful capture after failure. Integration scoping applies to discovery and reconciliation, while current identifier claims from the active epoch remain advisory for ordinary catalogue commands. Retain explicit, typed, UUID-based associations. A stale capture within the active epoch can support a new or reassigned link after the user confirms the warning and the service rechecks endpoint eligibility and dependencies. Disassociation remains available regardless of freshness.

Allow an administrator to declare a known break in source or registry continuity after an impact preview and explicit confirmation. Atomically audit the declaration, fence the old refresh and advance the observation identity epoch. Scope native key uniqueness to that epoch. Prior UUIDs and links remain inspectable and ineligible for current reconciliation, creation or reassignment. After a successful capture in the new epoch, new observations receive new UUIDs even when native keys recur. Link to the new observations only by an explicit association or reassignment. Ordinary restart, upgrade, rename and temporary connectivity failure preserve the epoch. The [architecture](../01_Architecture/HASSET_ARCHITECTURE.md#71-declare-a-home-assistant-continuity-break) defines the transaction and eligibility rules.

## Context

DDR-08-014 established the Core 2026.11.0 floor, the bounded Supervisor proxy and Group read contract, and the one-installation observation model. It required a known continuity break to make affected endpoints ineligible but left the detection and native-key reuse rules unspecified. On 6 December 2026 at 13:43 UTC the owner approved an explicit operator declaration and a fresh identity epoch. The approved reads do not provide an authoritative registry continuity signal.

## Alternatives considered

- Infer a continuity break from the registry shape or HA version. Ordinary upgrades and removals can resemble a break, and a reset or restore can present the same keys.
- Continue to match native keys after a declared break. Key reuse could attach a historical link to a different registry object.
- Delete prior observations or transfer their links automatically. Either action would discard the operator's link decision and obscure the previous relationship.

## Rationale

The administrator can confirm an external change HAsset cannot infer from its approved reads. An epoch prevents false identity matches and preserves the observations and association history needed for explicit resolution. Fencing the previous attempt keeps the declaration effective even when a refresh is underway.

## Consequences and trade-offs

HAsset relies on an administrator declaring a known break. After declaration it has no current observations until a successful refresh. Existing links need explicit resolution, and historical data must remain accessible. The refresh contract, coverage limitations, credential risk, and bounded Group response accepted in DDR-08-014 carry forward. The continuity workflow adds no Home Assistant read surface or permission.

## Source Linear issue

[ASTV-395 owner decision](https://linear.app/83degrees/issue/ASTV-395/implement-hasset-ha-discovery-integration-scoping-and-catalogue#comment-ef57abff-57e2-4431-afb4-d598bd91cbea)

## Supersedes

[DDR-08-014](DDR-08-014-home-assistant-observation-and-association.md).
