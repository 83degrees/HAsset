# HAsset Architecture

## 1. Authority and state

This document is the proposed authoritative architecture for HAsset's agreed target design established by `ASTV-377`.

The design is a **proposed target** until it receives governed human acceptance and the governing issue completes. It is not a description of current runtime implementation. At the start of `ASTV-377`, the repository contained only the governance projection and a short README; HAsset application source, database, App packaging and deployment evidence did not exist.

The architecture deliberately leaves implementation details unresolved where the governing issue supplied no decision. Proposed DDRs preserve the three significant durable design constraints without inventing alternatives or comparative rationale.

## 2. Product intent and boundaries

HAsset provides a durable expected catalogue of Home Assistant-related physical assets, models, capabilities and logical groups. It generates and validates expected identifiers, observes selected Home Assistant registry metadata through a strictly read-only connection, and presents discrepancies for a user to resolve manually.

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
| Application/API layer | Coordinates commands, validation, previews, imports/exports, refresh and queries | Python target; framework and process topology unresolved. |
| Catalogue service | Maintains reference registers, models, assets, expected entities, groups and memberships | Writes only to HAsset persistence. |
| Naming and identity service | Evaluates configurable masks and suffix rules, allocates suggestions, validates ranges/duplicates, and previews rule impact | Does not apply identifiers in Home Assistant. |
| Reconciliation service | Compares expected catalogue with the last successful actual snapshot and produces consolidated discrepancies | Deterministic comparison; does not mutate either side. |
| Read-only Home Assistant adapter | On explicit refresh, retrieves supported device/entity registry metadata, areas and group membership where available | No Home Assistant mutation operations are permitted. Exact API/auth route unresolved. |
| Excel adapter | Validates, previews and commits supported imports; exports registers and reconciliation views | Exact workbook schema awaits original-workbook verification. |
| Audit service | Records revisions to models, assets, naming rules and expected IDs and retains prior reconciliation results | Retention and compaction policy unresolved. |
| SQLite persistence | Stores the owned catalogue, configuration, exclusions, snapshots, discrepancies and audit history | Exact schema, data path, migration and recovery mechanics unresolved. |

## 4. Information model

All models, assets, expected entities and logical groups have immutable internal IDs. User-facing technical identifiers may change through governed HAsset actions, but internal identity and history persist.

### 4.1 Reference registers

HAsset maintains separate registers for:

- manufacturers;
- device classes;
- controllers; and
- group classes.

Each register enforces a unique code within that register. Codes are not assumed globally unique across registers. Device-class configuration determines which model attributes are identifying and which are descriptive. Manufacturer configuration supplies the permitted model-number range.

### 4.2 Models

A model belongs to a manufacturer and device class. The user manually assigns its model number within the configured manufacturer-specific range; HAsset validates range and uniqueness.

A model holds:

- identifying attributes used by the configured model mask;
- descriptive attributes that do not affect identity unless a later accepted rule explicitly makes them identifying; and
- zero or more expected entity definitions.

The existing lighting convention is only the initial configured pattern: device class + manufacturer + manually assigned model number, followed at asset level by a two-digit sequence. Fitting, wattage, colour, temperature and dimming remain descriptive in that initial configuration. Manufacturer and controller remain independent concepts.

### 4.3 Physical assets

A physical asset references one model and receives a sequence unique within that model. HAsset suggests the next available sequence and validates an explicit user override. Retired or historical sequences are never reused.

The physical asset identifier is the evaluated model mask plus its sequence. Location and Home Assistant area are not part of physical identity. Moving an asset must not change that identity.

An asset may be associated with multiple Home Assistant device records. This association does not split the physical asset or transfer identity authority to Home Assistant.

Retirement preserves the asset's immutable ID, identifier and sequence, history, expected entities and Home Assistant associations. Deletion is disallowed while unresolved dependencies exist.

### 4.4 Expected entities

An expected entity represents one capability of an asset. Model entity definitions specify the Home Assistant domain, function and suffix. Assets inherit those definitions and may carry explicit asset-level exceptions needed for integration differences.

The primary entity inherits the asset identifier without a suffix. Secondary entities append a function suffix. For illustration only, an asset identifier `motionh62101` could yield `binary_sensor.motionh62101` and `sensor.motionh62101_temperature`.

Generated IDs are validated against applicable Home Assistant identifier rules and against duplicates in:

