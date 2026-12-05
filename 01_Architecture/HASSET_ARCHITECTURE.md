# HAsset Architecture

## 1. Authority and state

This document is the authoritative architecture for HAsset’s target design established by `ASTV-377`, its v0.1.0 foundation approved through `ASTV-378`, its v0.1.0 client-support boundary amended through `ASTV-381`, its reference-register design extended through `ASTV-382`, its Models-register design extended through `ASTV-385`, and the candidate-specific 0.3.0-beta.1 client-support boundary accepted through `ASTV-387`.

The v0.4.0 Physical Assets design was accepted through `ASTV-388`. [DDR-08-011](../02_Decisions/DDR-08-011-physical-asset-identity-allocation-and-lifecycle.md) records the decision and alternatives.

ASTV-390 approved the v0.5.0 Expected Entities design in §§4.4, 5.2, 9 and 10. [DDR-08-012](../02_Decisions/DDR-08-012-model-owned-expected-entities.md) records the accepted decision. ASTV-391 implemented and validated that design; schema 5 is the implementation baseline.

ASTV-392 approved the v0.6.0 Groups, membership and shared Expected Entity namespace design in §§4.5, 5.3, 9 and 10. [DDR-08-013](../02_Decisions/DDR-08-013-groups-membership-and-shared-expected-entity-namespace.md) records the accepted durable decision. Schema 6 is not implemented by this design increment.

The accepted baseline describes the **approved target**. Current runtime implementation is established by candidate evidence. At the start of `ASTV-377`, the repository contained only the governance projection and a short README; HAsset application source, database, App packaging and deployment evidence did not exist.

The DDRs preserve the durable decisions. [DDR-08-004](../02_Decisions/DDR-08-004-foundation-deployment-and-recovery.md) records the foundation deployment and recovery trade-offs. [DDR-08-005](../02_Decisions/DDR-08-005-v010-ios-ingress-compatibility-limitation.md) records the v0.1.0 iOS Ingress compatibility limitation. [DDR-08-006](../02_Decisions/DDR-08-006-reference-register-schema-and-extensible-model-attributes.md) records the relational reference-register and configurable model-attribute design. [DDR-08-009](../02_Decisions/DDR-08-009-device-class-model-masks-and-atomic-identifier-changes.md) records device-class-owned model masks and atomic identifier-impact changes. [DDR-08-010](../02_Decisions/DDR-08-010-030-beta1-desktop-only-client-acceptance.md) records the candidate-specific desktop-only client acceptance boundary for 0.3.0-beta.1.

## 2. Product intent and boundaries

HAsset provides a durable expected catalogue of Home Assistant-related physical assets, Models, Expected Entities and logical groups. It generates and validates expected identifiers, observes selected Home Assistant registry metadata through a strictly read-only connection, and presents discrepancies for a user to resolve manually.

HAsset owns its expected catalogue, rules, audit history, exclusions, actual snapshots and discrepancy calculations. Home Assistant owns its devices, entities, areas, groups, identifiers, friendly names, runtime readings and states.

The boundary is absolute for this product baseline:

- HAsset never creates, updates, deletes, renames, reassigns or groups anything in Home Assistant.
- A user makes any desired Home Assistant change using Home Assistant-controlled tools.
- A later user-initiated HAsset refresh observes the resulting registry state.
- Discovery or reconciliation never changes expected or actual data automatically; only explicit user actions change HAsset expectations.
- Live readings, current states and state history are outside reconciliation scope.

Each deployment connects to exactly one independently configurable Home Assistant instance. HAsset is reusable across deployments, but a deployment does not aggregate several instances.

## 3. Context and target components

The target is a self-contained Home Assistant App implemented in Python, using SQLite for owned persistent data, and exposed in the Home Assistant sidebar through Ingress. It has no external hosting, external database or product-specific external login.

| Component | Target responsibility | Boundary |
| --- | --- | --- |
| Ingress web interface | Desktop-first tables, filters, sorting, searching, bulk workflows and mobile-usable access | Relies on Home Assistant Ingress; no separate external login. |
| Application/API layer | Coordinates commands, validation, previews, imports/exports, refresh and queries | Python and Flask with server-rendered Jinja; the foundation uses one Gunicorn worker. |
| Catalogue service | Maintains reference registers, models, assets, expected entities, groups and memberships | Writes only to HAsset persistence. |
| Naming and identity service | Evaluates configurable masks and suffix rules, allocates suggestions, validates ranges/duplicates, and previews rule impact | Does not apply identifiers in Home Assistant. |
| Reconciliation service | Compares expected catalogue with the last successful actual snapshot and produces consolidated discrepancies | Deterministic comparison; does not mutate either side. |
| Read-only Home Assistant adapter | On explicit refresh, retrieves supported device/entity registry metadata, areas and group membership where available | No Home Assistant mutation operations are permitted. Exact API/auth route unresolved. |
| Excel adapter | Validates, previews and commits supported imports; exports registers and reconciliation views | Exact workbook schema awaits original-workbook verification. |
| Audit service | Records revisions to models, assets, naming rules and expected IDs and retains prior reconciliation results | Retention and compaction policy unresolved. |
| SQLite persistence | Stores the owned catalogue, configuration, exclusions, snapshots, discrepancies and audit history | Foundation storage, schema versioning and recovery are defined in Section 10. Domain schemas are defined incrementally in Sections 4 and 10. |

## 4. Information model

All models, assets, expected entities and logical groups have immutable internal IDs. User-facing technical identifiers may change through governed HAsset actions, but internal identity and history persist.

### 4.1 Reference registers

HAsset maintains four independent registers:

- manufacturers;
- device classes;
- controllers; and
- group classes.

Each record has an immutable, application-generated UUID internal ID, a code, display name, optional description and positive integer revision used to reject stale edits. A code is nonempty lowercase ASCII alphanumeric (`[a-z0-9]+`) and unique within its own register; the same code may exist in different registers. Display names are nonempty after trimming. Empty optional descriptions are stored as `NULL`.

A manufacturer additionally owns one inclusive integer interval, `model_number_min` through `model_number_max`. The lower bound must not exceed the upper bound, and no two manufacturer intervals may touch or overlap: for every other manufacturer, either the new maximum is less than the existing minimum or the new minimum is greater than the existing maximum. Model numbers remain manually assigned. HAsset supplies no real manufacturers, codes or ranges.

A device class owns zero or more model-attribute definitions as linked records. Each definition has an immutable UUID, device-class foreign key, code unique within that device class, display name, optional description, value type (`text`, `number`, `boolean` or `choice`), required flag, classification (`identifying` or `descriptive`), nonnegative display order unique within the device class, optional numeric unit, and revision. A numeric unit is permitted only for `number`; `choice` requires at least one choice before the definition may be used by a model. Definition codes use `[a-z0-9]+` as stable machine keys within their device class.

A choice-list definition owns ordered choices. Each choice has an immutable UUID, owning-definition foreign key, stable code unique within that definition, nonempty display label, nonnegative display order unique within the definition, and revision. Choice codes use `[a-z0-9]+`. Future model values reference the choice UUID rather than copying a mutable label or positional index.

Controllers are logical controller classifications. They are not Home Assistant integrations, integration instances or devices and remain independent of manufacturer and device class. Group classes are likewise independent of controller and device class. Groups reference both registers as defined in §4.5.

#### 4.1.1 Relational schema and integrity

Schema 2 adds `manufacturers`, `device_classes`, `controllers`, `group_classes`, `device_class_attribute_definitions` and `device_class_attribute_choices`. All tables use immutable text UUID primary keys and the common code/name/description/revision checks above. Register code uniqueness is a separate `UNIQUE(code)` constraint on each register. Attribute definitions use `UNIQUE(device_class_id, code)` and `UNIQUE(device_class_id, display_order)`; choices use `UNIQUE(attribute_definition_id, code)` and `UNIQUE(attribute_definition_id, display_order)`.

| Table | Additional columns | Principal constraints |
| --- | --- | --- |
| `manufacturers` | `model_number_min INTEGER`, `model_number_max INTEGER` | Both values have SQLite integer storage type; minimum is not greater than maximum; inclusive interval does not overlap any other manufacturer. |
| `device_classes` | None | Register-local code uniqueness. |
| `controllers` | None | Register-local code uniqueness. |
| `group_classes` | None | Register-local code uniqueness. |
| `device_class_attribute_definitions` | `device_class_id`, `value_type`, `is_required`, `classification`, `display_order`, `numeric_unit` | Owner exists; type and classification are from their closed sets; Boolean flag is `0` or `1`; order is a nonnegative integer; unit is `NULL` unless type is `number`. |
| `device_class_attribute_choices` | `attribute_definition_id`, `code`, `display_label`, `display_order` | Owner exists and has type `choice`; label is nonempty after trimming; order is a nonnegative integer. |

Database `CHECK` constraints enforce positive revisions, trimmed nonempty names and labels, integer/Boolean domains, closed enumerations and the code grammar using `length(code) > 0 AND code NOT GLOB '*[^a-z0-9]*'`. Optional blank text is normalised to `NULL` before persistence. Binary uniqueness is sufficient because only lowercase ASCII codes are valid.

Attribute definitions reference device classes with `ON UPDATE RESTRICT ON DELETE RESTRICT`. Choices reference their definitions with the same behaviour. Foreign keys are enabled on every connection. Deletion therefore fails while a dependent definition or choice exists, and future domain tables must use restrictive foreign keys rather than cascading catalogue identity. The application translates constraint failures into field-specific, actionable messages; database constraints remain the final race-safe authority.

Two database triggers, covering manufacturer insert and range update, reject an interval when the inclusive-overlap predicate is true for another manufacturer. Additional triggers prevent primary-key or owner changes, reject choices whose owner is not a choice-list definition, and reject changing a definition away from `choice` while choices exist. All mutations use `BEGIN IMMEDIATE`, re-read dependencies and the submitted revision inside the transaction, apply the change, then commit. SQLite's single-writer lock plus the unique constraints and triggers makes concurrent uniqueness and overlap checks authoritative rather than relying on a preflight query. Updates increment `revision`; a stale submitted revision causes no mutation and asks the user to reload.

#### 4.1.2 Dependency-safe changes

An unreferenced code may be edited. Once a register or attribute-definition code contributes to a model, asset, expected identifier or rule, changing it requires the Section 5 impact preview and explicit confirmation; until that capability exists the write path rejects the change. Manufacturer range edits must also prove that every existing model number remains inside the proposed interval. Deletion is rejected while any dependent record exists.

Display name, description and display order changes do not alter stored model values. Changing an attribute's type, required flag, identifying/descriptive classification, unit, owning device class, numeric bounds or choice population can change validity or identity. Once model values exist, such a change must run the Section 4.2.3 compatibility and identifier-impact rules and commit all accepted effects atomically. Attribute-definition ownership is immutable. A choice label may change because values reference its UUID; a referenced choice code changes only through the impact path when it contributes to an identifier, and referenced choice deletion remains blocked.

### 4.2 Models

A model has an immutable application-generated UUID and belongs to one manufacturer and one device class. It has a trimmed nonempty display name, optional description, manually assigned integer model number, generated model identifier and positive aggregate revision. The model number must fall inside the manufacturer's configured inclusive range and is unique within that manufacturer. The generated identifier is unique across the complete Models register. HAsset never appends or changes content silently to resolve a collision.

Manufacturer, device class and model number are core model fields rather than configurable attributes. Model attribute values belong to the model; physical assets inherit those specifications and do not duplicate them. Each model has at most one value per device-class attribute definition. The definition must belong to the model's device class, every required definition and every definition selected by the class mask must have a value, and a choice value references an immutable choice UUID owned by that definition. Missing is distinct from numeric zero and Boolean false.

Values use the following closed representations and validation rules:

- `text` is trimmed nonempty Unicode of at most 255 code points. An identifying text value is additionally lowercase ASCII alphanumeric (`[a-z0-9]+`) and at most 64 characters. This increment does not add configurable regular expressions or silent character removal.
- `number` is stored as canonical decimal text, not binary floating point. Input must be finite base-10 notation with no exponent, at most 18 significant digits and at most 6 fractional digits; canonicalisation removes a leading plus, redundant integer zeroes and trailing fractional zeroes and maps negative zero to `0`. A definition may specify inclusive canonical decimal minimum and maximum bounds. Bounds, values and comparisons use Python `Decimal` exact arithmetic and never SQLite numeric coercion.
- `boolean` is stored as database integer `0` or `1`; both are present values.
- `choice` stores the selected choice UUID. The choice must still belong to the model's definition at commit time.

Changing a model's device class is an aggregate replacement: the command supplies the complete candidate value set for the new class, validates its mask and definitions, and removes old-class values only in the same successful transaction. Changing manufacturer revalidates the model number against the new range and manufacturer-local uniqueness. Deletion is rejected while any dependent asset, expected definition, identifier-history or other governed record exists. Foreign keys use restrictive update and deletion.

