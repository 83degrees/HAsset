# DDR-08-014 — Home Assistant observation, scoping and catalogue association

## Status

`Superseded`

Superseded by [DDR-08-015](DDR-08-015-home-assistant-registry-continuity.md).

## Decision

Use a manually refreshed, read-only Home Assistant observation model separate from the expected catalogue. Publish one coherent supported generation in schema 7, preserving the prior generation on failed refresh. Correlate observations only by native registry identity within the installation. Classify integration scope independently from complete observation and collision coverage. Record user-controlled, UUID-based device and entity associations with typed constraints and durable history. Permit new and reassigned links using the last successful committed observation after a failed or abandoned refresh. Show its generation, capture time and freshness, and require explicit confirmation displaying the stale-data warning. Recheck the observed UUID, presence, effective scope, expected lifecycle, applicable domain, cardinality and association dependencies. A material endpoint or link-outcome change requires a new preview. With no successful observation or a known source/registry continuity break, the affected observed endpoint is ineligible. An in-flight refresh leaves the committed view available. Disassociation remains available independently of freshness. The [approved architecture](../01_Architecture/HASSET_ARCHITECTURE.md#46-observed-home-assistant-records) defines the capture contract, scope inheritance, schema, lifecycle and validation.

Use Home Assistant Core 2026.11.0 as the minimum and the Supervisor Core proxy with strict application-side read and projection allowlists. Obtain native Group membership from registry metadata first. Where needed, use a bounded GET for one identified native Group and discard unrelated transient state data. Retain direct member IDs, including nested edges, or distinguish expanded evidence and unavailable membership. Use all current actual identifier claims, including excluded, disabled, hidden and source-only claims, to warn about opposing holders. Associated self and Missing historical IDs do not produce warnings. Actual observations never block an otherwise valid expected catalogue creation, rekey or reactivation, including with a stale, running or absent refresh. HAsset catalogue constraints and association integrity remain binding. Presenting reconciliation discrepancies remains a v0.8 increment.

## Context

[DDR-08-002](DDR-08-002-read-only-expected-actual-reconciliation.md) establishes the manual, read-only expected/actual boundary. [DDR-08-011](DDR-08-011-physical-asset-identity-allocation-and-lifecycle.md), [DDR-08-012](DDR-08-012-model-owned-expected-entities.md) and [DDR-08-013](DDR-08-013-groups-membership-and-shared-expected-entity-namespace.md) establish immutable expected identities, typed ownership and shared identifier reservations. ASTV-393 completed the schema 6 baseline. On 6 December 2026 the owner approved the Core minimum at 13:05 UTC, proxy transport and residual credential risk at 13:08 UTC, and bounded native Group membership read at 13:16 UTC. The owner accepted the integration assignment and unresolved-relation rules at 13:18 UTC and chose warnings only for actual identifier collisions at 13:19 UTC. At 13:25 UTC the owner approved the last-successful-observation policy for new and reassigned associations. At 13:29:28 UTC the owner accepted the exact design at PR #31 head `c8260c632276aad004797488ae3eacac29007562`. The acceptance retains the documented credential risk, bounded state exposure and observation coverage. Runtime compatibility awaits implementation validation.

## Alternatives considered

- Collect only from included integrations. That would hide excluded collision holders and require refresh to reconsider scope.
- Correlate by display name, Entity ID, physical identifiers or split mappings. These can change, be reused or identify several registry records.
- Read all Core states, config-entry options or an arbitrary template. These interfaces exceed the approved read surface.
- Treat the expanded membership output as the actual direct graph. Expanded identifiers omit intermediate edges and cannot prove direct topology.
- Enforce actual claims as part of the catalogue's reserved identifier namespace or require an up-to-date observation to edit the catalogue. This would couple expected modelling to external observations that can be incomplete or stale.
- Require a fresh observation for every new or reassigned link. This would prevent a user from linking against a last good generation after a failed or abandoned refresh, even when the known endpoints and integrity checks remain valid.
- Use a long-lived user token or custom intermediary. The token adds credential provisioning without a verified registry-only platform scope. An intermediary adds a new deployment and trust boundary that would need separate design and approval.

## Rationale

Complete supported observation provides ownership warnings and allows scope to change locally. Advisory warnings preserve independent catalogue planning during coverage gaps or observed conflicts. Explicit association avoids accidental catalogue adoption and preserves the meaning of expected records through actual renames and missing/recreated objects. A fenced, atomic generation switch prevents transient failures from looking like removals. The Core proxy uses the existing App channel, while the client confines state exposure to identified native Group membership requests.

## Consequences and trade-offs

The Supervisor credential can write to Core despite the App's read-only client. The bounded Group response transiently includes operational values, timestamps and context even though HAsset retains only permitted membership metadata and evidence of its coverage. Supported captures can miss state-machine-only entities and direct edges for unavailable or unsupported groups. Two projected collections increase refresh cost and provide consistency evidence within the observed contract. Operators can commit valid catalogue IDs with advisory warnings or unavailable coverage. New or reassigned associations still depend on verified identity, presence, effective scope, active expected lifecycle, applicable domain and cardinality. A stale observation can omit later Home Assistant changes, so the confirmation discloses which generation the link will rely on. The association event records that generation and freshness. A successful later capture can suspend the link if presence, scope or domain has changed.

## Source Linear issue

[ASTV-394](https://linear.app/83degrees/issue/ASTV-394/define-hasset-ha-discovery-integration-scoping-and-catalogue)

## Supersedes

Not applicable. This decision elaborates DDR-08-002 and preserves the accepted catalogue identity and lifecycle rules. It defines a later target beyond the zero-Core-API foundation described in DDR-08-004.
