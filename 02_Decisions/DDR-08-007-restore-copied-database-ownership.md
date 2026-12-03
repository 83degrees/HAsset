# DDR-08-007 — Normalize copied SQLite metadata at App startup

## Status

`Proposed`

## Context

Supervisor's App restore copies the extracted App data. POSIX copy operations can lose file ownership while preserving the permission mode. A readable schema 1 database owned by root can pass a read and fail at migration. A private copy can fail even earlier. Keep the App-only recovery boundary of DDR-08-004 and the transactional schema migration of DDR-08-006.

## Decision

Allow the existing privileged App launcher to normalize ownership and private modes on the App-private database directory, its exact SQLite database file and its rollback journal. Anchor lookups to directory descriptors, accept only root or App ownership metadata and require existing SQLite entries to be singly linked regular files. Refuse a read-only mount, WAL sidecars, an orphaned rollback journal and unsafe entries. Retain journal content and let SQLite recover it after the launcher switches to UID/GID 10001. The launcher performs no SQLite operations.

## Alternatives and rationale

An unprivileged chmod cannot repair a root-owned restore. Recursive ownership changes would touch unrelated files and Supervisor options. Running SQLite as root would change the application security boundary. The narrowly scoped metadata repair allows the existing unprivileged application to use its restored data without recreating the database or changing the backup mechanism.

## Consequences

The native regression must recreate the Supervisor copy behavior and verify writable schema 2 after restoring populated data. Live recovery evidence includes a controlled Settings write where the restored schema supports it. Unsafe storage requires operator review of the App-only recovery set.

## Source Linear issue

[ASTV-383](https://linear.app/83degrees/issue/ASTV-383/implement-hasset-reference-registers-and-configurable-model-attributes)

## Supersedes

None. This adds restore metadata handling to the existing deployment and migration design.
