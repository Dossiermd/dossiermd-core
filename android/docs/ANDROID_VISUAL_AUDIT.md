# Android Mobile App — UI/UX Visual Audit (Agent Handoff)

> **Target repository:** `Dossiermd/dossiermd-core` (`android/app/`)
> **Audit date:** 2026-12-25
> **Audience:** Engineering / UI agent picking up fixes from this report.
> **Scope:** Phone app (`android/app/`) — all tabs, hubs, detail views, sheets, dialogs, auth/onboarding/lock flows, plus dark mode, high contrast, 2.0× font scale, and adaptive (600dp/840dp/landscape) variants. Hosted-only screens (billing/plans/referrals/support/feedback), home-screen widgets, and Wear OS (`:wear`) are excluded unless they bleed into core flows.
> **Constraint:** Audit-only handoff. No production code was modified during this audit.

---

## How to Use This Handoff

1. **Triage by severity:**
   - **P1 (User-blocking / safety / confusing bug):** An average user will get stuck, misread clinical data, hit a broken control, lose work, or be confused by jargon/broken layout.
   - **P2 (High-reach UX / polish / accessibility):** Noticeable friction, cramped/clipped layouts, inconsistent spacing/copy/buttons, missing a11y labels, or dark/large-font regressions on common flows.
   - **P3 (Minor polish / consistency):** Small visual alignment tweaks, micro-copy improvements, or design-system token/spacing drift against `android/CLAUDE.md`.
2. **Every P1/P2 finding includes:**
   - **Screen / Flow** and **Evidence** (Roborazzi snapshot filename in `android/app/src/test/snapshots/` and/or Compose source `file:line`).
   - **User impact** (what an average non-technical user experiences).
   - **Concrete fix** (exact component/file to change, plus what *not* to touch).
3. **Before editing:** Check `CLAUDE.md` (cross-platform parity with `web/` and `ios/`, `shared/TWINS.md`, canonical components) and `android/CLAUDE.md` (spacing tokens, radii, colour tokens, `AppWindows.kt` wrappers, Roborazzi golden updates via `./gradlew :app:recordRoborazziDebug`).

---

## Audit Progress & Area Index

| # | Area | Status | Findings (P1 / P2 / P3) |
| --- | --- | --- | --- |
| 1 | Auth, Onboarding, App Lock & Offline Entry | Done | 2 P1 · 4 P2 · 2 P3 (8) |
| 2 | Main Shell, Today Dashboard, Me, Calendar, Reminders & Inbox | Done | 3 P1 · 6 P2 · 1 P3 (10) |
| 3 | Quick Add Sheet, Voice Capture & Entry Forms/Dialogs | Done | 3 P1 · 2 P2 · 1 P3 (6) |
| 4 | Track Library & Hubs (Measurements, Regimen, Exercise, Nutrition, Sleep, Cycle, Journal, Episodes, Assessments, Treatments, Growth, Newborn, Pregnancy) | Done | 3 P1 · 6 P2 · 2 P3 (11) |
| 5 | Records & Clinical Views (Documents, Labs, Allergies, Immunisations, Screening, Travel, Care Team, Insurance, Condition Hubs, History, Genetics, Family Tree, People, Caregiver, Search, Assistant) | Done | 2 P1 · 6 P2 · 1 P3 (9) |
| 6 | More, Settings, Sharing, Reports, Connections, Integrations, Devices, Portability, Users, Audit, Security, API Keys, AI Assistants, Data Quality, Year Review & Help | Done | 3 P1 · 4 P2 · 1 P3 (8) |
| 7 | Cross-Cutting, Accessibility, Variants (Dark / High-Contrast / 2.0× Font / Adaptive) & Uncovered Screens | Done | 1 P1 · 5 P2 · 0 P3 (6) |
| **Total** | **All phone screens & flows** | **Complete** | **17 P1 · 33 P2 · 8 P3 (58 findings)** |

---

## Findings by Area

---

## Area 1: Auth, Onboarding, App Lock & Offline Entry

**Reviewed snapshots:** `screen-login-redesign.png`, `screen-login-redesign-error.png`, `login-other-ways-light.png`, `login-own-server-light.png`, `signup-form-light.png`, `onboarding-profile-failure.png`, `disclaimer-light.png`, `screen-pin-lock-redesign.png`, `screen-pin-setup-redesign-large-text.png`, `screen-biometric-lock-redesign-large-text.png`, `unreachable-redesign.png`, `recovery-words-redesign.png`.
**Cross-referenced source:** `AuthScreens.kt`, `SignUpScreen.kt`, `OnboardingScreens.kt`, `UpdateRequiredScreen.kt`.

### P1 — User-blocking / misleading

1. **Onboarding Step 1 promises a photo uploader that does not exist on the step**
   - **Screen / Flow:** Getting Started Wizard → Step 1 ("Complete your profile")
   - **Evidence:** `onboarding-profile-failure.png`; `OnboardingScreens.kt:189` (`"Add a photo, birth year or sex so your record feels like yours."`) vs `OnboardProfileForm` (`OnboardingScreens.kt:553–580`), which only renders `Birth year` and 4 sex chips.
   - **User impact:** A brand-new user is told to add a photo and sees no avatar/photo control anywhere on the screen, making the first screen of onboarding feel broken.
   - **Fix:** Either add the shared avatar photo picker to `OnboardProfileForm`, or change the step blurb at `OnboardingScreens.kt:189` (and its web/iOS twins in `GettingStartedWizard`) to `"Add your birth year or sex so your record feels like yours."`. Do not change `profileDone` (`self.has_photo || ...`) since users who already uploaded a photo via People should still count as done.

2. **PIN setup sheet clips explanatory copy behind the sticky action buttons at 2.0× font scale**
   - **Screen / Flow:** Settings → Security → Set a PIN (large font)
   - **Evidence:** `screen-pin-setup-redesign-large-text.png`; `PinSetupSheet` in `AuthScreens.kt` (around line 680+).
   - **User impact:** At 2.0× font scale, `"It must differ from your real PIN"` is sliced mid-glyph against the top edge of `Turn on PIN lock` with no divider or scroll fade, and the primary button looks visually active/enabled even while `PIN` and `Confirm PIN` are empty.
   - **Fix:** Add a `HorizontalDivider` + bottom content padding (`12.dp`) inside the scrollable body above the sticky footer in `PinSetupSheet`, and verify whether `Turn on PIN lock` should be disabled until both fields meet `PIN_MIN_DIGITS` (or show clear inline validation on tap).

### P2 — High-reach UX / accessibility / consistency

3. **Sex selector on Onboarding Step 1 has no field label**
   - **Screen / Flow:** Getting Started Wizard → Step 1 ("Complete your profile")
   - **Evidence:** `onboarding-profile-failure.png`; `OnboardProfileForm` (`OnboardingScreens.kt:553–580`).
   - **User impact:** `Birth year` has a visible label above the field, whereas the row of chips (`Female`, `Male`, `Intersex`, `Unknown`) appears unlabeled below it. Screen-reader users also lack a group label explaining what the chips set (biological sex vs gender).
   - **Fix:** Add a `Sex` (or `Biological sex`) label above `ChipRow` matching `DossierTextField`'s label style, and group the chips with a semantic description.

