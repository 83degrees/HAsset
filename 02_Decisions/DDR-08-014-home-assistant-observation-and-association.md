# DDR-08-014 — Home Assistant observation, scoping and catalogue association

## Status

`Proposed`

## Decision

Use a manually refreshed, read-only Home Assistant observation model separate from the expected catalogue. Publish one coherent supported generation in schema 7, preserving the prior generation on failed refresh. Correlate observations only by native registry identity within the installation. Classify integration scope independently from complete observation and collision coverage. Record user-controlled, UUID-based device and entity associations with typed constraints and durable history. The [proposed architecture](../01_Architecture/HASSET_ARCHITECTURE.md#46-observed-home-assistant-records) defines the capture contract, scope inheritance, schema, lifecycle and validation.

Use Home Assistant's registry and metadata WebSocket commands with strict application-side command and projection allowlists. Propose Core 2026.11.0 as the floor and the Supervisor Core proxy as the transport, conditional on owner approval of its credential capability. Capture supported expanded group metadata and source-only collision claims with explicit coverage. Presenting reconciliation discrepancies remains a later increment.

## Context

[DDR-08-002](DDR-08-002-read-only-expected-actual-reconciliation.md) establishes the manual, read-only expected/actual boundary. [DDR-08-011](DDR-08-011-physical-asset-identity-allocation-and-lifecycle.md), [DDR-08-012](DDR-08-012-model-owned-expected-entities.md) and [DDR-08-013](DDR-08-013-groups-membership-and-shared-expected-entity-namespace.md) establish immutable expected identities, typed ownership and shared identifier reservations. ASTV-393 completed the schema 6 baseline and the owner agreed the v0.7 design scope on 6 December 2026.

## Alternatives considered

- Collect only from included integrations. That would hide excluded collision holders and require refresh to reconsider scope.
- Correlate by display name, Entity ID, physical identifiers or split mappings. These can change, be reused or identify several registry records.
- Read all Core states or config-entry options for broader coverage. Those interfaces acquire operational readings or unrelated configuration data and exceed the agreed collection boundary.
- Use a long-lived user token or custom intermediary. The token adds credential provisioning without a verified registry-only platform scope. An intermediary adds a new deployment and trust boundary that would need separate design and approval.

## Rationale

Complete supported observation preserves collision checks and allows scope to change locally. Explicit association avoids accidental catalogue adoption and preserves the meaning of expected records through actual renames and missing/recreated objects. A fenced, atomic generation switch prevents transient failures from looking like removals. The Core proxy uses the existing App channel, while a narrow client constrains the actual operations. The design exposes the platform privilege and coverage limits for owner acceptance.

## Consequences and trade-offs

The Supervisor credential can write to Core despite the App's read-only client. Owner approval is required before enabling it, and a requirement for an intrinsically read-only credential would block this transport. Supported captures can miss state-machine-only entities and cannot guarantee direct group edges or absolute cross-registry point-in-time consistency. Double collection increases refresh cost. Stale and first-run behaviour protects claim-sensitive edits at the cost of making them dependent on a successful refresh.

## Review choices

1. Approve or decline the privileged Core proxy transport and proposed runtime floor, subject to tagged and authorised target verification.
2. Accept the proposed supported coverage for source-only identifiers and expanded group metadata, including unavailable membership and lack of a direct topology. If broader coverage is required, identify categories and approve a compatible metadata-only interface before implementation.
3. Confirm the integration assignment and unresolved-relation rules, including withholding uncertain rows and using the attached device's individual exclusion across integration boundaries.
4. Confirm proposed first-run/stale blocking, historical Missing ID reuse, associated-self handling and the refresh-dependent rules for creating or reassigning associations.

## Source Linear issue

[ASTV-394](https://linear.app/83degrees/issue/ASTV-394/define-hasset-ha-discovery-integration-scoping-and-catalogue)

## Supersedes

Not applicable. This decision elaborates DDR-08-002 and preserves the accepted catalogue identity and lifecycle rules. It defines a later target beyond the zero-Core-API foundation described in DDR-08-004.
