# DDR-08-001 — Stable asset identity and configurable naming

## Status

`Superseded`

[DDR-08-012](DDR-08-012-model-owned-expected-entities.md) supersedes the primary/secondary entity naming decision. [DDR-08-013](DDR-08-013-groups-membership-and-shared-expected-entity-namespace.md) proposes to supersede the logical-Group identity and membership decision on acceptance. The other decisions in this record carry forward.

## Decision

HAsset identifies a physical asset with a location-independent model mask plus a sequence unique within that model. Models separate configurable identifying attributes from descriptive attributes, and entity identifiers inherit the asset identifier with function suffixes for secondary capabilities. Logical groups use a separate class/controller/technical-ID identity and are not physical assets.

Models, assets, entities and groups also receive immutable internal IDs. Asset retirement preserves identity, associations and history; sequences are not reused. Naming rules are configurable and changes require validation and impact preview before an atomic HAsset commit with identifier history retained.

## Context

HAsset must catalogue durable physical objects independently of Home Assistant's device-record shape, entity capabilities and location metadata. One physical object can appear as several Home Assistant devices and entities, and its location can change without changing what the object is. The initial lighting convention is one configured pattern, not a fixed product-wide identity algorithm.

## Alternatives considered

`ASTV-377` records no evaluated alternatives. This DDR does not infer or reconstruct alternatives that were not supplied by the governing issue.

## Rationale

This record preserves the agreed durable identity and naming constraint from `ASTV-377`. The source issue does not record comparative selection rationale, so no additional rationale is asserted here.

## Consequences / trade-offs

- HAsset identity remains stable across moves, Home Assistant record changes and integration-specific device splitting.
- Configurable masks support different device classes without turning descriptive data into identity accidentally.
- Immutable internal IDs and non-reused sequences require retained retired records and identifier history.
- Rule changes and user overrides require collision, range and Home Assistant-format validation before commit.
- Home Assistant identifiers remain expected values only until a user independently applies changes in Home Assistant.

## Source Linear issue

`ASTV-377`

## Supersedes

`Not applicable`