The existing lighting convention remains only an initial configuration. A device class's configured mask determines the model identifier. Section 4.3 defines the separate asset sequence and suffix format. Fitting, wattage, colour, temperature and dimming remain descriptive unless their definitions are explicitly classified as identifying and selected by that device class's mask. Manufacturer and controller remain independent concepts.

#### 4.2.1 Device-class model masks

Each device class owns exactly one model mask before any model of that class may be created. A mask is a versioned aggregate with an immutable UUID and ordered components; there is no global default, inheritance or per-model override. The mask is structured data, never an expression or executable code. Copying another class's mask is a possible later editing convenience only and does not create inheritance.

A valid mask contains each of `device_class_code`, `manufacturer_code` and `model_number` exactly once. It may additionally contain an identifying attribute definition from the same device class at most once. Descriptive definitions, display names, descriptions and controller are ineligible. Any component may be ordered anywhere. The separator before each component after the first is independently either empty or `_`; the first has no separator. Empty separators are the UI default, but no mask or model data is seeded automatically.

The `model_number` component may declare a minimum magnitude digit width. Model numbers retain schema 2's full signed SQLite-int64 domain (`-9223372036854775808` through `9223372036854775807`); schema 3 does not introduce a nonnegative restriction. Width adds leading zeroes to the absolute magnitude without truncating or changing the stored integer, range rule or manufacturer-local uniqueness. An identifying numeric component may likewise declare a minimum integer-part width. Identifying Boolean components require distinct lowercase alphanumeric true and false codes. Choice components render the stable choice code, never the display label.

Component rendering is deterministic:

- device-class, manufacturer, identifying-text and choice components render their validated lowercase alphanumeric codes or value;
- model number renders an optional `n` negative marker followed by the zero-padded absolute decimal magnitude. Positive input never renders a plus marker, and zero is nonnegative; for example `-12` at width 4 renders `n0012`, `12` at width 4 renders `0012`, and the int64 minimum at width 19 renders `n9223372036854775808`;
- a canonical identifying number renders an optional `n` negative marker, the zero-padded magnitude's integer part, and, when present, `d` followed by canonical fractional digits; for example `-12.50` renders `n12d5` before any configured padding;
- Boolean renders the configured true or false code.

The numeric `n` and `d` markers keep components lowercase alphanumeric without rounding or losing sign or scale meaning. Model-number parsing accepts the existing optional input sign, stores the exact signed int64, and performs padding in Python after obtaining the absolute arbitrary-precision magnitude so the int64 minimum is lossless. A configured minimum width is an integer from 1 through 19 for model number and 1 through 18 for an attribute number; `NULL` means no padding. Mask evaluation rejects missing values, invalid formatting and an identifier longer than 255 characters or outside lowercase ASCII alphanumeric plus configured underscore separators. Global identifier uniqueness remains the final protection against collisions between different component boundaries or masks.

#### 4.2.2 Schema 3 model structures

Schema 3 adds only the Models increment structures and the definition metadata needed to validate number values. It adds nullable `numeric_min` and `numeric_max` canonical-decimal columns to `device_class_attribute_definitions`; they are permitted only for `number`, must satisfy the common precision and scale limit, and minimum must not exceed maximum.

| Table | Purpose and principal constraints |
| --- | --- |
| `device_class_model_masks` | `id`, unique restrictive `device_class_id`, `revision`. One committed row represents the class's complete mask aggregate; UUID and owner are immutable and revision is positive. |
| `device_class_model_mask_components` | `id`, restrictive `mask_id`, unique nonnegative `position`, `component_kind`, nullable `attribute_definition_id`, `separator_before`, nullable `minimum_integer_width`, nullable `boolean_true_code`, nullable `boolean_false_code`. The closed kinds are the three core components plus `attribute`; partial uniqueness prevents a repeated core kind or attribute. Only an attribute component may name a same-class identifying definition. The first component has empty separator and later separators are empty or `_`; formatting columns are non-`NULL` only for their applicable kinds/types. |
| `models` | `id`, restrictive `manufacturer_id`, restrictive `device_class_id`, `model_number`, `display_name`, nullable `description`, `generated_identifier`, `revision`. UUID and generated identifier are immutable except through their named aggregate/impact commands; revision is positive; model number has signed SQLite integer type with the unchanged int64 domain; `UNIQUE(manufacturer_id, model_number)` and `UNIQUE(generated_identifier)` enforce both uniqueness scopes. The identifier domain also reserves an internal rekey namespace that no valid mask can generate and that may never exist in a committed state. |
| `model_attribute_values` | `id`, restrictive `model_id`, restrictive `attribute_definition_id`, nullable `text_value`, nullable canonical `number_value`, nullable `boolean_value`, nullable restrictive `choice_id`. Exactly one value column is populated and `UNIQUE(model_id, attribute_definition_id)` holds. Cross-table triggers enforce same-class ownership, declared type, Boolean domain and choice ownership. |
| `model_identifier_history` | `id`, restrictive `model_id`, `prior_identifier`, `replaced_at`. The UTC timestamp is canonical ISO 8601 text. A row records every committed replacement and is not a source for current identity. |

Model and mask aggregate commands use `BEGIN IMMEDIATE`, re-read revisions and dependencies, validate the complete proposed aggregate, calculate all affected identifiers, append prior identifiers where values change, apply the complete change and increment revisions before commit. Database uniqueness, foreign keys, checks and triggers are the final race-safe authority. No Assets, expected-entity or other downstream placeholder tables are created.

SQLite unique constraints are immediate, including within one multi-row statement, so a valid swap or cycle cannot be applied directly. After preview freshness succeeds under the write lock, an identifier-changing command therefore:

1. builds the complete final mapping and rejects duplicate proposed identifiers or any collision with a model outside the changed set, including an affected model whose identifier remains unchanged;
2. assigns every actually changing model a unique transaction-local identifier in the reserved `__hasset_rekey__<transaction UUID>__<model UUID>` namespace without changing revision or history;
3. assigns the validated final identifiers now that every old changed identifier is vacant;
4. appends exactly the original committed identifier, never the rekey value, to history and increments each changed model revision once;
5. asserts that no reserved identifier remains, reruns applicable integrity checks and commits.

Final mask output must begin and end with an alphanumeric component and can contain only single configured underscores between nonempty components, so it can never enter the leading-double-underscore rekey namespace. `BEGIN IMMEDIATE` serialises writers, while rollback-journal readers continue to see the old committed snapshot; the command connection is not used to render intermediate state. Thus rekey identifiers are neither externally visible nor historical. Any stale preview, true final-state collision, constraint failure, incomplete final assignment or assertion failure rolls back the reference/mask change, identifiers, history and revisions together.

The application validates a submitted mask as one complete aggregate before opening the transaction, then revalidates it under the write lock. Database checks, foreign keys, partial unique indexes and triggers enforce every row-local and cross-row invariant that remains valid while components are being replaced. Model insert and update triggers reject a class whose committed mask lacks exactly the three mandatory components or contains an invalid definition reference. The service is the only supported mutation surface and never exposes partially replaced mask rows outside the transaction.

#### 4.2.3 Compatibility and identifier-impact rules

Compatibility checks apply to the complete affected model population, not a sample:

- changing a manufacturer range is rejected if any model number falls outside it; overlap checks remain authoritative;
- changing a model's manufacturer or number validates the destination range and manufacturer-local uniqueness;
- changing a required flag from false to true succeeds only when every existing model of the class already has a value, unless the same aggregate command supplies all missing values; changing it to false does not make a mask-selected value optional;
- changing an attribute type is rejected while any model value or mask component references the definition. An unused definition may change type subject to normal definition and choice constraints;
- changing `identifying` to `descriptive` is rejected while the definition is in the mask unless the same mask command removes it; the removal follows impact preview. Changing to `identifying` does not affect identifiers until a later mask command selects it;
- changing numeric bounds succeeds only when every existing value remains valid. Bound edits do not rewrite a valid canonical value;
- changing a referenced choice code, manufacturer code, device-class code, mask, or selected identifying value recalculates all affected identifiers through Section 5. Choice deletion, definition deletion and register deletion remain blocked while referenced;
- display labels, display names, descriptions, units and order may change without identifier preview when they leave value validity and rendered codes unchanged.

If a proposed command would require implicit value conversion, silent truncation, rounding, automatic collision repair or deletion of a dependent value, it is rejected. The user must first make explicit compatible model changes through governed commands.

### 4.3 Physical assets

The v0.4.0 design adds the Physical Assets register to the HAsset catalogue. Each asset has one existing model and an immutable application-generated UUID. Manufacturer, device class, model identifier and model attributes are derived through the model relationship. The asset owns its sequence, generated asset identifier, lifecycle, and optional display name, serial number, free-text location and notes. Blank optional text is stored as `NULL`. Free-text location has no relationship to a Home Assistant area and never contributes to identity. Purchase, warranty and maintenance data are outside this register.

A physical asset can eventually be associated with several Home Assistant device records without losing its own identity. Schema 4 creates no placeholder rows or tables for Expected Entities, logical groups, discovery or associations. The Expected Entities relationships are defined in §4.4. Group membership references an asset-derived Expected Entity UUID rather than the asset UUID as defined in §4.5; future association references use the applicable stable catalogue UUID. Both participate in deletion and impact checks.

#### 4.3.1 Sequence allocation and display format

A sequence is a whole positive integer in the SQLite signed 64-bit range 1–9,223,372,036,854,775,807. Parse decimal digit input directly as an integer before binding it to SQLite. Reject zero, negative, fractional, exponent and out-of-range input. Preserve exact values in forms, previews and digests, including values beyond JavaScript's safe integer range. Leading zeroes in input do not change the underlying allocation.

An allocation permanently reserves a pair of model UUID and sequence. The suggestion is 1 for a model with no allocations and otherwise one above the highest sequence ever allocated to that model. Use the ledger rather than the live register or identifier history to compute it. If the highest allocation already equals the integer maximum, show no automatic suggestion and allow a valid manually selected gap. Explicit overrides can use any unallocated value in range. Always claim the submitted exact value under the write lock and never substitute a different sequence.

Append the formatted sequence to the evaluated identifier of the assigned model. The device class owns one separate suffix format shared by all its models. Configure the format explicitly before the first allocation for that class, with no seeded rows, implicit fallback or per-model override. The editor accepts an empty or underscore separator and a minimum width of 1–19 digits. Width 1 gives unpadded output. Pad on the left without truncation. For example, the synthetic model identifier `sensora12` with sequence 3, underscore and width 3 yields `sensora12_003`. Validate the complete identifier against the existing lowercase ASCII alphanumeric and single-underscore grammar and a 255-character limit, including the suffix. A destination without a configured format, or a final identifier exceeding the limit, prevents an operation that needs to render it. The format cannot be removed while any current asset, including a retired asset, belongs to the class through its model.

Generated asset identifiers are globally unique across current active and retired rows, in their own namespace. An identifier string may be used again once no current row holds it. Historical entries can therefore repeat and must be interpreted through their asset UUID and change order. The separate model/sequence ledger never permits reuse, even if the original asset was deleted or is currently using another allocation.

#### 4.3.2 Schema 4 relational design

UUIDs are canonical text, timestamps are UTC ISO 8601, and revisions are positive SQLite integers. All new foreign keys use restrictive update and deletion. New tables and indexes start empty.

| Table | Columns and principal constraints |
| --- | --- |
| `device_class_asset_sequence_formats` | `device_class_id` primary key and FK to `device_classes.id`, `separator`, `minimum_width`, `revision`. Immutable class ownership. Check separator and integer width against §4.3.1. |
| `physical_asset_identities` | `id` primary key, `created_at`. Immutable retained UUID anchor, with one row created in the same transaction as each initial registration. It prevents identity reuse and retains allocation and lifecycle evidence if the live asset is deleted. |
| `physical_asset_sequence_allocations` | `model_id` FK to `models.id`, `sequence`, `asset_id` FK to `physical_asset_identities.id`, `allocated_at`. Primary key `(model_id, sequence)`, alternate unique key `(asset_id, model_id, sequence)`, integer and positive range checks. Append-only. The primary key also supports reverse lookup of a model's allocation high-water mark. |
| `physical_assets` | `id` primary key and FK to the identity anchor, `model_id`, `sequence`, `generated_identifier`, nullable `display_name`, `serial_number`, `location` and `notes`, `status` (`active` or `retired`), nullable `retired_at`, `revision`. Composite FK `(id, model_id, sequence)` to the allocation's alternate key proves that the selected pair belongs to this asset. Binary `UNIQUE(generated_identifier)` covers both statuses. Check that `retired_at` is present exactly when retired. |
| `physical_asset_identifier_history` | `asset_id` FK to `physical_assets.id`, `change_revision`, `prior_identifier`, `replaced_at`. Primary key `(asset_id, change_revision)`. Append the original identifier at each revision that changes it. No uniqueness constraint on historical identifier strings. Its restrictive FK blocks deletion of an asset with identifier history. |
| `physical_asset_lifecycle_events` | `asset_id` FK to the retained identity anchor, `event_revision`, `event_kind`, `occurred_at`, optional prior and resulting model/sequence pairs. Primary key `(asset_id, event_revision)`. Closed event kinds are `created`, `retired`, `reactivated`, `model_reassigned`, `sequence_amended` and `deleted`. Each supplied pair references `(asset_id, model_id, sequence)` in the ledger. Require absent pairs to be wholly null, with only a resulting pair on creation, only a prior pair on deletion, both on assignment changes, and the same pair on retirement/reactivation. Events are append-only and record identity actions even when the rendered string stays the same. |

