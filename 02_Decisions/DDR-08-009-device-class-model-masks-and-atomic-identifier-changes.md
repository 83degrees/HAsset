# DDR-08-009 — Device-class model masks and atomic identifier changes

## Status

`Accepted`

## Decision

Each device class owns one structured, versioned model-identifier mask. Every mask contains the device-class code, manufacturer code and manual model number exactly once, may include selected identifying attributes, and controls component order, empty-or-underscore separators and type-specific formatting. Masks have no global default, inheritance or per-model override. Model identifiers are generated deterministically and must be globally unique.

Persist models and their typed attribute values relationally with immutable UUID identities, restrictive references and aggregate revisions. Preserve schema 2's signed SQLite-int64 manufacturer/model-number domain. Store exact decimal values as bounded canonical text and render negative model numbers and decimal identity components with lowercase alphanumeric `n`/`d` markers rather than rounding or binary floating point. Padding applies to magnitude and never truncates. Preserve current identity on the model and append every replaced identifier to model history.

Any command that could change existing model identifiers must first present a complete impact preview. Confirmation re-runs the command and its dependency reads inside one immediate transaction and commits only when the recalculated result exactly matches the confirmed preview. Because SQLite uniqueness is immediate, a validated permutation first moves only the changing rows through a reserved transaction-local rekey namespace, then assigns final identifiers, records only original identifiers in history and asserts that no rekey value remains. Readers continue to see the old committed snapshot and any failure rolls back the whole operation. Identifier history, all affected models, their mask or reference change, and revisions commit atomically; otherwise no mutation occurs.

Apply the accepted same-origin document policy to every write-capable Models document, dynamic validation redisplay, impact preview and confirmation screen before assets load. This extends DDR-08-008's Settings protection while retaining authenticated Ingress, Secure session cookie, synchronizer CSRF token and server-side origin/referrer checks.

## Context

DDR-08-001 establishes configurable model masks, stable internal identity and preview-before-commit identifier changes. DDR-08-006 establishes device-class attribute definitions, immutable choice identities, manufacturer number ranges and transactionally safe reference registers but deliberately leaves Models and values to a later increment. ASTV-385 records the owner decisions needed to make those boundaries executable without hardcoding the illustrative lighting convention or inventing deployment data.

Model identity can change because of edits to a model, its identifying values, a device-class mask, reference codes, numeric bounds, choice codes or manufacturer range. A preflight query alone cannot protect a confirmation from concurrent edits. SQLite checks unique values row by row even for a single multi-row update, so a direct swap or longer cycle fails despite a valid final mapping. The representation also needs exact signed-number semantics and an identifier-safe encoding without treating display labels or binary floating-point output as identity. Models introduces new write-capable documents that must preserve the browser-origin behavior already accepted for Settings.

## Alternatives considered

- Free-form masks or executable expressions offer broad flexibility but make validation, dependency analysis, migration and safe administration materially harder. Structured ordered components cover the accepted requirement with a closed evaluator.
- A global mask, inherited defaults or per-model overrides reduce initial configuration but blur device-class ownership and make impact scope less predictable. One complete mask per class keeps evaluation and dependencies explicit.
- JSON model values reduce table count but move type, choice and ownership integrity out of the relational boundary. Typed relational values preserve stable references and race-safe constraints.
- Binary floating point is convenient in Python and SQLite but can round identity inputs or emit unstable strings. Canonical bounded decimal text preserves the supplied value and gives deterministic comparison and rendering.
- Restricting model numbers to nonnegative values would simplify rendering but would silently narrow the accepted schema 2 manufacturer-range domain. Lossless signed-int64 rendering preserves existing data and uses the same negative marker as other numeric components.
- Direct final-identifier updates are simple but fail on swaps and cycles because SQLite unique constraints are immediate. Dropping uniqueness, disabling constraints or committing in stages would weaken integrity. Transaction-local reserved rekey values preserve the unique constraint and remain invisible outside the single atomic transaction.
- Persisted preview rows could survive process restarts but introduce cleanup, recovery and stale-draft state. A short-lived signed confirmation artifact plus mandatory transactional recalculation makes restarts fail closed without adding domain tables.
- Updating affected identifiers incrementally would reduce transaction size but could expose mixed rule states and partial history. The expected manual catalogue volume favours one atomic SQLite writer transaction.

## Rationale

The design makes device-class configuration the single source of model-identifier composition while preserving immutable model identity behind changeable technical identifiers. Closed component and value representations allow accessible forms, deterministic tests and explicit validation. Recalculation under the write lock closes the time-of-check/time-of-use gap, and global uniqueness plus atomic history prevents silent or partial collision handling. The schema remains limited to the Models increment and leaves future Assets and expected entities to extend the same impact planner through their own governed designs.

## Consequences / trade-offs

- A device class cannot own models until it has a complete valid mask. There is intentionally no automatic default mask.
- Mask and reference edits can touch many models and hold SQLite's single-writer lock while recalculating them. Catalogue scale and manual administration make that acceptable; the implementation must report the affected count before confirmation.
- Identifier text is deterministic but numeric mask rendering uses product-specific `n` and `d` markers. Users see the rendered result in the preview before committing it.
- Negative model numbers remain valid when allowed by the owning manufacturer range. Padding applies after the `n` marker to the absolute magnitude, including the int64 minimum without overflow.
- Identifying text is narrower than descriptive text, and numbers have an 18-significant-digit, 6-fractional-digit limit. Broader formatting or validation capabilities require a later accepted design rather than an executable expression escape hatch.
- Confirmation expires or becomes stale when the process, session, submitted command, relevant revision, dependency set or recalculated result changes. The user must review a refreshed preview.
- Rekey staging expands the implementation and test surface. The reserved namespace is forbidden for final mask output, never rendered or recorded in history, and must be absent before commit.
- Every Models write page must carry the same-origin document policy before assets. Browser coverage must include CRUD and identifier confirmation through the two-hop Core-policy fixture on supported HTTPS clients plus safe HTTP rejection when the Secure cookie is withheld.
- This decision does not implement Assets, expected entities, Home Assistant writes, runtime deployment, a stable release or seed real manufacturer/model data.

## Source Linear issue

[ASTV-385](https://linear.app/83degrees/issue/ASTV-385/define-hasset-models-register-and-model-attribute-values)

## Supersedes

`Not applicable`. This elaborates DDR-08-001 and DDR-08-006 without replacing their identity or reference-register decisions.
