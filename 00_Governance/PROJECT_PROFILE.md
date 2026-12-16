# PROJECT_PROFILE: HAsset

The product baseline and v0.1.0 foundation are approved targets. ASTV-395 accepted the schema 7 discovery and association baseline. Linear and approved production evidence remain authoritative for the exact runtime state. [Approved v0.8.0 reconciliation target](../01_Architecture/HASSET_ARCHITECTURE.md#72-approved-v080-reconciliation-astv-396) defines current findings and acceptances.

## Product identity

- Product name: `HAsset`
- Repository: `83degrees/HAsset`
- DDR origin code: `08`

## Linear work routing

- Default Linear team: `ASTV`

## Purpose

HAsset helps Home Assistant users maintain an expected catalogue of physical assets and compare it with read-only observations from one Home Assistant instance.

## Scope

- In scope — catalogue and reference registers, naming rules, read-only discovery and reconciliation, audit history, validated Excel interchange, and a desktop-first interface through Home Assistant sidebar Ingress. Mobile usability remains a product target; version-specific client support is defined by the approved architecture.
- Out of scope — Home Assistant writes, live readings and state history, automatic adoption of observed values, multi-instance deployments, external hosting, an external database, and a product-specific external login.
- Foundation scope — the v0.1.0 App shell and persistent database initialisation. Catalogue and registry features are later product work. [Foundation architecture](../01_Architecture/HASSET_ARCHITECTURE.md#11-foundation-deployment-architecture-and-security-boundary)

## Ownership and boundaries

| Boundary | Relationship | Owner |
| --- | --- | --- |
| Expected catalogue, naming rules, read-only observations, exclusions, and audit history | Owned | HAsset |
| HAsset App runtime and App-private SQLite data | Owned | HAsset |
| Device and entity registries, areas, and supported group data | Consumed, strictly read-only | Home Assistant |
| Authentication, Ingress, and backup/restore platform services | External | Home Assistant |
| Excel import/export workbooks | Shared data exchange | User and HAsset |

## Approved architecture location

[HAsset architecture](../01_Architecture/HASSET_ARCHITECTURE.md) defines the approved product and foundation targets and links to the decision records.

## Contracts provided

- [Catalogue Excel v2](../03_Contracts/HASSET_CATALOGUE_EXCEL_V2.md) defines editable catalogue exchange.
- [Analysis Excel v2](../03_Contracts/HASSET_ANALYSIS_EXCEL_V2.md) defines independent read-only reporting.
- [Catalogue v1 conversion](../03_Contracts/HASSET_CATALOGUE_V1_CONVERSION.md) defines the reviewed dry-run route into the v2 format.

## Contracts consumed

For the v0.7 discovery candidate, HAsset consumes the [approved Home Assistant Core read surface](../01_Architecture/HASSET_ARCHITECTURE.md#115-approved-discovery-api-boundary) through the Supervisor proxy.

## Product dependencies

- Home Assistant OS and Supervisor for App delivery, Ingress, and backup/restore. Discovery reads one Home Assistant instance. The approved reconciliation target uses the last successful observation from that instance.
- Python and SQLite within the App. The [architecture](../01_Architecture/HASSET_ARCHITECTURE.md#11-foundation-deployment-architecture-and-security-boundary) defines runtime and platform compatibility.
- Excel workbook format for catalogue exchange and analysis reporting.

## Implementation namespace / naming identity

HAsset owns App slug and Python package `hasset`. Supervisor qualifies the installed App identity by repository source. Home Assistant owns the entity identifier namespace. HAsset proposes expected identifiers for reconciliation.

## Production and evidence route

- Production route — one HAsset App on one Home Assistant OS instance, accessed through sidebar Ingress.
- Evidence route — governing Linear issue with linked GitHub candidate and build evidence, plus dated, sanitised observations from the authorised target. The [runbook](../08_Deployment/HASSET_APP_DEPLOYMENT_RUNBOOK.md) defines evidence capture.
- Keep credentials, private workbooks, instance data, backups, and sensitive operational evidence in authorised private storage.

## Deployable units

| Unit | Deployment type | Authoritative source | Target | Mechanism | Release/update route | Validation route | Rollback/recovery identity |
| --- | --- | --- | --- | --- | --- | --- | --- |
| HAsset Home Assistant App (target) | `haos_app` | `04_Implementation/haos/source/apps/hasset/` | One HAOS instance per deployment | `app_repository` | [App repository channels](#home-assistant-app-repository-deployment) | Governing Linear issue and deployment runbook | Prior known-good App candidate and matching HAsset-only backup |

## Home Assistant App repository deployment

- Package and manifest — App slug `hasset` in the source path above, with `repository.yaml` at the repository root.
- Beta source — `https://github.com/83degrees/HAsset#beta`. Designated initial Beta environment is `ha-starburst`.
- Stable source — `https://github.com/83degrees/HAsset#main`. Stable environment selection is pending.
- Visibility — private during initial development, then permanently public after the initial publication review passes and the user gives separate explicit approval. Beta deployment, stable release and stable deployment have separate approval gates.
- App-private data — database at `/data/hasset/hasset.sqlite3` and Supervisor options at `/data/options.json`. Preserve both through updates and HAsset-only cold backup/restore.
- Deployment runbook — [HAsset App deployment runbook](../08_Deployment/HASSET_APP_DEPLOYMENT_RUNBOOK.md) governs publication checks, deployment and recovery. Record evidence on the governing Linear issue. Identify the prior working candidate and matching backup under the same Supervisor App identity.