4. **Onboarding error message uses raw red text and omits recovery guidance**
   - **Screen / Flow:** Getting Started Wizard → Step 1 failure state
   - **Evidence:** `onboarding-profile-failure.png`; `OnboardingScreens.kt:557` (`Text(it, color = MaterialTheme.colorScheme.error)`).
   - **User impact:** `"Couldn't save. Your fields are unchanged."` violates `android/CLAUDE.md` ("Tone tokens are fills or glyphs, never text colour"; "Errors: Say what failed, whether the data is safe, and what the one action is"). It tells the user fields are unchanged but gives no next action ("Check your connection and try again").
   - **Fix:** Render inline errors using the shared toned error banner / `FormActionMessage` component and include a concrete next step (`"Check your connection and tap Save again."`).

5. **Button corner radius and alignment drift across Auth, Onboarding, Lock, and Disclaimer**
   - **Screen / Flow:** Login (`12.dp`), SignUp (`12.dp`), Onboarding `OnboardSaveButton` (default Material 3 pill `999.dp`), Disclaimer (`999.dp` pill), Lock `Unlock` (`999.dp` narrow pill), Unreachable `Try again` (`999.dp` narrow pill).
   - **Evidence:** `screen-login-redesign.png`, `signup-form-light.png`, `onboarding-profile-failure.png`, `disclaimer-light.png`, `screen-pin-lock-redesign.png`, `unreachable-redesign.png`; `OnboardingScreens.kt:534`, `AuthScreens.kt:144,340`.
   - **User impact:** Buttons look like they come from two different design systems (rounded rectangles on Login/SignUp vs full capsules on Onboarding/Lock/Disclaimer). On Onboarding Step 1, `Skip step` (`OnboardingScreens.kt:408`) sits indented left under a full-width pill `Save` button, creating awkward visual misalignment.
   - **Fix:** Standardize primary `Button` shape to `RoundedCornerShape(12.dp)` (per `android/CLAUDE.md`: `"12dp controls, 999dp pills"` — pills are status tags/chips, not primary action buttons) across `OnboardSaveButton`, `PinLockScreen`, `BiometricLockScreen`, `DisclaimerDialog`, and `UpdateRequiredScreen`. Center `Skip step` or flush-align it with `contentPadding = PaddingValues(0.dp)`.

6. **Disabled primary buttons on SignUp, Disclaimer, and Lock screens have very low contrast**
   - **Screen / Flow:** Create your space (`Continue`), Before you start (`I understand — continue`), Lock screens (`Unlock`).
   - **Evidence:** `signup-form-light.png`, `disclaimer-light.png`, `screen-pin-lock-redesign.png`, `screen-biometric-lock-redesign-large-text.png`.
   - **User impact:** On light cream (`disclaimer-light.png`, `screen-pin-lock-redesign.png`), disabled button text is faint grey on light grey, making it hard for low-vision users to even read what the button says before enabling it. On `BiometricLockScreen` (`AuthScreens.kt:146`), if `activity == null` or while unlocking, the button appears disabled without explaining why.
   - **Fix:** Raise disabled button label alpha/contrast in `Theme.kt` / `ButtonDefaults` so disabled labels remain legible, and on `BiometricLockScreen` show a brief status line if biometric hardware is unavailable.

### P3 — Minor polish

7. **Onboarding progress bar shows Material 3's default stop-indicator dot and orphan-wraps `"7."`**
   - **Screen / Flow:** Getting Started Wizard header
   - **Evidence:** `onboarding-profile-failure.png`; `OnboardingScreens.kt:365–366`.
   - **User impact:** `"Step 1 of 7."` wraps `"7."` onto a line by itself, and `LinearProgressIndicator` draws a tiny teal dot at the right end of the track (`drawStopIndicator` default in M3 1.3+).
   - **Fix:** Pass `drawStopIndicator = {}` to `LinearProgressIndicator` and use a non-breaking space (`Step\u00A0${stepIndex + 1}\u00A0of\u00A0${steps.size}.`) so the step number never orphans.

8. **Login password helper link changes label unpredictably (`Forgot password?` → `Reset password`)**
   - **Screen / Flow:** Login screen normal vs error state
   - **Evidence:** `screen-login-redesign.png` vs `screen-login-redesign-error.png`; `AuthScreens.kt:524`.
   - **User impact:** Minor cognitive flicker when the link text rewrites itself after a typo, even though both open the exact same `SignInStep.FORGOT` screen.
   - **Fix:** Keep one consistent label (`"Forgot password?"`) or ensure the error copy matches the exact link label.

---

## Area 2: Main Shell, Today Dashboard, Me, Calendar, Reminders & Inbox

**Reviewed snapshots:** `screen-today.png`, `screen-today-large.png`, `screen-home.png`, `screen-edit-today.png`, `screen-me.png`, `screen-calendar.png`, `tab-bar.png`, `tab-bar-2x.png`, `notifications-redesign.png`, `actual-shell-flags-pending-inbox.png`.
**Cross-referenced source:** `TodayScreen.kt`, `MeScreen.kt`, `CalendarScreen.kt`, `InboxScreen.kt`.

### P1 — User-blocking / confusing

1. **Today's Sleep card repeats `"Asleep time not recorded"` verbatim as both headline and subtitle**
   - **Screen / Flow:** Today → "THE DAY SO FAR" → Sleep card
   - **Evidence:** `screen-today.png`, `screen-today-large.png`; `TodayScreen.kt` (sleep day-so-far tile builder).
   - **User impact:** The large bold headline reads `"Asleep time not recorded"` (wrapping onto 2 lines) and the supporting line immediately beneath it repeats `"Asleep time not recorded"` word-for-word. Looks like a rendering bug and wastes vertical space.
   - **Fix:** When sleep duration is absent, show `"—"` or `"Not recorded"` as the figure and a helpful supporting line (`"Log last night's sleep"` or `"No sleep entry for last night"`), never duplicating the same string in both slots.

2. **Quick Log tiles reuse identical icons for distinct actions (`Weight` = `Reading`; `Medication` = `Dose` = `Supplement`)**
   - **Screen / Flow:** Today → "QUICK LOG" row
   - **Evidence:** `screen-today.png` (`Weight` & `Reading` both show the monitor-pulse glyph; `Medication` & `Dose` both show the pill-bottle glyph), `screen-home.png` (`Medication`, `Dose`, and `Supplement` all show the exact same pill-bottle glyph); `TodayScreen.kt:967` (`QuickLogTile`) + `QuickAddTargets.kt`.
   - **User impact:** An average user scanning Quick Log cannot visually distinguish "add a new medication to my list" (`Medication`) from "mark a dose taken" (`Dose`) or "log a supplement" (`Supplement`). Identical icons + single-word nouns invite wrong taps.
   - **Fix:** Assign distinct `Icons.Outlined.*` glyphs per quick-log target (e.g., scale/straighten for `Weight`, monitor for `Reading`, check-circle/medication-liquid for `Dose`, add-box/medication for `Medication`, eco/spa for `Supplement`) and clarify ambiguous labels (`"Log dose"` vs `"New med"`).

