# DDR-08-008 — Use a same-origin document policy for Settings forms

## Status

`Proposed`

## Context

The live Settings request used `Origin: null` with no `Referer`. Home Assistant Core 2026.11.3 applies `Referrer-Policy: no-referrer` to responses. The Fetch algorithm serializes the origin as null for a normal non-CORS form POST under that policy.

## Decision

Declare `same-origin` in the Settings HTML document. Keep the existing authenticated Ingress, synchronizer token, Secure cookie, CSP and server-side origin checks. Continue rejecting a supplied null origin and do not use forwarded authority headers as a substitute for the browser's origin.

## Alternatives and rationale

Allowing null or inferring external authority from forwarding headers would alter the write trust boundary. The document policy lets same-origin browsers emit their normal headers without relaxing the server checks or sharing a referrer cross-origin. A response header alone is unsuitable because Core sets its own response policy.

## Consequences

The policy is scoped to Settings, including confirmation and validation redisplays. Clients that withhold the Secure cookie still cannot write. Validate browser form submission through the proxy chain without retaining session-bearing URLs.

## Source Linear issue

[ASTV-383](https://linear.app/83degrees/issue/ASTV-383/implement-hasset-reference-registers-and-configurable-model-attributes)

## Supersedes

None. This preserves the write boundary in DDR-08-006.
