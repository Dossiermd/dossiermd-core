# Architecture: onboarding (first-run wizard + per-page setup)

Onboarding progress is a **synced per-user** map: `User.onboarding` (JSON `{key:
"done"|"skipped"}`, on `MeResponse`/`ProfileUpdate`, **merge**-PATCHed via
`/me` — marking one key never wipes another — synced across devices by the `profile` realtime
event, exactly like `hidden_features`). Absent key = not started; "skipped" is deliberately
distinguishable from not-started, which is why it's server-synced, not device-local (it
replaced the old per-device localStorage/DataStore dismissal). The **key registry is a twin**:
`web/src/lib/onboarding.ts` `ONBOARDING_KEYS` ↔ Android `onboarding` keys — keep them
byte-for-byte identical: `welcome` (the app-level wizard) + one per setup page (`nutrition`,
`medications`, `supplements`, `measurements`, `people`, `records`), plus `hubs` and `mfa_prompt`
(the "Protect your health records" card, `MfaPromptCard` on web Home, Android and iOS Today).

- **App-level welcome wizard** — a stepped, re-launchable flow over the 5 essentials
  (`buildStarterSteps`): web `components/GettingStartedWizard.tsx` (a page of its own over the hidden app) ↔ Android
  `GettingStartedCard` in `ui/OnboardingScreens.kt` (a full-screen page) ↔ iOS `Screens/Onboarding.swift` (a `fullScreenCover`).
  Auto-opens **once** for a fresh, editable, empty account when `onboarding.welcome` is unset and
  `User.unit_system` is still null (+ the `hasRealActivity` gate). The units are the first thing setup
  saves, so an account that has them is never set up again by itself, whatever the reads say; a read
  that failed or could not run (offline) is a wait, never "nothing there". Once open it stays open
  through a reload, a lost connection and, on Android, a turned phone; marks `welcome` `done`/`skipped`; re-launchable from Settings → "Getting
  started → Replay setup". Viewers excluded. **The trigger is app-level, NOT tied to one page (binding).**
  The landing screen is **Me**, not the Dashboard, so a Dashboard-only auto-open silently never fires on
  first login. Web mounts the wizard once in a `OnboardingProvider` in `AppShell` (outside the
  pathname-keyed boundary so it survives navigation) — `useOnboardingState` is the shared fresh-account
  gate, and `useLaunchGettingStarted()` reopens it from the dashboard card; Android/iOS instead land a
  fresh editable account on the **Dashboard** (`Dest.Home`) via a conditional NavHost start /
  `MainShell` init. **It chains off the "not a medical device" disclaimer** (`DisclaimerGate`,
  `User.disclaimer_acknowledged_at`): the auto-open is **gated on the disclaimer being acknowledged**, so
  accepting the tickbox flows straight into onboarding and the two modals never stack (web
  `disclaimerAcked` gate; Android/iOS `if (session.me.disclaimer_acknowledged_at == null) return` in the
  card). When you move the landing screen again, keep the wizard trigger landing-independent. **Required basics (binding):** the
  first screen asks for the measurement units (`User.unit_system`, null until chosen, saved with the
  matching `temperature_unit`) and cannot be skipped, closed or swiped away on any client: until a
  choice is saved the only way out is "Sign out", and nothing is recorded in `onboarding.welcome`, so
  the next visit opens on the same screen. Everything after it is optional. **Full page +
  self-contained flow (binding):** the wizard is a page, never a dialog or a sheet, so the empty app
  never shows behind it, and each step renders
  a **minimal quick-add form INLINE inside the wizard itself** (never a second modal, never a
  navigate) — profile/member/record/measurement/document, saving via the same API the full editors
  use, then auto-advancing. The full page editors stay canonical for detailed edits; these are
  intentionally-minimal onboarding inputs (curated field/option subsets, no logic to drift). "Skip
  step" skips only the current step (never the whole setup); "Finish later" (and Android Back)
  leaves the wizard. Never reintroduce a per-step navigate, a nested modal, or a "skip whole
  setup" button. The record step uses the app's catalogue pickers (condition/allergy: the coded
  `ConditionCodingField` on web / `ConditionCatalogSelection` on mobile, stored with
  `code_system`/`code`/`code_display`). Its Medication type saves a REAL medication (`POST
  …/supplements`, never a `medication` record) through the `MedicationStep` the goals use, over the
  name already typed; a medication counts towards the step's done check and the `hasRealActivity`
  gate on all three clients, and the type is not offered while the `medications` flag is off. The
  document step's button reads "Upload and continue" on web (Android/iOS use the form's own Save) —
  it uploads the chosen file and moves on only on success; with nothing chosen it is "Skip step".
- **Goal gate + follow-up steps**. After the five base steps the
  wizard asks which goals the user has (`User.goals`, a closed set `condition`/`family`/`documents`/
  `everyday`, deduped and fixed-order on write, merge-PATCHed via `/me`, `MeResponse.goals`; NOT in the
  `onboarding` map, which only accepts done/skipped) and then runs the follow-up steps for each
  ticked goal: condition → medication (a REAL `Supplement kind=medication` with a schedule preset) and
  one lab result; family → close relatives (person + relationship in one request) and an invite;
  documents → more uploads and the Email-in address; everyday → connect a device and targets
  (calories, body weight, workouts, steps, sleep). Visibility is the pure registry `onboardingGoals`
  (`web/src/lib/onboardingGoals.ts` ↔ Android `ui/OnboardingGoals.kt` ↔ iOS `UI/OnboardingGoals.swift`,
  vectors `tests/fixtures/onboarding_goals_v1.json`): manager-only steps (device, invite, Email-in),
  invite needs a free login seat, "family" hides on a 1-seat unit. Follow-up steps write to the user's
  OWN profile only (no person picker). One discard guard (`Discard what you've typed?`) covers Skip,
  Back and "Finish later"; the unconfirmed-save prompt wins. The run ends on a recap of what was
  saved. Web "Connect a device" leaves for the provider's sign-in, so it saves a resume marker
  (`lib/onboardingResume.ts`, sessionStorage `dm_onboarding_resume`, step keys + recap items only,
  1 hour, same user) and `/integrations/callback` returns to `/` where the wizard reopens on that step.
- **Targets**: steps target = `MetricRange.target` for `steps` (no new storage); sleep target =
  `FamilyMember.sleep_target_min` (nullable, 240-840, `0` clears, written through the existing member
  PATCH, rides the archive/export/viewer; readers `sleepTargetMin` in web `lib/sleep.ts` ↔ Android
  `ui/SleepScreen.kt` ↔ iOS `Screens/SleepScreen.swift`, default `SLEEP_TARGET_MIN` 480).
- **Per-page first-run setup** — ONE shared component built on `BlurredPreview` (one concept,
  one component): web `components/PageSetup.tsx` ↔ Android `ui/PageSetup.kt`. Shows on a page
  only when it's empty AND `onboarding[pageKey]` is unset AND the caller can edit; offers a
  focused primary CTA (the page's **existing** add/goal dialog — reused, never duplicated) +
  "Skip for now" (marks `skipped`); marks `done` when the first item is created. Wired on
  Nutrition (goals), Medications + Supplements, Measurements, People, and Medical history. (This
  is also why Medical-history gained a header add-button and Nutrition goals are reachable for a
  brand-new user — both were parity gaps.) `TokenStore.gettingStartedDismissed` is now dead
  (onboarding state moved to the synced field); left in place for a later cleanup.