3. **Cycle card (`Log a cycle day — periods, symptoms, intimacy`) displays by default for male household members on Today**
   - **Screen / Flow:** Today → "CYCLE" life-stage card
   - **Evidence:** `screen-today.png` and `screen-home.png` (selected person is `Robert`, yet the bottom card prompts `"Log a cycle day — Nothing logged yet · periods, symptoms, intimacy"`); `TodayScreen.kt:792–796`.
   - **User impact:** Seeing a menstrual-cycle prompt on a male family member's Today dashboard feels jarring and unpersonalized.
   - **Fix:** Hide the un-logged Cycle empty prompt when the selected member's `sex == "male"` (unless they already have cycle entries or explicitly pinned Life stages in Edit Today).

### P2 — High-reach UX / layout / design-system drift

4. **Inbox loading state renders a raw top-left spinner instead of skeleton rows**
   - **Screen / Flow:** Records / More → Inbox (initial load / flags pending)
   - **Evidence:** `actual-shell-flags-pending-inbox.png`; `InboxScreen.kt:120,341,367,420` (`CircularProgressIndicator(Modifier.size(20.dp))`).
   - **User impact:** A tiny 20dp spinner sits stranded in the upper-left corner of a blank screen, directly violating `android/CLAUDE.md` ("Loading: The layout with its text removed, not a spinner. Row heights match the real rows.").
   - **Fix:** Replace the four `CircularProgressIndicator` loading branches in `InboxScreen.kt` with the shared skeleton card/row placeholder (`SkeletonList` / `LoadingRows`).

5. **Today "Due now" shows identical rows for multi-dose medications with no time-of-day distinction**
   - **Screen / Flow:** Today → "DUE NOW" card
   - **Evidence:** `screen-today.png`, `screen-today-large.png` (two rows both read `Metformin 500 mg / with meals` — one `8:12 AM Taken`, one `Due`).
   - **User impact:** When a medication is scheduled twice or three times daily, the user cannot tell whether the remaining `Due` row is their lunchtime or evening dose.
   - **Fix:** Include the slot label or scheduled time (e.g. `"Dose 2 of 2 · with meals"` or `"Evening · with meals"`) when a medication has multiple daily doses.

6. **Today Person Rail status dots have no text legend or accessible explanation**
   - **Screen / Flow:** Today → top household Person Rail (`Robert`, `Maya`, `Ada`)
   - **Evidence:** `screen-today.png`, `screen-home.png` (ochre, neutral grey, and clay dots below each avatar).
   - **User impact:** Users see coloured dots under family members' names without knowing what ochre vs clay vs grey signifies, and colour-blind users cannot distinguish them (`android/CLAUDE.md`: "Tone is never the only signal").
   - **Fix:** Ensure TalkBack `contentDescription` states the status in words (e.g., `"Ada, attention needed"` / `"Robert, readings outside range"`), and consider pairing or surfacing the status reason in the header when that person is selected.

7. **Sparkline endpoint circles clip at the right edge on Today and Me**
   - **Screen / Flow:** Today → "WORTH A LOOK" BP chart; Me → "LATEST VITALS" (`Weight`, `Resting HR`, `Sleep`)
   - **Evidence:** `screen-today.png`, `screen-me.png` (the hollow circular marker on the rightmost data point touches/clips the right bound of the `Canvas`).
   - **User impact:** Charts look slightly cut off on the right edge.
   - **Fix:** Inset the sparkline `Canvas` horizontal drawing range by `markerRadius + strokeWidth` on both left and right so endpoint rings never clip.

8. **Stray trailing divider at the bottom of `SectionCard("Taking")` on Me**
   - **Screen / Flow:** Me → "TAKING" card
   - **Evidence:** `screen-me.png` (hairline divider drawn beneath the last row `Vitamin D3 · 1000 IU`); `MeScreen.kt:238–243` (`RowItem` draws a bottom divider on every item including the last).
   - **User impact:** Visual clutter — an orphan horizontal rule sits right above the card's bottom border.
   - **Fix:** Pass `showDivider = index < taking.lastIndex` (or suppress the last divider in `SectionCard` / `RowItem` callers across `MeScreen.kt`).

9. **Calendar header `"Calendar options"` button is horizontally misaligned, and overdue date uses raw clay text**
   - **Screen / Flow:** Track → Calendar
   - **Evidence:** `screen-calendar.png`; `CalendarScreen.kt:235` (`TextButton` default horizontal padding indents `"Calendar options"` ~12dp inward from `"Calendar"`). Also `AUG 12` under `OVERDUE` renders `12` in clay text colour directly on white, and `OVERDUE`/`PAST` rows omit the `>` chevron shown on `UPCOMING` rows.
   - **User impact:** Header looks misaligned; clay-on-white numeral violates the tone-never-text rule; users may assume overdue/past cards aren't tappable because they lack chevrons.
   - **Fix:** Use `contentPadding = PaddingValues(0.dp)` (or a bordered chip/button) for `"Calendar options"`, render `AUG 12` in standard foreground text (the `OVERDUE` `StatusTag` already carries the clay tone), and keep a consistent trailing chevron on all tappable event cards.

### P3 — Minor polish

10. **Edit Today sheet `Done` button uses a 999dp pill while Calendar's `Add an event` uses a 12dp rounded button**
    - **Screen / Flow:** Today → Edit Today sheet vs Calendar
    - **Evidence:** `screen-edit-today.png` vs `screen-calendar.png`.
    - **Fix:** Standardize sheet primary CTA buttons to `RoundedCornerShape(12.dp)` to match `android/CLAUDE.md` radii rules.

---

## Area 3: Quick Add Sheet, Voice Capture & Entry Forms/Dialogs

**Reviewed snapshots:** `add-sheet-light.png`, `quick-add-selected-large.png`, `capture-redesign.png`, `capture-listening-v3-reference.png`, `manual-reading-live-range.png`, `record-editor-sheet-light.png`.
**Cross-referenced source:** `QuickAddTargets.kt`, `VoiceAssistant.kt`, `AddMeasurementDialog.kt`, `WriteDialogs.kt`, `design/EditorDialog.kt`.

### P1 — User-blocking / privacy-trust / clipping

1. **Voice capture screen says `"Recording for <Name>"` BEFORE the microphone is active**
   - **Screen / Flow:** Quick Add (`+`) → Just say it (idle state)
   - **Evidence:** `capture-redesign.png`; `VoiceAssistant.kt:1143` (`"Recording for"`) and `VoiceAssistant.kt:1156` (`if (listening) "Listening for $firstName" else "Recording for $firstName"`).
   - **User impact:** A privacy-sensitive patient opens the voice screen and immediately sees `"Recording for Robert"` in large display type, even though the subtitle says `"Tap the microphone to start"`. Saying "Recording" when idle erodes privacy trust and makes the state ambiguous.
   - **Fix:** Change the idle header/label at `VoiceAssistant.kt:1143,1156` to `"Speak an entry"` / `"Ready for $firstName"` (or `"Voice entry for $firstName"`), reserving `"Listening for $firstName"` for active recording.