Use immutable-key and append-only triggers for retained identities, ledger, history and lifecycle events. Reject insertion of a live asset for an identity that has a deletion event. Check integer storage type for sequences and revisions, and enforce the closed lifecycle status and UTC timestamp shape. For lifecycle event pairs, explicitly require both columns present or both absent so a partial NULL cannot bypass the composite foreign key. A model reassignment changes model UUID and a sequence amendment changes sequence within the same model. Index current assets by model and lifecycle for impact enumeration and list filters, and allocations by asset for history lookup. Use database constraints as the final authority alongside the service's supported command surface. A model cannot be deleted once any allocation refers to it, even after all of its active and retired assets are gone. Those restrictive references also preserve the model's owner links. The identity anchor and ledger record reservations and audit provenance without retaining optional personal catalogue text after deletion.

#### 4.3.3 Lifecycle and controlled commands

Every mutation uses one `BEGIN IMMEDIATE` transaction with foreign keys enabled. The service checks submitted asset revisions and affected dependencies and increments each changed aggregate exactly once. It rolls back allocations, identifiers, audit and data changes together on failure. Creation inserts the anchor, first allocation, active asset and creation event atomically, using the exact model and sequence submitted. Descriptive edits validate the active asset revision and preserve identity.

Model reassignment and sequence amendment are explicit active-asset actions. Preview the destination, old and proposed identifier and permanently reserved prior pair. Reassignment requires an existing destination model and an explicit, valid unallocated sequence in that model, even if the suggested integer equals the previous one. Amendment requires an unallocated sequence in the current model. Confirmation appends the new allocation, updates the live asset, records the assignment event, and writes identifier history only if the rendered identifier changes. A successful move never releases the original pair. Reverting to a previously used pair is rejected even for the same asset.

Retirement records the lifecycle event and time, preserving the immutable ID, current allocation, identifier, history and any future dependent relationships. A retired record is read-only except for reactivation or restricted deletion. The identifier remains frozen during upstream changes, even though displayed model metadata is derived from the current model. A retired row continues to occupy its exact identifier. Reactivation always previews the identifier generated under the current model and format with the retained sequence, and rejects a collision or invalid format rather than choosing another pair. A successful confirmation clears the retirement timestamp, records reactivation, and adds identifier history only if the identifier changed.

Restricted deletion is explicit and available for either lifecycle state when no dependent records or identifier history exist. Recheck those conditions and revision inside the transaction. Record the deletion event with the prior pair and the next revision and remove the live row. The identity anchor, audit events and permanent ledger remain attached to the retained UUID. Associations must reference the live asset restrictively when introduced. Group membership never references a Physical Asset directly; it references an asset-derived Expected Entity as defined in §4.5. In the schema 5 design, generated Expected Entity rows reference the live asset restrictively. The asset deletion command removes eligible generated rows explicitly as described in §4.4.3, and schema 6 additionally blocks deletion while any such row is a current Group member. The retained audit and allocation records are owned by the durable identity anchor and survive permitted deletion; they do not require a live row.

### 4.4 Expected Entity Definitions and Expected Entities

**Approved v0.5.0 design under ASTV-390 and implemented under ASTV-391.** Schema 5 is the implementation baseline. This increment adds HAsset-owned expectations derived from the catalogue. Home Assistant discovery, reconciliation and associations remain later increments; schema 6 extends the namespace and register presentation for Groups without changing Model-owned inheritance.

A Model owns its Expected Entity Definitions. Each definition has a required name and Domain, an optional suffix and description, and an internal UUID and revision. Every active asset inherits every active definition of its current Model. Each inherited Expected Entity is a persistent asset-level record with its own immutable UUID. Users manage definitions in Models and register assets through Assets. The Entities register provides read-only access to the derived records. Asset-level exclusions, overrides and additions are deliberately deferred until a concrete use case establishes the need. The existing reconciliation exclusions in §6 serve a different purpose.

#### 4.4.1 Domains and identifier construction

Settings provides a user-maintained Domains reference register with code, display name and optional description. The code is the technical Home Assistant domain, such as `binary_sensor`. Schema 5 starts with an empty register and makes no assumptions about which domains the instance uses. A referenced domain cannot be deleted, including when its only references are retired definitions. A code edit preserves the domain UUID and previews the recalculated identifiers of all affected active entities across Models. Retired entities retain their full stored identifiers. Name and description edits use the ordinary revision-checked form.

Render `domain.asset_identifier` for a blank suffix and `domain.asset_identifier_suffix` for a nonblank suffix, joining with one literal underscore. The same rule applies to every definition. For example, `binary_sensor.motionh62101` and `sensor.motionh62101_temperature` can both be inherited from one Model. The device-class code `sen` is a catalogue convention. The Domain and device class remain independently configurable.

Domain codes accept lowercase ASCII letters, digits and single internal underscores, up to 64 characters. For suffixes, store missing or blank input as the empty string and accept only lowercase ASCII letters, digits and underscores in nonblank input. The rendered object ID must begin and end with an ASCII letter or digit. A trailing suffix underscore therefore fails, as does an underscore-only suffix. A leading suffix underscore or adjacent internal underscores are allowed when they remain internal to the rendered object ID, which Home Assistant Core accepts. For example, suffix `_temperature` renders `sensor.motionh62101__temperature`. Reject invalid input and rendered identifiers over 255 characters including the dot. Preserve the submitted technical text without slugification, truncation or automatic disambiguation. Validate the suffix boundary on definition save even with zero active assets. Validate the full length and shape for every rendered candidate, including at later registration or reactivation. The grammar and length bounds follow Core's domain/object ID validator and registry limits. [Core identifier validator](https://github.com/home-assistant/core/blob/94fcde2c906dc781cc7f00f43b21e4eda241f72b/homeassistant/core.py#L186-L206), [Core registry generation](https://github.com/home-assistant/core/blob/94fcde2c906dc781cc7f00f43b21e4eda241f72b/homeassistant/helpers/entity_registry.py#L1493-L1515), [Core length constants](https://github.com/home-assistant/core/blob/94fcde2c906dc781cc7f00f43b21e4eda241f72b/homeassistant/const.py#L58-L59)

The full domain-qualified ID is unique across all current Expected Entity rows, including retired rows. Prior identifiers remain available in history and are reusable once no current row holds them. Schema 6 moves this current-value reservation into the shared registry in §4.5.2 so asset-derived and Group-derived IDs occupy one namespace. Checking against the last successful Home Assistant registry snapshot remains a target requirement for discovery and reconciliation. HAsset checks its catalogue only until that increment exists and never writes to Home Assistant. When later snapshot validation detects a conflict, resolve it by changing the HAsset expectation or making a separate manual change in Home Assistant and refreshing the snapshot.

#### 4.4.2 Schema 5 relational design

Use the schema 4 canonical UUID, UTC timestamp and positive SQLite integer revision conventions. New foreign keys restrict update and delete. Enforce binary uniqueness, normalized optional text, closed status and event values, and retirement timestamp consistency. Status on a live definition or entity row is `active` or `retired`. Schema 5 adds these empty structures.

| Table | Columns and principal constraints |
| --- | --- |
| `domains` | `id` primary key, `code` unique, `display_name`, nullable `description`, `revision`. Use the domain code grammar in §4.4.1. |
| `expected_entity_definitions` | `id` primary key, `model_id` FK to `models.id`, `domain_id` FK to `domains.id`, `name`, non-null `suffix` with empty string for blank, nullable `description`, `status`, nullable `retired_at`, `revision`. Model ownership is immutable. `UNIQUE(model_id, domain_id, suffix)` includes blank suffix and both statuses. |
| `expected_entity_definition_events` | `definition_id` FK to the definition, `event_revision`, `event_kind` (`created`, `retired`, `restored`), `occurred_at`. Primary key `(definition_id, event_revision)`. |
| `expected_entity_identities` | `id` primary key, `asset_id` FK to `physical_asset_identities.id`, `definition_id` FK to the definition, `created_at`. Immutable retained anchor. `UNIQUE(asset_id, definition_id)` establishes identity across reactivation and reassignment. `UNIQUE(id, asset_id)` supports the live-row ownership reference. |
| `expected_entities` | `id` primary key, `asset_id` FK to `physical_assets.id`, composite FK `(id, asset_id)` to the anchor, `expected_entity_id` unique across both statuses, `status`, nullable `retired_at`, `revision`. The anchor supplies the owning definition and Model. |
| `expected_entity_events` | `entity_id` FK to the anchor, `event_revision`, `event_kind` (`created`, `identifier_changed`, `retired`, `reactivated`, `deleted`), `cause`, `occurred_at`, nullable `prior_identifier` and `resulting_identifier`. Primary key `(entity_id, event_revision)`. Keep technical IDs and lifecycle evidence after live-row deletion. |

The immutable-key and append-only triggers follow schema 4. Both history tables reject updates and deletes. Entity creation records only the resulting ID, deletion only the original ID, and retirement records the same original and resulting ID. An identifier-only event records distinct original and resulting IDs. Reactivation records both IDs even when equal so a single event captures a lifecycle transition and any accompanying rename. Bind `cause` to the command: asset registration, asset retirement, asset reactivation, asset reassignment, asset deletion, definition creation, definition retirement, definition restoration, or identifier impact. Require the applicable event and cause pair. Historical strings have no uniqueness constraint. A deletion event prevents reinsertion of a live row for that anchor. Index definitions by Model and status and by Domain, and live rows by asset and status. Keep the existing asset indexes and history.

Application commands maintain the cross-row invariant after every transaction: the active entities of an active asset correspond one-to-one with the active definitions of its current Model. Retired assets have no active entity rows. Retired definitions and entities remain available to history and collision checks. A definition, including a retired one, prevents Model deletion. The design keeps the schema 4 asset allocation ledger and asset identifier history intact.

#### 4.4.3 Lifecycle and identity

| Owner command | Expected Entity effect |
| --- | --- |
| Register an asset | Allocate the asset and create the active rows, anchors and creation events for all current active definitions in the same transaction. Invalid or colliding IDs fail the entire asset registration. |
| Add a definition | Confirm the affected active asset set and create its rows and events atomically. Retired assets receive their applicable rows when reactivated. |
| Edit a definition | Name and description edits preserve identity and render current metadata through the definition. An active definition's Domain or suffix edit uses the impact preview. Recompute applicable active IDs in place and leave retired IDs frozen. |
| Remove a definition | Retire the definition through preview and confirmation. Retire its active entity rows and freeze their IDs. Already-retired rows and their existing retirement events are retained. The retired definition is read-only except for explicit restoration. Retiring a definition reserves its current combination. Editing an active definition can vacate its previous combination. |
| Restore a definition | Restore the same definition UUID and reserved combination through the signed preview. For currently active assets of its Model, reactivate existing matching rows and create rows for missing pairs. Retired assets are handled on asset reactivation. Removing and restoring a definition creates definition lifecycle events even if no assets change. |
| Retire an asset | Retire each active entity with its existing UUID and full identifier. Previously retired rows keep their status, timestamp and history. |
| Reactivate an asset | Re-evaluate the current Model, retained asset allocation and active definitions. Reactivate any applicable existing entity with the same UUID under current naming inputs. Create a row if the applicable pair has no existing identity. Entities of removed definitions or other Models stay retired. |
| Reassign an active asset | Retire the old Model's active entities and freeze their IDs. Inherit the destination Model's active definitions. A first visit to that Model creates new entity UUIDs. Returning to a former Model reactivates existing pairs and creates any missing pairs. The asset still needs a valid new permanent allocation under §4.3.3. |
| Delete an eligible asset | Confirm explicit deletion under §4.3.3. Delete its generated active and retired entity rows and release their current entity IDs. Append a deletion event for each generated row and retain its anchor, prior event history and the asset's existing retained identity, ledger and lifecycle evidence. |

A previously used entity UUID is never transferred to another asset or another definition. On reactivation the same row may keep its own frozen ID, or acquire a different valid ID and record the prior one. A different frozen row remains a blocker, including a just-retired row of the same asset on reassignment. Reject the whole reassignment, restoration or reactivation if the final ID belongs to a different active or retired row. Report both claimants and the definition and asset that hold the conflicting ID.

For deletion, recheck the asset revision, existing asset identifier history and independent dependencies, as well as restrictive dependencies on generated entity rows. These dependencies block deletion. Retained Expected Entity event history follows the retained identity anchor and survives eligible deletion. This is the specific extension to §4.3.3 for generated children. Remove the live child rows explicitly before the asset row through the same writer transaction. A late blocker rolls back both the deletion and its event writes. The permanent allocation reservation survives. No Entity register action can independently create, edit, retire, reactivate or delete an entity.

### 4.5 Logical groups

