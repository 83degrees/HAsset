# DDR-08-004 — HAsset foundation deployment and recovery

## Status

`Proposed`

## Decision

Deliver HAsset through Supervisor’s custom App repository mechanism with a local build and one Ingress-only Python application process stack per installation. Keep fixed Beta and stable repository source URLs, with independent Supervisor App identities. Bind each deployed candidate to its full Git SHA through the App manifest version and an independently verified build-input digest. Keep SQLite in App-private storage and use HAsset-only cold backup/restore to recover the matched prior application and data.

## Context

DDR-08-003 establishes the self-contained Home Assistant App boundary and the need for durable local data. v0.1.0 must turn that boundary into an operable shell. The repository remains private initially, Supervisor derives App identity from the exact source URL, and the application must prove both exact deployed identity and data recovery without touching Home Assistant configuration or domain data.

## Alternatives considered

- A prebuilt application image registry would give each image a pullable digest, but would add registry availability, publication and distribution controls. Local Supervisor builds meet the foundation objective with a pinned base, hash-locked inputs and runtime evidence.
- Reusing a single mutable source URL for both stages would avoid separate Supervisor storage identities but would couple Beta and stable delivery. Fixed branch-qualified sources preserve channel identity and require an explicit data handoff if a deployment changes channels.
- A hot backup with SQLite coordination would preserve availability. A cold, App-only backup uses Supervisor stop/copy/start, fits the initial workload and removes backup-time concurrency across App processes.

## Rationale

The combination gives the operator a verifiable candidate and a single recovery boundary for image, schema and data. It keeps install-time build inputs explicit and avoids a separate HAsset service or write path into Home Assistant.

## Consequences / trade-offs

- Candidate changes require a new manifest version and new evidence. Build or update must stop when the version, source, SHA or digest cannot be bound.
- Beta and stable installations have different storage identities. Moving a deployment between them requires a separate, proven data-transfer plan.
- HAsset is briefly unavailable during a cold backup. Rollback may discard HAsset-only changes made after the recovery point.
- Publication and target operations require separately recorded authority. Temporary anonymous access can leave persistent third-party copies.

## Source Linear issue

[ASTV-378](https://linear.app/83degrees/issue/ASTV-378/define-hasset-application-foundation-design)

## Supersedes

`Not applicable`. This decision elaborates DDR-08-003.
