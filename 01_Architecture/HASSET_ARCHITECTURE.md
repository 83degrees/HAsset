# HAsset Architecture

## 1. Authority and state

This document is the authoritative architecture for HAsset’s target design established by `ASTV-377`, its v0.1.0 foundation approved through `ASTV-378`, and its v0.1.0 client-support boundary amended through `ASTV-381`.

The design is an **approved target**. It is not a description of current runtime implementation. At the start of `ASTV-377`, the repository contained only the governance projection and a short README; HAsset application source, database, App packaging and deployment evidence did not exist.

The DDRs preserve the durable decisions. [DDR-08-004](../02_Decisions/DDR-08-004-foundation-deployment-and-recovery.md) records the foundation deployment and recovery trade-offs. [DDR-08-005](../02_Decisions/DDR-08-005-v010-ios-ingress-compatibility-limitation.md) records the v0.1.0 iOS Ingress compatibility limitation.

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
| Application/API layer | Coordinates commands, validation, previews, imports/exports, refresh and queries | Python and Flask with server-rendered Jinja; the foundation uses one Gunicorn worker. |
| Catalogue service | Maintains reference registers, models, assets, expected entities, groups and memberships | Writes only to HAsset persistence. |
| Naming and identity service | Evaluates configurable masks and suffix rules, allocates suggestions, validates ranges/duplicates, and previews rule impact | Does not apply identifiers in Home Assistant. |
| Reconciliation service | Compares expected catalogue with the last successful actual snapshot and produces consolidated discrepancies | Deterministic comparison; does not mutate either side. |
| Read-only Home Assistant adapter | On explicit refresh, retrieves supported device/entity registry metadata, areas and group membership where available | No Home Assistant mutation operations are permitted. Exact API/auth route unresolved. |
| Excel adapter | Validates, previews and commits supported imports; exports registers and reconciliation views | Exact workbook schema awaits original-workbook verification. |
| Audit service | Records revisions to models, assets, naming rules and expected IDs and retains prior reconciliation results | Retention and compaction policy unresolved. |
| SQLite persistence | Stores the owned catalogue, configuration, exclusions, snapshots, discrepancies and audit history | Foundation storage, schema versioning and recovery are defined in Section 10. Domain schemas are later work. |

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

Mobile usability remains a product requirement beyond v0.1.0. For v0.1.0 acceptance only, HAsset defers support for Ingress rendering on physical iPhone in the Home Assistant Companion app and Safari because the observed panel can flash and then render blank. These affected client paths are not supported for v0.1.0, their failed result must remain recorded, and HAsset must not claim general iOS support. The limitation is tracked for evidence-led resolution in `ASTV-380` and does not weaken Ingress security, runtime identity, persistence, native custom-repository installation or recovery requirements. Supported browser paths must still provide a usable adaptive layout at narrow viewport widths.

Primary navigation is:

1. Overview
2. Models
3. Assets
4. Entities
5. Groups
6. Reconciliation
7. Settings

In v0.1.0 each section is a navigable placeholder. A shared server-rendered layout uses a spreadsheet-oriented visual hierarchy, keyboard-accessible navigation, visible focus and an adaptive layout that remains usable on narrow screens. Theme follows the browser preference with a local light/dark override. The stable and Beta builds of the shell use the same UI and navigation.

The later product design places reference-register and naming-rule management in Settings. Register screens provide CRUD, filter, search and sort operations. Deletion is prevented where unresolved dependencies exist; asset retirement is used instead of destructive deletion where identity/history must remain.

## 10. Persistence, lifecycle and recovery

The foundation uses Python’s standard `sqlite3` module and SQLite rollback journaling in `DELETE` mode. The database is `/data/hasset/hasset.sqlite3` on Supervisor’s App-private persistent mount. Supervisor owns its App options at `/data/options.json`. v0.1.0 has empty options and no secrets or runtime configuration file. The image contains code and default settings only. The App process can write to its own directory under `/data`; no Home Assistant configuration or shared folder is mounted.

Schema 1 consists of a single internal `app_metadata` table with `key TEXT NOT NULL PRIMARY KEY` and `value TEXT NOT NULL`, seeded with an immutable UTC `initialized_at` timestamp. `PRAGMA user_version` holds the schema version and is independent of the App version. Asset, model and other domain tables are later work.

