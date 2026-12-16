# DDR-08-020 — Hue and ZHA Group observation and reported Entity membership

## Status

`Superseded`

Superseded in the scope below by [DDR-08-022](DDR-08-022-two-way-reconciliation-and-joint-association.md) under [ASTV-416](https://linear.app/83degrees/issue/ASTV-416/formalise-hasset-v20-multi-integration-and-reconciliation-architecture).

For v2.0, this retires Group friendly-name comparison only. The approved Hue and ZHA producer/read and membership evidence rules, along with observed name provenance for display, carry forward.

Owner product: HAsset.

[Owner acceptance, 9 December 2026 at 12:35:16 UTC](https://linear.app/83degrees/issue/ASTV-410/define-hasset-hue-and-zha-group-observation-and-reconciliation#comment-a2a5787e-ffaa-4b20-b582-592267456761) at [PR #54 head `3efad63c96604ab3196062aa3262ca837b3ef3ec`](https://github.com/83degrees/HAsset/commit/3efad63c96604ab3196062aa3262ca837b3ef3ec), based on `main` at `924a04945a59000023ae1fe3850038ee7aa07373`.

## Decision

Extend the existing manual Home Assistant observation to Hue v2 Rooms and Zones and ZHA light, switch and fan Groups through explicit, registry-first producer rules. Use the existing bounded state GET for eligible Groups where membership or Group name requires it. Preserve native Group coverage and semantics. Use registry assigned name, registry original name, then verified state friendly name for Group reconciliation and retain the selected source.

Compare Hue and ZHA membership within the resolved Entity list published by Home Assistant. A valid list can support matches and differences within that scope, including comparison against an explicit empty list. Missing, invalid or contradictory evidence yields incomplete coverage. Keep the producer and evidence source distinct from native Direct evidence. Use current typed associations for identity and show the comparison scope in findings. The [approved architecture](../01_Architecture/HASSET_ARCHITECTURE.md#633-approved-hue-and-zha-group-observation-astv-410) defines eligibility, fields, consistency, findings and validation.

## Context

[DDR-08-014](DDR-08-014-home-assistant-observation-and-association.md) records the original native Group read boundary. [DDR-08-015](DDR-08-015-home-assistant-registry-continuity.md) preserves observation identity, atomic refresh and continuity. [DDR-08-016](DDR-08-016-current-reconciliation-findings-and-acceptances.md) establishes typed membership reconciliation and current-only acceptances. The v1.1.0 evidence retained on ASTV-410 shows that the selected integrations publish candidate Group names and resolved member IDs. Candidate evidence by itself establishes neither eligibility for the bounded reads nor comparison outcomes.

The owner approved integration-specific coverage, registry-first acquisition and Group name precedence on 9 December 2026. The owner then approved the HA-reported resolved Entity comparison scope and the design-only review handoff at 12:13:58 UTC. [Owner decision](https://linear.app/83degrees/issue/ASTV-410/define-hasset-hue-and-zha-group-observation-and-reconciliation#comment-0d2dd8d9-1e5c-4bf7-8acc-f117e0cf85b9).

## Alternatives considered

- Broader state reads, a Hue bridge query or ZHA endpoint inventory. These would expand the read surface and introduce a different topology contract.
- Treat published lists as verified physical topology or use expanded results as direct edges. Both would overstate evidence, especially for omitted members or nested Groups.
- Make every Hue and ZHA membership outcome incomplete. This would discard a comparable HA Entity projection and was declined in the owner decision.
- Derive Group names from linked Device names or identifiers. This would substitute a different value for the name Core actually exposes and could hide an expected-name difference.

## Rationale

Hue maps light resources through the entity registry and skips unmapped resources. ZHA selects associated entities for the Group entity's platform before resolving registry IDs. Core exposes the ZHA result in registry capabilities and state, so the registry path avoids state reads when it supplies valid membership and registry names suffice. Stability across two passes confirms agreement within the supported projection. Distinct comparison scope and provenance let the user interpret differences without assuming physical topology. [Hue projection](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/hue/v2/group.py#L128-L148) · [Hue registry resolution](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/hue/v2/group.py#L330-L356) · [ZHA platform filtering](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/components/zha/entity.py#L48-L60) · [Core registry resolution and omission](https://github.com/home-assistant/core/blob/2026.11.3/homeassistant/helpers/group.py#L68-L98).

## Consequences

The existing privileged Supervisor credential and fixed proxy remain the security boundary. The client projects a few more fields from existing responses and can transiently receive state responses for more explicitly eligible Groups. Persist only the selected Group metadata and provenance. Preserve catalogue values, associations, historical evidence and native acceptance semantics. Older captures acquire new coverage only after a successful refresh. The design may expose advisories or membership discrepancies and may leave incomplete findings where evidence or associations are unresolved.

## Source Linear issue

[ASTV-410](https://linear.app/83degrees/issue/ASTV-410/define-hasset-hue-and-zha-group-observation-and-reconciliation)

## Supersedes

None. This extends the observation and comparison scope of the earlier decisions for the named producers and preserves their wider identity, refresh and acceptance rules.