2. **Listening state shows two separate cancel buttons simultaneously (`Cancel` and `Cancel recording`)**
   - **Screen / Flow:** Voice capture → active listening state
   - **Evidence:** `capture-listening-v3-reference.png`; `VoiceAssistant.kt:1200` (`TextButton(onClick = onCancelListening) { Text("Cancel recording") }`) alongside the top-right `Cancel` button.
   - **User impact:** Seeing both `Cancel` (top right) and `Cancel recording` (next to `Stop`) makes users wonder what the difference is (does one discard the clip and stay on the screen while the other closes the sheet?).
   - **Fix:** Replace the redundant `Cancel recording` next to `Stop` with a clearer `"Discard"` (or hide the top-right `Cancel` while actively listening so there is only one cancel path).

3. **Record Editor sticky footer clips the `Keep private` toggle and misaligns `Cancel`**
   - **Screen / Flow:** Edit record bottom sheet
   - **Evidence:** `record-editor-sheet-light.png`; `WriteDialogs.kt:1084` + `design/EditorDialog.kt` (sticky footer row).
   - **User impact:** The bottom third of the `Keep private` toggle switch is clipped behind the sticky footer divider, and `Cancel` in the footer is top-aligned instead of vertically centered with `Save`.
   - **Fix:** Add bottom padding (`16.dp`) to the scrollable body inside `EditorDialog` so the last row clears the sticky footer, and set `verticalAlignment = Alignment.CenterVertically` on the footer button `Row`.

### P2 — High-reach UX / copy / layout

4. **`Log a reading` floats the unit (`kg`) far right, repeats `"Weight"` 3× and `"Above your range"` 2×, and leaks internal `"unit"` jargon**
   - **Screen / Flow:** Quick Add / Measurements → Log a reading
   - **Evidence:** `manual-reading-live-range.png`; `AddMeasurementDialog.kt:606` (`"Encrypted on save · visible to co-members of ... this unit"`).
   - **User impact:**
     - `kg` sits detached at the far right margin instead of inline beside `96`.
     - `"Weight"` appears three times in a small vertical span (`METRIC / Weight`, `WEIGHT`, and lowercase `weight` inside the `- / +` stepper).
     - Both `"Above your range"` and `"Reading: 96 kg · Above your range"` appear within 3 lines of each other.
     - Footer reads `"visible to co-members of this unit"` — `"unit"` is internal data-model terminology (`FamilyUnit`), not user language (`"your space"` / `"your family"`).
   - **Fix:** Place the unit baseline-aligned beside the value (`96 kg`), remove the redundant `"Above your range"` duplicate line, drop the lowercase `"weight"` inside the stepper pill (or show the step increment like `±0.5 kg`), and reword `AddMeasurementDialog.kt:606` to `"Encrypted on save · visible to people in your space"`.

5. **Quick Add sheet uses passive/jargon subtitles (`"Added to the regimen"`) and inconsistent action naming (`Log sleep` vs nouns)**
   - **Screen / Flow:** Bottom bar `+` → Add something sheet
   - **Evidence:** `add-sheet-light.png`, `quick-add-selected-large.png`; `QuickAddTargets.kt:62,78`.
   - **User impact:** Both `Medication` and `Supplement` say `"Added to the regimen"` (past tense + clinical word "regimen"), which doesn't clearly contrast with `Dose` (`"Medication or supplement taken"`). Eleven tiles use noun titles (`Food`, `Workout`, `Document`) while one uses a verb (`Log sleep`).
   - **Fix:** Reword `Medication` subtitle to `"Add a medication you take"`, `Supplement` to `"Add a supplement you take"`, and rename `"Log sleep"` → `"Sleep"` (subtitle `"Last night's rest"`).

### P3 — Minor polish

6. **Record Editor retry error uses raw clay text without an action verb**
   - **Screen / Flow:** Edit record bottom sheet (failed save)
   - **Evidence:** `record-editor-sheet-light.png` (`"Previous save failed; your record is still here."`).
   - **Fix:** Pair with `"Tap Save to try again."` and render via the shared error banner token rather than raw clay text on cream.

---

## Area 4: Track Library & Hubs (Measurements, Regimen, Exercise, Nutrition, Sleep, Cycle, Journal, Episodes, Assessments, Treatments, Pregnancy)

**Reviewed snapshots:** `screen-trends.png`, `screen-measurements.png`, `screen-regimen-today.png`, `screen-exercise-overview.png`, `screen-nutrition.png`, `screen-sleep.png`, `screen-cycle-redesign.png`, `screen-journal.png`, `screen-episodes-redesign.png`, `screen-assessments.png`, `screen-treatments-redesign.png`, `screen-pregnancy-redesign.png`.
**Cross-referenced source:** `MeasurementsScreen.kt`, `ExerciseScreen.kt`, `SleepScreen.kt`, `CycleScreen.kt`, `AssessmentsScreen.kt`, `TreatmentScreen.kt`, `PregnancyScreen.kt`, `JournalScreen.kt`, `EpisodesScreen.kt`.

### P1 — User-blocking / surprising / clinical clarity

1. **Tapping a history row triggers delete (`"tap to delete"`) instead of opening detail**
   - **Screen / Flow:** Assessments → PHQ-9 history rows (also chart notes in `MeasurementsScreen.kt:960` and `PersonScreen.kt:2205,4008`)
   - **Evidence:** `screen-assessments.png` (`02/14/2026 · tap to delete`); `AssessmentsScreen.kt:761`, `MeasurementsScreen.kt:960`, `PersonScreen.kt:2205,4008`.
   - **User impact:** Everywhere else in the app, tapping a row opens its detail (`android/CLAUDE.md`: `"Any list row | Tap | Opens detail"`). Having a regular list row trigger delete on tap violates muscle memory and surprises users trying to review a past score.
   - **Fix:** Make row tap open a read-only detail sheet (with a Delete action inside) or provide an explicit trailing delete/overflow icon matching `EpisodesScreen`, never "tap anywhere on row to delete".

2. **Measurements trend pill uppercases scientific units (`↓ 6.8 MMHG`) and repeats Average BP twice**
   - **Screen / Flow:** Track → Measurements (Blood pressure) → Analytics card
   - **Evidence:** `screen-measurements.png` (`132/85 Average BP` on row 1, then `124/79 mmHg Latest` and `132/85 mmHg Average` immediately below; trend pill reads `↓ 6.8 MMHG`).
   - **User impact:** `MMHG` (and similarly `MMOL/L`, `MG/DL`) is clinically incorrect casing — metric/SI units are case-sensitive (`mmHg`, `mmol/L`). Repeating `Latest` (already hero) and `Average` (already row 1) clutters the analytics card.
   - **Fix:** Add a `preserveCase: Boolean = false` option to `StatusTag` (or stop calling `.uppercase()` on strings containing units), and remove the duplicated `Latest`/`Average` row when the BP-specific summary row is already shown.

3. **Exercise sub-tabs clip `"Sport & other"` off the right edge with no scroll affordance, and `Spike` load bar uses teal**
   - **Screen / Flow:** Track → Exercise → Overview
   - **Evidence:** `screen-exercise-overview.png`; `ExerciseScreen.kt:1702–1706` (`"ACUTE : CHRONIC LOAD"`, `3.36 · Spike`).
   - **User impact:** `"Sport & other"` is cut off mid-word (`Sport & othe`) with no edge fade, making it look like broken layout rather than a scrollable strip. Inside the hero card, `"ACUTE : CHRONIC LOAD"` is sports-science jargon, and the `3.36 · Spike` indicator pill is bright teal (brand/positive) instead of ochre/clay warning.
   - **Fix:** Add horizontal content padding / trailing fade on `HubSubTabs`, use warning tone (ochre/clay) for `Spike` load, and add a plain-English label or subtitle (`"Training load vs 4-week baseline"`).

