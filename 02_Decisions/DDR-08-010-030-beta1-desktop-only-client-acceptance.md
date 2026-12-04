# DDR-08-010 — 0.3.0-beta.1 desktop-only client acceptance

## Status

`Accepted`

## Decision

For only the exact 0.3.0-beta.1 candidate integrated at Beta SHA `c8536e326a48596cc3276ad2106924c24d69b1a1`, bound client acceptance to the recorded supported desktop HTTPS Ingress test scope without changing the runtime candidate. Preserve the reproduced physical-iPhone Home Assistant Companion portrait flash-then-blank result as failed. Do not claim physical-iPhone Companion support, physical-iPhone Safari support, general iPhone support or general iOS support for this candidate; physical-iPhone Safari was not tested on it. Preserve mobile usability as a product requirement and keep `ASTV-380` unresolved as the evidence-led diagnosis and correction route.

The owner made this bounded acceptance decision at 21:22 UTC on 4 December 2026. The exception expires with this exact candidate: it does not transfer to a later Beta candidate, stable release or other runtime state. Any later client-support claim requires evidence for that exact state, and resolution of the underlying physical-iPhone failure remains dependent on `ASTV-380`.

## Context

The unchanged 0.3.0-beta.1 runtime from `ASTV-386` passed the recorded supported desktop HTTPS Ingress acceptance scope. A physical-iPhone Home Assistant Companion portrait check reproduced the existing behaviour in which the panel flashes and then renders blank. Physical-iPhone Safari was not tested on this candidate. The evidence does not establish a root cause, and neither narrow-viewport desktop evidence nor the desktop HTTPS result proves physical-device support.

[DDR-08-005](DDR-08-005-v010-ios-ingress-compatibility-limitation.md) preserves the earlier v0.1.0-only limitation. This decision does not rewrite or supersede that historical decision; it records a separately bounded exception for the exact 0.3.0-beta.1 candidate.

## Alternatives considered

- Hold acceptance until the physical-iPhone failure is diagnosed and corrected through `ASTV-380`. This would keep the unchanged candidate from progressing despite the accepted desktop result, while the owner had not authorised additional runtime work in `ASTV-386`.
- Accept the unchanged candidate only within the demonstrated desktop HTTPS Ingress scope. This preserves the failed physical-device observation, avoids an unsupported mobile claim and leaves diagnosis and correction on `ASTV-380`.

## Rationale

The bounded desktop-only acceptance states exactly what the candidate demonstrated without treating desktop viewport behaviour as physical-device evidence or inventing a mobile root cause. It preserves the unchanged runtime identity and the prior accepted architecture while making the candidate-specific support boundary explicit. Keeping `ASTV-380` open prevents the exception from silently weakening the product’s mobile-usability requirement.

## Consequences / trade-offs

- The exact 0.3.0-beta.1 candidate may be assessed only against its recorded supported desktop HTTPS Ingress scope.
- The physical-iPhone Companion portrait result remains failed, and physical-iPhone Safari remains untested for this candidate.
- The decision neither diagnoses the failure nor authorises speculative runtime correction.
- The exception cannot be reused for a later candidate or stable release. Later support claims require state-specific evidence.
- Mobile usability remains required, and `ASTV-380` remains the unresolved dependency for evidence-led physical-iPhone diagnosis and correction.
- The accepted decisions in DDR-08-005 and DDR-08-009 remain unchanged.

## Source Linear issue

[ASTV-387](https://linear.app/83degrees/issue/ASTV-387/document-hasset-030-beta1-compatibility-limitation-and-post-restore), a documentation-only sub-issue of [ASTV-386](https://linear.app/83degrees/issue/ASTV-386/implement-hasset-models-register-and-device-class-model-masks). The unresolved client dependency is [ASTV-380](https://linear.app/83degrees/issue/ASTV-380/hasset-ios-ingress-panel-flashes-then-renders-blank).

## Supersedes

`Not applicable`.