- HAsset expected identifiers; and
- the last successfully retrieved Home Assistant registry snapshot.

Conflicts must be resolved before committing an expected identifier. Because Home Assistant connectivity is read-only, resolution changes only HAsset expectations or requires a separate manual Home Assistant action followed by refresh.

### 4.5 Logical groups

Logical groups are not physical assets and have no model or asset sequence. Their technical identifier is produced from group class + controller + `_` + technical ID, for example `grmh_bedrm`.

Groups support many-to-many membership of assets and/or entities. Nested groups are represented only where the selected Home Assistant capability supports them; unsupported nesting remains an HAsset validation discrepancy or is excluded from the expected target rather than silently flattened.

### 4.6 Observed Home Assistant records

A successful refresh stores an actual snapshot sufficient to represent supported device and entity registration, entity IDs, friendly names, area assignments and available group membership. Snapshot records retain Home Assistant-native identifiers needed to correlate successive observations and to associate records with HAsset assets/entities.

Exact Home Assistant fields, stable correlation keys and group APIs are unresolved. Implementation must use supported governed interfaces rather than undocumented internals.

## 5. Naming and rule configuration

Naming patterns are data-driven configuration. For each applicable identity or naming context, configuration defines selected attributes, ordering, formatting and separators. Validation must reject a rule that cannot generate valid, unambiguous identifiers.

A rule change follows a preview-before-commit workflow:

1. evaluate the proposed rule without changing stored expected identifiers;
2. calculate every affected model, asset, entity or group value;
3. show old and proposed values plus validation failures and collisions;
4. require explicit user confirmation; and
5. commit the rule and affected expected values atomically to HAsset, retaining identifier history.

Model-number and asset-sequence assignment likewise validate before commit. Suggestions are conveniences, never authority to bypass a user choice or uniqueness checks.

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

Primary navigation is:

1. Overview
2. Models
3. Assets
4. Entities
5. Groups
6. Reconciliation
7. Settings

Settings includes reference-register and naming-rule management. Register screens provide CRUD, filter, search and sort operations. Deletion is prevented where unresolved dependencies exist; asset retirement is used instead of destructive deletion where identity/history must remain.

## 10. Persistence, lifecycle and recovery

HAsset owns a persistent SQLite database that survives App restarts and updates. The database contains configuration, expected catalogue, actual snapshots, exclusions, discrepancies and audit history.

The database and required configuration must participate in Home Assistant-supported backup and restore. Exact storage paths, transaction/schema design, migrations, backup inclusion, restore verification and corruption recovery are unresolved and require governed implementation design.

Product versions use SemVer beginning at `v0.1.0` and progress toward `v1.0.0`. Versioning is independent of monthly Linear project organisation.

## 11. Deployment architecture and security boundary

The target deployable unit is classified `haos_app` and uses the governed `app_repository` mechanism. Its future authoritative source belongs under `04_Implementation/haos/source/apps/<app>/`; root `repository.yaml` is permitted only as the required thin platform manifest once implementation exists.

The repository is private initially. A future public transition for deployment requires separate explicit authority and the publication controls in the Home Assistant App Deployment Standard. Making a repository private again cannot retract copies already fetched or cached. This issue authorises no publication, App installation, update, environment change or Home Assistant mutation.

Secrets and credentials are never repository content. HAsset relies on the Home Assistant-controlled Ingress and App environment; the exact authentication/API and App-private-data mechanisms remain unresolved.

## 12. Operational and governance model

- Linear team: `ASTV`.
- Initiative/product context: `HAsset`.
- Initial monthly project: `HAsset 2026.12`.
- Repository: private `83degrees/HAsset`, until a separately authorised visibility change.
- Governance: the existing projected Central Governance is authoritative; HAsset defines no parallel product governance.
- Release model: SemVer from `v0.1.0` toward `v1.0.0`, separate from monthly Linear projects.

## 13. Unresolved implementation decisions

The following are intentionally unresolved and are not implementation authority:

- supported Home Assistant APIs, authentication path, registry fields and stable correlation identifiers;
- group-membership and nested-group capability detection;
- Home Assistant App slug, Python web framework, module/package names and process topology;
- App build/image inputs, configuration schema and root manifest content;
- SQLite schema, migrations, storage/data paths, transaction strategy, retention and corruption handling;
- concrete Home Assistant environment(s), Beta association, stable repository source and evidence capture;
- backup validation, update preservation and rollback/recovery procedure;
- Excel interchange schema, workbook versioning and mapping from the original workbook;
- exact Home Assistant entity-ID validation grammar and version compatibility policy;
- audit retention/compaction policy and export layout/versioning.

