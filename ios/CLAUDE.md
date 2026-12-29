# ios/ — iOS app (CLAUDE.md)

SwiftUI patient app, a 1:1 port of the Android app. **`ios/PORTING.md` is binding**
(naming-parity conventions + App Store compliance notes; see also
`APP_STORE_COMPLIANCE.md`); buildable via XcodeGen on a Mac (`project.yml`). The root
CLAUDE.md's binding rules (cross-platform parity, the twins list, the a11y /
axis-label / date-input conventions) apply here. The patient-UI feature map is
`web/CLAUDE.md`'s "Web UI" section; domain architecture is in `app/guide/`
(index in `app/CLAUDE.md`) — read the subject's guide before feature work.
Offline vault: the offline-vault design is binding (overview: `devdocs/docs/explanation/security/devices-and-offline-data.md`, ADR-0031) — quick-log writes go through the
repository wrappers so they queue offline, and a new vaulted dataset is added to
`VaultSync` on BOTH mobile clients (full detail in `app/CLAUDE.md` → "Architecture:
login security (devices) & offline vault").

**Tests.** Two pre-merge iOS lanes run on macOS when a pull request touches iOS, and both block a
merge through `CI passed`. `ios` (`.github/workflows/ios.yml`) builds the app and the test bundles.
`ios-tests` (`ios-tests.yml`) runs every `DossierMDTests` XCTest with coverage. No test is known to
fail: `ios/known-test-failures.txt` is empty. If a test is ever listed there, delete its line when
you fix it: a listed test that passes fails the lane. So does a test that never ran: Xcode can drop
queued classes after a crash or a timeout, so the lane runs those once more and names any that still
have no result. One or two tests stopped only by the time limit also get a second run, because the
simulator can stall; the summary names one that then passes, and a test named there twice is treated
as a possible app hang. The simulator can also stand still for seconds, so give a wait for something
that must happen 30 seconds (it returns as soon as it holds), and prove a deadline with work that
stalls far longer than the limit you check. The UI tests are compiled, not run.

**Screens for optional server services.** The store app serves every server, so this code also
holds plan status, referral, promotion, support and feedback screens. Each stays behind its gate:
`showsBillingEntryPoints` for every plan, payment, referral and promotion surface, and the
`support` / `feedback` flags for the rest. A server that does not report them gets neither the
screens nor a call to their routes. Keep any new surface of this kind behind the same gates.

## iOS widgets (WidgetKit)

**iOS widgets (`ios/DossierMDWidgets/`, WidgetKit) are the twin of the Android widgets (`android/CLAUDE.md` → "Architecture: glanceable surfaces").** Same architecture for the same
reason — the extension has no session, no Keychain access to the token and no way to prompt for
Face ID, so the APP writes one snapshot blob into the **App Group** (`group.com.dossiermd.app`) and
the extension only reads it. `ios/DossierMDWidgetsShared/` holds the schema + chart maths compiled
into both targets (and the test target). Two structural differences from Android: SwiftUI **can**
draw, so charts are real vector `Canvas` paths rather than bitmaps; and WidgetKit's **accessory
families** (`.accessoryCircular`/`.accessoryRectangular`/`.accessoryInline`) cover the lock screen
*and* Apple Watch complications, so there is no separate watchOS target. Interactive taps are
`AppIntent`s. The water tap runs in the EXTENSION, which cannot reach the repository; the dose tick
(`LogDoseIntent`, a `LiveActivityIntent`) runs in the app's process, so that it can take the dose's
waiting reminder down at once (`Reminders.widgetDoseTapped`). That can launch the app, so a launch keeps a
lock timeout that is still running (`WidgetRefresh.setLockStateOnLaunch`). Both queue into
`WidgetActionQueue` and the app sends them through the same wrappers on its next run (a tap is
optimistic; the widget shows the bump immediately). `WidgetRefresh.clear()` fires on logout and
duress, the twin of Android's `clearWidgets`.

The snapshot lives in a backup-excluded `widget-cache/snapshot.json` file in the App Group;
the old UserDefaults blob is migrated once and removed. It carries the app-lock state and the
background wall/continuous-clock deadlines, both recorded background readings, and the boot identity.
Either clock expiring or moving backwards, an incomplete record, or an unreadable/changed boot locks
that policy. Armed extensions require a record: foreground unlock publishes a separate timeout lease,
so a crash/jetsam expires disclosure without a background callback. **A shut app lock hides the
lock screen only**: the accessory families, StandBy and the iPad Lock Screen (`widgetOnLockScreen`,
`mode(at:onLockScreen:)`): Home Screen widgets keep their last values,
and their buttons open the app instead of logging (`isLockShut`). With no
published policy nothing is shown anywhere. Instant's foreground lease is already due: its lock
counts as shut while the app is in use. All widget families schedule an entry at the
background/lease deadline. App-side drains and Taken actions consult the real
background deadline and live token only, never the foreground lease. A no-lock process launch can
publish its Keychain session proof, including a background-only launch. Content refreshes preserve
the latest lock policy. The persisted `widget-cache/session.json`
generation fences app refreshes, extension intents, glucose patches and queued actions; teardown
retires it before another writer can publish. Pre-generation queued taps are dropped because their
session ownership cannot be recovered. PHI views are `privacySensitive`.
Cold start, lock, unlock and background publish policy and reload timelines. Keep-private regimen
names keep the "Medication reminder" / "Supplement reminder" rule.

Degraded-network rules (twin: Android `widget/WidgetRefresh.kt`, same rules):

- **Freshness.** The snapshot carries freshness stamps (`syncedAt`, `readingsSyncedAt`,
  `latestReadingAt`) and the `zone` its day was built in. Stale day, water and reading figures are
  withheld (`widgetFreshness`/`latestReadingFresh`), and the timeline re-renders at each deadline
  (`widgetTimelineDeadlines`).
- **Reads.** Refreshes read `repo.rawApi`, never `repo.api`, each read bounded at
  `OfflinePolicy.readDeadline`. A failed day read (events or medications) publishes nothing: the
  last good snapshot, stamps and all, stands. A failed readings read keeps this person's cached
  readings, their stamps and today's readiness.
- **Tap settle.** A tap carries one `idempotencyKey` from the moment it is made, through every send
  and the offline queue. It leaves the App Group (`WidgetActionQueue.remove`) only on `.SYNCED` /
  `.CAPTURED` / `.SAVED_OFFLINE`, on DossierMD's own JSON 4xx (`isRefused`: not 401/408/429, not an
  appliance's non-JSON page; toasts `WATER_NOT_LOGGED` / `DOSE_NOT_LOGGED`), or when the user discards
  it. The drain waits for a captured tap's verdict (`awaitSync`, twin: Android), so an accepted one is
  rebuilt from the server at once; a refused one (`RefusedForReviewError`) stays in the offline queue
  for review and its figures are withheld (`withholdFigures`) until the rebuild. Anything else, an undecodable 2xx included, stays queued for the next run. A tap whose send
  was answered without a verdict (a sign-in page, a proxy's page, a 5xx), or that could not be saved on
  the device, `STUCK_AFTER` (3) times is shown in the shell (`StuckWidgetTapsNotice`).
- **Drain and rebuild.** Overlapping refreshes share one drain. Only a tap left waiting in the offline
  queue, a lock or a session change skips the rebuild; a tap still held is counted into the rebuilt
  figures (`withHeldTaps`), in the same transaction as the write. A refresh never publishes over a
  later one's figures (`isNewer`), and a tap saved during its reads keeps the larger of the two counts
  (`keepingTapCounts`). Discarding a stuck dose withholds the day's figures, and a glass the water
  total, until their next read. A captured tap keeps its
  tap-time `measured_at`/`taken_at`. Widget writes are headless (`headless: true`, no known-offline
  latch). A dose tap is guarded against repeats (`WidgetActionQueue.enqueueDoseIfNotRepeat`,
  10 s) and bumps the tile only by `withDoseLogged` (`dosesToday`/`perDay`, counted as the rebuild
  counts it).
- **Where things live.** `PendingWidgetAction`/`WidgetActionQueue` live in
  `DossierMDWidgetsShared/WidgetActionQueue.swift` and `withDoseLogged` in
  `DossierMDWidgetsShared/WidgetSnapshot.swift` (both compiled into the app, the extension and the
  tests), as is `LogDoseIntent.swift`; `DossierMDWidgets/WidgetIntents.swift` is extension-only. The next-item clock is the
  account zone's wall clock (`WidgetRefresh.clock`).

## App lock and session end

The frozen auth contract of the degraded-network repair (twin: Android, same names and rules).

Non-active scenes always have an opaque window cover, installed at scene connection by
`ScenePrivacyCoverController` (Android's unconditional recents twin). It covers sheets and Quick Look
too; iOS cannot block screenshots. Instant calls `lockNow` on background. With a lock armed,
backgrounding and `lockNow` remove the condition-named Home Screen quick actions, and
`launcherShortcutsAllowed` (twin: Android) keeps them unpublished until unlocked and in front. `LocalPHI` sweeps
`Caches/docs`, `tmp/exports`, `tmp/reports`, `tmp/picked-photos` and the workout draft on every
session end, including duress. Decrypted files use complete file protection; share temps are
removed on completion. Draft/file publication shares the LocalPHI teardown generation and lock.
Every lock retires older unlock attempts; setup and timeout changes reconcile the original
background instant. Reminder delivery is neutral whenever a lock is configured, and arming replaces
changed delivered and pending server notices passively, with no sound/banner. Item/reminder kinds
use neutral copy; fixed notices retain their titles, and support/security/API-token/file-blocked
bodies stay fixed. Family-history/adherence/inbox member-name bodies become "Open DossierMD to see it."
Requests already matching armed copy and local notifications are untouched. Disarming leaves
neutral copy neutral. A dose still waiting for its time keeps its sound and banner, with neutral copy.

- **The lock covers the screens, it does not remove them** (`App/AppLockCover.swift`: one window per
  app window, above every sheet, alert and menu and below the app switcher's cover). The covered window
  takes no touch, focus or VoiceOver. Duress, "Use password instead" and every sign-out drop the
  screens and their sheets before the cover lifts (`MainViewModel.keepsShellBehindLock`): the cover
  waits until the window no longer holds their pages or their `ShellMark`. Pinned by
  `AppLockKeepsPlaceTests`. Twin: Android `ui/HiddenShell.kt`.
  - Typed text, drafts and retry keys follow the login: `tokens.formEpoch()` and
    `TokenStore.formBoundaryChanged`, which an app lock does not move. A typed password or code is
    `@UntilLock`, and sign-in codes and step-up receipts stay on the session generation. A result that
    is shown once waits for the unlock, because it may be the only copy.
  - A task reads an `@UntilLock` value ONCE, before it suspends: the lock empties it mid-send.
  - A request from behind the lock fails with `KnownOfflineError(appLocked: true)`: not an outage, no
    vault answer. `boundedRead` waits for the unlock, and a warm unlock re-reads the mounted screens
    (`OfflineState.refreshAfterUnlock`). Work that opens a passkey prompt or
    a browser, or uses up a one-time code, calls `HiddenShell.awaitUnlocked` first.
  - VoiceOver announcements go through `announce()`. The microphone and camera never run behind the lock.
- **Doses scheduled ahead.** `Notify/DoseNotices.swift` (pure, `DoseNoticesTests`): after each feed
  read, `Reminders.poll` reads the regimen and `reconcileDoses` schedules the next 7 days of timed doses
  (at most 48, soonest first) and removes the ones no longer due. The id is item + day + time, so
  scheduling again replaces. The text is fixed when scheduled, so only doses in the next 24 hours name
  the item (`DOSE_NAMED_AHEAD`); later ones read as a "Keep private" item's. `TokenStore.scheduledDoses`
  records what was handed over: when the feed later lists a dose that was already shown, it is not shown
  twice. The feed stays the authority on what is on screen. The days come from the item's calendar
  reminders, so one cancelled or moved there follows. A dose logged on this phone and not sent yet takes
  its notice down through the offline queue (`doseCovered`, `takenDown`), and a log that is undone or
  refused brings it back; every send of a dose ends in a poll. A failed regimen read leaves what is
  waiting. Sign-out, a family switch and a session end remove everything; an app lock keeps the waiting
  doses only when all of them carry the neutral copy, and those have no "✓ Taken". Every add goes
  through `ReminderPublication`.

- **Refusal codes.** `Data/SessionEnd.swift` `RefreshRefusal` ↔ Android `data/SessionEnd.kt`: the
  `detail.code` of `/auth/refresh`'s JSON 401/403 (`refresh_expired`, `revoked`,
  `device_revoked`, `invalid`, else `.unknown`, treated as a revocation). `keepsOfflineData` is
  true only for `refresh_expired`.
- **Held vault.** On `refresh_expired` the repository's `retainOfflineVault()` calls
  `OfflineVault.hold()`: the snapshot and unsent queue stay on disk under a `held.json` marker
  (no active marker, so nothing reads, replays or sweeps them) and the Keychain vault key is kept.
  On the next sign-in `reconcileHeldVault` releases it (`release`) for the SAME user and schedules
  the replay, or silently wipes it for a different user. Every other refusal wipes, as do logout,
  duress, account close and an environment switch (`wipeOfflineVault` → `wipeAll`);
  `discardSessionData` wipes only when nothing is held. Cancel on the sign-in form and Sign out on
  the unreachable screen (`signOutUnreachable`) hold claimed data again through `abandonSignIn`, until the app opens (`endClaim`).
  A claim is refused once its login is ending, and `endExpiredSession` lets nothing write to the
  vault until the tokens are gone. A sign-in cancels and waits for an unlock still reading its
  session (`unlockTask`). Lock order: `TokenStore`, then the publication guard, then the vault.
  The workout draft is held with it (`keepUnsentWork`, Android `unsentWork`, which also keeps the
  recorded route) and given back by `reconcileHeldVault`; a new per-login store holding what the
  person typed goes there too.
- **Durable native refresh.** `native_credentials_v1` holds the full record (server identity,
  refresh generation/deadlines, pending request id and superseded flag). Lock-mode records omit
  access. The real unlock's biometric key or PIN seals `prepareRefresh` BEFORE the native POST;
  `saveRefreshed` commits the sealed successor BEFORE publishing access or resolving waiters.
  Crypto preparation runs off the mutation lock, followed by owner/canonical-item revalidation.
  Storage/seal failure preserves the predecessor and offers Retry. Disarm preserves refresh-only
  pending state; startup resolves it before `/me` or queued writes.
- **One flight.** `ApiService.refreshSession` binds its URL to the captured API base and joins
  `TokenStore.refreshSingleFlight`, keyed by local generation and exact refresh identity. The
  independent worker is bounded at 20 s; repository waiters leave at 4 s without cancelling it.
  The 429/503 auth cooldown remains owner-keyed, carries retry metadata and keeps the same pending id.
- **Superseded recovery.** Fixed JSON 409 `refresh_superseded` rereads a newer durable same-login
  owner once, or persists sign-in-required. The explicit `beginReauthentication` action calls
  checked `retainForReauthentication`: write held marker, remove active marker, then invalidate
  queues and clear auth. Marker failure keeps credentials, ciphertext, key and usable queue
  instances for Retry; it never falls back to destructive `hold()`. A background write
  can make the scope active again before the old guard is retired, so it is held once more after
  that. Existing same-/different-user
  `/me` reconciliation and cancelled-sign-in retention stay binding.
- **Reserved refusal cleanup.** Verified expiry holds before credential removal; other verified
  refusals retain the existing wipe policy. Vault IO runs outside the token monitor. Detach old
  publication guards under the owner fence, cancel off-lock, and require scoped cleanup success
  before clearing. Final worker/widget invalidation shares that fence, including headless calls.
- **Credential-change fence.** `DossierMDRepository.changePassword` opens
  `TokenStore.beginCredentialChange` before the call: a `revoked` refusal from a request still in
  flight under the old token is held (the request fails as unreachable) until the new pair is
  published. `endCredentialChange` applies it only if nothing was published and no
  change is unsettled. `sendPasswordChange` seals a change ID first (`beginChange`, through `sendChange`); after a
  lost answer the next refresh carries it, also after a restart, and brings the session the change
  issued or rules the change out (`PasswordNotChanged`). Twin: Android, `PasswordChangeLostAnswerTests`.
- **Copy.** `MainViewModel.sessionExpiredKeepsEntries` ↔ Android `SESSION_EXPIRED_KEEPS_ENTRIES` and
  `MainViewModel.sessionExpired` ↔ Android `SESSION_EXPIRED` (`ui/MainViewModel.kt`), chosen by
  `expiredSessionCopy()` over `holdsOfflineDataForSignIn()` on both. Keep the strings identical.
- **One form-write primitive.** Every create/edit sheet goes through `UI/WriteSubmit.swift`
  `runFormWrite` (bounded at `OfflinePolicy.formWriteDeadline`) with its idempotency key and busy
  guard in `CreateSubmit` (`Screens/WriteDialogs.swift`); twin Android `ui/FormWriteState.kt`.

## Password-never-sent sign-in and key custody (TNO) — iOS specifics

Twin: Android `data/DossierMDRepository.kt` / `security/VaultCustody.kt`, web `lib/vaultCustody.ts`.

- **Sign-in** is `LoginScreen` (`App/AppRoot.swift`): one form that fits a phone, and one short screen
  per other step (`Screens/SignInSteps.swift`, all in the `AuthStep` frame). It, sign-up and the reset
  screen are drawn on `signInCover()` (`UI/SignInCover.swift`), the homepage's deep green in both
  themes. A new way in gets its own step, never another block on the form.
- **Pin check on every sign-in round.** `MainViewModel.serverKeysVerified` runs before login,
  sign-up, the TOTP step and the passkey step send anything: an unpinned server asks for first-use
  confirmation (the alert in `App/AppRoot.swift`), a mismatch is a hard refusal with no way to
  accept it, and a check that fails refuses. Without a verified pin `VaultCustody` caches no epoch
  and seals no grant. Pins come from the bundled `shared/tno-pins.json` (primary OR any
  `*_backup_*` entry) or a confirmed first-use pin; a pinned host with no recovery hash seals no
  escrow.
- **A vault that stays locked fails the sign-in.** `DossierMDRepository.VaultUnlockError` (key
  bundle unreadable, failed verification, or a second factor that outlived its 5-minute pending
  key) is handled by `MainViewModel.vaultUnlockFailed`: the saved session is abandoned and the form
  says why. Never `try?` around an unlock.
- **The account password is never sent.** `ApiService.encodeBody` turns
  any `AccountPasswordBody` carrying a password into the web's proof
  (`Security/OpaqueAccount.swift`, `POST /auth/opaque/reauth/start` run on the device;
  `opaque_ceremony_id` + `opaque_ke3`, the password emptied, or dropped where
  `omitsPasswordBesideProof`). A wrong password is caught on the device and reads as the server's
  400. Change password (`repo.changeOpaquePassword`) and change email (`repo.opaqueEmailChange`)
  have their own flows; an account with a Secret Key is refused (`OpaqueAccount.Refusal`). A new
  password-bearing DTO must conform to `AccountPasswordBody`. Twin: Android
  `OpaquePasswordProofInterceptor`.
- **Sign-up** is `Screens/SignUpScreen.swift` (twin: Android `ui/SignUpScreen.kt`, web
  `pages/RegisterPage.tsx`), shown by `AppRoot` while `MainViewModel.signupOpen`: the live
  `GET /auth/account-policy` (`accountAcceptance` sends its versions, never constants; a closed
  server shows `signup_closed_message`), the server-key check (`signUpKeysVerified`),
  `repo.startSignup`, the emailed code when the start says `verification_required`
  (`finishSignup` with `email_code`; `signUpFailure` reads refusals by `detail.code`), then the
  recovery phrase shown once before `signedUp`. The "Use your recovery phrase" step opens `/recover`
  on the chosen server (`ApiEnvironment.recoveryUrl`, twin of Android `loginRecoveryUrl`).
- **Background writes carry no keys.** Inside `ApiService.$backgroundWrite.withValue(true)` (the
  BGTask syncs in `Notify/Reminders.swift`, HealthKit delivery in `Health/GlucoseObserver.swift`)
  every non-GET request goes out with no `X-Vault-Grant` and no keyed 428 re-send.
  `X-DossierMD-Background-Write: 1` (`backgroundWriteHeader`) is SENT ON THE WIRE for
  `POST …/measurements` and `POST …/measurements/batch` (`takesBackgroundWriteMarker`; `batch` /
  `batchDevice` pass it): the server takes a keyless write only from a request that carries it.
  One exception, as on Android: overwrites of a custom series or a step total (`needsVaultKeysToReplace`) go up
  apart with `keyless: false`, and a 428 there holds them (`HealthSyncResult.heldForKeys`) and the
  cursor until a sync that has the keys. "Re-import" sends every row that way, and so does the first sync after a sign-in, with `keep_stored`: the server leaves out what it has, so the person's corrections stay. A HealthKit query that failed (`healthReadResult`) also holds the cursor. The sync sends while it reads (`readSamples(emit:)`, a week of one type at a time), because a year does not fit in memory; `healthUploadCut` keeps the readings of one moment in one upload. One sync runs at a time (`healthSyncLease`). Any other background write (sleep entries, health sources) goes keyless without the marker,
  is refused, and waits for a foreground sync.
- **Apple Health in two steps.** `syncHealthNow` sends the last days first (14 on a first sync, 3 later),
  and then the app, never a background run, sends what was written since the last look (`catchUpHealth`):
  at first the whole year, later what an app wrote late. Each type has its own HealthKit anchor in
  `TokenStore.healthCatchUp`, saved only once everything before it is sent, so a sync that is cut short or
  cancelled ("Cancel sync") goes on there. A type that gave nothing yet keeps no anchor, so one the person
  allows later gets its whole year. Those rows go up with keys and `keep_stored`; a late sample of a total or
  of sleep only names its day (`HealthCatchUp.days`/`nights`), which is then read whole. "Re-import" touches no anchor.
- **Journal prose.** `journalSealAuthor` is the one rule for which journal is sealed: the person's own,
  shared or not (only `UI/JournalShare.swift` sends its words readable, after a yes on this device);
  `DossierMDRepository.sealedJournalBody` seals for the family and person like the screen does; a
  dictated note for a sealed journal leaves as the day's WHOLE sealed prose
  (`sealDictatedNotes`, UI/VoiceCard.swift: a live `rawApi` read of the day, opened, the note
  added after a blank line), because the server replaces sealed prose; with no key it is refused
  with `JOURNAL_KEY_LOCKED`, with an unreadable day with `VOICE_JOURNAL_DAY_UNREAD`.
- **Copy.** No "zero-knowledge" / "end-to-end encrypted" wording anywhere under `ios/DossierMD`
  (comments included): `tests/test_client_encryption_claims.py`. The custody card's strings are
  the web card's (`SecurityCards.tsx` "Getting back into your account").
- **72-hour recovery.** `UI/RecoveryEscrow.swift` (twin of web `lib/recoveryEscrow.ts`, fixture
  `tests/fixtures/recovery_escrow_v1.json`), `Data/RecoveryEscrowDevice.swift` (Keychain item
  `recovery_escrow_v1`: seed, email, user id, hold id, release time; deliberately NOT in
  `TokenStore.clear()`'s list, so it survives sign-out; a start's unconfirmed key waits in the
  separate item `recovery_escrow_draft_v1`; both written by `KeychainStore.putData`, update then
  add, never delete first), `Data/OpaqueReset.swift` (the OPAQUE reset
  the finish runs with `recovery_grant`), `Screens/RecoveryEscrowScreen.swift` (opened from the
  sign-in screen's `RecoveryWaitingNotice`). The release is asked for only by Finish or Check again.
  The start (`RecoveryEscrowStartSection`) is part of the reset screen below.
- **Reset links** (twin Android, by name). `Screens/ResetPasswordScreen.swift` opens from
  `PendingReset`: a universal link (`applinks:` in `project.yml`, checked again by
  `resetLinkFromUrl`), or a link pasted on the sign-in screen (`resetTokenFromLink`), which is the
  only way in on a self-hosted server. It covers the app lock and touches no session.
- **Emergency keys only against approved settings** (twin web/Android by name).
  `OutwardSeal.checkEmergencyApproval` runs before any emergency key is made: a human save passes
  `submitted` to `OutwardShares.rekeyEmergencyGrant` (or edits through `editEmergencyGrant`, settings
  and keys in one update) and seals a fresh approval; the automatic `/outward/pending` pass passes
  none and must open the grant's `sealed_approval`, else no keys and the row reads
  `EMERGENCY_REVIEW_REQUIRED` with Review (`Screens/BreakGlassPanel.swift`). The contact family is
  always `ConnectionOut.other_family_id`, never this family. The own safety code comes only from the
  vault seed this device holds (`OutwardShares.ownSafetyCode`). The save is bound to
  the contact key `GrantDialog` showed (`shownContactKeySha256`, never refetched); approvals carry a
  `seq`, and `Data/EmergencyApprovalSeqs.swift` remembers the highest per user and grant (cleared in
  `LocalPHI.clearAll`), so the automatic pass refuses an older one; it also remembers the highest key
  epoch (after a save lands, or on an accepted snapshot prepare), so keys go above it and an older
  snapshot prepare seals nothing; only `can_set_keys` (the
  creator) gets Review, the keyed edit and the automatic rekey.
- **Tests** sign in through `DossierMDTests/OpaqueLoginStub.swift` (fixed client randomness in
  DEBUG builds + the recorded KE2 of `tests/fixtures/tno_crypto_vectors_v1.json`).

## Client signal and "Update required" (ADR-0062)

Twin: `app/services/client_signal.py` ↔ web `lib/clientSignal.ts` ↔ Android `data/ClientSignal.kt`
↔ `Data/ClientSignal.swift` (pure, Foundation only); fixture `tests/fixtures/client_signal_v1.json`,
a test-bundle resource read by `ClientSignalTests.swift`.

- **Every DossierMD request carries the signal.** `stampClientSignal` (`Data/ApiService.swift`) sets
  `X-Client: ios`, `X-Client-Version` (the bundle's `CFBundleShortVersionString`, `CLIENT_VERSION`)
  and `X-Client-Capabilities`. It is called from `ApiService.makeRequest` (every typed call, upload,
  download, stream, refresh and queued replay) and the realtime stream in `Data/RealtimeClient.swift`.
  Build constants only. A new request path to DossierMD goes through `makeRequest`; a third-party
  request (LibreLinkUp) never gets these headers. The widget extension has no network client.
- **The 426.** DossierMD's own JSON 426 `client_upgrade_required` is detected in ONE helper,
  `ApiService.throwIfUpgradeRequired` (called by `dataResponse` and `streamRequest`): it raises
  `ClientUpgradeState` and fails the call as `ClientUpgradeRequiredError`, which
  `OfflinePolicy.isTransportFailure` counts as "could not ask". So a read falls back to the vault, a
  quick-log is queued, a replay drain stops with every entry live, and a refresh is `.unreachable`.
  It never ends a session and clears nothing. Any other 426 stays an ordinary `ApiError`.
  Twin: Android `ClientSignalInterceptor` / `ClientUpgradeRequiredException`.
- **The state.** `Data/ClientUpgradeState.swift` (`required`, `raise`, `clear`; twin Android
  `ClientUpgradeState`) is memory only: a relaunch asks the server again. Also raised by the start
  check (`AppRoot`'s `.task`, at launch and on each return to the foreground, through
  `DossierMDRepository.checkClientPolicy`: public `GET /client-policy`, no Authorization, bounded by
  `OfflinePolicy.sessionDeadline`, any failure does nothing) and by `requireKnownTnoMode`
  (`checkServerKeyPin`: a `tno_mode` other than "enforce" refuses the sign-in round with
  `SERVER_NEEDS_NEWER_APP` before a credential is sent).
- **The screen.** `Screens/UpdateRequiredScreen.swift` is the one canonical view; `AppRoot` shows it
  INSTEAD of everything else (lock screen included) while the state is set. "Check again" re-reads
  the policy (`ClientUpgradeState.checkAgain`). `APP_STORE_URL` is nil until the app has a store
  listing, and the store button is hidden while it is (tracked as an issue).
- **View offline copy.** `ClientUpgradeState.viewingOffline` (memory only; `viewOffline()` sets
  it, `leaveOffline()` and `clear()` reset it, `raise()` leaves it) lets a signed-in person read
  the copy saved on this device. Root rule: `blocksApp` (`required && !viewingOffline`), or
  required and signed out, shows the screen; otherwise the normal tree, so the lock screen and
  session checks still come first. The button (`update.offline`) shows only when
  `DossierMDRepository.canViewOfflineCopy()` is true: credentials present, refresh-only or
  locked, AND an `ME` snapshot in the active vault scope. While viewing, `OfflineState` is marked
  offline (the existing known-offline mode) and `ApiService.refuseWhileViewingOffline` throws
  `KnownOfflineError` before dispatch for EVERY request except `/client-policy` (called first by
  `execute`, `streamRequest`, `replayQuickLogReceipt`; `refreshSession` returns `.unreachable`
  before preparing anything). Reads come from the vault, quick-logs queue, nothing else is sent.
  `MainShell` shows `UpdateRequiredOfflineBanner` (`update.offline.banner`, action
  `update.offline.back`) INSTEAD of `OfflineBanner`. A new request path must call
  `refuseWhileViewingOffline` too.
- **Family key epoch (428 `vault_key_epoch_mismatch`).** `isVaultKeyEpochMismatch` /
  `VAULT_KEYS_CHANGED` live in `Data/ClientSignal.swift` (same fixture). `ApiService`'s keyed
  re-send (`resendWithVaultKeys`: each vault code answered once per request, the scopes added up,
  export orders included) handles the code through
  `familyKeysRefreshed`: at most ONE `GET /auth/vault-keys`, taken through
  `VaultCustody.refreshFamilyBundle` (the unlock function `unlockFromVaultKeys` with `onlyFamily`:
  same pin, epoch, signature and AAD checks; only that family; never a lower key epoch), then ONE
  re-send with a fresh grant. No fetch when another request already brought the newer bundle, or
  once the prompt shows that need. `streamRequest` answers the vault codes the same way. If no
  newer bundle is held afterwards, or the re-send gets the same code, `execute` throws
  `VaultKeysChangedError` (`VAULT_KEYS_CHANGED`): never a session end, nothing wiped. The replay
  path keeps its 428 (`replayAwaitsVaultKeys`). **Limit:** the user's private keys are not kept after
  sign-in, and the app has no demo session (`VaultCustody.acceptDemoBundles` stays false), so a
  member family's rotated wrap needs the password: `VaultUnlockPrompt` asks for it in place and
  never ends the session. `unlockFromVaultKeys` opens each family's copy on its own; one that
  doesn't open, or that an owner still has to share (`pending_family_keys`), is kept as
  `VaultUnlockPrompt.blockOf`, and `UI/FamilyKeyGate.swift` replaces that family's pages only.
  `loadSession` in the foreground takes a vault 428 on the family's people as `Session.selfLocked`
  (the person is unknown), so sign-in still opens the app; the shell reads the session again once
  the key is here. Until it has, `SelfPendingPage` stands in for the pages (`selfPending`): a page
  would take the family's first person for the login's own. Offline the page is a
  chooser instead (`ChoosePersonPage`): a saved copy that names nobody as the login's own is
  `Session.selfUnknown` too, because only the server can say that a login has no person. While it
  is, nothing falls back to the family's first person: the chosen one (`ActivePerson.standInId`,
  someone shared from another family only when there is nobody else) ends the wait. A fallback for a new entry is
  `Session.defaultPersonId`, never `selfMemberId` alone. Every
  unlock, a full sign-in included, refuses a bundle below the held epoch or below the per-login floor
  (`keyEpochFloorKey` in `UserDefaults`, kept across sign-out).

## Offline write queue: "cannot open" is never "empty"

Twin: Android `data/offline/OfflineQueue.kt` / `VaultKey.kt` (same names).

- **Key.** `VaultKey.get()` creates a key ONLY when the Keychain answers `errSecItemNotFound`
  (`VaultKeyRead`: `.key` / `.absent` / `.cannotOpen`, decided by the pure `keyRead(status:data:)`
  and `resolve(_:create:)`). Any other status, or an item that is not 32 bytes, is cannot-open:
  `get()` returns nil, nothing is created, and `createKey` no longer deletes first.
- **Queue file.** The sealed plaintext is `{"schema_version": 1, "entries": [...]}`
  (`QUEUE_SCHEMA_VERSION`); a bare array is the pre-version layout and is read, then written back
  versioned by the next mutation. `QueueOpen`: file absent is `.empty`; present but not decryptable,
  not parseable, at a newer schema version, or with an unreadable key is `.cannotOpen`. Then the
  file stays byte for byte, every mutation throws `QueueCannotOpenError`
  (`QUEUE_CANNOT_OPEN_MESSAGE`), nothing is held in memory, and every access tries the read again.
  One undecodable ENTRY is kept raw and written back after the readable ones on each rewrite; the
  readable entries load and replay, and `.entries(live, unreadable:)` lists it (never `.empty`).
- **Discard.** `.cannotOpen(damage:)` names a `QueueDamage` only when no later read can succeed; nil is
  a phone still locked, a Keychain that did not answer or a newer build's file, and offers nothing.
  `OfflineQueue.discardUnreadable(_:)` deletes exactly the damage the confirmation named, checked
  again under the queue's lock, and keeps every readable entry. Nothing calls it without a tap.
- **Journal drafts** exist only on this device, so they are read with `OfflineVault.open` (`SavedFile`:
  absent / opened / cannot open, damaged or not), never `read`. `DossierMDRepository.journalDrafts` lists every day from the
  files on disk; `openJournalDrafts` splits off the days that do not open. `JournalScreen` shows a
  line for each, never writes or removes that day's file, and offers a confirmed
  `discardJournalDraft` only when it is damaged. Twin: Android, same names.
- **Saved copies.** A snapshot that is there and cannot be opened throws `SavedCopyUnreadableError`
  (`ReadFailureKind.savedCopy`), never "nothing saved".
- **Wipes** go through `OfflineVault.wipe` / `wipeAll`, which delete the file whatever its state.
- **Surface.** `UnreadableQueueNotice` in `MainShell`'s banner area shows
  `QUEUE_CANNOT_OPEN_MESSAGE` or the count (`OfflineQueue.unreadableNow()`, memory only) and the
  discard. Every sign-out confirm, the change-email and change-password dialogs and the lock screens
  take their line from `MainViewModel.signOutQueueLine()`, never from a count alone.

## Email in (Inbox) — iOS specifics

A port of the Android Inbox wiring; names follow `ios/PORTING.md`. Architecture:
`app/CLAUDE.md` → "Architecture: email in (forwarded mail → Inbox)".

- **Screens:** `Screens/InboxScreen.swift` is routed by `App/RouteBuilder.swift` (`inbox`,
  `inbox/<id>`) inside `RequireFlag("email_in", …)`, with the canonical manage-features
  callback. `email_in` fails closed in `operatorFlagValue`.
- **Notifications:** `App/NotificationRoutes.swift` maps `inbox` and `inbox_held`;
  `inbox/<id>` stays accepted by `isAllowedPendingRoute` for OS-notification taps.
- **Attention count:** ready + held + failed shows in `App/MainShell.swift`'s menu badge
  (accessible "{n} waiting") and a `Screens/DocumentsScreen.swift` banner. Failed reads
  remain unavailable, never an empty Inbox.
- **Filed emails:** `DocumentPreviewCard` in `Screens/DocumentsScreen.swift` uses
  `emailPreviewText(bytes:)` → `UI/EmailPreview.swift` `parseEmail`; `Screens/EmailViewer.swift`
  uses the same helper. Private `.ics` parts are fileable opaque attachments with no preview.
- **Proposals:** edited through `AddEventDialog(draft:)`, in their own zone without
  conversion; `proposalZoneNote` labels a zone different from the account zone. Held items
  alone show `trustNote`.
- **Records:** the "Add to your records" section in `Screens/InboxScreen.swift` (twins in
  `UI/Inbox.swift`) renders from `can_add` AND the composed `insurance`/`medications` flags, and
  stays while drafts exist even when nothing is left to offer (no Add button then).
  Records are confirmed in their canonical editors in draft mode (person picker hidden, no API
  call): `AddEventDialog(draft:)`, `ClaimDialog`/`ExpenseDialog` (`Screens/InsuranceDialogs.swift`)
  and `AddSupplementDialog`/`EditSupplementDialog` (`Screens/SupplementDialogs.swift`). An update
  draft holds `changedFields(target, body)` as `[String: JSONValue]` (only what changed, `.null`
  for a clear, encoded explicitly — synthesized Codable would drop it). In draft mode the
  medication editors hide Keep private; the Change picker leaves private medications out
  (`PRIVATE_MEDICATIONS_NOTE`). Update pickers load only once opened. Insurance rows with a `document_id` show "Attached file", which
  opens the document detail.
- **Settings:** `Screens/EmailInSettings.swift` is embedded in `Screens/SettingsScreen.swift`
  only with `email_in` and write access, and in the empty `Screens/InboxScreen.swift` so the
  user turns Email in on in place (twin: Android/web). Address/sender state is scoped to the signed-in
  session generation; late mutation effects are dropped after session changes. Reads use
  `LoadState`, writes use the bounded house form-write flow. "How to forward" invokes the
  Help-root callback from `App/RouteBuilder.swift`.


### File safety

File previews/saves use `UI/FileSafety.swift`, paired with TS/Kotlin goldens. `DocumentDownloadButton` binds one prepared byte value, classified UTType and opaque filename. PDF previews use bounded CoreGraphics page rasterization, not interactive PDFKit. PDF pages, photos and scans open full screen on the one `ZoomableImage` (`UI/ZoomableImage.swift`, twin of Android's); never add a second zoom. Unknown/active originals get an explicit `.bin` share button; pending uploader bytes cannot leave the app.

Every system share sheet opens through `ShareButton`/`ShareSecretButton` (`UI/SharePasswords.swift`) or `presentFileShareSheet`, so `OpenShareSheets` can close it when the app locks. Never use SwiftUI's `ShareLink`: nothing can close it, and it stays above the lock screen.
