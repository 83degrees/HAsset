# DDR-08-004 — HAsset foundation deployment and recovery

## Status

`Accepted`

## Decision

Deliver HAsset through Supervisor’s custom App repository mechanism with a local build and one Ingress-only Python application process stack per installation. Keep fixed Beta and stable repository source URLs, with independent Supervisor App identities. Bind each deployed candidate to its full Git SHA through the App manifest version and an independently verified build-input digest. Keep SQLite in App-private storage and use HAsset-only cold backup/restore to recover the matched prior application and data. Keep `83degrees/HAsset` private during initial development, then transition once to permanent public visibility after the initial publication review passes and the user separately authorises publication.

## Context

DDR-08-003 establishes the self-contained Home Assistant App boundary and the need for durable local data. v0.1.0 must turn that boundary into an operable shell. The repository remains private initially, Supervisor derives App identity from the exact source URL, and the application must prove both exact deployed identity and data recovery without touching Home Assistant configuration or domain data.

## Alternatives considered

- A prebuilt application image registry would give each image a pullable digest, but would add registry availability, publication and distribution controls. Local Supervisor builds meet the foundation objective with a pinned base, hash-locked inputs and runtime evidence.
- Reusing a single mutable source URL for both stages would avoid separate Supervisor storage identities but would couple Beta and stable delivery. Fixed branch-qualified sources preserve channel identity and require an explicit data handoff if a deployment changes channels.
- Repeated temporary public access would require repeated visibility changes and deployment coordination. Permanent public access gives Supervisor a consistent source for installation and updates and requires ongoing public-repository hygiene.
- A hot backup with SQLite coordination would preserve availability. A cold, App-only backup uses Supervisor stop/copy/start, fits the initial workload and removes backup-time concurrency across App processes.

## Rationale

The combination gives the operator a verifiable candidate and a single recovery boundary for image, schema and data. It keeps install-time build inputs explicit and avoids a separate HAsset service or write path into Home Assistant. A public source allows Supervisor to clone and refresh without GitHub credentials on the target.

## Consequences / trade-offs

- Candidate changes require a new manifest version and new evidence. Build or update must stop when the version, source, SHA or digest cannot be bound.
- Beta and stable installations have different storage identities. Moving a deployment between them requires a separate, proven data-transfer plan.
- HAsset is briefly unavailable during a cold backup. Rollback may discard HAsset-only changes made after the recovery point.
- Before publication, review the complete tree, reachable history and other material becoming public for secrets, private data, licensing and dependency suitability. Third-party copies may persist. Maintain that boundary for public branches, PRs, releases, logs and artefacts after publication.
- Initial publication, exact-candidate Beta operations, stable release and any stable deployment retain their own applicable gates and authorities.

## Source Linear issue

[ASTV-378](https://linear.app/83degrees/issue/ASTV-378/define-hasset-application-foundation-design)

## Supersedes

`Not applicable`. This decision elaborates DDR-08-003.