Run ordered, bundled, forward-only migrations once at startup before serving. Enable foreign keys on connections. Use an explicit `BEGIN IMMEDIATE` transaction for each migration, with the version check, schema change and version increment committed together. Initialise a missing database once. An existing database with an unknown layout, a newer schema version, corruption or failed migration stops startup with a non-secret diagnostic and the existing data preserved. Restart and compatible image updates open the same file and keep the original initialisation marker. Startup has no fallback to an empty database after a failure.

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
| Execution | Set `startup: application`, `boot: auto` and `init: true`. The container entry point prepares only the App-owned data directory. Drop to fixed unprivileged UID and GID 10001 before touching the database or listening. Initialise/migrate, then exec Gunicorn in the foreground under the container init with one synchronous worker on container port 8099. Emit lifecycle and non-secret errors to stdout/stderr. Use graceful shutdown, with a 30-second Gunicorn graceful timeout and a longer Supervisor `timeout` of 45 seconds. Keep Supervisor protection enabled and Flask debug and request access logs disabled. |

### 11.2 Ingress and authentication

Set `ingress: true`, `ingress_port: 8099` and `panel_admin: true`. Rely on Home Assistant for session authentication and the administrator sidebar setting. The sidebar setting controls visibility. The foundation has no App-defined roles and exposes only the placeholder UI and non-secret diagnostics to authenticated Ingress sessions. A deployment test must exercise Home Assistant’s entry path and anonymous denial before acceptance.

Bind Gunicorn on the container network. Before routing, accept only the documented Supervisor peer `172.30.32.2` using the socket peer address and reject missing Supervisor-supplied `X-Remote-User-Id`. Do not infer identity, role or peer from browser-controlled headers or forwarded addresses. The version and schema diagnostics follow the same request checks. Do not expose `ports` or a direct `webui` URL. Turn on the sidebar entry from Home Assistant when testing.

Use a validated Supervisor-supplied `X-Ingress-Path` as the WSGI script prefix after those checks. Accept a path-only prefix within Home Assistant’s Ingress namespace and reject absent or malformed values. Generate app URLs with Flask routing under that prefix. Verify navigation, scoped styles/assets, refresh on a nested page and any redirects through the actual Ingress URL. Avoid logging the prefix, session values or user headers.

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
- Repository: `83degrees/HAsset`. Current visibility is private. The approved operating model calls for permanent public visibility after initial publication review and separate explicit authority.
- Governance: the existing projected Central Governance is authoritative; HAsset defines no parallel product governance.
- Release model: SemVer from `v0.1.0` toward `v1.0.0`, separate from monthly Linear projects.

## 13. Unresolved implementation decisions

The following are intentionally unresolved and are not implementation authority:

- supported Home Assistant APIs, authentication path, registry fields and stable correlation identifiers;
- group-membership and nested-group capability detection;
- exact base image digest, dependency pins and package manifest content for the implementation candidate;
- domain database schemas and retention beyond the foundation;
- stable target environment and candidate-specific deployment, persistence and recovery evidence;
- Excel interchange schema, workbook versioning and mapping from the original workbook;
- exact Home Assistant entity-ID validation grammar and version compatibility policy;
- audit retention/compaction policy and export layout/versioning.

## 14. Decision traceability

The table traces the `ASTV-377` decisions to architecture sections and their related Project Profile declarations where applicable. The DDR column identifies the relevant decision records.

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
| 31 | Register CRUD/filter/search/sort; dependency-safe deletion | 9 | Scope | — |
| 32 | Retirement; no identity/sequence reuse | 4.3, 9 | Scope | DDR-08-001 |
| 33 | Failed refresh retains last good snapshot | 7 | — | DDR-08-002 |
| 34 | Consolidated filtered side-by-side discrepancies | 7 | Scope | DDR-08-002 |
| 35 | Validated HAsset-only bulk edit | 6, 7, 9 | Scope; Boundaries | DDR-08-002 |
| 36 | ID rules and duplicate validation | 4.4, 5 | Scope; Implementation namespace | DDR-08-001 |
| 37 | Rule impact preview and ID history | 5, 8 | Scope | DDR-08-001 |
| 38 | v0.1.0 physical-iPhone Companion and Safari Ingress limitation | 9 | Scope | DDR-08-005 |
