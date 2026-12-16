---
title: "ADR-0031: Phones keep an encrypted offline vault and a replay queue"
sidebar_label: "0031: Encrypted offline vault on phones"
sidebar_position: 31
sidebar_custom_props:
  area: "Platform and architecture"
description: Why the Android and iOS apps keep an encrypted offline copy of recent data and a queue of writes to replay.
---

# ADR-0031: Phones keep an encrypted offline vault and a replay queue

- **Status:** Accepted
- **Date:** 2026-07-18
- **Deciders:** Project maintainers

## Context

A medical record is often needed where the signal is worst: at a pharmacy counter, in a
hospital basement, on a plane, abroad without data. A phone app that shows a spinner there
fails the person exactly when they need it. Logging has the same problem. A dose taken at
09:00 with no signal should still be recorded as 09:00.

The server decrypts data through its audited boundary and sends plaintext over TLS
([ADR-0008](/adr/0008-one-audited-plaintext-boundary)); the apps hold that plaintext in
memory while they run. Keeping a copy on the phone means health data at rest on a device
that can be lost or stolen, so the copy has to be encrypted, bounded, and removed when the
session ends for good.

The Android and iOS vaults, the write queue and the design document landed together on
2026-07-18.

## Options considered

### Online only

Nothing on disk. The app is useless without a connection.

### An HTTP cache

Cheap, but caches store responses in the clear, follow HTTP freshness rules rather than
ours, and have no notion of which user and family a response belongs to.

### A full offline-first sync engine

Every record editable offline, with conflict resolution. Much more than the use cases need,
and conflict resolution on medical data is risky to get wrong.

### An encrypted snapshot for reading, and a queue for append-only quick logs

Read the last-synced core data offline; capture the few kinds of write that can't
conflict; replay them when the server is reachable.

## Decision

We give the Android and iOS apps an **offline vault** and a **replay queue**, as twins.

- **What is readable offline.** The last-synced snapshot of the signed-in family's core
  data, bounded per dataset: people, records, supplements and recent intakes, recent
  measurements, events, doses, sleep, notifications, the daily trackers, and the session's
  own profile and flags. The same screens render it under an "offline, data as of …"
  banner. Documents, photos and routes are metadata only. Anything that needs server
  compute (assistant, search, reports, sharing) is not available offline.
- **How it is stored.** One file per dataset, AES-256-GCM, with associated data
  `offline:<user_id>:<family_id>:<dataset>`, so a file copied between accounts or datasets
  fails to decrypt. On Android a non-exportable Android Keystore key wraps a random vault
  data key that encrypts the files. On iOS a random key lives in the Keychain, available
  after first unlock, on this device only, never synced. The vault never holds the family
  data key or tokens.
- **What can be written offline.** Quick logs that can't conflict. The first five were
  supplement intake, measurement, dose, sleep entry and a new workout; the queue now also
  carries the daily trackers (food, check-ins, episodes, journal, cycle, newborn and pregnancy
  logs and others), fifteen kinds in all. All are creates except the journal, which replays
  as a whole-day replace. Each queued write carries its capture time and a client-minted
  `Idempotency-Key`, and the server deduplicates replays. Edits and deletes of existing
  records are not queued; they need conflict handling.
- **One rule decides "offline".** Only DossierMD's own JSON 401 or 403 ends a session. A
  transport failure, a deadline, any 5xx, or a non-JSON 401/403 from something in between
  (a captive portal, a proxy) counts as unreachable, and is what triggers the vault and the
  queue. The deadlines (4 s for the session, 20 s for a screen read, 12 s for a vault
  attempt, 6 s for a quick write) are pinned by value on both platforms.
- **When it is removed.** A revoked, device-revoked or invalid session wipes the vault and
  the queue. An expired refresh token holds them for the same user, so offline entries
  survive a re-sign-in; a different user signing in wipes them. When a live profile read no
  longer lists the vault's family among the person's memberships, that vault is wiped.

The web app has no vault or queue. It keeps nothing for offline use and uses one 30-second
request timeout.

## Consequences

- The apps stay useful without a signal, and offline logs keep their real times.
- Health data now rests on phones, protected by the platform keystore and the app lock.
  An attacker with an unlocked phone and the app open sees what the person sees; the vault
  adds no protection there. Background sync can write without user authentication, so the
  vault key isn't bound to biometrics; the app lock gates the screens.
- Every new vaulted dataset must be added to the sync on both platforms, and every quick-log
  write must go through the repository wrappers so it queues. The two implementations are
  twins and change together ([ADR-0017](/adr/0017-shared-logic-twins)).
- The unreachable rule matters beyond the vault: treating a proxy's 401 as a sign-out would
  wipe offline entries. Contributors must not end sessions on other status codes.
- The design has grown since 2026-07: faster key handling on Android, per-reader quarantine
  for hub snapshots, and the hold-on-expiry rule. The design document records each change.
- **Revisit if** people need to edit or delete offline. That needs a conflict model first.

## Where it lives

- [android/app/src/main/java/com/dossiermd/data/offline/](gh:android/app/src/main/java/com/dossiermd/data/offline/):
  `OfflineVault`, `VaultCodec`, `VaultKey`, `VaultDataKey`, `OfflineQueue`, `ReplayWorker`,
  `OfflinePolicy`
- [ios/DossierMD/Data/Offline/](gh:ios/DossierMD/Data/Offline/): the iOS twins
- [android/app/src/main/java/com/dossiermd/data/SessionEnd.kt](gh:android/app/src/main/java/com/dossiermd/data/SessionEnd.kt)
  and [ios/DossierMD/Data/SessionEnd.swift](gh:ios/DossierMD/Data/SessionEnd.swift): which
  refusals keep data
- [app/models/idempotency.py](gh:app/models/idempotency.py): server-side replay dedup
- [android/app/src/test/java/com/dossiermd/OfflinePolicyTest.kt](gh:android/app/src/test/java/com/dossiermd/OfflinePolicyTest.kt)
  and [ios/DossierMDTests/OfflinePolicyTests.swift](gh:ios/DossierMDTests/OfflinePolicyTests.swift)
- [Devices and offline data on phones](../explanation/security/devices-and-offline-data.md)