**Approved v0.6.0 design under ASTV-392.** Logical Groups are HAsset-owned catalogue records independent of Models and Physical Assets. A Group is itself the source of one Group-derived Expected Entity; there is no duplicate persisted entity aggregate or separately editable entity lifecycle for that source. Groups and their memberships do not imply that Home Assistant supports an equivalent group. Later reconciliation reports unsupported combinations without flattening or changing the HAsset expectation.

Each Group has an immutable application-generated UUID, required Group class, Controller and Domain references, a manually entered technical ID, required trimmed display name, optional normalized description, lifecycle status, retirement timestamp and positive revision. It has no Model, asset sequence or configurable mask. Render the Group identifier as `group_class_code + controller_code + "_" + technical_id`, with no separator between the two reference codes; for example, `grmh_bedrm`. Render the full Expected Entity ID as `domain_code + "." + group_identifier`.

Technical IDs accept lowercase ASCII letters, digits and internal underscores, must begin and end with an ASCII letter or digit, and are limited to 255 characters before the stricter rendered checks. The rendered Group identifier follows the same object-ID grammar, and the full ID follows §4.4.1's Domain grammar and 255-character total limit. Preserve entered technical text without slugification, truncation or automatic disambiguation. Validate both rendered values on create, edit, reactivation and every affected reference-code change. The Group identifier is binary-unique across every current Group row, active or retired, irrespective of Domain. The full ID is unique across all current asset-derived and Group-derived Expected Entities through the shared registry below.

#### 4.5.1 Lifecycle, membership and deletion

Create, descriptive edit, identifier edit, retire, reactivate and restricted delete are explicit Group commands. An active Group may change Group class, Controller, Domain or technical ID only through the signed impact path in §5.3. Retirement preserves the Group UUID, both current identifiers, all memberships and history and makes the Group read-only except for reactivation or restricted deletion. In particular, a retired Group cannot add or remove its outgoing memberships. It must be reactivated before any outgoing membership change, including removal needed to make it eligible for deletion. Upstream code changes rekey affected active Groups but leave identifiers on retired Groups frozen. Reactivation retains the UUID and recalculates both identifiers under current reference codes, rejecting invalid values or collisions rather than altering input. Memberships do not change during a rekey, retirement or reactivation.

A Group owns zero or more direct memberships. A direct member is exactly one asset-derived Expected Entity or one Group; a Physical Asset is selection context only and is never a membership target. The relation is many-to-many across owning Groups, permits an empty Group, rejects duplicate direct membership and permits nested Groups. The complete retained membership graph must remain acyclic. Evaluate cycles across every current membership row, including rows whose owner or member is retired, so lifecycle changes cannot hide a cycle that would return on reactivation. A direct self-membership is invalid independently of the graph check.

A membership is active only when its owning Group and its member are both active; otherwise it is inactive. Activity is derived at query time and is never independently stored or edited. Retirement of either endpoint preserves the same membership UUID and makes it inactive; reactivation restores activity when both endpoints are active. A current active or retired member may be selected by an active owning Group, with the preview identifying any membership that will be inactive immediately; deleted records are unavailable. Only an active owning Group may add or remove its outgoing memberships. An active owner may remove an incoming membership whose member endpoint is a retired Group or retired asset-derived Expected Entity; retirement of the member does not make the active owner's relation read-only. Existing inactive memberships remain visible, but an outgoing relation owned by a retired Group is not removable until that owner is reactivated. Adding or removing a set of memberships is one atomic command against the active owning Group revision; it validates the complete final set and graph before writing, increments the owning Group revision once, and either applies the whole set or none of it.

Deletion is permitted for either Group lifecycle state only when the submitted revision is current, the Group has no Group-identifier history, no incoming or outgoing current membership, and no other restrictive dependent record. Deletion never silently deletes membership. An active Group must explicitly remove its outgoing memberships first. A retired Group with outgoing memberships must be reactivated and then remove them before deletion can become eligible. A Group referenced as a nested member remains blocked until the active owning Group removes that incoming relation; the member may remain retired during that removal. Deletion removes the live Group and its shared full-ID reservation in one transaction, while retaining its identity anchor, lifecycle events and historical membership evidence. An asset-derived Expected Entity likewise cannot be deleted while a current membership references it. Removing a membership first releases that live dependency but does not erase its append-only audit.

Group-class, Controller and Domain deletion is restricted while any active or retired Group references the record. A Group-class or Controller code edit recalculates Group and full IDs for affected active Groups. A Domain code edit recalculates their full IDs only. All three changes use the cross-register planner and preserve frozen retired values. Display-name and description edits do not affect identifiers and use ordinary revision-checked commands.

#### 4.5.2 Schema 6 relational design and shared namespace

Schema 6 retains the canonical UUID, UTC timestamp, normalized optional text, positive SQLite integer revision, closed lifecycle and append-only event conventions. All owner and member references are typed restrictive foreign keys. It does not use a free-form polymorphic member UUID.

| Table | Columns and principal constraints |
| --- | --- |
| `group_identities` | `id` UUID primary key and `created_at`. Retained immutable identity anchor; rejects update, delete and replacement. |
| `groups` | `id` primary key and FK to `group_identities.id`; `group_class_id`, `controller_id` and `domain_id` restrictive FKs; `technical_id`; `group_identifier` unique across both statuses; `expected_entity_id`; `display_name`; nullable `description`; `status`; nullable `retired_at`; `revision`. The UUID is immutable; reference UUIDs and technical ID change only through the governed Group command. Lifecycle timestamp must match status. Final identifiers obey §4.5 and transient values are limited to the reserved rekey namespace. |
| `group_identifier_history` | `group_id` FK to `group_identities.id`, `event_revision`, `occurred_at`, `prior_group_identifier`, `resulting_group_identifier`, `prior_expected_entity_id`, `resulting_expected_entity_id`, and `cause`. Primary key `(group_id, event_revision)`; append-only; records only a change to one or both identifier strings. |
| `group_events` | `group_id` FK to `group_identities.id`, `event_revision`, `event_kind` (`created`, `edited`, `retired`, `reactivated`, `deleted`, `membership_changed`), `occurred_at` and `cause`. Primary key `(group_id, event_revision)`; append-only. Creation is revision 1; deletion uses the next revision after the removed live row. |
| `expected_entity_identifiers` | `expected_entity_id` binary primary key; nullable `asset_entity_id` typed FK to `expected_entities.id`; nullable `group_id` typed FK to `groups.id`; exactly one owner column is non-null; each owner column is individually unique. The full ID accepts §4.4.1 final syntax or the reserved transaction-local staging syntax. Composite unique keys support reciprocal owner FKs. Every FK in the reciprocal owner/registry pair is `ON UPDATE NO ACTION ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED`. |
| `group_membership_identities` | `id` UUID primary key and `created_at`. Retained immutable anchor for one membership lifetime. |
| `group_memberships` | `id` primary key and FK to `group_membership_identities.id`; `owner_group_id` restrictive FK to `groups.id`; `member_type` (`asset_entity` or `group`); nullable `asset_entity_id` restrictive FK to `expected_entities.id`; nullable `member_group_id` restrictive FK to `groups.id`. The type and exactly-one-target checks agree. Partial unique indexes on `(owner_group_id, asset_entity_id)` and `(owner_group_id, member_group_id)` for their respective types reject duplicates despite nullable columns. A check rejects direct self-membership. |
| `group_membership_events` | `membership_id` FK to the retained membership anchor, `event_revision`, `event_kind` (`added` or `removed`), `occurred_at`, owning Group identity and the typed member identity as recorded at the event. Event endpoint FKs target retained `group_identities` or `expected_entity_identities` anchors, so audit survives eligible live-row deletion. Primary key `(membership_id, event_revision)`; append-only. |

The shared registry is the database-level authority for current full IDs. Schema 6 retains `expected_entities.expected_entity_id` and adds deferred reciprocal composite foreign keys between each owner and its registry row: `(expected_entity_id, id)` maps to the matching typed registry owner, and each registry owner UUID references its live owner. Groups use the equivalent pair. Every reciprocal FK declares `ON UPDATE NO ACTION ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED`. `NO ACTION`, rather than `RESTRICT`, is required because SQLite evaluates `RESTRICT` immediately even when the FK is declared deferred; that would prevent the temporary owner/registry key mismatch required for atomic staging. These constraints, the exactly-one-owner check and unique owner indexes make missing, duplicated, cross-typed or mismatched reservations invalid at transaction commit. Foreign-key enforcement remains enabled, and before commit every successful writer proves exact owner/reservation equality and runs `foreign_key_check` and integrity verification after final values replace all staging values. Ordinary catalogue and membership dependency FKs remain `ON UPDATE RESTRICT ON DELETE RESTRICT` so their deletion blocks are immediate and are not weakened by the registry exception. Identifier history is not a reservation. A current active or retired owner holds its full ID until an eligible deletion removes both live owner and registry row.

Triggers preserve immutable anchors and typed ownership, reject history update/delete/replacement, and reject a Group or membership identity resurrection after its deletion/removal event. Index Groups by lifecycle and each reference, memberships by owner and each typed member, and events by retained identity and revision. Application verification additionally proves that every active Group's stored identifiers equal its current reference codes and technical ID, every active or retired owner has exactly one matching registry row, membership endpoints and type agree, and the full retained nesting graph is acyclic.

### 4.6 Observed Home Assistant records

A successful refresh stores an actual snapshot sufficient to represent supported device and entity registration, entity IDs, friendly names, area assignments and available group membership. Snapshot records retain Home Assistant-native identifiers needed to correlate successive observations and to associate records with HAsset assets/entities.

Exact Home Assistant fields, stable correlation keys and group APIs are unresolved. Implementation must use supported governed interfaces rather than undocumented internals.

## 5. Naming and rule configuration

Naming patterns are data-driven configuration. For each applicable identity or naming context, configuration defines selected attributes, ordering, formatting and separators. Validation must reject a rule that cannot generate valid, unambiguous identifiers. Section 4.2.1 defines the closed component and formatting rules for model masks; broader rule syntax is outside the Models increment.

A rule change follows a preview-before-commit workflow:

1. validate the proposed command and evaluate it without changing stored identifiers;
2. calculate every affected model and every currently implemented downstream identity, stopping when impact is no longer credible;
3. show old and proposed values, affected counts, validation failures and collisions, including the conflicting model for a model-identifier collision;
4. issue a short-lived signed confirmation artifact bound to the authenticated Ingress user and CSRF session, canonical command, source revisions, dependency set and preview-result digest;
5. require explicit user confirmation; and
6. inside one `BEGIN IMMEDIATE` transaction, re-read the submitted revisions and dependencies, recalculate the preview and commit only if its exact digest still matches the confirmed result.

A stale, expired or mismatched confirmation performs no write and offers a refreshed preview where the command remains valid. The confirmation artifact is not durable domain state and becomes invalid after an application restart. The transaction updates the rule or reference record, every affected current identifier, identifier history and all revisions as one unit. Any constraint failure or difference from the confirmed preview rolls back the complete command.

Model-number and asset-sequence assignment likewise validate before commit. Suggestions are conveniences, never authority to bypass a user choice or uniqueness checks.

Manufacturer and device-class codes, choice codes and selected identifying values are technical inputs to model-mask evaluation. A code, mask, bound or definition change is unavailable unless the impact planner can enumerate every currently affected identifier, validate every dependent model and commit the confirmed result atomically. Schema 3 covers model identifiers. Schema 4 extends the same impact boundary to physical asset identifiers as described below. The schema 5 impact pass uses immutable asset UUIDs and the final asset identifiers described in §5.2. Later associations must join applicable impact checks before their behaviours are introduced. Renaming a display label or description does not itself change a code or identifier.

### 5.1 Physical asset identifier impact

Extend the existing signed, freshness-bound model impact planner. For identifying model edits, manufacturer or class changes, selected values or choice codes, model masks, ranges and definition changes, retain the complete model compatibility analysis and feed the candidate model identifiers and class assignments into the dependent asset pass. A class suffix change evaluates all active assets whose models belong to that class, even where model identifiers stay the same. Asset reassignment, amendment and reactivation use the same confirmation boundary, including actions with no resulting identifier-string change. Display-only edits whose values have no identity or compatibility effect use the normal revision-checked write path.

The preview includes the affected model and asset counts, original and final identifiers, frozen retired blockers, assignment or lifecycle changes and actionable conflicts. Evaluate model candidates first, then compute active asset candidates using the final model and format values. Include any asset explicitly being reactivated in the proposed active set. Other retired rows retain the exact stored identifier and remain in the collision check. Compare both namespaces independently, including unchanged affected rows and all out-of-set holders. A conflict identifies the proposed claimant and current holder or both proposed claimants, with their lifecycle states for assets. A true final-state collision rejects the entire command without automatic sequence changes. An identifier being vacated in the same command may be taken by another row if the complete final mapping is unique.

