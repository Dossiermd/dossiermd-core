---
title: "ADR-0079: Two-factor and Secret Key changes survive a lost answer too"
sidebar_label: "0079: Recover every lost credential change"
sidebar_position: 79
sidebar_custom_props:
  area: "Accounts and access"
description: Why the recovery of a lost password change now covers two-factor and Secret Key changes, and what the server never sends twice.
---

# ADR-0079: Two-factor and Secret Key changes survive a lost answer too

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** Project maintainers

## Context

[ADR-0074](/adr/0074-recover-a-lost-password-change) lets the device that changed a password fetch
its replacement session again when the answer was lost. Four other changes end every session and
answer with a replacement: turning two-factor authentication on, turning it off, getting new
recovery codes, and binding the account to a new Secret Key. A dropped connection during one of
them still signed a phone out and deleted the entries it had not sent.

## Options considered

### Use the same recovery for all of them

The mechanism only knows about sessions, not about what changed, so nothing new is stored. It
applies the same small trade-off to more changes.

### Keep it to password changes

Fewer paths can hand out a session a second time, but the same loss of health entries stays.

### Also send the recovery codes again

The device would see the codes it missed. The server would have to keep them readable for
24 hours, although today it stores only their hashes.

## Decision

We will use the recovery of ADR-0074, with the same two proofs, the same 24 hours and the same
end at first use, for every change that replaces the session.

- The server never sends recovery codes a second time. A client that recovers says that the codes
  didn't arrive and offers new ones.
- The Secret Key never leaves the device, so the server can't help with it. While the outcome is
  unknown, the client keeps the new key on the screen and tells the person to keep it. The client
  doesn't store the key.
- Switching strict mode on or off replaces no session. The server refuses a change id on it.
- A device has one unsettled change at a time, of any kind. It settles that one before it sends
  another.

Every other session still ends with the change.

## Consequences

- The consequences of ADR-0074 apply to these changes too: only someone with both the refresh
  credential and the change id could fetch the replacement.
- Someone who loses the answer to "turn on two-factor authentication" stays signed in with it on,
  and must get new recovery codes before they have any.
- `DM_SESSION_MODE=prepare` still has no recovery.

Related: [ADR-0074](/adr/0074-recover-a-lost-password-change), [ADR-0046](/adr/0046-server-side-sessions).

## Where it lives

- [`app/api/auth.py`](gh:app/api/auth.py): `_enforced_factor_replacement`
- [`app/api/opaque_auth.py`](gh:app/api/opaque_auth.py): the `change_id` of `StrictTnoIn`
- [`shared/src/browserSession.ts`](gh:shared/src/browserSession.ts), [`DossierMDRepository.kt`](gh:android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt), [`DossierMDRepository.swift`](gh:ios/DossierMD/Data/DossierMDRepository.swift): the clients
- [`tests/test_factor_change_recovery.py`](gh:tests/test_factor_change_recovery.py)
