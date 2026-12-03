# DDR-08-003 — Self-contained Home Assistant App

## Status

`Accepted`

## Decision

HAsset targets a self-contained Home Assistant App for one Home Assistant instance per deployment. It is implemented in Python, uses its own persistent SQLite database, appears in the Home Assistant sidebar through Ingress, and has no external hosting, external database or product-specific external login.

The repository remains private initially. Any later public transition for App installation or update requires separate explicit user authority and the applicable publication/deployment controls. Product versions use SemVer beginning at `v0.1.0`, independent of monthly Linear projects.

## Context

HAsset needs a durable application and data boundary that is colocated with the intended Home Assistant deployment while remaining independently configurable and reusable for another single-instance deployment. Persistence must survive restart/update and participate in Home Assistant backup/restore.

## Alternatives considered

`ASTV-377` records no evaluated alternatives. This DDR does not infer comparisons with external hosting, other databases or other Home Assistant extension types.

## Rationale

This record preserves the agreed durable product and deployment boundary from `ASTV-377`. The source issue does not record comparative selection rationale, so no additional rationale is asserted here.

## Consequences / trade-offs

- The product depends on Home Assistant App, Ingress and backup/restore capabilities.
- A deployment connects to one Home Assistant instance and stores owned data locally in SQLite.
- App identity, storage paths, build inputs, target environments, evidence and rollback require later governed design.
- Private-repository deployment cannot assume anonymous platform access; any publication is security-sensitive, separately authorised and not fully reversible.
- No App manifest or runtime tree is created until implementation work defines the unresolved platform details.

## Source Linear issue

`ASTV-377`

## Supersedes

`Not applicable`