Bind the existing short-lived signed preview to the authenticated Ingress user, CSRF session, canonical command, expected revisions, relevant reference/mask/format inputs and dependency-set and result digests. The asset part includes model/class membership, current asset identity, lifecycle, revision and allocation, proposed allocation availability where applicable, evaluated pairs, and holders relevant to the collision result. Digest the ordered data deterministically using exact integers or their canonical decimal strings. Confirmation re-reads these inputs under the SQLite writer lock and repeats the complete plan. A stale form, dependency-set change, retire/reactivate race, conflicting allocation, altered signature, expiry or restart prevents applying the prior confirmation. Return current results for explicit review when the command is still meaningful.

After exact confirmation, stage only changing model and asset identifier rows with unique transaction-local values in the existing reserved rekey namespace, distinguishing the table and immutable row ID. Apply owner/reference/format and allocation changes and assign final model identifiers before final asset identifiers. Stage no frozen retired row. Use the original committed text for each actual identifier-history entry, record assignment and lifecycle events separately, and increment each affected aggregate revision once. Keep uniqueness enabled throughout. Check both namespaces for residual rekey values before commit. The command connection renders no intermediate state. Any late conflict, failure during either level of rekey, stale dependency, invalid format, integrity failure or incomplete final assignment rolls back the entire transaction, including new ledger rows and audit events.

The schema 5 extension follows in §5.2.

### 5.2 Expected Entity impact

Extend the same planner in model → asset → expected entity order. Feed the final rendered asset identifier, final Model and final asset status into the entity pass. Include asset registration, allocation changes, reassignment, retirement, reactivation and deletion when their entity sets are affected. Definition creation, technical edits, retirement and restoration use the signed preview, including when the affected asset set is empty. A referenced Domain code edit uses it across all relevant definitions. Keep ordinary revision-checked writes for display-only changes with no effect on inheritance or identifiers.

Preview the create, retire, reactivate, rekey and delete counts and each affected asset and definition. For each affected entity show the old and new identifier and status, or the planned removal and retention of history. Include unchanged current holders and frozen retired blockers in the uniqueness check. Compute the complete final mapping by stable entity UUID for existing rows and asset/definition pair for proposed new rows. A row that moves or is deleted may vacate a value for another claimant in the same command. A frozen row continues to hold its stored value. Reassignment retirement is a freeze, so it does not vacate the old ID. Report an invalid candidate or true final-state collision against its claimant and block confirmation. Evaluate the model, asset and entity namespaces independently.

Bind the signed artifact to the existing authenticated Ingress identity, CSRF session, expiry and restart boundary, plus the canonical command, expected revisions and deterministic dependency and result digests. Include sorted membership of affected Models, definitions and assets in all relevant statuses, including empty sets. Include relevant Domain codes and revisions, definition UUID/status/suffix/revision, asset UUID/Model/final allocation/status/revision, existing entity UUID and definition mapping/status/identifier/revision, relevant out-of-set holders and deletion dependencies. Include the impacting model, format and allocation inputs from §5.1. Represent new rows by their deterministic asset/definition pairs and allocate their UUIDs only on commit. Re-read under `BEGIN IMMEDIATE` and rebuild the plan. Changes to owner revisions, dependencies, membership, holders or the resulting mapping invalidate the confirmation. Return the latest preview where the command remains meaningful and requires confirmation again.

After validation and exact confirmation, stage only existing rows that must vacate identifiers for rekeying. Extend the reserved `__hasset_rekey__` namespace to distinguish expected entities, using a per-transaction nonce and immutable row ID. The identifier column's storage check permits this transient form alongside final values. The planner validates all final values, keeps uniqueness constraints enabled and finishes any eligible deletions before assigning identifiers they vacate. Apply final model and asset data before assigning final Expected Entity IDs. Treat fresh inserts and reactivations as final-state writes. Keep staged values invisible to rendering, histories and other connections. Append events using original committed and final values, never staged values. Insert at revision 1 and advance each changed entity or definition once for each command. Use the next revision for deletion events. Keep unchanged aggregates at their prior revision. Existing model, asset and Domain revisions follow the same rule for changes to their own persisted data. A reactivation that also rekeys is one entity revision with both identifiers recorded.

Before commit, check all three namespaces for residual staging values, validate changed final identifiers and inheritance, and run the existing foreign-key and integrity checks. A stale dependency, failed insert, collision or incomplete assignment rolls back the whole writer transaction, including Domain or definition changes, model/asset identifiers and allocation claims, new entity anchors, revisions and all audit history. Association and group increments can add dependency readers to the same transaction when their contracts exist.

### 5.3 Group and shared Expected Entity impact

Schema 6 extends the signed planner after the asset-derived entity pass with affected Groups and the one shared full-ID namespace. A Group create, technical edit, retirement, reactivation or deletion and a Group-class, Controller or Domain code edit supply the complete intended Group state. Domain changes also retain the schema 5 asset-derived dependency pass. Membership bulk changes use the same confirmation security and freshness rules when their affected set is not already fully displayed on the owning Group command. A membership command requires an active owning Group at preview and commit; retirement invalidates its outstanding confirmation. A deletion plan treats outgoing membership on a retired Group as a blocker and directs reactivation rather than planning an implicit removal.

The preview shows old and proposed Group identifiers, full Expected Entity IDs, lifecycle, affected reference records, membership activity changes and current blockers. It reports separate counts for Group creates, rekeys, retirements, reactivations and deletions and membership additions/removals. For a shared-ID collision, identify whether each claimant is asset-derived or Group-derived and link to its owning Asset/definition or Group. Group-identifier collisions are reported independently of Domain. Frozen retired Groups and retired asset-derived entities remain holders. A row deleted by the same eligible command may vacate its current full ID; retirement never does.

Bind the signed artifact to the canonical command and security context from §5, all submitted aggregate revisions, the sorted affected Group UUIDs and reference UUID/code/revision inputs, current and proposed Group/full IDs and statuses, the complete current shared-registry holder set relevant to candidate values, deletion dependencies, and the sorted current and proposed membership edges relevant to cycle or activity evaluation. Membership planning includes both active and inactive edges across the whole nesting graph. Re-read under one `BEGIN IMMEDIATE` writer transaction, rebuild the exact final graph and namespace and reject a changed revision, dependency, edge, holder, digest or result.

For a Group-class or Controller code change, calculate final Group identifiers first; for a Domain change, retain Group identifiers and calculate both asset-derived and Group-derived full IDs. Validate every final identifier and the complete shared namespace before staging. Stage only changing current values with transaction-local forms distinguished as `__hasset_rekey__group_<nonce>_<uuid>` for Group identifiers and `__hasset_rekey__identifier_<nonce>_<uuid>` for full IDs. Update each affected owner value and its reciprocal registry key under `ON UPDATE NO ACTION ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED` foreign keys. Apply final reference data, then final Group identifiers, then final full IDs. Fresh inserts and reactivations use final values after collision validation. Retired rows unaffected by reactivation remain frozen and unstaged. Before commit, both columns of every reciprocal pair must contain the same final identifier and owner UUID; a staging value or deferred mismatch is a failed command, not an intermediate state that may commit.

Append Group lifecycle and identifier history from original committed values directly to final values, never staging values. Increment each changed Group once per command. A bulk membership command increments its owning Group once and records every added or removed membership event in the same transaction; each new membership starts at event revision 1 and an explicit removal records revision 2 before deleting the live relation. Existing schema 5 aggregate revision rules remain unchanged.

Before commit, prove there is no reserved staging value, every live owner has one reciprocal typed registry reservation, active Group derivations are current, all foreign keys and checks pass, and the complete retained membership graph is acyclic. Any collision in either direction, invalid candidate, stale preview, cycle, restrictive dependency, late race or injected failure rolls back reference changes, both owner types, registry reservations, Group rows, membership edges, revisions and append-only audit together.

## 6. Discovery, association and exclusions

After a successful refresh, previously unknown Home Assistant devices/entities enter a discovery workflow. The user may:

- register the observation as a new expected HAsset record;
- associate it with an existing asset/entity; or
- exclude it.

Exclusions are persistent and reversible and may apply to a device or entity. Re-inclusion restores normal discovery/reconciliation without discarding the observation's prior history. Bulk classification, model assignment and exclusion changes validate as a set before they are saved, and they affect HAsset only.

Association is explicit. Similar names or metadata may support a suggestion but must not automatically merge records or overwrite expected data.

## 7. Refresh and reconciliation

Refresh is always user initiated. A successful refresh:

1. obtains a complete supported read-only registry view for the configured Home Assistant instance;
2. validates that the retrieved data is sufficient to form a coherent snapshot;
3. atomically replaces the current actual snapshot while retaining required history;
4. records the last successful refresh timestamp; and
5. recomputes discrepancies without changing the expected catalogue.

If retrieval or snapshot validation fails, HAsset retains the last good snapshot, records the failure, and marks actual data and reconciliation as stale/error. It must not replace a complete snapshot with partial results or infer missing devices/entities from a failed refresh.

Reconciliation covers:

- expected versus observed device/entity registration;
- expected versus observed entity IDs and friendly names;
- expected versus observed area assignments; and
- expected versus observed group membership where the selected supported Home Assistant interface makes it available.

Discrepancies appear in one consolidated view with filters for asset/device class, area, integration and discrepancy type. The interface presents expected and actual values side by side. User choices can change HAsset expectations, associations or exclusions; they cannot invoke a Home Assistant write.

## 8. Import, export and audit

Excel import supports reference data, models, assets, groups and memberships. Import is staged:

1. parse a defined workbook schema;
2. validate required fields, codes, ranges, references, identifiers and duplicates;
3. present errors and a complete change preview;
4. require explicit user confirmation; and
5. commit the valid reviewed set atomically to HAsset.

The exact schema and mapping must be verified from the original private workbook in separate authorised work. The workbook, private reference data and Home Assistant registry extracts must not be committed to this repository.

Excel export covers HAsset registers and reconciliation results. Export format/version details remain unresolved.

Audit history records changes to models, assets, naming rules and expected IDs and preserves previous reconciliation results. History supports explanation and recovery of prior HAsset expectations; it is not Home Assistant state history.

## 9. User experience

The browser interface is desktop first, with tables, filtering, sorting, searching and validated bulk workflows. It remains usable on mobile without requiring desktop-equivalent density.

Mobile usability remains a product requirement beyond v0.1.0. For v0.1.0 acceptance only, HAsset defers support for Ingress rendering on physical iPhone in the Home Assistant Companion app and Safari because the observed panel can flash and then render blank. These affected client paths are not supported for v0.1.0, their failed result must remain recorded, and HAsset must not claim general iOS support. The limitation is tracked for evidence-led resolution in `ASTV-380` and does not weaken Ingress security, runtime identity, persistence, native custom-repository installation or recovery requirements. Supported browser paths must still provide a usable adaptive layout at narrow viewport widths.

For the exact 0.3.0-beta.1 candidate integrated at Beta SHA `c8536e326a48596cc3276ad2106924c24d69b1a1`, acceptance is bounded to the recorded supported desktop HTTPS Ingress test scope. A physical-iPhone Home Assistant Companion portrait test reproduced the flash-then-blank failure. Physical-iPhone Companion is therefore not claimed as supported for this candidate, physical-iPhone Safari was not tested on this candidate, and no general physical-iPhone or iOS support is claimed. This exception applies only to that exact candidate, does not establish the failure’s root cause, and does not carry forward to another candidate or release. Mobile usability remains a product requirement, and `ASTV-380` remains unresolved. [DDR-08-010](../02_Decisions/DDR-08-010-030-beta1-desktop-only-client-acceptance.md) records the durable decision and its expiry.

Primary navigation is:

1. Overview
2. Models
3. Assets
4. Entities
5. Groups
6. Reconciliation
7. Settings

In v0.1.0 each section is a navigable placeholder. A shared server-rendered layout uses a spreadsheet-oriented visual hierarchy, keyboard-accessible navigation, visible focus and an adaptive layout that remains usable on narrow screens. Theme follows the browser preference with a local light/dark override. The stable and Beta builds of the shell use the same UI and navigation.

Settings contains a separate screen for each of Manufacturers, Device classes, Controllers and Group classes. Each screen provides create, view, edit and dependency-safe delete; case-insensitive search across code, display name and description; field filters; and explicit ascending/descending sorting with a stable internal-ID tie-break. Device-class detail manages its attribute definitions independently, and a choice-type definition has a nested ordered choice editor. All lists start empty; no production seed data or inferred defaults are shown.

Models replaces its placeholder with a register list and create/detail/edit/delete workflows. The list supports case-insensitive search across generated identifier, display name and description; manufacturer and device-class filters; exact or inclusive-range model-number filters; and, after selecting one device class, exact filters for Boolean/choice values and validated exact or inclusive-range filters for text/number values. Sorts cover generated identifier, display name, manufacturer, device class and model number in either direction, followed by the immutable-ID tie-break. Results use stable bounded pagination. Detail shows the current identifier, core fields, dynamic attribute values and prior identifier history. Forms derive their dynamic fields from the selected device class, preserve zero and false, and explain which fields are required by the definition or mask.