### P2 — High-reach UX / copy / layout

4. **Sleep screen surfaces raw medical jargon (`Avg nocturia`, `Latency`), noisy triple-counts, and tight pill padding**
   - **Screen / Flow:** Track → Sleep
   - **Evidence:** `screen-sleep.png`; `SleepScreen.kt:1709,1765`.
   - **User impact:**
     - Average users don't know `"nocturia"` (night-time bathroom trips) or `"latency"` (time to fall asleep — note the journal below literally says `"14 min to sleep"`).
     - `"Asleep time · 5 eligible asleep nights · 5 timed nights · 5 nights logged"` repeats three near-identical counts in one run-on line, and the ochre debt banner repeats `"5 eligible asleep nights"` again in tiny squeezed text.
     - `"Looks restful — based on stages only"` touches the right edge of the `SENSOR SLEEP QUALITY` pill with minimal horizontal padding.
   - **Fix:** Rename `"Avg nocturia"` → `"Bathroom trips"` and `"Latency"` → `"Time to sleep"`, collapse the redundant night counts to `"5 nights logged"`, and add `12.dp` horizontal padding on the quality pill.

5. **Cycle calendar shows 4 colour-coded dot/tile states with no legend**
   - **Screen / Flow:** Track → Cycle → Calendar card
   - **Evidence:** `screen-cycle-redesign.png` (clay tiles 16–20, light teal tiles 21–25 & 27, dark teal dot 26, grey dots 28–29).
   - **User impact:** An average user cannot tell which dot colour means period, fertile window, confirmed ovulation, or symptoms (`android/CLAUDE.md`: "Tone is never the only signal").
   - **Fix:** Add a compact 1-line colour + label legend (`Period · Fertile · Ovulation · Notes`) at the bottom of the Calendar card.

6. **Episodes frequency bar chart uses bare month numbers (`04`–`09`) and lacks a Y-axis label**
   - **Screen / Flow:** Track → Episodes → Frequency (last 6 months)
   - **Evidence:** `screen-episodes-redesign.png` (bars labeled `04`, `05`, `06`, `07`, `08`, `09`).
   - **User impact:** Month numbers look like day-of-month or arbitrary indices rather than `Apr`–`Sep`, and the chart omits a Y-axis title (`Episodes`) required by `CLAUDE.md`.
   - **Fix:** Format X-axis ticks as 3-letter month abbreviations (`Apr`–`Sep`) and add a Y-axis title.

7. **Treatment cycles stacks status pills vertically, uses ambiguous icon-only actions (`X`), and omits table column headers**
   - **Screen / Flow:** Track → Treatment cycles
   - **Evidence:** `screen-treatments-redesign.png`; `TreatmentScreen.kt:568`.
   - **User impact:** `Active`, `Private`, and `C2D14 · cycle 2/6` each take their own row; the three bare icons (`bell+`, `pencil`, `X`) leave users guessing whether `X` ends or deletes the treatment; and the schedule rows (`C1  08/10/2026  08/23/2026  Done`) have no `Cycle / Start / End / Status` headers.
   - **Fix:** Place the status pills in a horizontal `FlowRow`, replace bare `X` with labeled or overflow menu actions (`End treatment` / `Delete`), and add a subtle header row to the schedule table.

8. **Assessments mixes US/UK spelling (`"Standardized"` vs `"Energised"`), duplicates score bands, and prints `"6 score"`**
   - **Screen / Flow:** Track → Assessments
   - **Evidence:** `screen-assessments.png`; `AssessmentsScreen.kt:237` (`"Standardized"` violates `android/CLAUDE.md` British spelling rule). Score bands (`0-4 MINIMAL` … `20-27 SEVERE`) appear both as pills AND as a 5-line text list below the chart; chart caption says `"range 6–16 score"` / `"Latest 6 score"`.
   - **Fix:** Change `"Standardized"` → `"Standardised"`, remove the duplicate text band list when pills are already visible, and format `"range 6–16"` / `"Latest 6/27"`.

9. **Journal editor uses raw M3 `OutlinedTextField` (notched floating label) instead of `DossierTextField`**
   - **Screen / Flow:** Track → Journal → Edit today's entry
   - **Evidence:** `screen-journal.png` (`"How was your day?"` cuts through the top border).
   - **Fix:** Switch to `DossierTextField` (label above field) for visual consistency across the app.

### P3 — Minor polish

10. **Pregnancy Week 24 grammar typo: `"About the size of a ear of corn"`**
    - **Screen / Flow:** Track → Pregnancy (Week 24)
    - **Evidence:** `screen-pregnancy-redesign.png`; `PregnancyScreen.kt:156` (`WeekInfo(24, "ear of corn", ...)`).
    - **Fix:** Use `"an"` before vowel-starting items (check all weeks in `PregnancyScreen.kt` for `"a "` + vowel, e.g., `"a avocado"`, `"a apple"`, `"a ear of corn"`).

11. **Indented `TextButton` links (`Detailed trends`, `Phase details`, `Hide cycle schedule`, `Per-question trend`) and inconsistent pill vs 12dp CTA buttons**
    - **Screen / Flow:** Sleep, Cycle, Treatments, Assessments, Measurements, Exercise
    - **Evidence:** `screen-sleep.png`, `screen-cycle-redesign.png`, `screen-treatments-redesign.png`, `screen-assessments.png`, `screen-measurements.png`, `screen-exercise-overview.png`.
    - **Fix:** Flush-align inline `TextButton`s with `contentPadding = PaddingValues(0.dp)` and standardize primary CTA buttons (`Log blood pressure`, `Start workout`, `Take questionnaire`, `Add treatment`) to `RoundedCornerShape(12.dp)` matching `Log sleep` and `Add an event`.

---

## Area 5: Records & Clinical Views (Records, Documents, Labs, Allergies, Immunisations, Screening, Condition Hubs, Family Tree, People/Person, Search, Assistant)

**Reviewed snapshots:** `screen-records.png`, `screen-documents.png`, `screen-labs.png`, `screen-immunisations.png`, `screen-screening.png`, `screen-person.png`, `actual-shell-condition-asthma.png`, `tree-annotated-graph.png`, `screen-search-redesign.png`, `screen-assistant-redesign.png`, `people-directory.png`, `allergy-details-redesign.png`.
**Cross-referenced source:** `PersonScreen.kt`, `TreeScreen.kt`, `SearchScreen.kt`, `AllergiesScreen.kt`, `HubScreen.kt`, `LabsScreen.kt`, `ScreeningScreen.kt`.

### P1 — User-blocking / clinical clarity / severe duplication

