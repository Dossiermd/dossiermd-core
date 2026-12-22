---
title: "ADR-0074: A device can fetch the session its password change issued once more"
sidebar_label: "0074: Recover a lost password change"
sidebar_position: 74
sidebar_custom_props:
  area: "Accounts and access"
description: Why the device that changed a password may receive the replacement session again when the first answer was lost, and what proves it is the same device.
---

# ADR-0074: A device can fetch the session its password change issued once more

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** Project maintainers

## Context

A password change ends every session of the account, including the one that asked. Its answer
carries a replacement session for the device that made the change. If that answer is lost on the
network, the change has still happened: the device holds a revoked session, and its next refresh
is refused with `revoked`. A phone treats that refusal as a sign-out by someone else, so it
deletes its offline copy and the entries it has not sent yet. A dropped connection could destroy
health entries.

An ordinary refresh already survives a lost answer
([ADR-0046](/adr/0046-server-side-sessions)). A password change did not.

## Options considered

### Send the replacement session again to the same device

The device names the change before sending it, and asks about it with the credential it already
holds. Nothing is lost. The server must keep the replacement's first refresh credential for a
while and must be sure who is asking.

### Keep the entries, but still sign the device out

The server answers `refresh_expired` instead of `revoked`, so a phone keeps its data for the next
sign-in. This hands out no session again, but the person is signed out in the middle of a change
and does not know which password now works.

### Recognise the device by its device id

The device id is an identifier, not a secret, so it can't prove anything on its own.

## Decision

We will send the replacement session again to the device that made the change.

- Before it sends a change, the client stores a random 256-bit change id and puts it in the
  request. After a lost answer it sends the id with its next `POST /auth/refresh`.
- Two secrets together prove that it is the same device: the refresh credential of the session
  that made the change, and the change id. The credential must be the current one of that
  session, or the one just before it, in case the last refresh answer was lost too. In a browser
  the request must also come from the same browser context.
- The server stores the change id as a hash. It stores the replacement's first refresh credential
  encrypted under a key derived from the id, so a copy of the database doesn't open it.
- Recovery lasts 24 hours. It ends earlier when the replacement is used for the first time, or
  when anything ends it: signing out, removing the device, a reset or a later password change.
  After 24 hours the answer is `refresh_expired`, on which a phone keeps its entries for the same
  person's next sign-in.
- A refresh that names a change the server never committed is an ordinary refresh, and rules that
  change out: a delayed copy of the request is refused with `409 change_superseded`. The client
  can then say for certain that the password was not changed.
- Every recovery writes a `session_change_recovered` audit row.

Every other session still ends with the change.

## Consequences

- Someone who copied both the refresh credential and the change id from the device can fetch the
  replacement during the window. They could already have used the session itself, and the device's
  own next refresh then exposes the copy as reuse, which revokes the session. A copied refresh
  credential without the id gets nothing after a password change, as before.
- The client must store the id before it sends the change. If it can't, it doesn't send.
- While a change has no known outcome, a client doesn't treat a refused request as a sign-out. The
  refresh that names the change decides.
- `DM_SESSION_MODE=prepare` has no session records, so recovery exists only in `enforce`.
- Other changes that replace the session, such as turning two-factor authentication on or off,
  don't use this yet.

Related: [ADR-0046](/adr/0046-server-side-sessions).

## Where it lives

- [`app/services/sessions.py`](gh:app/services/sessions.py): `record_change_locked`, `refuse_abandoned_change` and `_recover_change_locked`
- [`app/models/auth_session.py`](gh:app/models/auth_session.py): the columns on `AuthSession`
- [`shared/src/browserSession.ts`](gh:shared/src/browserSession.ts), [`TokenStore.kt`](gh:android/app/src/main/java/com/dossiermd/data/TokenStore.kt), [`TokenStore.swift`](gh:ios/DossierMD/Data/TokenStore.swift): the clients
- [`tests/test_password_change_recovery.py`](gh:tests/test_password_change_recovery.py)