Device-class detail also provides an ordered mask editor. It exposes only eligible components, keeps mandatory components visible and non-removable, prevents duplicates, supports keyboard ordering, configures each inter-component separator and shows representative rendering from synthetic form input only. Saving a new class mask or changing a mask with no models uses the normal validated command path. Any edit that can affect existing identifiers moves to the impact-preview confirmation screen rather than writing immediately.

Model create validates the complete aggregate and shows the generated identifier before commit. Model edit detects a stale aggregate revision, retains non-secret submitted input and requires reload or re-preview. A manufacturer, device-class, model-number, mask-component value or other identifying edit shows an impact preview whenever the generated identifier changes. Reference or definition edits can show a multi-model preview. Confirmation pages display old and proposed identifiers, affected counts and all collisions, are keyboard operable and require an explicit submit distinct from ordinary save. Display-only edits that do not affect identity retain the normal atomic form workflow.

Assets follows the desktop-first Models register pattern. List columns default to asset identifier, model, display name, location and status. The initial view shows active assets. Lifecycle filters offer Active, Retired and All, alongside manufacturer, class and model filters derived through Models. Search matches identifier, model identifier/name, asset display name, location and serial number case-insensitively. Offer ascending and descending sort on the listed fields, an immutable-ID tie-break and stable bounded pagination. Detail shows current status, derived model metadata, sequence, serial number, notes, lifecycle/assignment events and prior identifiers. Blank optional fields have a consistent accessible presentation.

Create selects an existing model, shows its available suggestion or an explanation when a suggestion cannot be offered, and lets the user enter an explicit sequence. On a model change, refresh the suggestion without silently overwriting an explicit value. Show the rendered identifier in a server-validated preview. Confirm the submitted exact pair and recheck the class format, rendered identifier and pair availability under the writer lock. Refresh the preview if the configuration or result changes. Edit handles descriptive data separately from Change model and Change sequence. Those actions show the resulting identifier and the permanent reservation before a separate confirmation. Retire, Reactivate and Delete name the asset and explain the immediate consequence, including frozen identifiers, any reactivation conflicts and deletion dependencies. A stale or conflicting form retains appropriate non-secret values and offers reload or a fresh preview. Device-class Settings adds the distinct suffix-format editor, with a synthetic output example and the same affected-list confirmation when active identifiers can change.


For v0.5.0, Settings adds a Domains register using the existing reference-register search, sort, detail and revision-checked forms. Model detail lists active Expected Entity Definitions and allows viewing retired definitions. Manage definition create, edit, retire and restore from Model detail, linking to the affected entities. Use accessible field errors, explicit confirmation for impact commands and current dependency information on stale redisplay. Asset detail links to its generated entities and shows the effect of asset lifecycle commands in the existing confirmation surface.

The read-only Entities register initially exposes asset-derived rows. Schema 6 consolidates asset-derived and Group-derived sources without creating a second Group entity aggregate. Default columns are expected entity ID, source type, source, name and status, with active rows and source type All selected by default. Search case-insensitively across expected ID, asset/Group identifier and display or definition name. Sort in either direction with source type and immutable source UUID as deterministic tie-breaks, and use stable bounded pagination over the union. Filters cover source type, Domain and status across both sources. Manufacturer, device class, Model and asset filters apply only to asset-derived rows; selecting any of them intentionally excludes Group-derived rows. Match Domain filters against the stored identifier prefix so a frozen retired ID remains findable after a Domain rename.

Asset-derived detail retains the stored ID, definition metadata, lifecycle/identifier history and owning Model and Asset links. Group-derived detail navigates to the owning Group, where all edits occur, and shows that Group's lifecycle and identifier history. Both source types show containing Groups derived from current membership rows; inactive memberships are labelled with the inactive endpoint rather than hidden. Deleted owners leave the register when their shared reservation is released, while retained events remain attributable through their identity anchors. Entities exposes no create, edit, retire, reactivate or delete action for either source type and displays expected catalogue data only.

Schema 6 replaces the Groups placeholder with a register whose default columns are Group identifier, Domain, display name, member count and status. Member count shows `active / total` when inactive preserved memberships exist. Search covers Group identifier, full Expected Entity ID, display name and description case-insensitively. Filters cover Group class, Controller, Domain and Active/Retired/All lifecycle; all listed fields support explicit ascending/descending sort followed by immutable Group UUID, with stable bounded pagination. Group detail shows source references, both identifiers, lifecycle and identifier history, containing Groups, direct members with source type, identifier and lifecycle, and links to asset-derived Entity or nested Group detail.

Create/edit/lifecycle/delete forms follow the existing secure revision and preview patterns. Active Group detail provides one bulk outgoing-membership editor: search and filter available asset-derived Expected Entities and Groups by lifecycle, optionally narrowing asset-derived choices through Asset context, add or remove several direct members, preview the complete final set and resulting activity, and commit atomically. Retired Group detail shows outgoing memberships read-only and directs the user to reactivate before changing them, including before removal required for deletion. An incoming membership is managed from its owning Group; an active owner may remove it even while the displayed member Group is retired. Deleted records are never offered. The page explains cycle, duplicate, inactive-result, incoming/outgoing dependency and collision failures without exposing internal SQL. Group identifier, full ID and membership-impact confirmations are separate explicit submits and retain keyboard navigation, error summaries, visible focus and narrow-layout usability.

Forms use associated labels, instructions, keyboard-operable controls, visible focus, error summaries linked to invalid fields and status text announced to assistive technology. Tables retain headers and usable actions on desktop and adapt to labelled stacked rows or horizontal scrolling at narrow widths without hiding data or requiring pointer-only interaction. Validation messages state the conflicting field and corrective action without exposing SQL, credentials or internal exception details. Destructive actions name the record, require explicit confirmation and explain blocking dependencies.

Read routes use `GET`; state changes use explicit `POST` commands followed by redirect-after-success. Every mutation is server-side validated and protected by a synchronizer CSRF token bound to a short-lived signed session cookie. The application generates its signing secret cryptographically at process start, never logs or exposes it, marks the cookie `Secure`, `HttpOnly` and `SameSite=Strict`, and invalidates outstanding forms after restart. Mutations additionally require the authenticated Ingress request context already defined in Section 11.2 and reject an inconsistent `Origin` or `Referer` when supplied. No write occurs through a `GET`, and no form carries Home Assistant credentials or Ingress tokens.

Every write-capable Settings, Models or Assets document declares a `same-origin` referrer policy in the document head before loading any stylesheet, script, image or other asset. This includes the Domains and Model definition forms, all create/edit/delete forms, retirement and restoration actions, dynamic validation redisplays, impact previews and identifier-change confirmation screens. The document policy scopes browser-generated referrer information to the same origin and allows a normal same-origin form submission to carry its origin despite Home Assistant Core's response-level `no-referrer` default. Keep the server-side Ingress, CSRF and origin checks in place, including rejection of a supplied null origin. The App does not trust forwarded host or scheme headers to authorize writes. A client that withholds the Secure session cookie cannot write. DDR-08-008 establishes the accepted Settings boundary; [DDR-08-009](../02_Decisions/DDR-08-009-device-class-model-masks-and-atomic-identifier-changes.md) extends the same boundary to Models documents without weakening it.

Each accepted command runs in one `BEGIN IMMEDIATE` transaction containing revision, uniqueness, overlap and dependency checks plus the mutation. Preview-confirmed commands additionally follow Section 5's transactional recalculation and exact-result comparison. Expected validation conflicts return the form with retained non-secret input and actionable messages; unexpected persistence errors roll back and return a correlation identifier while detailed non-secret diagnostics remain in application logs. Groups and membership reuse the same Ingress, early document referrer-policy, session, CSRF and origin controls. This write path grants no Home Assistant or Supervisor API permission and does not change the existing Ingress-only boundary.

## 10. Persistence, lifecycle and recovery

The foundation uses Python’s standard `sqlite3` module and SQLite rollback journaling in `DELETE` mode. The database is `/data/hasset/hasset.sqlite3` on Supervisor’s App-private persistent mount. Supervisor owns its App options at `/data/options.json`. v0.1.0 has empty options and no secrets or runtime configuration file. The image contains code and default settings only. The App process can write to its own directory under `/data`; no Home Assistant configuration or shared folder is mounted.

Schema 1 consists of a single internal `app_metadata` table with `key TEXT NOT NULL PRIMARY KEY` and `value TEXT NOT NULL`, seeded with an immutable UTC `initialized_at` timestamp. Schema 2 adds only the six reference-register and attribute-definition tables and their indexes and triggers defined in Section 4.1. Schema 3 adds the five model/mask/history tables and numeric-definition bounds defined in Section 4.2.2. `PRAGMA user_version` holds the schema version and is independent of the App version. Schema 4 adds the Physical Assets structures in Section 4.3.2. Schema 5 adds the structures in §4.4.2 and is the implemented baseline. The accepted schema 6 design adds Groups, typed memberships and the shared Expected Entity identifier registry in §4.5.2; it remains unimplemented. Association tables remain later work.

Run ordered, bundled, forward-only migrations once at startup before serving. Enable foreign keys on connections. Use an explicit `BEGIN IMMEDIATE` transaction for each migration, with the version check, schema change and version increment committed together. Initialise a missing database once. An existing database with an unknown layout, a newer schema version, corruption or failed migration stops startup with a non-secret diagnostic and the existing data preserved. Restart and compatible image updates open the same file and keep the original initialisation marker. Startup has no fallback to an empty database after a failure.

The schema 1-to-2 migration revalidates `user_version = 1` and the expected `app_metadata` shape inside its transaction, creates the new empty structures, verifies their foreign-key and integrity checks, sets `user_version = 2`, and commits. It neither rewrites nor reseeds `app_metadata`; the original `initialized_at` value is preserved byte-for-byte. A failure rolls back the entire migration and leaves schema 1 and its marker intact. Synthetic register fixtures belong only in tests.

The schema 2-to-3 migration revalidates `user_version = 2`, the expected schema 2 objects and the original `initialized_at` marker inside its transaction. It adds nullable numeric-bound columns and the empty mask/model/value/history structures, verifies foreign keys and integrity, sets `user_version = 3`, and commits. Existing reference-register records, including negative or zero manufacturer range endpoints, remain byte-for-byte and semantically unchanged; no masks or models are inferred, and the marker is preserved byte-for-byte. A failure rolls back to the complete schema 2 state. Direct schema 1 startup applies the ordered 1-to-2 and 2-to-3 migrations; each committed step remains restart-safe.

The Models implementation increment must retain the schema 2 coverage and test fresh schema 3 creation plus schema 1 and populated schema 2 upgrades; exact marker and existing-row preservation, including signed manufacturer endpoints; migration rollback and restart; signed-int64 model-number extrema, sign rendering and width examples; all model, value, mask and rendering domains; exact decimal bounds and canonicalisation; missing/zero/false semantics; choice and device-class ownership; manufacturer-local model-number and global identifier collisions under concurrent attempts; revision conflicts; restrictive dependencies; identifier history; single- and multi-model impact previews; preview expiry and every freshness mismatch; exact transactional recalculation and rollback; two-model swaps, three-model cycles, reuse of a vacated identifier, collision with unaffected or unchanged models, injected failure after rekey staging, absence of committed rekey identifiers, and history/revision assertions proving only original-to-final changes; CRUD search/filter/sort/pagination; CSRF and Ingress rejection; and accessible dynamic fields, error summaries and confirmation workflows.

Representative browser tests exercise create, edit and delete plus an identifier-change confirmation through the two-hop Ingress fixture with the outer hop reproducing Home Assistant Core's observed `Referrer-Policy: no-referrer`. Run the supported non-loopback HTTPS path in Chromium and WebKit and verify the document-level `same-origin` policy is present before assets and preserves normal origin/referrer submission on initial forms, dynamic error redisplays, previews and confirmations. The corresponding plain-HTTP path must fail safely when the browser withholds the Secure session cookie. Recovery tests restore a populated schema 2 database, migrate it to schema 3, create models including signed numbers, restart and prove the original marker and data remain writable. Tests use synthetic data only. Live installation, migration of the authorised Beta database and recovery evidence require their own later governed authority.

The schema 3-to-4 migration verifies the version, expected schema 3 layout and original initialisation marker under `BEGIN IMMEDIATE`. It adds the six empty asset, suffix, allocation and history structures in Section 4.3.2 with their indexes and triggers, checks foreign keys and integrity, sets `PRAGMA user_version = 4` and commits. Existing reference, mask, model, typed-value and model-history rows and the existing marker retain their original values. No format, allocation or asset is inferred. Fresh startup and upgrades from earlier supported schemas use the ordered migrations. Failure leaves the complete schema 3 state restartable, and a pre-upgrade App-only backup with the matching prior image is the recovery boundary for reverting an incompatible schema.

The later implementation must retain schema 3 regressions and exercise:

