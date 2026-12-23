---
title: "ADR-0027: LibreView is pulled on the phone, so the password stays there"
sidebar_label: "0027: LibreView on the phone"
sidebar_position: 27
sidebar_custom_props:
  area: "Health data"
description: "Why the LibreView pull runs on the phone, so the user's LibreView password never reaches the server."
---

# ADR-0027: LibreView is pulled on the phone, so the password stays there

- **Status:** Accepted
- **Date:** 2026-07-10
- **Deciders:** Project maintainers

## Context

Abbott FreeStyle Libre glucose sensors upload to Abbott's cloud. The only way to read that data
automatically is LibreLinkUp, the follower app's API. It has no OAuth: a client signs in with the user's LibreView email and password.

The first commit already had a server-side connector (`app/services/libreview.py`). The user
typed their LibreView email and password into DossierMD, the server stored them encrypted
under the family's data key, and the worker signed in and pulled readings on a schedule. The
commit that changed this, on 2026-07-10, names two problems with that design:

- **One server for everyone.** Every user's LibreLinkUp sign-in arrives from the same server
  address. The server is a single point of failure: one rate limit or one refused address stops
  imports for every user.
- **Credential custody.** The server concentrates every user's vendor password in one place,
  each a reusable, resettable password for a medical account that is not ours to hold.
  Encrypted or not, a compromise of the server
  ([ADR-0005](/adr/0005-server-held-keys-not-end-to-end)) exposes them, and a password lets an
  attacker do far more than read glucose.

## Options considered

### Keep the server-side pull

Works for every client, including the web app, and needs no phone. Keeps both problems above.

### Ask Abbott for an official API

The right answer in principle, and not something the project controls.

### Pull on the user's own phone (chosen)

The phone signs in to LibreLinkUp from its own network address, as the official follower app
does, with the password sealed on the device. It posts only the resulting readings to the API.
The web app cannot do this: a browser cannot call `api.libreview.io` because of CORS, and it
cannot run in the background.

### CSV import only

Abbott lets users download their history as CSV. No credentials are involved, but there are no
live updates.

## Decision

We pull LibreView **on the phone**. The Android app (and the iOS app since its port) contains a
LibreLinkUp client that is a port of the server's protocol code: sign-in, the version
handshake, regional redirects with a guard on the region value, and the timestamp rules. It
uses its own HTTP client, never the one that attaches DossierMD credentials.

- **The password stays on the device.** The email and password are sealed with AES-256-GCM
  under a key in the Android Keystore (hardware-backed where available) or the iOS Keychain
  (`ThisDeviceOnly`, so it never migrates in a device backup). The key is not gated on a
  biometric, because the background sync must decrypt it unattended.
- **Only readings reach the server**, through the ordinary `POST /families/{id}/measurements/batch`.
  No new endpoints were needed. A device watermark and minute-truncated timestamps make the
  upload idempotent, and future-dated readings are dropped so they cannot move the watermark.
- **Android syncs in the background** every 15 minutes with WorkManager.
- **The web app offers CSV import** for LibreView history and points to the phone app for
  live sync.

## Consequences

- **No reusable vendor password on the server**, for users who connect through the app.
- **Each phone looks like what it is**: one person's follower app on their own network.
- **Live CGM needs the phone app.** A web-only user gets history import, not live data. This is
  a recorded parity gap between the clients, accepted on purpose.
- **The protocol code exists three times.** The server's client and the two phone clients must
  stay in step when Abbott changes the API. The rule for picking which followed patient to
  import is a shared twin with identical error strings on all three
  ([ADR-0017](/adr/0017-shared-logic-twins)).
- **The decision tightened over time.** On 2026-08-26 the server-pull credential form was
  removed from the web, Android and iOS apps, and a static test now fails if any client screen
  asks for the password. On 2026-10-06 the server-side pull became opt-in for operators
  (`DM_LIBREVIEW_ENABLED`, off by default). The endpoint remains for API and CLI use, and an
  already-connected server integration keeps syncing while the operator leaves it on.
- **Revisit if** Abbott offers an official, token-based API, which would let the server sync
  without holding a password.

## Where it lives

- [`android/app/src/main/java/com/dossiermd/data/LibreLinkUpClient.kt`](gh:android/app/src/main/java/com/dossiermd/data/LibreLinkUpClient.kt)
  and [`CgmCredentialStore.kt`](gh:android/app/src/main/java/com/dossiermd/data/CgmCredentialStore.kt):
  the Android client and sealed credentials
- [`ios/DossierMD/Data/LibreLinkUpClient.swift`](gh:ios/DossierMD/Data/LibreLinkUpClient.swift)
  and [`CgmCredentialStore.swift`](gh:ios/DossierMD/Data/CgmCredentialStore.swift): the iOS port
- [`android/app/src/main/java/com/dossiermd/notify/Reminders.kt`](gh:android/app/src/main/java/com/dossiermd/notify/Reminders.kt):
  `CgmSyncWorker`
- [`app/services/integration_registry.py`](gh:app/services/integration_registry.py#INTEGRATIONS):
  LibreView listed for Android and iOS only
- [`app/services/libreview.py`](gh:app/services/libreview.py) and
  [`app/config.py`](gh:app/config.py#Settings.libreview_enabled): the server-side connector and its off-by-default
  switch
- [`tests/test_libreview_client_policy.py`](gh:tests/test_libreview_client_policy.py) and
  [`tests/test_ondevice_cgm.py`](gh:tests/test_ondevice_cgm.py): no password screens, and the
  device ingest contract
