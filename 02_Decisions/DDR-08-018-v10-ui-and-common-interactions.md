# DDR-08-018 — HAsset v1.0 UI and common interactions

## Status

`Accepted`

Owner: HAsset

[Owner acceptance, 7 December 2026 at 21:15:07 UTC](https://linear.app/83degrees/issue/ASTV-400/define-hasset-v10-ui-refinement-and-common-interaction-design#comment-77ccb829-cd59-4efd-b187-a2d34a4a26da) covers PR #43 review head `f9298fb9d76b0f8caafb7cd19cc1c81c3a852dca`.

## Decision

Use a single compact application header and shared presentation components across Overview, registers, record detail, editors and reconciliation. Surface current catalogue, Home Assistant scope and reconciliation statistics with the same meaning as their source queries. Keep the expected catalogue, observed metadata and reconciliation evidence distinct. Use dedicated editors, explicit high-impact confirmations and keyboard-operable overlays and selectors.

Retain Flask/Jinja, lightweight native JavaScript and schema 9. Use URL state for current register context, browser-local storage for theme and per-register sort and column visibility, and server-authoritative validation and projections for dynamic fields, identifier previews and eligible options. The [approved v1.0 architecture](../01_Architecture/HASSET_ARCHITECTURE.md#91-approved-v10-interaction-design-astv-400) defines the interaction details and validation.

## Context

The schema 9 baseline extends a shared shell with catalogue, observation, reconciliation and Excel workspaces. It combines a permanent application sidebar with screen-specific filters, forms and actions, and the Overview route renders the shell placeholder. The owner agreed on ten functional UI decisions and the technical direction on 7 December 2026. ASTV-399 records the accepted schema 9 baseline at `d4e8dd4ea3d2ca5912c8d733dd1eef57cb1b9341`.

## Alternatives considered

- Keep the persistent HAsset sidebar and polish each feature independently. This preserves the familiar shell but takes horizontal space from registers and leaves interaction behavior split across screens.
- Use a single-page application or a generic register engine. Both add coordination and abstraction across workflows whose predicates, relationships and write rules differ.
- Store preferences in a server-side profile. This would add durable identity and data management for three display preferences that can use existing browser-local storage.
- Recompute dynamic fields or proposed identifiers in JavaScript. This would duplicate naming, allocation and eligibility logic and could disagree with the server at confirmation.

## Rationale

A compact header leaves more room for dense tables and forms. Shared components make common actions predictable while letting each screen use its own domain rules. Server-rendered pages retain existing authenticated Ingress behavior, navigable URLs and form controls, and targeted internal reads can improve responsiveness without duplicating domain logic.

## Consequences and trade-offs

Display preferences are browser-local, may be unavailable, and do not follow the user across clients. The UI must recover sensible defaults, keep current register context in the URL and leave record data and session values out of local storage. Overlays, deep navigation and dynamic reads need focused keyboard, responsive and HTTPS Ingress testing. The candidate retains schema 9, existing audit and recovery boundaries and manual, read-only Home Assistant observation. Physical iPhone compatibility remains separately tracked in ASTV-380.

## Source Linear issue

[ASTV-400](https://linear.app/83degrees/issue/ASTV-400/define-hasset-v10-ui-refinement-and-common-interaction-design)

## Supersedes

No complete DDR is superseded. For v1.0, this decision replaces the v0.1.0 placeholder layout and the v0.7.0 in-App navigation arrangement formerly specified in architecture §9 for the v1.0 target. The accepted decisions on Home Assistant sidebar Ingress, historical client-support exceptions, catalogue, observation, reconciliation and Excel contracts retain their scope.
