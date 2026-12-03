# PROJECT_PROFILE: HAsset

## Document status

- Governance state: `approved target`
- Last approved through Linear: `ASTV-377`
- Proposed foundation design under review: `ASTV-378`

This profile describes the approved target product and the proposed v0.1.0 foundation. The repository contains governance and design documentation. HAsset has no implemented or deployed runtime.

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
| HAsset SQLite database | owned | HAsset | Foundation data is stored at `/data/hasset/hasset.sqlite3` on the Supervisor-managed App-private mount. |
| Home Assistant device/entity registries, areas and supported group data | consumed | Home Assistant | Read-only observation only; HAsset never writes to Home Assistant. |
| Home Assistant authentication, Ingress and backup/restore platform services | external | Home Assistant | Foundation uses Home Assistant Ingress and HAsset-only cold backup/restore. Registry API selection is deferred to the read-only adapter work. |
| Excel workbooks used for import/export | shared data exchange | User and HAsset | Private source workbooks and instance data are not repository content. |
| Linear workflow and GitHub repository history | external governance/work evidence | Linear and GitHub | Operational state is held in Linear; exact repository states are held in Git/GitHub. |

## Approved architecture location

- Approved architecture location: `01_Architecture/HASSET_ARCHITECTURE.md`
- Architecture state: `approved target`
- Material DDRs: `DDR-08-001`, `DDR-08-002`, `DDR-08-003`
- Proposed foundation decision: [`DDR-08-004`](../02_Decisions/DDR-08-004-foundation-deployment-and-recovery.md)

## Contracts provided

No provider-owned external contract is established by the baseline. Any future public or cross-product interface requires separate governed definition.

## Contracts consumed

No governed external contract is declared by this baseline. The exact Home Assistant APIs and Excel interchange schema remain unresolved and must be established without depending on undocumented internals.

## Product dependencies

| Dependency | Type | Owner | Governed interface/evidence | Required state | Failure boundary |
| --- | --- | --- | --- | --- | --- |
| Home Assistant OS and App platform | platform | Home Assistant | Applicable platform documentation and future implementation evidence | Supports local App builds, authenticated sidebar Ingress and App-only cold backup/restore | HAsset remains unavailable or stale; it must not bypass the platform or mutate Home Assistant. |
| One Home Assistant instance | external service/data | User / Home Assistant | Exact supported read-only API route unresolved | Configured and reachable for user-initiated refresh | Retain last good snapshot, mark refresh error/stale, and do not report false missing items. |
| Python runtime | platform/runtime | HAsset App image | Python 3.13 slim Trixie image, pinned by digest in ASTV-379 | Flask 3.1, Jinja 3.1 and Gunicorn with a hash-locked dependency set for `amd64` and `aarch64` | App cannot start; no Home Assistant state is changed. |
| SQLite | data/runtime | HAsset | Python `sqlite3`, App-private `/data/hasset/hasset.sqlite3`, schema 1 | Persistent database survives restart/update | Stop startup on incompatible schema, corruption or failed migration and preserve data for App-only restore. |
| Excel workbook format | data exchange | HAsset and user | Import/export schema and original-workbook verification unresolved | Input passes validation and user review | Reject invalid input before commit; retain existing HAsset data. |

## Implementation namespace / naming identity

- Display name and sidebar title: `HAsset`. Sidebar icon: `mdi:devices`.
- Home Assistant App slug and Python package: `hasset`. Supervisor qualifies the installed slug with the repository ID. The database is `/data/hasset/hasset.sqlite3`.

Home Assistant entity identifiers generated by HAsset follow configurable HAsset rules but remain Home Assistant identifiers owned and applied by Home Assistant. HAsset only proposes and validates expected values; it does not claim the Home Assistant namespaces or write those identifiers.

## Production and evidence route

- Production route: Target deployment is one Home Assistant App installed for one Home Assistant instance and presented through Home Assistant sidebar Ingress. No runtime is currently implemented or deployed.
- Evidence route: Governing Linear issue, linked GitHub candidate and build results, and dated, scrubbed observations from the authorised target. Bind target, source/branch, full SHA, App slug/version, build inputs and running identity through the architecture and runbook.
- Provenance and freshness requirement: Reconciliation records the last successful user-initiated refresh timestamp and clearly identifies stale/error state. Deployment evidence includes the observation time and exact running candidate identity.
- Secrets and mutable-state boundary: Credentials, instance-specific registry data, private workbooks, backups and sensitive operational evidence remain outside Git and associated public PRs, logs, artefacts and releases. Supervisor keeps App-private state and options under `/data` and includes them in the HAsset-only cold backup.
- Validation evidence route: Linear issue evidence with supporting GitHub and future environment evidence.
- Known limitations: Platform documentation supports the design. Candidate-specific build, Ingress and recovery evidence awaits implementation and separately authorised Beta. Record exact base and dependency pins, observed HAOS/Supervisor versions, candidate identities and backup identifiers in the implementation/deployment evidence.

