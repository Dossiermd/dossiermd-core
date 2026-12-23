---
title: "ADR-0046: Sessions are server-side records"
sidebar_label: "0046: Server-side sessions"
sidebar_position: 46
sidebar_custom_props:
  area: "Accounts and access"
description: Why sign-in sessions are records on the server that can be checked and revoked, not only signed tokens.
---

# ADR-0046: Sessions are server-side records

- **Status:** Accepted (the `prepare` mode is gone since [ADR-0083](/adr/0083-server-side-sessions-only))
- **Date:** 2026-10-19
- **Deciders:** Project maintainers

## Context

DossierMD started with stateless JSON Web Tokens: a 15-minute access token and a 30-day refresh
token, both signed with `DM_JWT_SECRET`. The server kept no session record; the device
registry recorded devices, not sign-ins. Two levers ended access. Bumping the account's
`token_version`, which every token carries, invalidated every token minted before the bump. A
token bound to a device (the device registry's `did` claim) stopped working once that device
row was revoked.

That model has weaknesses for an account that guards medical records:

- No theft detection. A stolen refresh token kept working alongside the real one, and nothing
  could tell the two apart.
- No absolute limit. Each refresh issued a fresh 30-day refresh token, so a sign-in could be
  renewed indefinitely.
- Revocation was coarse. It worked per device or per account, never per sign-in, and there was
  no record of a sign-in to inspect or end.

## Options considered

### Keep stateless tokens, add a denylist

Record revoked token ids in Redis. Revocation becomes targeted, but reuse is still invisible,
the denylist has to outlive every token it lists, and a Redis loss un-revokes everything.

### Shorter refresh lifetimes

Fewer days for a stolen token to work, at the cost of signing people out more often. It
detects nothing.

### Server-side sessions with rotating refresh credentials

Each sign-in creates a session row. The refresh credential is opaque, stored only as a hash,
and replaced on every use. Presenting a credential that has already been used is evidence of
theft. Access tokens name their session and are checked against it on every request.

## Decision

We record every sign-in as a server-side session (`AuthSession`).

- A session belongs to one realm (patient or operator), one account and, for patients, one
  device. It has an idle deadline and an absolute deadline (`DM_SESSION_IDLE_TTL_SECONDS`,
  30 days, and `DM_SESSION_ABSOLUTE_TTL_SECONDS`, 90 days, by default). Operator sessions are
  much shorter ([ADR-0049](/adr/0049-operator-passkeys)).
- The refresh credential is a random opaque value. Only its hash is stored
  (`RefreshCredential`), with its generation. [`rotate`](gh:app/services/sessions.py#rotate)
  consumes it and issues a successor. A retry of the same refresh request, or a concurrent
  refresh within a 30-second grace window, receives the same successor, so a lost response
  doesn't sign anyone out.
- Presenting a consumed credential outside that allowance revokes the whole chain, writes an
  audit row and, for a patient account, sends the owner a security notice.
- Access tokens carry the session id, device id and versions.
  [`validate_access_session`](gh:app/services/sessions.py#validate_access_session) rereads the account, session,
  device and browser context on every request, with no positive cache. Revoking a session ends
  its access at once, without bumping the account version.
- Browsers hold their session in cookies bound to a browser context, rather than in scripts.

The mode is an installation setting. `DM_SESSION_MODE=prepare` (the default) keeps the earlier
JWT pairs for the native clients, so an existing install can upgrade without signing everyone
out. `DM_SESSION_MODE=enforce` issues the server-side sessions above. Enforce is a one-way
floor: once any session row exists, or a legacy issuance cutoff is configured, the server
refuses to start in `prepare`.

## Consequences

- In `enforce` mode, refresh-reuse detection and idle and absolute limits apply, and each
  sign-in is a record that can be revoked on its own, with immediate effect.
- Every authenticated request reads the session row. That is a database read on the hot path,
  accepted for immediate revocation. A session-store outage answers `503
  session_unavailable` and is retryable, never a sign-out.
- The tables for the new model shipped first, unused, on 2026-10-19; the request path that
  enforces them landed on 2026-10-25. Prepare mode keeps some gaps that only enforce closes,
  and features that need a live session row are unavailable there: web sign-in, operator
  sign-in ([ADR-0049](/adr/0049-operator-passkeys)) and live updates
  ([ADR-0050](/adr/0050-one-use-live-update-tickets)). The web client signs in only through
  the browser cookie transport, which the server refuses with `503 session_not_enabled` outside
  `enforce`, so an installation that serves the web app must run in `enforce`.
- Changing the deployment's auth namespace (region, issuers, audiences) after sessions exist
  invalidates every session, so those settings are treated as permanent.
- Clients had to adopt the rotation protocol before enforce could be switched on: each refresh
  carries a request id so a retry is recognised, and the web client moved to cookies.

Related: [ADR-0009](/adr/0009-capability-tokens-stored-hashed) (secrets stored only as hashes),
[ADR-0052](/adr/0052-account-takeover-defences).

## Where it lives

- [`app/services/sessions.py`](gh:app/services/sessions.py): issuing, rotation, reuse handling, revocation and validation
- [`app/models/auth_session.py`](gh:app/models/auth_session.py): `AuthSession`, `RefreshCredential`, `BrowserAuthContext`
- [`app/services/browser_sessions.py`](gh:app/services/browser_sessions.py), [`app/security/browser_transport.py`](gh:app/security/browser_transport.py): the browser transport
- [`app/deps.py`](gh:app/deps.py): per-request validation
- [`tests/test_sessions_core.py`](gh:tests/test_sessions_core.py), [`tests/test_session_enforcement.py`](gh:tests/test_session_enforcement.py)