1. **Person → Vitals triple-duplicates the same metrics and truncates `"Blood pressure"` to `"Blood"` and `"Resting heart rate"` to `"Resting"`**
   - **Screen / Flow:** People / Records → Person profile → Vitals tab
   - **Evidence:** `screen-person.png`; `PersonScreen.kt:1300` (`SNAPSHOT` carousel rendered directly below the three full vitals cards, followed by a third `MEASUREMENTS` selector with another `Log a reading` button while the sticky footer already shows `Speak an entry | Log manually`).
   - **User impact:** Scrolling Vitals shows Blood pressure, Weight, and Resting HR three separate times in three different layouts; the narrow `SNAPSHOT` tiles chop clinical labels to `"Blood"` and `"Resting"` and truncate `"Above your range ·…"`, making the screen feel cluttered and half-migrated.
   - **Fix:** Remove the redundant `SNAPSHOT` carousel when full vitals cards are already shown (or move it to the `Profile` overview), and avoid duplicating the `Log a reading` CTA inside the scroll body when the sticky bottom bar already provides `Log manually`.

2. **Severe allergy detail (`Peanuts` / `Anaphylaxis`) shows `"Severe"` in plain un-tinted body text with no clay `StatusTag`**
   - **Screen / Flow:** Records → Allergies → Allergy detail
   - **Evidence:** `allergy-details-redesign.png`; `AllergiesScreen.kt:386`.
   - **User impact:** Life-threatening anaphylaxis severity looks visually identical to a mild note, missing the clay severity cue defined by `android/CLAUDE.md` (`"clay = overdue / severe / destructive"`).
   - **Fix:** Render `SEVERITY` using `StatusTag` with `Tone.CLAY` for `Severe`, `Tone.OCHRE` for `Moderate`, and neutral for `Mild`.

### P2 — High-reach UX / layout / copy

3. **Condition Hub wastes four vertical control rows above clinical data and repeats the condition name in the eyebrow**
   - **Screen / Flow:** Records → Condition hubs → Condition detail (`Persistent asthma`)
   - **Evidence:** `actual-shell-condition-asthma.png` (eyebrow `ROBERT ELLISON · PERSISTENT ASTHMA` above title `Persistent asthma`; standalone floating `☆` icon on its own row; `7D…All` + `Custom` chips on rows 2–3; `Share` + `⋮` on row 4).
   - **User impact:** Nearly half the phone viewport is consumed by scattered toolbar chrome before the user sees their asthma medications or episodes.
   - **Fix:** Change eyebrow to `"CONDITION HUB · ROBERT ELLISON"` (or `"RECORDS · CONDITION HUB"`), move the star/pin toggle and `⋮` menu into the header trailing slot (matching `MeasurementsScreen`), and keep `Share` compact next to the range selector.

4. **Documents screen uses an unlabeled lab-beaker icon in the header and raw `"DICOM"` tag**
   - **Screen / Flow:** Records → Documents
   - **Evidence:** `screen-documents.png` (top-right flask icon beside `⋮`, plus `DICOM` pill on `Chest CT — Feb 2026`).
   - **User impact:** Average users do not know what a chemistry flask icon in Documents means (lab extraction) or what `DICOM` stands for (especially when the filter tab right above calls it `Imaging`).
   - **Fix:** Move lab-extraction into the `⋮` menu with a clear text label (`"Extract lab results from file"`) or pair the icon with a label, and display `"IMAGING"` (or `"SCAN"`) on the pill instead of `"DICOM"`.

5. **Lab results stacks four distinct pill/chip styles before the first panel card**
   - **Screen / Flow:** Records → Lab results
   - **Evidence:** `screen-labs.png` (full-width outlined pill `Add lab panel`, bordered `Abnormal only`, borderless filled `All panel types` / `Lipid panel` / `Metabolic panel`, bordered `Total cholesterol` / `LDL cholesterol` with the 3rd chip clipped off-screen).
   - **User impact:** The actual `PANELS` content is pushed below the fold behind a noisy stack of mixed pill styles.
   - **Fix:** Move `Add lab panel` to the sticky bottom bar (consistent with `Documents`, `Calendar`, `People`, `Regimen`), unify filter chip styling, and keep `Trend` collapsible or below the panels list when only 1 result exists.

6. **Screening repeats the wide `"NOTHING RECORDED"` pill on every row inside the `"NOTHING RECORDED"` section**
   - **Screen / Flow:** Records → Screening
   - **Evidence:** `screen-screening.png` (4 consecutive rows each carrying a `NOTHING RECORDED` badge inside the `NOTHING RECORDED` card).
   - **User impact:** The repeated pill steals ~40% of horizontal width and forces short descriptions to wrap to 3 lines while conveying zero new information beyond the section header.
   - **Fix:** Omit the `NOTHING RECORDED` row badge inside the `NOTHING RECORDED` section (or use a compact `>` chevron inviting the user to record one).

7. **Family Tree inverts primary/secondary button hierarchy (`Fit to screen` filled teal, `Add a person` outlined) and duplicates `"You"`**
   - **Screen / Flow:** People → Family tree (Graph view)
   - **Evidence:** `tree-annotated-graph.png`; `TreeScreen.kt:175` (`Button` for `Fit to screen`, `OutlinedButton` for `Add a person`; node reads `Robert (you)` / `You`).
   - **User impact:** Primary visual emphasis draws the user to a viewport utility (`Fit to screen`) instead of the main action (`Add a person`).
   - **Fix:** Make `Add a person` the primary filled `Button` and `Fit to screen` the secondary `OutlinedButton` (or a compact icon/chip in the graph corner), and drop `(you)` from the title when the subtitle already says `You`.

8. **Search field has no leading search icon or trailing clear (`×`) button**
   - **Screen / Flow:** Search screen
   - **Evidence:** `screen-search-redesign.png` (populated query `hba1c` inside a plain rounded-pill box with no clear button).
   - **User impact:** Users must backspace character-by-character to clear a query.
   - **Fix:** Add a leading search icon and a trailing clear (`×`, `contentDescription = "Clear search"`) button whenever the query is non-empty, and use `RoundedCornerShape(12.dp)` consistent with `DossierTextField`.

### P3 — Minor polish

9. **Button radius inconsistency (`Add a person` on People is a 999dp pill; `Edit` on Allergy detail and `Scan document` on Documents are 12dp) and indented `TextButton` links (`Details & scheduling`, `Navigation and actions`, `Edit details`)**
   - **Screen / Flow:** People, Screening, Search, Person
   - **Evidence:** `people-directory.png`, `screen-screening.png`, `screen-search-redesign.png`, `screen-person.png`.
   - **Fix:** Standardize bottom CTA buttons to `12.dp` radius and flush-align inline `TextButton`s with `contentPadding = PaddingValues(0.dp)`.

---

## Area 6: More, Settings, Sharing, Reports, Connections, Integrations, Devices, Portability, Users, Data Quality & Help

**Reviewed snapshots:** `screen-more.png`, `settings-redesign.png`, `reports.png`, `screen-integrations.png`, `screen-connections.png`, `portability-data-phone-light.png`, `users-list-redesign.png`, `data-quality-clear.png`, `devices-history-phone.png`, `help-article-redesign-dark.png`.
**Cross-referenced source:** `SettingsScreen.kt`, `IntegrationsScreen.kt`, `ConnectionsScreen.kt`, `DataQualityScreen.kt`, `UsersScreen.kt`, `AppRoot.kt`.

