---
title: "Devices and offline data on phones"
sidebar_label: "Devices and offline data"
sidebar_position: 7
description: "What the Android and iOS apps keep on the phone, how it is encrypted and locked, when it is wiped, how offline entries are replayed, and why only DossierMD's own refusal ends a session."
---

# Devices and offline data on phones

The Android and iOS apps keep working without a signal: the last-synced data stays readable, and
quick entries made offline are sent later. This page explains what that puts on the phone, how it
is protected, and when it is destroyed. It is for people deciding whether that trade is
acceptable for them. The design is recorded in
[ADR-0031](/adr/0031-encrypted-offline-vault-on-phones).

The web app keeps no offline copy. It holds data in page memory while it is open and clears its
few local drafts when a session starts or ends (see [Browser and HTTP hardening](web-hardening.md)).
It also holds the family keys, as described
[below](#family-keys-on-the-device).

## What the phone stores

The app keeps these kinds of data on the phone for sign-in and offline use, each protected
differently.

| Data | Where | Protection |
| --- | --- | --- |
| Sign-in tokens | Android: app-private DataStore, excluded from OS backup and device transfer. iOS: Keychain, `AfterFirstUnlockThisDeviceOnly` | With an app lock on, the stored credential record (refresh token included) is sealed under a biometric-gated or PIN-derived key, and the access token is kept only in memory |
| The offline vault (a snapshot of the family's recent data) | App-private files, excluded from OS backup (on Android also from device-to-device transfer) | AES-256-GCM under a device key, per file |
| The offline queue (entries made without a signal) | A file in the vault | The same encryption as the vault |
| Unsaved journal words | Files in the vault, one per person and day | The same encryption as the vault; the text of a person's own journal is also sealed with its author's journal key. Removed when the entry is saved or discarded, and whenever the vault is wiped |
| Coming dose times (Android) | App-private DataStore, excluded from OS backup and device transfer | For the next 24 hours: times, dates, time zones, item ids and how many doses are left, with no names or amounts. Cleared on sign-out and when the app locks; if Android ended the app before it could lock, when the lock screen next opens |
| Coming dose notifications (iOS) | The system's notification store, and the app's preferences for the times | For the next 7 days. The preferences hold times, dates, time zones, item ids and how many doses are left, with no names or amounts. The notification text names the person, and the medication only for the next 24 hours; with an app lock on it names neither. Cleared on sign-out |
| Family keys | Android: app-private preferences. iOS: Keychain | See [Family keys on the device](#family-keys-on-the-device) |

The Android exclusions are in
[`data_extraction_rules.xml`](gh:android/app/src/main/res/xml/data_extraction_rules.xml) and
[`backup_rules.xml`](gh:android/app/src/main/res/xml/backup_rules.xml).

The vault never contains the family's keys, tokens or document files. It holds what the app
could already show on screen, re-encrypted for storage on the device.

### Family keys on the device

The server stores no key that opens the family's data. Each signed-in app keeps the family keys and sends them, sealed, with each request that needs
them. How the app keeps them depends on the app lock
([`VaultCustody.kt`](gh:android/app/src/main/java/com/dossiermd/security/VaultCustody.kt),
[`VaultCustody.swift`](gh:ios/DossierMD/Security/VaultCustody.swift)):

- **App lock off (the default).** The keys are wrapped under a device key that needs no user
  authentication: on Android the Keystore key `mm_tno_vault_hw_v1`, on iOS a Keychain item
  available after first unlock, this device only. Background sync, reminders and widgets can then
  use them while the phone is locked. Anyone who can run code as the app can use them too.
- **App lock on.** That device key is deleted, the keys are sealed under the app lock's own key,
  and they are dropped from memory when the app locks. Background work that needs them waits until
  the app is unlocked. One exception: while an owner [changes the family's
  keys](encryption-model.md#changing-the-keys), the new keys and recovery phrase stay in memory
  until the owner has saved the phrase, because no other copy of the phrase exists.

The keys are deleted when the session ends. Removing a person from the family stops the server
answering their requests, but it does not take back keys their phone already held. An owner can
then [change the family's keys](encryption-model.md#changing-the-keys), so that the old ones do not
open later data.

After such a change, the phone apps ask every other member for their password once, because the
phone keeps nothing that opens the new copy. The person stays signed in, so entries that are still
waiting to be sent are not lost.

The web app keeps the keys in the memory of a shared worker. To survive a page reload it splits
the key that protects them in two: one share in session storage, the other a non-extractable key
in IndexedDB. Both are wiped at sign-out.

Some health data sits outside the vault, in the app's private storage, and most of it is not
encrypted by the app. The home-screen widget snapshot (today's reminders, medications and latest readings)
is stored for the widgets to read. Home-screen widgets keep showing those last values while the app
lock is on and DossierMD is locked, so anyone holding the unlocked phone can read them; widgets on
the lock screen show nothing then. A widget cannot log anything until the app is unlocked. An unfinished workout is kept as a draft. On Android, a GPS route is saved at least every 30
seconds while it is recorded, and until it is saved as a workout, so it survives the app being closed. It is
encrypted with its own Android Keystore key
([`TrackKey.kt`](gh:android/app/src/main/java/com/dossiermd/data/TrackKey.kt)).
Documents, photos and exports the person opens or saves are written decrypted to the app's cache
so another app can show them. All of these are cleared when the session ends and by the duress
PIN ([`LocalPhi`](gh:android/app/src/main/java/com/dossiermd/ui/WorkoutDraft.kt#LocalPhi),
[`LocalPHI.swift`](gh:ios/DossierMD/Data/LocalPHI.swift)). On iOS a document opened from the app
is also deleted when its preview closes and when the app locks. On Android another app may still be
reading the file, so files older than an hour are deleted when the app locks, when it starts and by a
background job every few hours ([`OldFilesWorker.kt`](gh:android/app/src/main/java/com/dossiermd/notify/OldFilesWorker.kt)).
While the app is still running in the background, that job leaves the files only its own screens use,
such as a photo waiting to be uploaded. For a downloaded archive or backup the hour starts again each
time you save or share it.
A photo or scan that you take for an upload is deleted as soon as the form has no more use for it
([`CapturedFiles.kt`](gh:android/app/src/main/java/com/dossiermd/ui/CapturedFiles.kt)).

### The snapshot

The snapshot covers what a person might need at a pharmacy counter or in a clinic basement: people,
records, medications and supplements with recent intakes and doses, measurements (the server's
default 90-day window, downsampled), calendar events, sleep, notifications, the care team with its
emergency contacts, the food diary for the last 30 days and the condition-hub views last opened. On Android it also holds recent entries from the daily trackers (journal, cycle,
check-ins and others); the iOS snapshot does not yet
([`VaultSync.kt`](gh:android/app/src/main/java/com/dossiermd/data/offline/VaultSync.kt),
[`VaultSync.swift`](gh:ios/DossierMD/Data/Offline/VaultSync.swift)). Documents, photos, workouts
and GPS routes are not in the snapshot. Anything that needs server work, such as the
assistant, search, reports, sharing and connections, is unavailable offline.

The food diary (meal names, amounts and nutrients, for everyone in the family) is stored with the
days it covers. Offline, those days show their entries and totals, with food still waiting to be
sent added once. Any other day says that its food could not be loaded, never that nothing was
logged.

Records are saved whole, up to 10,000 of them or 8 MB. Beyond that the newest are saved and the copy
is marked incomplete, so no screen reads an absence from it.

When DossierMD says that a person is gone or that this login may not see them, the phone stops
showing them, whatever it has saved. Losing the connection or restarting the app does not bring them
back; only a new answer from DossierMD does. The list of these people is one more encrypted file in
the snapshot. If it cannot be written, the saved copies are deleted, and if it cannot be read, none
of them is shown
([`RefusedPeople.kt`](gh:android/app/src/main/java/com/dossiermd/data/offline/RefusedPeople.kt),
[`RefusedPeople.swift`](gh:ios/DossierMD/Data/Offline/RefusedPeople.swift)). A network that answers in
DossierMD's place, such as a Wi-Fi sign-in page, does not count.

A change to a record, a medication or a care contact is put in the snapshot as soon as DossierMD
confirms it, and the list is then read again. When a refresh no longer lists someone in the family,
the saved hub views and measurement summaries of that person are deleted.

The snapshot never expires. An old copy beats no copy at a pharmacy counter, so the app always
shows its age instead of discarding it.

## How the vault is encrypted

Each dataset is one file, framed as a version byte, a 12-byte nonce and the AES-256-GCM
ciphertext with its tag. The associated data is `offline:<user id>:<family id>:<dataset>`, the
same context-binding rule the server uses, so a file copied between accounts or datasets fails to
decrypt ([`VaultCodec.kt`](gh:android/app/src/main/java/com/dossiermd/data/offline/VaultCodec.kt),
[`VaultCodec.swift`](gh:ios/DossierMD/Data/Offline/VaultCodec.swift)).

**Android.** A non-exportable AES key in the Android Keystore, created in StrongBox when the phone
has a secure element, wraps a 32-byte vault data key. The data key encrypts the files in software.
The two layers exist for speed: StrongBox is slow at bulk decryption, so the secure element does
one small unwrap per process and the bulk work happens in memory
([`VaultKey.kt`](gh:android/app/src/main/java/com/dossiermd/data/offline/VaultKey.kt),
[`VaultDataKey.kt`](gh:android/app/src/main/java/com/dossiermd/data/offline/VaultDataKey.kt)).
The Keystore key does not require user authentication, because background sync must be able to
write while the screen is locked. The app lock gates the screens instead, and while the app is
locked the unwrapped data key and the decrypted cache are dropped from memory. Background work
while locked unwraps the data key again for each operation and does not keep it.

**iOS.** A random key in the Keychain with `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`,
never synced, used with CryptoKit AES-GCM. The vault directory is flagged
`isExcludedFromBackup` ([`VaultKey.swift`](gh:ios/DossierMD/Data/Offline/VaultKey.swift),
[`OfflineVault.swift`](gh:ios/DossierMD/Data/Offline/OfflineVault.swift)).

On both platforms the vault is about as strong as the device's own encryption. Someone who can run
code as the app on an unlocked phone can read it. Its job is to keep the copy encrypted at rest under
a key that never leaves that device, and to make wiping it certain.

## App lock: biometric or PIN

A person can turn on one of two app locks. Each seals the long-lived refresh token, so that with
the lock on no usable token is written to disk in the clear.

**Biometric.** On Android the credentials are sealed under a random 32-byte data key, and that
key is wrapped by an AES-256-GCM Keystore key created with `setUserAuthenticationRequired(true)`
and invalidated if fingerprints or faces are re-enrolled. The wrap opens only through a
cryptographically bound BiometricPrompt, and only strong (Class 3) biometrics qualify. While the
app is unlocked the data key stays in memory, so a token refresh can be sealed again without a
prompt ([`AppLock.kt`](gh:android/app/src/main/java/com/dossiermd/data/AppLock.kt#AppLock.keySpec),
[`sealV2`](gh:android/app/src/main/java/com/dossiermd/data/AppLock.kt#sealV2)). On iOS the key is a
Keychain item protected by `.biometryCurrentSet`, so it too is invalidated by re-enrolment
([`AppLock.swift`](gh:ios/DossierMD/Data/AppLock.swift#AppLock.createKey)). Re-enrolment forces a fresh password
sign-in, which stops someone adding their own fingerprint to an unlocked phone.

**PIN with a duress PIN.** The key is derived from the PIN with PBKDF2-HMAC-SHA256 at 210,000
iterations and a random salt per sealed blob
([`PinLock.kt`](gh:android/app/src/main/java/com/dossiermd/data/PinLock.kt#PinLock),
[`PinLock.swift`](gh:ios/DossierMD/Data/PinLock.swift)). New PINs need at least six digits
([`PIN_MIN_DIGITS`](gh:android/app/src/main/java/com/dossiermd/data/PinLock.kt#PIN_MIN_DIGITS)). Checking a
PIN is trial decryption: there is no stored hash to compare against. An optional second PIN, the
duress PIN, opens an empty, signed-out decoy and wipes the vault and queue. Two sealed
blobs always exist on disk, the real one and a duress one; without a duress PIN the second is sealed
under a random, unrecoverable PIN, so the files look the same whether or not duress is set up. The
real token is never touched by the duress path, so the real PIN still recovers the account later. What
else the account keeps on the phone, such as a LibreView connection, waits for it too. If someone signs in
from the decoy instead, the new session replaces the real token and deletes all of it first, so one
login never inherits another's
([`TokenStore.kt`](gh:android/app/src/main/java/com/dossiermd/data/TokenStore.kt),
[`TokenStore.swift`](gh:ios/DossierMD/Data/TokenStore.swift)).

A PIN lock has no server-side attempt counter, so the phone limits guessing itself. After five
wrong PINs in a row, each further try waits 30 seconds, doubling up to an hour
([`PinAttempts.kt`](gh:android/app/src/main/java/com/dossiermd/data/PinAttempts.kt),
[`PinAttempts.swift`](gh:ios/DossierMD/Data/PinAttempts.swift)); the real or the duress PIN resets
the count. That puts the six-digit space at years of guessing through the app's own screen. The
wait follows the phone's clock, so someone who can change the clock can shorten it. On Android each
sealed blob is also sealed under a non-exportable Keystore key
([`KeystorePinWrap.kt`](gh:android/app/src/main/java/com/dossiermd/data/KeystorePinWrap.kt)), so a
copy of the files taken off the phone cannot be guessed elsewhere; on iOS the blobs sit in the
Keychain, available only on this device. Someone who controls the unlocked device itself can still
guess faster than the screen allows, and would learn whether a duress PIN is set. Biometric unlock
is rate limited by the operating system's biometric lockout instead.

**The screen behind the lock.** Locking does not close the screen a person was on. It stays in
memory with any text they had typed, so unlocking returns them to the same place. Typed passwords and
codes are cleared. While the lock screen is up, that screen cannot be seen, read by a screen reader,
touched or typed into, and it stops its timers and reads. Its open dialogs and menus are hidden as
well, and a request it tries to make is refused on the phone. Android stops drawing the screen
([`HiddenShell.kt`](gh:android/app/src/main/java/com/dossiermd/ui/HiddenShell.kt),
[`AppWindows.kt`](gh:android/app/src/main/java/com/dossiermd/ui/design/AppWindows.kt)); iOS puts the
lock screen in a window above it
([`AppLockCover.swift`](gh:ios/DossierMD/App/AppLockCover.swift)). The duress PIN and "Use password
instead" remove the screen and its text before anything else is shown. If the phone closes the app
while it is locked, unlocking opens the first screen. So the lock protects a phone someone else picks
up, not one on which they can read the app's memory.

Without either lock, tokens sit in the app's private storage and rely on the operating system's
sandbox and device encryption.

## When the phone's copy is wiped

The vault and queue are deleted on sign-out, account closure, erasing the family from the phone,
a switch to another server, the duress PIN, a different person signing in on the same phone, and
when the server refuses a refresh with `revoked`, `device_revoked`, `invalid` or an unrecognised
code
([`SessionEnd.kt`](gh:android/app/src/main/java/com/dossiermd/data/SessionEnd.kt),
[`SessionEnd.swift`](gh:ios/DossierMD/Data/SessionEnd.swift),
[`wipeOfflineVault`](gh:android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt#wipeOfflineVault)).
A wipe also deletes the device's vault key. Switching to another family of
the same person keeps both: each family's files stay bound to that family by their associated
data, and the queue belongs to the person.

One refusal keeps them: `refresh_expired`, which means the session was otherwise valid and had
timed out. Then the app writes a small marker naming the user and family, keeps the vault key, and
serves nothing from the held data
([`hold`](gh:android/app/src/main/java/com/dossiermd/data/offline/OfflineVault.kt#hold),
[`reconcileHeldVault`](gh:android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt#reconcileHeldVault)). If the same person signs in again, the data becomes active and
the queue replays. A workout being typed in and, on Android, a recorded route that was not saved yet
are kept and given back in the same way; on iPhone the draft keeps its own file, readable only
while the phone is unlocked, rather than being sealed with the vault key. If someone else signs in, it is all wiped. If the marker cannot be written (for
example, the disk is full), the data is wiped instead, because data under no marker would open for
whoever signs in next. A sign-in that took the held data back but never opened the app holds it again
when the person gives up, with **Cancel** or with **Sign out** on the screen that says the app can't
connect ([`abandonSignIn`](gh:android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt#abandonSignIn)).

A password, two-factor or Secret Key change whose answer was lost is not a refusal. Until the app
has learned what became of the change, a refused refresh deletes nothing
([ADR-0074](/adr/0074-recover-a-lost-password-change),
[ADR-0079](/adr/0079-recover-every-lost-credential-change)).

After every successful live read of `/me`, the app also checks that the vault's family is still
one of the person's memberships. If it is not, because the person left or the family was erased
on another device, the whole vault (the unsent queue included) and the app's temporary exports
are wiped
([`wipeOfflineVaultIfScope`](gh:android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt#wipeOfflineVaultIfScope)). A failed or offline read
cannot prove removal and never triggers this. A phone that stays offline therefore keeps its copy
until it next reaches the server; files the person copied elsewhere are out of the app's reach.

## Entries made offline

Quick entries (a dose, a measurement, a supplement intake, a sleep night, a new workout, food
entries, and the daily trackers) are written to the encrypted queue before the first send, each
with a client-minted `Idempotency-Key` and the time it was captured. The person gets a local receipt at once and can
close the screen. A dose logged offline at 09:00 is recorded at 09:00, not when it is sent.

A dose ticked on a checklist can be undone for five seconds. It is in the encrypted queue from the
tick, held back until that window closes, and Undo removes it. If the phone ends the app inside the
window, the dose stays in the queue and is sent when the app next runs.

A cycle day that has not been sent can be changed: the new save takes the old one's place in the
queue, under its own key, but never while the queue is sending something.

```mermaid
sequenceDiagram
    participant U as Person
    participant P as Phone
    participant Q as Encrypted queue
    participant A as API
    U->>P: Log a dose
    P->>Q: Store body + Idempotency-Key
    P-->>U: Saved (on this phone)
    P->>A: POST with Idempotency-Key
    alt DossierMD answers 2xx
        A-->>P: Created (or the earlier receipt)
        P->>Q: Mark accepted
    else Unreachable, timeout, 5xx or a non-JSON answer
        P->>Q: Keep for later replay
    else DossierMD refuses (a 4xx)
        P->>Q: Keep as "Needs review"
    end
```

The server stores an ids-only receipt per key in `idempotency_keys`, never the response body, since
the body would hold decrypted values in a plaintext column
([`app/services/idempotency.py`](gh:app/services/idempotency.py)). A replay of a key that already
landed answers with the original receipt instead of creating a second row. Receipts are scoped to
the user and the family, so a key replayed against another family is refused. For queued kinds the
receipt is kept for a year, because a queue can sit through a long trip or a hospital stay
([`QUEUE_RETENTION_DAYS`](gh:app/services/idempotency.py#QUEUE_RETENTION_DAYS)). The phones stop
resending a week before that ([`OfflinePolicy.kt`](gh:android/app/src/main/java/com/dossiermd/data/offline/OfflinePolicy.kt)):
an older entry stays on the phone until the person has checked the saved history and discards it.

A refused entry is never deleted automatically. It becomes an encrypted "Needs review" item with
Retry and a confirmed Discard, because the queue may be the only copy. An entry that fails
in three replays with a 5xx, or with a proxy's or firewall's own 4xx page, is parked the same way.
A failure counts only while DossierMD itself answers another entry or a read of the account
(a 503, which means "try later", counts only when it answers another entry)
([`ReplayWorker.kt`](gh:android/app/src/main/java/com/dossiermd/data/offline/ReplayWorker.kt)).
Offline edits and deletes are not supported. Apart from the journal, whose save replaces the
whole day, only new entries are queued. A journal save names the version of the day it was written
over ([`put_entry`](gh:app/services/journal.py)). If the day changed on another device meanwhile,
DossierMD stores nothing and the phone holds the entry until the person chooses which one to keep.
Deleting a journal or cycle day names that version too
([`entry_to_delete`](gh:app/services/journal.py)): a day that changed since is shown again before
anything is deleted. A saved journal or cycle day that can no longer be opened is listed as damaged, and it
is replaced or deleted only after a confirmation. One whose key is only missing is listed as locked,
and nothing offers to replace or delete it.

A queue the phone cannot read is never shown as empty. The phone says that the entries are kept, and
signing out still warns that it deletes them. When the file or some entries are damaged for good, the
phone offers to discard them after a confirmation, and every entry it can still read stays queued
([`OfflineQueue.kt`](gh:android/app/src/main/java/com/dossiermd/data/offline/OfflineQueue.kt)). It
offers nothing while the phone is locked, while its key store does not answer, or when a newer
version of the app wrote the file. On Android the vault's own key can also be damaged for good while
nothing is waiting. New entries cannot be saved then, so the phone says so and offers to discard the
unreadable copy.

Unsaved journal words follow the same rule. When a day's words are on the phone but cannot be opened,
the journal says so and never writes over them. It offers to discard them, after a confirmation, only
when they can never be opened again.

## Only DossierMD can end a session

A phone on hospital Wi-Fi that associates but does not route, or behind a captive portal, sees
timeouts, HTML pages and odd status codes. Treating any of those as "signed out" would delete the
vault, the queue and the app lock, and an offline person cannot sign back in.

The apps therefore follow one rule, implemented as twins in
[`OfflinePolicy.kt`](gh:android/app/src/main/java/com/dossiermd/data/offline/OfflinePolicy.kt) and
[`OfflinePolicy.swift`](gh:ios/DossierMD/Data/Offline/OfflinePolicy.swift): **only a 401 or 403
with a JSON body, which is how the DossierMD API answers, may end a session**
([`isApiRejection`](gh:android/app/src/main/java/com/dossiermd/data/offline/OfflinePolicy.kt#isApiRejection)).
A transport failure, a deadline, any 5xx, and a 401 or 403 that is not JSON (a firewall block page,
a reverse-proxy login page in front of a self-hosted server) all mean "we could not ask"
([`isUnreachable`](gh:android/app/src/main/java/com/dossiermd/data/offline/OfflinePolicy.kt#isUnreachable)). They switch the app to its offline copy and leave
everything in place.

The same reasoning reaches the server. When an operator blocks a network in the security console,
the API answers `503 network_blocked`, never 401 or 403, so that the block does not wipe the phones
of every patient behind that network
([`block_refusal`](gh:app/services/secops/blocks.py#block_refusal); see
[What an operator can see and do](operator-access.md)).

Requests are bounded so the app never hangs waiting: a cold start waits at most 4 seconds before
opening from the vault (with nothing saved to open, "Try again" allows each request 20 seconds), a vaulted read tries the network for 12 seconds inside a 20-second screen
budget, and a quick entry's send stops after 6 seconds, leaving the entry in the queue for replay
([`OfflinePolicy.kt`](gh:android/app/src/main/java/com/dossiermd/data/offline/OfflinePolicy.kt#SESSION_DEADLINE_MS)).

## Limits

- Without an app lock, tokens rely on the operating system. Anyone who can run code as the app
  can use them, and the family keys as well.
- The PIN lock is only as strong as the PIN. Four-digit PINs set before the six-digit rule still
  open the app.
- A held copy has no expiry and cannot be discarded while signed out, short of a different person
  signing in, switching the app to another server, or uninstalling the app. The app lock is
  switched off when the session ends, so the duress PIN cannot reach it either.
- A phone learns of a removal only when it next reaches the server. Until then its copy stays
  readable to whoever can unlock it.
- The vault protects against copying the files, not against an unlocked phone in someone else's
  hand. On an unlocked phone with the app unlocked, the data is on screen.