## 14. Decision traceability

The table records every agreed `ASTV-377` decision against authoritative deliverables. “Profile” means `00_Governance/PROJECT_PROFILE.md`; DDR references point to proposed durable rationale records.

| # | Decision topic | Architecture section(s) | Profile section(s) | DDR |
| ---: | --- | --- | --- | --- |
| 1 | Physical identity; multiple HA devices; entity capabilities | 2, 4.3, 4.4 | Purpose; Scope | DDR-08-001 |
| 2 | Model reference; identifying versus descriptive attributes | 4.1, 4.2 | Purpose; Scope | DDR-08-001 |
| 3 | Manual manufacturer-ranged model number | 4.1, 4.2, 5 | Scope | DDR-08-001 |
| 4 | Per-model sequence suggestion and override validation | 4.3, 5 | Scope | DDR-08-001 |
| 5 | Primary/secondary entity suffixing | 4.4 | Implementation namespace | DDR-08-001 |
| 6 | Model entity definitions and asset exceptions | 4.2, 4.4 | Scope | DDR-08-001 |
| 7 | Logical group identity | 4.5 | Scope | DDR-08-001 |
| 8 | Many-to-many and supported nesting | 4.5 | Scope | DDR-08-001 |
| 9 | Configurable patterns; lighting initial configuration | 4.2, 5 | Scope | DDR-08-001 |
| 10 | Separate coded reference registers | 4.1 | Scope | DDR-08-001 |
| 11 | Immutable internal IDs | 4, 4.3 | Scope | DDR-08-001 |
| 12 | Expected/actual separation and user decision | 2, 7 | Purpose; Boundaries | DDR-08-002 |
| 13 | Discover/register/associate/exclude | 6 | Scope | DDR-08-002 |
| 14 | Reconciliation scope; no live states | 2, 7 | Scope; Out of scope | DDR-08-002 |
| 15 | Strictly read-only Home Assistant | 2, 3, 7 | Scope; Boundaries | DDR-08-002 |
| 16 | User refresh, snapshot, timestamp | 7 | Production/evidence route | DDR-08-002 |
| 17 | Persistent reversible exclusions | 6 | Scope | DDR-08-002 |
| 18 | Validated/reviewed Excel import | 8 | Scope; Dependencies | — |
| 19 | Excel export | 8 | Scope | — |
| 20 | Audit history | 3, 8 | Scope | DDR-08-002 |
| 21 | Persistent DB and HA backup/restore | 3, 10 | Boundaries; Production route | DDR-08-003 |
| 22 | One HA instance per deployment | 2 | Purpose; Scope | DDR-08-003 |
| 23 | HA App, Ingress, no external hosting/DB/login | 3, 11 | Purpose; Deployable units | DDR-08-003 |
| 24 | Linear team, initiative and monthly project | 12 | Product identity; Linear routing | — |
| 25 | Repository private initially; separately authorised publication | 11, 12 | Product identity; App deployment | DDR-08-003 |
| 26 | Existing central governance | 12 | Current/target state | — |
| 27 | SemVer from v0.1.0 independent of monthly projects | 10, 12 | Product identity | — |
| 28 | Python and SQLite | 3, 10 | Dependencies; Deployable units | DDR-08-003 |
| 29 | Desktop-first browser UI, mobile usable | 3, 9 | Scope | — |
| 30 | Navigation | 9 | Scope | — |
| 31 | Register CRUD/filter/search/sort; dependency-safe deletion | 9 | Scope | — |
| 32 | Retirement; no identity/sequence reuse | 4.3, 9 | Scope | DDR-08-001 |
| 33 | Failed refresh retains last good snapshot | 7 | Dependencies; Evidence route | DDR-08-002 |
| 34 | Consolidated filtered side-by-side discrepancies | 7 | Scope | DDR-08-002 |
| 35 | Validated HAsset-only bulk edit | 6, 7, 9 | Scope; Boundaries | DDR-08-002 |
| 36 | ID rules and duplicate validation | 4.4, 5 | Scope; Implementation namespace | DDR-08-001 |
| 37 | Rule impact preview and ID history | 5, 8 | Scope | DDR-08-001 |