### P1 — Confusing / broken visual hierarchy

1. **Settings section list misaligns labels against chevrons with excessive blank vertical gaps**
   - **Screen / Flow:** More → Settings
   - **Evidence:** `settings-redesign.png`; `SettingsScreen.kt` (section index rows).
   - **User impact:** Every row (`Profile`, `Family & access`, `Dates, times & units`, …) has ~60dp height with no subtitles and no dividers, and the text sits near the top of the row while its `>` chevron sits noticeably lower. Looks visually broken on one of the most-visited screens in the app.
   - **Fix:** Align row text and trailing chevron with `Alignment.CenterVertically`, add subtle row dividers (matching `More`), and tighten row vertical padding to the standard 11–12dp from `android/CLAUDE.md`.

2. **Integrations contradicts itself (`"No apps synced yet"` directly above `"Pixel 9 · Health Connect — 42 readings · synced"`) and dumps a 7-line prose wall on connected wearables**
   - **Screen / Flow:** More → Your data → Integrations (`Where readings come from`)
   - **Evidence:** `screen-integrations.png`; `IntegrationsScreen.kt`.
   - **User impact:** An average user sees `"No apps synced yet"` in card 1 and `"42 readings · synced"` in card 2 directly underneath, making it unclear whether Health Connect is working. The `Oura` card embeds a dense 7-line paragraph explaining deduplication mechanics above `Sync now` / `Remove`.
   - **Fix:** Clarify card 1's copy when phone readings exist without per-app attribution (e.g., `"No individual source apps reported by Health Connect"`), and collapse the 7-line Oura deduplication explanation behind a `"How syncing works"` disclosure.

3. **Connections makes the destructive `Disconnect` button more prominent than `People and access`**
   - **Screen / Flow:** More → Connections (`IN PLACE` card)
   - **Evidence:** `screen-connections.png`; `ConnectionsScreen.kt`.
   - **User impact:** Inside `Ellison relatives`, `Disconnect` is a prominent outlined pill placed first, while `People and access` is a plain indented text link underneath — inviting accidental disconnects.
   - **Fix:** Make `People and access` the primary row/button (or chevron row) and move `Disconnect` to a secondary position or inside the detail/overflow menu.

### P2 — High-reach UX / layout / accessibility

4. **`Me` (your personal health summary) is buried under `SYSTEM` in the More tab**
   - **Screen / Flow:** More tab → `SYSTEM` card
   - **Evidence:** `screen-more.png` (`SYSTEM`: `Me`, `Assistant`, `Search`, `Settings`, `Help`, `More features`); `AppRoot.kt` (`moreGroups`).
   - **User impact:** Average users looking for their own personal dashboard expect `Me` under `HOUSEHOLD` (alongside `People` and `Family tree`), not under `SYSTEM`.
   - **Fix:** Move `Me` into `HOUSEHOLD` (or a dedicated top card) in `moreGroups`.

5. **Data Quality renders `"12 · never"` in raw ochre text and writes `"em-dash = never tracked"` literally**
   - **Screen / Flow:** More → Data quality → `FRESHNESS BY PERSON`
   - **Evidence:** `data-quality-clear.png`; `DataQualityScreen.kt`.
   - **User impact:** `"12 · never"` is nonsensical to a patient (12 documents exist, yet freshness says "never"), and `"em-dash = never tracked"` uses typographic jargon instead of showing `—`.
   - **Fix:** Show `"— means not tracked yet"` instead of `"em-dash"`, and for undated counts show `"12 · no date"` (in standard muted foreground, not raw ochre text).

6. **`Your data` (`Download my archive`) disabled button is near-invisible, and top links (`Import data`, `Integrations`) float unstyled**
   - **Screen / Flow:** More → Your data
   - **Evidence:** `portability-data-phone-light.png`.
   - **User impact:** Disabled `Download my archive` text is barely legible white-on-light-grey; `Import data` and `Integrations` sit as two widely spaced, indented bare text buttons above the card.
   - **Fix:** Group `Import data` and `Integrations` into a standard `SectionCard` with `>` chevrons, and raise disabled button label contrast globally in `Theme.kt`.

7. **Users screen zig-zags link alignment (centered → left-indented → left-indented → centered)**
   - **Screen / Flow:** Settings / More → Users
   - **Evidence:** `users-list-redesign.png` (`▸ Manage access` centered, `Learn more…` left, `Plan & limits` left, `▸ About roles` centered).
   - **User impact:** Unpolished, disjointed visual rhythm below the invitations card.
   - **Fix:** Left-align all disclosure/navigation links flush with the screen gutter (`18.dp`) or group navigation links into a `SectionCard`.

### P3 — Minor polish

8. **Devices screen misses `MORE · SECURITY` eyebrow and uses a 999dp pill for `Sign out everywhere`**
   - **Screen / Flow:** Settings → Devices
   - **Evidence:** `devices-history-phone.png`.
   - **Fix:** Add eyebrow for header consistency and use `12.dp` button radius.

---

## Area 7: Cross-Cutting, Accessibility, Variants (Dark / High-Contrast / 2.0× Font / Adaptive) & Uncovered Screens

**Reviewed snapshots:** `screen-today-dark.png`, `actual-shell-phone-high-contrast-measurements.png`, `adaptive-2x-list.png`, `adaptive-two-pane.png`, `adaptive-landscape-header.png`, `state-loading.png`, `tab-bar.png`, `tab-bar-2x.png`.
**Cross-referenced source:** `MeasurementDataScreen.kt`, `AiAssistantsScreen.kt`, `YearReviewScreen.kt`, `UpdateRequiredScreen.kt`, plus repo-wide Compose UI scan (`android/app/src/main/java/com/dossiermd/ui/`).

### P1 — High-contrast / accessibility / rendering bugs

1. **Hourly-mean Measurements chart draws barely-visible 1px specks with no connecting line in high-contrast mode**
   - **Screen / Flow:** Track → Measurements (Blood pressure, 90 days / hourly mean, High Contrast)
   - **Evidence:** `actual-shell-phone-high-contrast-measurements.png` (`n = 5 hours · hourly mean, shaded hourly range` shows only 1 visible green dot on the far right; earlier points appear as tiny 1px dots with no connecting line).
   - **User impact:** A user in high-contrast mode thinks their 5-hour blood pressure chart is missing data or broken.
   - **Fix:** Ensure hourly-mean points render with an explicit visible marker radius (≥3–4dp) and connecting stroke (or higher-contrast shaded range band) in high-contrast mode.

### P2 — Systemic design-system & accessibility drift (high leverage)

2. **Button corner radius is split ~50/50 between `12.dp` rounded rectangles and `999.dp` full pills**
   - **Evidence:** Login/SignUp/Calendar/Sleep/Documents/Allergy detail use `12.dp`; Onboarding `OnboardSaveButton`, Disclaimer, Lock screens, Measurements, Exercise, Treatments, People, Connections, Devices, Edit Today, and `UpdateRequiredScreen.kt:139` use default M3 `999.dp` pills.
   - **Rule (`android/CLAUDE.md`):** `"Radii: 18dp cards, 12dp controls, 999dp pills, 24dp sheets and dialogs. No other values."`
   - **Fix:** Set `shapes = Shapes(full = ...)` or provide a canonical `DossierButton` / `DossierOutlinedButton` defaulting to `RoundedCornerShape(12.dp)` and migrate call sites incrementally.

