---
title: "ADR-0083: Server-side sessions are the only session mode"
sidebar_label: "0083: Server-side sessions only"
sidebar_position: 83
sidebar_custom_props:
  area: "Accounts and access"
description: Why the setting that kept signed refresh tokens beside server-side sessions was removed.
---

# ADR-0083: Server-side sessions are the only session mode

- **Status:** Accepted
- **Date:** 2026-12-23
- **Deciders:** Project maintainers

## Context

[ADR-0046](/adr/0046-server-side-sessions) made every sign-in a record on the server and kept the
older signed token pairs behind a setting, `DM_SESSION_MODE=prepare`, so that an existing
installation could upgrade without signing everyone out. Production already refused that mode, no
browser could sign in under it, and it was weaker on every point the newer sessions were built
for: no reuse detection, no absolute limit, a one-time code accepted twice inside its window, and
passkeys without user verification.

Keeping it had a cost. Every sign-in, refresh, password reset, factor change and access check held
two branches, each answer had two shapes in the API contract, and the tests ran many cases twice.

## Options considered

### Keep both modes

No work now, but every change to accounts and sessions is written, reviewed and tested twice, and
a mistake in the choice of branch is a security bug.

### Remove the older mode

One path. An installation that still ran `prepare` signs everyone out once.

## Decision

Server-side sessions are the only mode. `DM_SESSION_MODE` and `DM_REFRESH_TOKEN_TTL_SECONDS` are
gone, and a value left in `.env` is ignored.

- No signed refresh token is issued or read. A phone that still holds one is told
  `refresh_expired`, which means "sign in again" and keeps its offline copy and unsent entries.
  The server does not read the token, so this holds even if that phone was signed out before the
  upgrade.
- `POST /auth/reset-password`, which served only the older reset links, is removed. A reset link
  is opened and confirmed through the capability routes.
- Every access token must name its session, device, region and account version.
- Passkeys always need user verification, and a one-time code is always spent once.

## Consequences

- The start-up check that refused to go back to `prepare` is no longer needed.
- The rest of ADR-0046 stands, as do [ADR-0074](/adr/0074-recover-a-lost-password-change) and
  [ADR-0079](/adr/0079-recover-every-lost-credential-change). Their remarks about `prepare` are
  history.

## Where it lives

- [`app/services/sessions.py`](gh:app/services/sessions.py): issuing, rotation, reuse handling, revocation and validation
- [`app/deps.py`](gh:app/deps.py): per-request validation
- [`app/security/tokens.py`](gh:app/security/tokens.py): the access and ceremony tokens that remain
