# DDR-08-006 — Reference-register schema and extensible model attributes

## Status

`Proposed`

## Decision

Represent manufacturers, device classes, controllers and group classes as four independent relational registers with immutable UUID identities and register-local codes. Store each manufacturer's one inclusive model-number interval and enforce non-overlap in SQLite. Represent device-class model attributes and choice options as linked records with stable identities, explicit validation metadata and restrictive dependencies. Add those structures through a forward-only schema 1-to-2 migration that preserves the original initialisation marker. Manage them through authenticated, CSRF-protected Settings forms whose mutations are validated and committed atomically.

Models will retain manufacturer and model number as core fields and own typed values for their device class's definitions; physical assets will inherit model specifications. The reference-register increment defines that future referential contract but creates no placeholder Models or Assets tables.

## Context

HAsset needs user-managed reference data before Models can be implemented. The registers start empty and must accept deployment-specific data without embedding private workbook content or assumed real-world codes. Manufacturer ranges, configurable attributes and future naming inputs introduce concurrency, dependency and compatibility risks that application-only prechecks cannot resolve safely. The existing foundation database is schema 1 and its `initialized_at` marker is recovery evidence that must survive migration.

## Alternatives considered

- One polymorphic register table would reduce table count, but would weaken type-specific constraints, complicate manufacturer ranges and make accidental cross-type references easier. Separate tables keep each register and its uniqueness boundary explicit.
- Hardcoded per-device-class model columns would be simple for the first classes, but every new attribute would require a schema and application change and would blur identifying versus descriptive configuration.
- JSON attribute definitions and values would be flexible, but would move referential integrity, choice identity and type validation out of the relational boundary.
- Application-only overlap and uniqueness checks would provide friendly preflight messages, but concurrent writers could both pass. Database constraints and triggers inside an immediate transaction provide the authoritative decision.
- Creating empty Models and Assets tables now would make dependency examples concrete, but would prematurely fix later schemas. A documented restrictive foreign-key and validation contract preserves the boundary without placeholder domain tables.

## Rationale

Separate constrained tables make the four product concepts and their code namespaces unambiguous. Linked definitions allow device classes to evolve without schema-per-class changes, while immutable definition and choice identities keep future values stable when labels or ordering change. Database enforcement protects invariants under concurrent requests, and revision-checked transactions make stale edits visible. The narrow migration advances persistence without altering foundation identity or authorising runtime, deployment or Home Assistant connectivity work.

## Consequences / trade-offs

- Schema 2 contains more tables and validation logic than a generic or JSON design, and the application must translate constraint failures into usable messages.
- SQLite serialises register mutations through `BEGIN IMMEDIATE`; this favours integrity and is acceptable for low-volume manual Settings administration.
- Attribute type, required/classification, unit, ownership, choice-code and deletion changes are blocked after model values exist until the Models increment supplies compatibility and identifier-impact analysis. This is intentionally safer than silently coercing or invalidating values.
- Manufacturer range changes are blocked if they overlap another range or would exclude an existing model number.
- Choice values use stable choice UUIDs, so display labels and order can change without rewriting model values; code changes and deletion remain dependency-sensitive.
- The four registers and attribute definitions start empty. Production defaults, inferred manufacturer data, Excel import, Models, Assets, naming evaluation and Home Assistant connectivity remain outside this decision.
- This design does not authorise a runtime change, Beta integration, deployment, foundation-gate waiver or release.

## Source Linear issue

[ASTV-382](https://linear.app/83degrees/issue/ASTV-382/define-hasset-reference-registers-and-configurable-model-attributes)

## Supersedes

`Not applicable`. This decision elaborates DDR-08-001 without changing its identity semantics.
