# PROJECT_PROFILE: HAsset

## Document status

- Governance state: `proposed`
- Last approved through Linear: Pending human acceptance and completion of `ASTV-377`
- Exact repository/version: `83degrees/HAsset`; proposed state on the `ASTV-377` issue branch

This profile describes the agreed target product. The repository currently contains governance projection and baseline documentation only; it does not yet contain an implemented or deployed HAsset runtime.

## Product identity

- Product name: `HAsset`
- Repository: `83degrees/HAsset`
- DDR origin code: `08`

## Linear work routing

- Default Linear team: `ASTV`

## Purpose

HAsset is a Home Assistant asset-management product for defining physical assets, their models and entities, applying configurable naming rules, and reconciling the expected catalogue with read-only observations from one Home Assistant instance.

## Scope

### In scope

- Reference registers for manufacturers, device classes, controllers and group classes.
- Models, physical assets, entity definitions, logical groups and memberships.
- Configurable identity and naming rules, validation, previews and retained identifier history.
- Read-only discovery of Home Assistant device and entity registries and reconciliation with HAsset expectations.
- Persistent reversible exclusions, discrepancy review and HAsset-only bulk changes.
- Validated Excel import and export for the registers and reconciliation information defined by the architecture.
- Audit history and durable local persistence.
- A desktop-first, mobile-usable browser interface delivered through Home Assistant sidebar Ingress.

### Out of scope

- Writing to or otherwise mutating Home Assistant.
- Managing live entity readings, states or state history.
- Automatically accepting discovered Home Assistant data as HAsset expectations, or automatically changing observed Home Assistant data.
- External hosting, an external database or a product-specific external login.
- Multiple Home Assistant instances in one HAsset deployment.
- Publication, deployment or access to private instance data without separate authority.

## Ownership and boundaries

| Boundary or capability | Relationship | Owner | Notes |
| --- | --- | --- | --- |
| Models, assets, expected entities, logical groups and naming rules | owned | HAsset | Authoritative expected catalogue and retained history. |
| HAsset SQLite database | owned | HAsset | Persistent application data; exact App data path remains unresolved. |
| Home Assistant device/entity registries, areas and supported group data | consumed | Home Assistant | Read-only observation only; HAsset never writes to Home Assistant. |
| Home Assistant authentication, Ingress and backup/restore platform services | external | Home Assistant | Exact APIs and App integration details remain unresolved. |
| Excel workbooks used for import/export | shared data exchange | User and HAsset | Private source workbooks and instance data are not repository content. |
| Linear workflow and GitHub repository history | external governance/work evidence | Linear and GitHub | Operational state is held in Linear; exact repository states are held in Git/GitHub. |

## Approved architecture location

- Approved architecture location: `01_Architecture/HASSET_ARCHITECTURE.md`
- Architecture state: `proposed`
- Material DDRs: `DDR-08-001`, `DDR-08-002`, `DDR-08-003` (proposed pending governed acceptance)

## Contracts provided

No provider-owned external contract is established by the baseline. Any future public or cross-product interface requires separate governed definition.

## Contracts consumed

No governed external contract is declared by this baseline. The exact Home Assistant APIs and Excel interchange schema remain unresolved and must be established without depending on undocumented internals.

## Product dependencies

| Dependency | Type | Owner | Governed interface/evidence | Required state | Failure boundary |
| --- | --- | --- | --- | --- | --- |
| Home Assistant OS and App platform | platform | Home Assistant | Applicable platform documentation and future implementation evidence | Supports App installation, sidebar Ingress and backup/restore | HAsset remains unavailable or stale; it must not bypass the platform or mutate Home Assistant. |
| One Home Assistant instance | external service/data | User / Home Assistant | Exact supported read-only API route unresolved | Configured and reachable for user-initiated refresh | Retain last good snapshot, mark refresh error/stale, and do not report false missing items. |
| Python runtime | platform/runtime | HAsset App image | Version and build evidence unresolved | Compatible supported runtime | App cannot start; no Home Assistant state is changed. |
| SQLite | data/runtime | HAsset | Database version, path and migration evidence unresolved | Persistent database survives restart/update | Fail safely and preserve recoverable data; detailed recovery route unresolved. |
| Excel workbook format | data exchange | HAsset and user | Import/export schema and original-workbook verification unresolved | Input passes validation and user review | Reject invalid input before commit; retain existing HAsset data. |

## Implementation namespace / naming identity