3. **Disabled primary/outlined buttons fail legibility contrast across light and dark themes**
   - **Evidence:** `signup-form-light.png` (`Continue`), `disclaimer-light.png` (`I understand — continue`), `screen-pin-lock-redesign.png` (`Unlock`), `screen-assistant-redesign.png` (`Send`), `portability-data-phone-light.png` (`Download my archive`).
   - **Fix:** Adjust `disabledContentColor` and `disabledContainerColor` in `Theme.kt` / canonical button defaults so disabled button labels remain clearly readable for low-vision users.

4. **Inline `TextButton`s are indented ~12dp inward from screen/card text edges across 10+ screens**
   - **Evidence:** `onboarding-profile-failure.png` (`Skip step`), `screen-calendar.png` (`Calendar options`), `screen-sleep.png` (`Detailed trends`), `screen-cycle-redesign.png` (`Phase details`), `screen-assessments.png` (`Per-question trend`, `Hide history`, `Take`), `screen-treatments-redesign.png` (`Hide cycle schedule`), `screen-person.png` (`Edit details`, `Manage`), `screen-screening.png` (`Details & scheduling`), `screen-search-redesign.png` (`Navigation and actions`), `screen-integrations.png`, `screen-connections.png`, `portability-data-phone-light.png`, `users-list-redesign.png`.
   - **Fix:** Introduce a canonical `InlineActionLink` (or pass `contentPadding = PaddingValues(horizontal = 0.dp)`) while preserving a `44.dp` minimum touch height (`Modifier.heightIn(min = 44.dp)`).

5. **Systemic drift from three `android/CLAUDE.md` rules (repo-wide scan counts)**
   - **Spinners instead of skeletons:** **27 UI files** still call `CenteredLoader()` (including `YearReviewScreen.kt:70,117`, `CycleScreen.kt`, `EpisodesScreen.kt`, `ExerciseScreen.kt`, `AssessmentsScreen.kt`) and `InboxScreen.kt` uses raw `CircularProgressIndicator`. Meanwhile, the canonical `state-loading.png` skeleton cards (`GENERAL PRACTICE`, `ENDOCRINOLOGY`) render as **empty white boxes** with no skeleton bars inside.
   - **Raw `OutlinedTextField` instead of `DossierTextField`:** **59 UI files** still use Material's notched floating-label `OutlinedTextField` instead of the canonical `DossierTextField` (label above field).
   - **Raw error-coloured text:** **73 UI files** still render `Text(..., color = MaterialTheme.colorScheme.error)` directly on cream/white/dark surfaces instead of using toned fills/banners.
   - **Fix:** Treat these three as tracked, batched cleanup waves — fix `state-loading` skeleton bars first (1 shared component), then migrate high-traffic screens first.

6. **Six core routes currently have zero Roborazzi snapshot coverage**
   - **Uncovered routes:**
     - `update-required` (`UpdateRequiredScreen.kt` — uses default pill `Button` at line 139)
     - `measurement-data` (`MeasurementDataScreen.kt` — uses raw M3 `FilterChip` at line 119 instead of `ChipRow`)
     - `intimacy` (sub-flow of Cycle / Reproductive health)
     - `security` (Settings → Security & privacy sub-screen)
     - `ai-assistants` (`AiAssistantsScreen.kt` — uses `CircularProgressIndicator` at line 15)
     - `year-review` (`YearReviewScreen.kt` — uses `CenteredLoader()` at lines 70, 117)
   - **Fix:** Add at least 1 light + 1 large-font/dark Roborazzi golden per uncovered route so regressions are caught in CI.

---

## What's Genuinely Good — Keep It

- **Typography & warm editorial aesthetic:** Newsreader display headings paired with Hanken Grotesk UI copy on warm cream (`light`) and deep charcoal (`dark`) feel calm, trustworthy, and distinctly non-clinical.
- **Dark mode & adaptive navigation:** `screen-today-dark.png`, `help-article-redesign-dark.png`, and `adaptive-two-pane.png` (600dp/840dp nav rail + two-pane master/detail) are clean, legible, and well-proportioned.
- **2.0× font-scale reflow:** `tab-bar-2x.png` (dropping labels for 56dp icons), `adaptive-2x-list.png` (moving trailing status tags under titles without truncating), and `screen-today-large.png` (switching 2-column grids to 1-column) work remarkably well.
- **Auth & safety copy:** The login cover (`screen-login-redesign.png`), custom-server trust warning (`login-own-server-light.png`), offline unreachable reassurance (`unreachable-redesign.png`), and sign-out unsent-entries warnings (`AuthScreens.kt:163–278`) are unusually clear and respectful of patient data.
- **Inline medical disclaimers & provenance:** Non-diagnostic disclaimers on Assessments, Immunisations, Measurements, and Assistant ("Answers come only from your records and cite their sources") are well-placed and calm.

---

## Suggested Execution Order for the Fixing Agent

1. **Wave 1 — Quick, high-impact clinical & trust fixes (isolated files):**
   - `OnboardingScreens.kt` (photo blurb mismatch + sex field label)
   - `VoiceAssistant.kt` (`"Recording for"` when idle + duplicate cancel buttons)
   - `AllergiesScreen.kt` (clay `StatusTag` for `Severe` anaphylaxis)
   - `TodayScreen.kt` (duplicate `"Asleep time not recorded"`, Cycle card for male members, distinct Quick Log icons)
   - `PregnancyScreen.kt` (`"a ear of corn"` → `"an ear of corn"`)
   - `AssessmentsScreen.kt` (`"Standardized"` → `"Standardised"`, remove `"tap to delete"` row behavior)
2. **Wave 2 — Shared component & layout fixes (touch carefully, re-record Roborazzi goldens):**
   - `design/EditorDialog.kt` (bottom scroll padding + vertical-center footer `Cancel`)
   - `SettingsScreen.kt` (align section labels & chevrons)
   - `StatusTag` (preserve scientific unit casing like `mmHg`, `mmol/L`)
   - Sparkline `Canvas` inset (fix right-edge clipped endpoint rings on Today, Me, Person, Regimen, Episodes)
   - `Theme.kt` / canonical buttons (`12.dp` radius + disabled label contrast + flush `InlineActionLink`)
3. **Wave 3 — Screen-specific UX decluttering & uncovered golden coverage:**
   - `PersonScreen.kt` (deduplicate Vitals `SNAPSHOT` + truncated `"Blood"` / `"Resting"`)
   - `HubScreen.kt` (consolidate Condition Hub header controls)
   - `SleepScreen.kt` (plain-English `"Bathroom trips"` / `"Time to sleep"`, tidy counts)
   - `IntegrationsScreen.kt`, `ConnectionsScreen.kt`, `DataQualityScreen.kt`, `TreeScreen.kt`, `SearchScreen.kt`
   - Add Roborazzi goldens for the 6 uncovered routes (`update-required`, `measurement-data`, `intimacy`, `security`, `ai-assistants`, `year-review`).