## Deployable units

| Unit | Deployment type | Authoritative source | Target | Mechanism | Release/update route | Validation route | Rollback/recovery identity |
| --- | --- | --- | --- | --- | --- | --- | --- |
| HAsset Home Assistant App | `haos_app` | `04_Implementation/haos/source/apps/hasset/` | One HAOS instance per deployment. Initial Beta: `ha-starburst`. | `app_repository` | `#beta` and `#main` custom repository sources with distinct Supervisor identities, local Supervisor builds and exact candidate versions | Validate the manifest, both architecture builds, running identity, Ingress, and persistence/recovery | Restore the recorded known-good App and its matching HAsset-only backup using the same repository identity |

The deployable source path is a target location only and is not materialised by this documentation change.

## Current and target state summary

| Area | State | Statement | Authority/evidence |
| --- | --- | --- | --- |
| Governance projection | current implemented | Central Governance, Standards, templates and tooling are projected into the repository. | `00_Governance/01_Central/` |
| Product design | approved target | The HAsset target design was accepted through `ASTV-377`; it is not yet implemented runtime state. | `01_Architecture/HASSET_ARCHITECTURE.md`; `02_Decisions/` |
| Runtime implementation | unresolved | No HAsset application runtime is present. | Repository tree at `ASTV-377` start |
| Foundation design | proposed target | v0.1.0 deployable shell, persistent schema initialisation and operational controls. | `ASTV-378` |
| Home Assistant deployment | unresolved | Initial Beta is designated as `ha-starburst`. No App package has been installed and no running candidate has been verified. | `ASTV-378` and planned `ASTV-379` evidence |
| Instance/reference data | unresolved | Private workbook mappings and instance-specific registry data require separate verification and must not be committed. | `ASTV-377` |

## Home Assistant App repository deployment

- App package path: `04_Implementation/haos/source/apps/hasset/`. Implementation will add the thin root `repository.yaml` and one App manifest.
- Beta source: `https://github.com/83degrees/HAsset#beta`, associated with `ha-starburst`. Establish and verify persistent `beta` before ASTV-379 enters Ready.
- Stable source: `https://github.com/83degrees/HAsset#main` following separate stable release authority. The stable target environment will be selected before stable deployment. A channel change alters the Supervisor App/storage identity and requires separately planned migration.
- Visibility: Currently private during initial development. Proposed delivery uses permanent public visibility following a one-time publication review and separate explicit user authority. Review the complete tree and reachable history, other content that becomes public, secrets and private data, dependencies and licensing. Verify and record public visibility and anonymous access. Public copies may persist.
- App-private data: `/data/hasset/hasset.sqlite3`; Supervisor options at `/data/options.json`. Preserve both in the HAsset-only cold backup. v0.1.0 needs no secrets, HA configuration mount or Core/Supervisor API permission.
- Runbook: [HAsset App deployment runbook](../08_Deployment/HASSET_APP_DEPLOYMENT_RUNBOOK.md).
- Candidate/evidence: Record the full Git SHA, exact source and branch, manifest version, App slug, build inputs, running input digest, target environment and results in the governing issue. Link the initial publication decision and verification. Record anonymous access to the exact branch and required inputs for each deployment. Validate restart, update, restore and rollback against that identity.
- Recovery: Preserve the exact source and Supervisor App association. Retain the prior working SHA, version, build input digest and matching backup. On first install record that there is no prior HAsset candidate and use the runbook’s first-install recovery path.

## Foundation and later work

- ASTV-379 selects the locked patch versions and base image digest, verifies supported builds, records target versions and tests Ingress and HAsset-only recovery. Initial publication approval and exact-candidate Beta deployment authority are separate. Stable release and deployment follow their applicable gates.
- The stable target environment and its release/deployment authority are deferred to stable planning.
- The read-only Home Assistant API/authentication and registry/group fields, private workbook mapping, domain schemas and governed Excel interchange are later product work. The foundation connects to no registry and imports no instance data.
