# Architecture: onboarding (first-run setup + per-page setup)

Onboarding progress is a **synced per-user** map: `User.onboarding` (JSON `{key:
"done"|"skipped"}`, on `MeResponse`/`ProfileUpdate`, **merge**-PATCHed via
`/me` — marking one key never wipes another — synced across devices by the `profile` realtime
event, exactly like `hidden_features`). Absent key = not started; "skipped" is deliberately
distinguishable from not-started, which is why it's server-synced, not device-local (it
replaced the old per-device localStorage/DataStore dismissal). The **key registry is a twin**:
`web/src/lib/onboarding.ts` `ONBOARDING_KEYS` ↔ Android `onboarding` keys — keep them
byte-for-byte identical: `welcome` (first-run setup), `first_steps` (the list setup leaves on Home) + one per setup page (`nutrition`,
`medications`, `supplements`, `measurements`, `people`, `records`), plus `hubs`, `health_prompt`
(the card below) and `mfa_prompt` (the "Protect your health records" card, `MfaPromptCard` on web Home, Android and iOS Today).

- **First-run setup: three questions, then the app** — units, about you (birth year and sex), and what
  brings you here (`User.goals`): web `components/WelcomeSetup.tsx` ↔ Android `ui/OnboardingScreens.kt`
  `WelcomeSetup` ↔ iOS `Screens/Onboarding.swift` `WelcomeSetup`. Each question saves as it is
  answered; the last one saves the goals and `onboarding.welcome` = `done` together and opens the app.
  **Binding:** it stays this short. Anything else a new person could do goes on the first-steps list
  below, never in setup.
- **When it opens by itself**: once, for an editor (not a viewer) whose `onboarding.welcome` is unset,
  whose `User.unit_system` is null, who has accepted the "not a medical device" disclaimer, and whose
  space holds at most themselves and no record, reading, document, collection or medication. The units
  are the first thing setup saves, so an account that has them is never set up again by itself,
  whatever the reads say. A read that failed or could not run (offline) is a wait, never "nothing
  there", and the phones take "nothing" only from the server, never from a saved copy. Once open it
  stays open through a reload, a lost connection and, on Android, a turned phone. Settings → "Getting
  started → Replay setup" opens it again, and then it can be left with Back.
- **The units are required (binding)**: the first question cannot be skipped, closed or swiped away on
  any client. Until a choice is saved (`User.unit_system` with the matching `temperature_unit`) the only
  way out is "Sign out", and nothing is recorded in `onboarding.welcome`, so the next visit opens on the
  same question. The other two are optional, and a failed save of the goals offers "Open without saving".
- **Full page (binding)**: setup is a page, never a dialog or a sheet, so the empty app never shows
  behind it. The phones draw it on the deep-green cover of the sign-in screens (`SignInCover`); web uses
  the light look of its own sign-in pages. On web it is mounted once around the shell
  (`WelcomeSetupProvider` in `AppShell`), so it doesn't matter which page the person landed on; the
  phones ask from the screen a new account lands on (Android Today, iOS Me).
- **"Good first steps"**: the card on web Home (`components/home/FirstStepsCard.tsx`) ↔ Android Today
  (`ui/FirstSteps.kt`) ↔ iOS Me (`Screens/FirstStepsCard.swift`). The registry (`onboardingGoals`: web
  `lib/onboardingGoals.ts` ↔ Android `ui/OnboardingGoals.kt` ↔ iOS `UI/OnboardingGoals.swift`, vectors
  `tests/fixtures/onboarding_goals_v1.json`) picks the steps of the ticked goals and tops a short list up
  to four; steps the person can't do (a switched-off page, connecting a device without the managing
  role, adding someone in a one-person space) are left out. A step leaves the list once the account
  holds one of its kind, the card goes with the last step, and "Hide this list" sets
  `onboarding.first_steps` to `skipped`. The units save writes `first_steps` = `done`, which is what
  puts the list there: an account set up before the list existed never sees it. A failed read shows no
  card rather than a step that may be done already. Each step opens the page's own editor, never a
  second form.
- **"Bring in your health data"** (Android Today, `ui/HealthConnectPrompt.kt`): the card at the top of Today that
  asks for Health Connect access and starts the first sync. It is not a setup question, and it also asks people who
  set up long ago. It shows to an editor with their own profile, on a phone that can run Health Connect and shares
  no kind of reading yet, until "Not now" sets `onboarding.health_prompt` to `skipped`. After an answer it stays to
  say what came in, or how to allow it. Asking for access goes through `rememberHealthConnectStart` everywhere: it
  syncs only when a kind of reading was allowed, and never opens the request from a screen that was left. The
  iPhone has no such card yet; web cannot read a phone's health store.
- **Goals** (`User.goals`): a closed set `condition`/`family`/`documents`/`everyday`, deduped and
  fixed-order on write, merge-PATCHed via `/me`; NOT in the `onboarding` map, which only accepts
  done/skipped. "family" is not offered in a one-person space.
- **Targets** (set on their own pages): steps target = `MetricRange.target` for `steps` (no new storage); sleep target =
  `FamilyMember.sleep_target_min` (nullable, 240-840, `0` clears, written through the existing member
  PATCH, rides the archive/export/viewer; readers `sleepTargetMin` in web `lib/sleep.ts` ↔ Android
  `ui/SleepScreen.kt` ↔ iOS `Screens/SleepScreen.swift`, default `SLEEP_TARGET_MIN` 480).
- **Per-page first-run setup** — ONE shared component per client: web `components/PageSetup.tsx` (on
  `BlurredPreview`) ↔ Android `ui/PageSetup.kt` ↔ iOS `UI/PageSetup.swift` (both on `FirstRunCard`, which
  has no sample behind it). Shows on a page
  only when it's empty AND `onboarding[pageKey]` is unset AND the caller can edit; offers a
  focused primary CTA (the page's **existing** add/goal dialog — reused, never duplicated) +
  "Skip for now" (marks `skipped`); marks `done` when the first item is created. Wired on
  Nutrition (goals), Medications + Supplements, Measurements, People, and Medical history. (This
  is also why Medical-history gained a header add-button and Nutrition goals are reachable for a
  brand-new user — both were parity gaps.) `TokenStore.gettingStartedDismissed` is now dead
  (onboarding state moved to the synced field); left in place for a later cleanup.
