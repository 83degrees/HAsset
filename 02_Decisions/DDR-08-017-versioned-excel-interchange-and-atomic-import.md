# DDR-08-017 — Versioned Excel interchange and atomic import

## Status

`Superseded`

Superseded in the scope below by [DDR-08-023](DDR-08-023-overhaul-migration-and-versioned-interchange.md) under [ASTV-416](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture).

For v2.0, this replaces the catalogue shape and workbook format scope. Separate profiles, typed UUIDs, atomic validation and receipts carry forward.

[Owner acceptance, 7 December 2026](https://linear.app/83degrees/issue/ASTV-398/define-hasset-excel-interchange-migration-mapping-and-atomic-import#comment-2b6b3d7d-c27a-4c3e-96f9-01fca80386b0) covers PR #40 head `b79b514a6425f7469487efc947c8443d7bf24cfe`.

## Decision

Use one independently versioned, relational Catalogue workbook for editable exchange and a separate Analysis workbook for a consistent snapshot of expected and observed data, associations and current reconciliation. HAsset validates and previews the final proposed catalogue before applying the confirmed change set and its existing audit and acceptance effects in one SQLite write transaction.

Use immutable, typed HAsset UUIDs for existing-record updates, readable business identifiers for existing references and optional typed workbook-local references for new records. HAsset allocates permanent identities. Explicit eligible Asset sequences are claimed exactly. Automatic allocation is deterministic and uses the existing permanent ledger. The import exposes explicit catalogue and relationship commands, preserves omitted data and applies the existing naming, lifecycle, ownership and impact controls.

Preserve the complete current configurable catalogue shape, including choices, class masks and Asset sequence formats. Migrate the private source through the standard workbook using a reviewed structural mapping. Store committed import receipts with the HAsset database. Keep the uploaded workbook and transient preview outside persistence and recovery.

[Architecture §8](../01_Architecture/HASSET_ARCHITECTURE.md#8-import-export-and-audit) specifies the format, write path, security boundary, mapping and verification.

## Context

The 0.8.0-beta.1 schema 8 baseline has permanent catalogue identities, class-owned naming rules, generated and typed Expected Entities, explicit Group memberships and current-only reconciliation acceptance. Bulk maintenance must produce the same integrity, history and consequences as the corresponding governed HAsset commands. Spreadsheet row order and computed private legacy columns provide neither catalogue identity nor authority to mutate it.

The owner agreed eight functional, six technical and two supplemental decisions in ASTV-398 on 7 December 2026. The original workbook was assessed privately. The assessment supports structural mapping while leaving individual source values and unresolved catalogue preparation for separately authorised migration work.

## Alternatives considered

- Supporting the private workbook as a standing format would couple HAsset to its historical formulas, matrix layout and unrelated extracts. A standard workbook gives migration and future interchange the same validation boundary.
- Using readable identifiers as update keys would make renames and generated namespace transitions ambiguous. UUID matching keeps update identity stable, and typed references keep workbook authoring comprehensible.
- Applying rows individually would expose partial effects, make allocation depend on presentation order and miss failures that appear only across relationships. Final-state planning and lock-time revalidation allow one user-confirmed, auditable commit.
- Combining editable catalogue and reporting data in one workbook would mix expected and observed authority. Separate purposes keep analysis exports out of the import path.

## Rationale

The approved scope needs a portable, inspectable editing format that extends the existing domain rather than creating a second catalogue authority. A single commit preserves identity, reservations, dependency integrity and reconciliation acceptance consistently across concurrent requests. The permanent ledger allows known eligible sequences to be preserved while keeping automatic allocation race-safe. Transient staging and a compact receipt preserve accountability with limited private data retention.

## Consequences / trade-offs

- Workbook authoring requires explicit operations and typed references. Cross-instance migration creates new UUIDs and requires review of missing source data and incompatible historical identifiers.
- A stale preview must be regenerated. Errors roll back the whole batch, including history, reservations and receipt. Domain and SQLite constraints govern every commit.
- The schema 9 receipt is additive. Backup and recovery continue to preserve the HAsset database, including its history. Staged work is lost on expiry or restart.
- Analytical output represents current findings and available observation evidence under one captured database snapshot. Home Assistant retains authority over observed records and HAsset makes no Home Assistant writes.

## Source Linear issue

[`ASTV-398`](https://linear.app/83degrees/issue/ASTV-398/define-hasset-excel-interchange-migration-mapping-and-atomic-import)

## Supersedes

`Not applicable`
