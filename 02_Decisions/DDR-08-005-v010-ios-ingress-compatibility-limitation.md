# DDR-08-005 — v0.1.0 iOS Ingress compatibility limitation

## Status

`Proposed`

## Decision

For v0.1.0 only, defer support for HAsset Ingress rendering on physical iPhone in the Home Assistant Companion app and Safari. Preserve desktop-browser narrow-viewport validation, the longer-term mobile-usability requirement and all existing Ingress security, runtime identity, persistence, installation and recovery criteria. Keep the physical-device failure recorded as failed and do not claim general iOS support. Use `ASTV-380` as the route to restore the affected iOS support from physical-device evidence.

## Context

The exact installed `0.1.0-beta.3` candidate at `8e8cb8974b414f1142e3111dfc2ec0729307e647` renders through Ingress on Windows 11 Edge and passed emulated iPhone-size WebKit paint and geometry checks, but a physical iPhone can show the panel briefly and then render blank in both Companion and Safari paths. The failure is unresolved, further device diagnosis is deferred, and v0.1.0 foundation acceptance needs an explicit support boundary without changing the installed runtime candidate.

## Alternatives considered

- Keep physical-iPhone Companion and Safari paths in v0.1.0 acceptance. This would leave the foundation blocked on an unresolved client-specific failure and deferred device investigation.
- Apply a speculative repaint or lifecycle workaround. Evidence does not establish the root cause, and an unproven runtime change would require a new WF-01 candidate and physical-device regression evidence.
- Remove mobile usability from the product design. This would turn a version-specific compatibility limitation into a broader product-scope reduction.

## Rationale

The chosen boundary states what has and has not been demonstrated, permits the unchanged foundation candidate to be assessed on its supported client scope, and preserves an evidence-led path to restore iPhone support. It avoids presenting viewport emulation as physical-device proof or weakening unrelated foundation controls.

## Consequences / trade-offs

- v0.1.0 is not supported on the affected physical-iPhone Companion and Safari Ingress paths and must not be represented as generally supporting iOS.
- Supported desktop-browser checks still include narrow-viewport layout, but that evidence does not close `ASTV-380`.
- The historical iPhone result remains failed; restoring support requires physical-device evidence and the applicable governed corrective route.
- The deferral is authorised only for v0.1.0. It does not remove the product’s longer-term mobile-usability requirement or establish support for a later version without evidence.
- The installed `0.1.0-beta.3` source, runtime identity, candidate evidence and recovery position remain unchanged.

## Source Linear issue

[ASTV-381](https://linear.app/83degrees/issue/ASTV-381/define-v010-ios-ingress-compatibility-limitation)

## Supersedes

`Not applicable`.