- Fresh schema 4, populated schema 3 and ordered schema 1/2 upgrades, exact marker and model-data preservation, empty new tables, injected migration rollback, restore from a populated schema 3 App-only backup, persistence/restart and subsequent writes under schema 4. Verify recovery with the matching image and data when reverting.
- Positive signed-int64 storage and exact round-tripping, invalid numeric input, maximum overflow without wraparound, width boundaries and non-truncating rendering, missing class format, identifier length, historical high-water marks and manually filled gaps. Exercise simultaneous claims to one pair, attempts to reuse removed or reassigned pairs, model deletion with historical allocations, and rollback leaving an uncommitted allocation available.
- Retirement, frozen retired identifiers across model/class/format changes, collisions across different models and between active and retired rows, reactivation with the same or recomputed identifier, previous-string reuse once vacated, restrictive deletion with history or dependent records, and preservation of immutable identity and audit when the identifier string stays unchanged.
- Signed-preview tampering and expiry, changed revision or dependency set, racing claims and lifecycle changes, model and asset swaps and cycles, true final-state collisions, and injected failures after staging either namespace. Assert original identifiers, lifecycle, history, audit, allocations and revisions roll back together and no reserved staging value is committed or displayed.
- Search, filters, stable sort and pagination, explicit confirmations, accessible errors and stale redisplay. Through the existing two-hop Core-policy fixture, exercise Settings suffix editing and Assets create, edit, retirement, reactivation, restricted deletion and impact confirmation on supported desktop Chromium and WebKit over HTTPS Ingress. Verify the early `same-origin` policy across write documents and redisplays, authenticated request context, CSRF and origin checks, safe HTTP failure without the Secure cookie, and accessible narrow layouts. The 0.3.0-beta.1 client exception remains scoped to its exact candidate. Runtime tests use synthetic data and the normal separately authorised implementation route.


The schema 4-to-5 migration verifies the exact schema 4 layout, integrity and initialisation marker under `BEGIN IMMEDIATE`, installs the empty schema 5 tables, indexes and triggers in §4.4.2, checks integrity and foreign keys, sets `PRAGMA user_version = 5`, and commits. Preserve every schema 4 row and the exact original marker, including asset UUIDs, allocation reservations, asset statuses, suffix formats and history. Do not infer Domains, definitions or entities during migration. Fresh startup and supported schema 1–4 upgrades run the ordered migrations. A failed migration leaves the previous schema and version restartable. Retain the current fail-closed behaviour for incompatible storage, verify the exact schema 5 layout before serving, and keep the existing startup ownership and rollback-journal recovery. To revert after a successful incompatible upgrade, restore the matching App image and cold App-only schema 4 backup together, including options. Follow the existing runbook recovery and verification steps.

The v0.5.0 implementation must retain the prior regression suite and add coverage for:

- Fresh schema 5, populated schema 4 and ordered schema 1–3 upgrades. Verify exact pre-existing row and marker preservation and that every new table is empty. Inject failures during migration, then prove prior-schema restart and a clean retry. Restore synthetic matching schema 4 App-only data and image, verify marker and writes, migrate again and verify writable restart.
- Domain syntax and 64-character boundary, blank-suffix uniqueness, full ID length including dot and separator, invalid leading/trailing boundaries and permitted internal underscores, duplicate qualified IDs, reference restrictions and rename propagation across Models. Include inactive and zero-asset definitions, no seeds, and the independence of class code and Domain.
- Existing allocation and asset lifecycle regressions with inheritance active. Cover asset registration, definition addition during retirement, removal and restoration, stable UUIDs, return to a former Model with a new asset allocation, and collisions against frozen rows including a source row just retired by reassignment. Verify reuse of vacated strings, exact prior IDs, lifecycle events with unchanged IDs, and deleted children releasing their current strings while audit anchors survive. Cover deletion blocked by asset history or by an independent dependent record.
- Signed-preview expiry, tampering, restart, wrong user/session, revision and membership changes, new competing holders and concurrent identifier claims. Exercise swaps, cycles and true final-state collisions across all relevant passes. Inject a failure after each staging level and after generated child removal. Assert full rollback of allocations, new anchors, IDs, events and revisions, and absence of committed or displayed staging values.
- Domains and Model definition forms, asset impacts and the read-only Entities experience, including filter combinations, stable pagination, details, narrow layouts and keyboard-accessible errors. Use the two-hop Core-policy fixture over supported non-loopback HTTPS Chromium and WebKit. Exercise create/edit, definition retirement/restoration, stale redisplays and confirmations with early `same-origin`, authenticated Ingress, CSRF and origin validation. Verify plain HTTP safely fails to write without the Secure cookie and Entities exposes no mutation path.
- Native `amd64` and `aarch64` App builds with candidate identity, packaged regressions, migration, writable restart and synthetic recovery smoke. Use synthetic data. Live candidate deployment, migration and recovery evidence belong to later authorised implementation validation. Physical iPhone investigation remains tracked separately in ASTV-380.

The schema 5-to-6 migration must verify the exact populated schema 5 layout, foreign-key and integrity state, and original initialisation marker inside one `BEGIN IMMEDIATE` transaction. Create the empty Group, Group history and membership structures; rebuild `expected_entities` with its reciprocal `ON UPDATE NO ACTION ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED` registry constraints while preserving every column value, UUID, revision, status and retirement timestamp; create the shared registry with the matching deferred `NO ACTION` owner constraints; and backfill exactly one asset-owned reservation from every current schema 5 Expected Entity, including retired rows. Preserve definitions, entity identities and events, all earlier catalogue data and the `initialized_at` value exactly. Do not create or infer a Group or membership.

Before setting `PRAGMA user_version = 6`, verify row counts and a bijection between current asset-derived rows and asset-owned registry reservations, exact identifier equality, no Group-owned reservations, the expected schema/index/trigger definitions, no staging values, `foreign_key_check` and integrity checks. Then commit the schema and version together. Any layout mismatch, duplicate, invalid existing ID, failed rebuild/backfill or injected fault rolls back to the complete restartable schema 5 database. A successful incompatible upgrade is reversed only by restoring the matching prior App image and cold schema 5 HAsset-only backup, including options; no down-migration is implied.

The later v0.6.0 implementation must retain the complete schema 5 suite and add regression coverage for:

- Fresh schema 6, populated schema 5 and ordered schema 1–4 upgrades; exact preservation of all prior rows, UUIDs, revisions, history and marker; one registry reservation for each active or retired schema 5 entity; empty Group and membership tables; failure injection at rebuild, backfill, verification and version update; restartable rollback and synthetic matching-image backup/restore.
- Group technical-ID grammar and length boundaries, exact class/controller concatenation, Group-identifier uniqueness across Domains and lifecycle states, full-ID uniqueness across both sources in both collision directions, frozen retired reservations, active reference-code propagation, reactivation under current codes, eligible deletion release and rejection of every residual staging value.
- Reciprocal typed registry constraints with `NO ACTION` and deferred timing in both directions, exactly-one-owner enforcement, missing/mismatched/duplicate reservations, owner/reservation equality at commit, deferred create/rekey/delete, cross-source swaps and cycles of final IDs, competing writers, stale revisions/previews and injected failure after each staging level. Prove a `RESTRICT` reciprocal test fixture fails the required staging flow, while ordinary dependency FKs remain immediately restrictive. Assert atomic rollback of reference data, owner rows, registry keys, histories and revisions.
- Empty and many-to-many Groups, duplicate and direct-self rejection, nested chains, cycles introduced through any edge, cycles composed partly or wholly of inactive retained relationships, atomic bulk add/remove, derived active/inactive membership across retirement/reactivation, stable membership UUIDs, append-only removal evidence and unchanged memberships through every rekey. Reject add/remove from a retired owning Group, invalidate a preview raced by owner retirement, permit an active owner to remove an incoming edge whose member is retired, and require reactivation before removing a retired Group's outgoing edge.
- Restricted deletion for incoming and outgoing membership, asset-derived Expected Entity deletion while referenced, reference deletion while active or retired Groups exist, deletion after explicit membership removal, retired-Group deletion blocked by outgoing membership until reactivation and removal, incoming removal by an active owner while the member stays retired, Group-identifier-history blocking and preservation of retained Group and membership anchors/events after eligible deletion.
- Consolidated Entities union queries for All/Asset/Group, cross-source search/sort/stable pagination, Domain/status filtering, asset-only filter exclusion of Group rows, source navigation and containing-Group visibility. Cover Groups list/detail, member active/total counts, lifecycle/history, bulk selection context, stale redisplay, accessible conflicts and no independent Group-derived Entity mutation path.
- Existing HTTPS two-hop Ingress, authenticated request, early `same-origin` document policy, CSRF/origin, restart/expiry and plain-HTTP safe-failure coverage for every new write surface; native `amd64` and `aarch64` builds, packaged regressions, writable restart and synthetic cold backup/restore. No test or runtime path gains a Home Assistant write permission. Live deployment evidence remains separate authorised implementation work.

Use Supervisor `backup: cold` and Home Assistant’s HAsset-only backup/restore. Include all App-private data and options. Keep the pre-update backup and a protected copy accessible during recovery. Restore the previous App and its matching data together if reverting an incompatible schema. A restore can discard HAsset changes since that backup, so record the recovery point and obtain restoration authority. The [HAsset deployment runbook](../08_Deployment/HASSET_APP_DEPLOYMENT_RUNBOOK.md) defines recovery and verification.

## 11. Foundation deployment architecture and security boundary

### 11.1 Scope, packaging and build

v0.1.0 delivers a startable HAOS App, sidebar shell and durable database initialisation. It grants zero Home Assistant API permissions. Registry connectivity, asset management, reconciliation, imports, exports and their data models wait for later governed work. The product’s Home Assistant boundary remains strictly read-only: future discovery may only read the agreed metadata on explicit refresh. The foundation has no Home Assistant or Supervisor API client, service calls, host or Docker access, device/registry mounts, automations, published ports, external hosting, external database or product login.

| Item | Foundation design |
| --- | --- |
| Deployable unit | `haos_app` via `app_repository`. Display name and sidebar title HAsset, App slug and Python package `hasset`, sidebar icon `mdi:devices`. |
| Paths | Thin `repository.yaml` at the repository root. The single App package is `04_Implementation/haos/source/apps/hasset/`, with `config.yaml`, `Dockerfile`, hashed Python lock file, launcher and `hasset/` Python sources/templates/static assets. Any independent build support belongs in `04_Implementation/haos/packaging/apps/`. |
| Build | Supervisor builds locally from the App directory. Use a fixed multi-platform Official Python 3.13 slim Trixie base pinned by manifest digest, with exact hash-locked Flask 3.1, Jinja 3.1, Gunicorn and transitive dependencies. ASTV-379 chooses the supported patch versions and base digest and records both as part of the candidate. Install locked packages at build time and keep a single Dockerfile. No private dependencies, prebuilt HAsset registry or runtime package downloads. |
| Supported targets | HAOS with Ingress and cold App backups. Build and smoke-test Supervisor `amd64` and `aarch64` targets. Establish the actual `ha-starburst` OS/Core/Supervisor versions and CPU before its authorised Beta operation. |
| Execution | Set `startup: application`, `boot: auto` and `init: true`. In the reference-register increment, the privileged entry point prepares only the App-private database directory and the ownership and mode of its exact SQLite database and rollback journal names. Drop to fixed unprivileged UID and GID 10001 before accessing database content or listening. Initialise/migrate, then exec Gunicorn in the foreground under the container init with one synchronous worker on container port 8099. Emit lifecycle and non-secret errors to stdout/stderr. Use graceful shutdown, with a 30-second Gunicorn graceful timeout and a longer Supervisor `timeout` of 45 seconds. Keep Supervisor protection enabled and Flask debug and request access logs disabled. |

Supervisor App-only restore may copy files without preserving ownership. Before dropping privileges, the launcher uses file descriptors anchored to the private `/data` directory to prepare `hasset/` as mode `0700` and its existing `hasset.sqlite3` and `hasset.sqlite3-journal` as mode `0600`, all owned by UID/GID 10001. The launcher accepts only root or App ownership metadata, rejects linked or non-regular database entries and unexpected storage layouts, and leaves Supervisor options and unrelated files alone. A legitimate rollback journal is retained for SQLite to recover as the App user. Unsupported WAL sidecars or an orphaned journal stop startup for recovery review. See [DDR-08-007](../02_Decisions/DDR-08-007-restore-copied-database-ownership.md).

### 11.2 Ingress and authentication

Set `ingress: true`, `ingress_port: 8099` and `panel_admin: true`. Rely on Home Assistant for session authentication and the administrator sidebar setting. The sidebar setting controls visibility. The foundation has no App-defined roles and exposes only the placeholder UI and non-secret diagnostics to authenticated Ingress sessions. A deployment test must exercise Home Assistant’s entry path and anonymous denial before acceptance.

Bind Gunicorn on the container network. Before routing, accept only the documented Supervisor peer `172.30.32.2` using the socket peer address and reject missing Supervisor-supplied `X-Remote-User-Id`. Do not infer identity, role or peer from browser-controlled headers or forwarded addresses. The version and schema diagnostics follow the same request checks. Do not expose `ports` or a direct `webui` URL. Turn on the sidebar entry from Home Assistant when testing.