- Implementation namespace / naming identity: `HAsset`; the Home Assistant App slug, package/module names and internal database path are unresolved.

Home Assistant entity identifiers generated by HAsset follow configurable HAsset rules but remain Home Assistant identifiers owned and applied by Home Assistant. HAsset only proposes and validates expected values; it does not claim the Home Assistant namespaces or write those identifiers.

## Production and evidence route

- Production route: Target deployment is one Home Assistant App installed for one Home Assistant instance and presented through Home Assistant sidebar Ingress. No runtime is currently implemented or deployed.
- Evidence route: Future deployment evidence must bind the App version and Git candidate to the selected Home Assistant environment; the detailed route is unresolved.
- Provenance and freshness requirement: Reconciliation records the last successful user-initiated refresh timestamp and clearly identifies stale/error state. Deployment evidence requirements remain unresolved until the deployment design is completed.
- Secrets and mutable-state boundary: Credentials, instance-specific registry data, private workbooks and mutable App data remain outside Git. Exact App-private storage and backup paths are unresolved.
- Validation evidence route: Linear issue evidence with supporting GitHub and future environment evidence.
- Known limitations: No current runtime/production evidence exists. Home Assistant API selection, App slug, image/build inputs, data paths, target environment, backup mechanics and rollback identity are unresolved.

## Deployable units

| Unit | Deployment type | Authoritative source | Target | Mechanism | Release/update route | Validation route | Rollback/recovery identity |
| --- | --- | --- | --- | --- | --- | --- | --- |
| HAsset Home Assistant App | `haos_app` | Target: `04_Implementation/haos/source/apps/<app>/` | One Home Assistant OS instance | `app_repository` | Custom App repository; exact App slug, source qualification, versioning/build and publication procedure unresolved | Future App configuration/build checks plus exact-candidate and running-version evidence | Prior known-good immutable candidate and App-private-data restore; exact mechanism unresolved |

The deployable source path is a target location only and is not materialised by this documentation change.

## Current and target state summary

| Area | State | Statement | Authority/evidence |
| --- | --- | --- | --- |
| Governance projection | current implemented | Central Governance, Standards, templates and tooling are projected into the repository. | `00_Governance/01_Central/` |
| Product design | proposed | The HAsset target design is proposed for governed human acceptance in `ASTV-377`. | `01_Architecture/HASSET_ARCHITECTURE.md`; `02_Decisions/` |
| Runtime implementation | unresolved | No HAsset application runtime is present. | Repository tree at `ASTV-377` start |
| Home Assistant deployment | unresolved | No App package, deployment environment or deployed candidate is established. | Repository tree and `ASTV-377` |
| Instance/reference data | unresolved | Private workbook mappings and instance-specific registry data require separate verification and must not be committed. | `ASTV-377` |

## Home Assistant App repository deployment

- App package path: Target `04_Implementation/haos/source/apps/<app>/`; App directory name unresolved.
- App slug/identity: Unresolved.
- Repository manifest: Target `repository.yaml` at product root when the App package is implemented; not created by this issue.
- Beta repository source: Target branch-qualified source is `https://github.com/83degrees/HAsset#beta`; use requires a future authorised Beta environment and exact-candidate design.
- Stable repository source: Unresolved.
- Repository visibility model: Currently private. Any public transition requires separate explicit user authority; whether publication is bounded or permanent remains unresolved, and public disclosure cannot be assumed reversible.
- Beta environment association: Unresolved; no environment is authorised by this profile.
- App-private data/configuration boundary: Persistent HAsset database and configuration must be preserved through Home Assistant backup/restore; exact locations and procedure unresolved.
- Deployment runbook: Not yet established; a future runbook must conform to `HOME_ASSISTANT_APP_DEPLOYMENT_RUNBOOK.template.md` and the active Standard.
- Deployment evidence route: Governing Linear issue plus GitHub and target-environment evidence; detailed capture unresolved.
- Prior working candidate / rollback route: Immutable prior known-good candidate plus preserved App data; exact selection and restoration procedure unresolved.

## Unresolved items

- Select and govern the exact read-only Home Assistant API/authentication route and supported registry/group fields.
- Allocate the App slug and implementation/package namespace.
- Define App configuration, database and backup/restore paths.
- Define supported deployment environments, build/image inputs, stable source and deployment evidence.
- Define rollback and database migration/recovery mechanics.
- Verify the Excel import mapping and instance reference values from the original private workbook before implementing import.
- Define a governed Excel interchange schema without committing private workbook or Home Assistant registry data.