Use a validated Supervisor-supplied `X-Ingress-Path` as the WSGI script prefix after those checks. Accept a path-only prefix within Home Assistant’s Ingress namespace and reject absent or malformed values. Generate app URLs with Flask routing under that prefix. Verify navigation, scoped styles/assets, refresh on a nested page and any redirects through the actual Ingress URL. Avoid logging the prefix, session values or user headers.

The write-capable Settings, Models and Assets increments retain this boundary and apply the Section 9 document-policy, CSRF, origin, form-validation and atomic-command controls. They do not add a product login, accept browser-asserted identity, expose a direct route or request any Home Assistant API grant. Because `panel_admin: true` is the current access policy, HAsset does not introduce a second role database; any later need for differentiated HAsset roles requires a separate accepted design and a supported authoritative identity/role source.

### 11.3 Repository, candidates and operational evidence

The initial Beta environment is `ha-starburst`, using `https://github.com/83degrees/HAsset#beta`. The approved stable delivery route uses `https://github.com/83degrees/HAsset#main` after a separately authorised stable release. Supervisor derives the repository/App identity from the exact source URL. Keep each channel’s source fixed, and treat a move between channels as a separate deployment with verified data-transfer and recovery steps. Use one HAsset channel per environment. The stable environment remains unselected and is required before any stable deployment.

Each deployed candidate has a unique manifest version per channel. Use increasing SemVer prereleases such as `0.1.0-beta.1` on Beta and `0.1.0` at the stable release; verify update ordering in Supervisor during candidate preflight. Bind the governing issue, environment, full Git SHA, exact source and branch, slug, manifest version, base image digest and dependency lock to a SHA-256 manifest of the App build inputs. Compute the digest independently from the exact Git tree and in the build over a canonical UTF-8 list sorted by App-relative path, one line per file with its lowercase SHA-256, two spaces, path and LF terminator. Include the Dockerfile, App manifest, lock, launcher and all runtime sources/assets. Hash the original file bytes before generating any build metadata. Write version, input digest and target architecture into the image, log them once on startup and expose them on an Ingress-protected diagnostics route. Record a build run and matching running identity. Verify that the accepted branch SHA has not moved at the install/update and identity-verification steps. A version or mutable branch alone cannot establish the candidate.

Keep `83degrees/HAsset` private during initial development. Once the first install candidate is ready, transition the repository to permanent public visibility only after the initial publication review passes and the user gives separate explicit authority for the transition. Record the reviewed Git refs and candidate, complete tree and reachable-history review, licensing and dependency checks, approval and observed visibility in the governing Linear issue. The [runbook](../08_Deployment/HASSET_APP_DEPLOYMENT_RUNBOOK.md) defines the publication preflight, anonymous-access verification and ongoing public-repository checks. Treat publication as durable disclosure because copies may persist.

Use the [deployment runbook](../08_Deployment/HASSET_APP_DEPLOYMENT_RUNBOOK.md) for operation checks and recovery. Retain a known-good candidate and matching App backup, then prove an App-only rollback on the selected Beta environment before relying on it for live updates. Runtime evidence belongs on the governing Linear issue with GitHub candidate/build links and dated, scrubbed Home Assistant observations. Keep credentials, private workbooks, instance data, backups and sensitive operational evidence outside the public repository and its associated PRs, logs, artefacts and releases. Use synthetic fixtures and sanitised diagnostics. Review new changes for disclosure and licensing before pushing them to the public repository.

### 11.4 Handoff and platform sources

- ASTV-379 implements the design, resolves and records the pinned build inputs, proves both architecture builds and exercises the evidence and recovery checks. Its WF-01 start requires the persistent `beta` branch to be established and verified through the applicable gate. The branch and later authority to deploy are dependencies for ASTV-379, with no bearing on review of this design.
- The read-only registry API/authentication mechanism, Excel interchange and domain model are later work and are outside foundation dependencies. Approve initial publication separately from the exact-candidate Beta deployment. Stable promotion, release and any stable deployment follow their applicable gates and authorities. Select the stable environment before stable deployment.
- Home Assistant sources checked for the design on 2026-12-03 include [App configuration](https://contributors.home-assistant.io/apps/reference/configuration/), [container builds](https://contributors.home-assistant.io/apps/guides/dockerfile/), [Ingress](https://contributors.home-assistant.io/apps/guides/ingress/), [repository identity](https://contributors.home-assistant.io/apps/guides/repository/) and [backups](https://www.home-assistant.io/common-tasks/general/#backups). Runtime stack references are [Flask installation](https://flask.palletsprojects.com/en/stable/installation/), [Gunicorn deployment](https://flask.palletsprojects.com/en/stable/deploying/gunicorn/) [Python SQLite](https://docs.python.org/3.13/library/sqlite3.html) and the [Official Python image](https://github.com/docker-library/docs/blob/master/python/README.md). These support the design assumptions. Two-architecture builds, the actual HAOS/Supervisor settings, Ingress behavior and recovery still require candidate-specific validation in ASTV-379.

## 12. Operational and governance model

- Linear team: `ASTV`.
- Initiative/product context: `HAsset`.
- Initial monthly project: `HAsset 2026.12`.
- Repository: `83degrees/HAsset`. Current visibility is public following the separately authorised initial publication recorded under `ASTV-379`; public-repository hygiene remains mandatory.
- Governance: the existing projected Central Governance is authoritative; HAsset defines no parallel product governance.
- Release model: SemVer from `v0.1.0` toward `v1.0.0`, separate from monthly Linear projects.

## 13. Unresolved implementation decisions

The following are intentionally unresolved and are not implementation authority:

- supported Home Assistant APIs, authentication path, registry fields and stable correlation identifiers;
- group-membership and nested-group capability detection;
- exact base image digest, dependency pins and package manifest content for the implementation candidate;
- Home Assistant associations and their schemas;
- asset-level Expected Entity inheritance exceptions and last-successful-snapshot collision validation;
- broader mask-component or text-validation capabilities beyond the closed Models rules, which require a separate design increment if evidence establishes a need;
- stable target environment and candidate-specific deployment, persistence and recovery evidence;
- Excel interchange schema, workbook versioning and mapping from the original workbook;
- the Home Assistant version compatibility policy for discovery and reconciliation;
- audit retention/compaction policy and export layout/versioning.

## 14. Decision traceability

The table traces the `ASTV-377` baseline and subsequent increments to architecture sections and related Project Profile declarations where applicable. The DDR column identifies the relevant decision records.

| # | Decision topic | Architecture section(s) | Profile section(s) | DDR |
| ---: | --- | --- | --- | --- |
| 1 | Physical identity; multiple HA devices; Expected Entities | 2, 4.3, 4.4 | Purpose; Scope | DDR-08-001 |
| 2 | Model reference; identifying versus descriptive attributes | 4.1, 4.2 | Purpose; Scope | DDR-08-001; DDR-08-006 |
| 3 | Manual manufacturer-ranged model number | 4.1, 4.2, 5 | Scope | DDR-08-001; DDR-08-006 |
| 4 | Per-model sequence suggestion and override validation | 4.3, 5 | Scope | DDR-08-001 |
| 5 | Fixed optional Expected Entity suffix and user-maintained Domains | 4.4.1 | Implementation namespace | DDR-08-001; DDR-08-012 |
| 6 | Model-owned definitions, asset inheritance and deliberate exception deferral | 4.4 | Scope | DDR-08-001; DDR-08-012 |
| 7 | Logical Group identity and directly derived Expected Entity | 4.5 | Scope | DDR-08-001; DDR-08-013 |
| 8 | Expected Entity membership, many-to-many nesting and cycle prevention | 4.5 | Scope | DDR-08-001; DDR-08-013 |
| 9 | Configurable patterns; lighting initial configuration | 4.2, 5 | Scope | DDR-08-001 |
| 10 | Separate coded reference registers | 4.1 | Scope | DDR-08-001; DDR-08-006 |
| 11 | Immutable internal IDs | 4, 4.3 | Scope | DDR-08-001 |
| 12 | Expected/actual separation and user decision | 2, 7 | Purpose; Boundaries | DDR-08-002 |
| 13 | Discover/register/associate/exclude | 6 | Scope | DDR-08-002 |
| 14 | Reconciliation scope; no live states | 2, 7 | Scope; Out of scope | DDR-08-002 |
| 15 | Strictly read-only Home Assistant | 2, 3, 7 | Scope; Boundaries | DDR-08-002 |
| 16 | User refresh, snapshot, timestamp | 7 | Scope | DDR-08-002 |
| 17 | Persistent reversible exclusions | 6 | Scope | DDR-08-002 |
| 18 | Validated/reviewed Excel import | 8 | Scope; Dependencies | — |
| 19 | Excel export | 8 | Scope | — |
| 20 | Audit history | 3, 8 | Scope | DDR-08-002 |
| 21 | Persistent DB and HA backup/restore | 3, 10 | Boundaries; Production route | DDR-08-003 |
| 22 | One HA instance per deployment | 2 | Purpose; Scope | DDR-08-003 |
| 23 | HA App, Ingress, no external hosting/DB/login | 3, 11 | Purpose; Deployable units | DDR-08-003 |
| 24 | Linear team, initiative and monthly project | 12 | Linear work routing | — |
| 25 | Repository private initially; separately authorised permanent public transition | 11, 12 | Product identity; App deployment | DDR-08-003; DDR-08-004 |
| 26 | Existing central governance | 12 | — | — |
| 27 | SemVer from v0.1.0 independent of monthly projects | 12 | — | — |
| 28 | Python and SQLite | 3, 10 | Dependencies; Deployable units | DDR-08-003 |
| 29 | Desktop-first browser UI, mobile usable | 3, 9 | Scope | — |
| 30 | Navigation | 9 | Scope | — |
| 31 | Register CRUD/filter/search/sort; dependency-safe deletion | 4.1, 9, 10 | Scope | DDR-08-006 |
| 32 | Retirement; no identity/sequence reuse | 4.3, 9 | Scope | DDR-08-001 |
| 33 | Failed refresh retains last good snapshot | 7 | — | DDR-08-002 |
| 34 | Consolidated filtered side-by-side discrepancies | 7 | Scope | DDR-08-002 |
| 35 | Validated HAsset-only bulk edit | 6, 7, 9 | Scope; Boundaries | DDR-08-002 |
| 36 | ID rules and duplicate validation | 4.4, 5 | Scope; Implementation namespace | DDR-08-001 |
| 37 | Rule impact preview and ID history | 5, 8 | Scope | DDR-08-001 |
| 38 | v0.1.0 physical-iPhone Companion and Safari Ingress limitation | 9 | Scope | DDR-08-005 |
| 39 | Schema 2 register constraints and mutually exclusive manufacturer ranges | 4.1, 10 | Scope; Dependencies | DDR-08-006 |
| 40 | Linked configurable attribute and choice identities with future Models contract | 4.1, 4.2 | Purpose; Scope | DDR-08-006 |
| 41 | Authenticated, CSRF-protected and atomic Settings write path | 9, 11.2 | Scope; Boundaries | DDR-08-006 |
| 42 | Device-class-owned structured model masks and globally unique generated model identifiers | 4.2, 5 | Purpose; Scope | DDR-08-001; DDR-08-009 |
| 43 | Typed relational model values with exact decimal semantics | 4.2, 10 | Purpose; Dependencies | DDR-08-006; DDR-08-009 |
| 44 | Fresh impact preview, atomic recalculation and identifier history | 4.2, 5, 9 | Scope | DDR-08-001; DDR-08-009 |
| 45 | Schema 3 Models migration and recovery coverage | 4.2, 10 | Production route; Deployable units | DDR-08-004; DDR-08-009 |
| 46 | Physical asset UUIDs, per-model permanent sequence allocation and configurable suffixes | 4.3, 5 | Scope | DDR-08-011 |
| 47 | Active propagation, frozen retired identifiers, controlled reactivation and retained audit | 4.3, 5, 9 | Scope | DDR-08-011 |
| 48 | Schema 4 migration, recovery and Assets validation | 4.3, 9, 10, 11.2 | Scope; Deployable units | DDR-08-011 |
| 49 | Expected Entity identity, deletion, atomic impact and schema 5 recovery | 4.4.2, 4.4.3, 5.2, 10 | Scope; Boundaries | DDR-08-011; DDR-08-012 |
| 50 | Shared asset-derived and Group-derived Expected Entity namespace | 4.4.1, 4.5.2, 5.3 | Scope; Implementation namespace | DDR-08-012; DDR-08-013 |
| 51 | Group lifecycle, frozen retirement, reactivation and restricted deletion | 4.5.1, 5.3, 9 | Scope | DDR-08-013 |
| 52 | Typed membership integrity, inactive interpretation and append-only audit | 4.5.1, 4.5.2, 5.3 | Scope; Boundaries | DDR-08-013 |
| 53 | Consolidated read-only Entities and governed Groups experience | 9 | Scope | DDR-08-012; DDR-08-013 |
| 54 | Populated schema 5-to-6 migration, rollback and regression boundary | 4.5.2, 10 | Production route; Deployable units | DDR-08-004; DDR-08-012; DDR-08-013 |
