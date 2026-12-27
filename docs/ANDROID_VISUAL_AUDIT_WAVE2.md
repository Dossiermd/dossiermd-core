# Android Mobile App — UI/UX Visual Audit Wave 2 (Follow-up)

> **Target repository:** `Dossiermd/dossiermd-core` (`android/app/`)
> **Audit date:** 2026-12-27
> **Base commit:** `ebfd015` (`origin/main`)
> **Scope:** Unfixed P1/P2 findings from `ANDROID_VISUAL_AUDIT.md` on screens untouched by PR #1394, plus visual inspection of newly landed `SignInProtection` (`#1390`) and redesigned `Your data` (`#1389`), and Roborazzi coverage for previously uncovered `UpdateRequiredScreen`.

---

## Findings Resolved in This Branch (`audit/android-visual-wave-2`)

### 1. P1 — Gap-isolated hourly-mean chart points vanished into 1px specks (`PersonScreen.kt`)
- **Evidence:** `actual-shell-phone-high-contrast-measurements.png` showed 4 of 5 hourly-mean blood pressure buckets as barely-visible 1px specks with no connecting line because each bucket was >3 hours apart (`gapThreshold`), leaving zero line segments and only a single dot on `pts.lastOrNull()`.
- **Fix:** Added `isIsolatedChartPoint(times, index, gapThreshold)` and drew explicit `radius = 5f` circles for every gap-isolated point (both systolic `lineColor` and paired diastolic `axisColor`) when `!markAll`, preserving honest gap breaks while making every plotted bucket clearly visible.

### 2. P1 — `ExerciseScreen` `LoadGauge` `Spike` marker rendered in teal instead of warning clay (`ExerciseScreen.kt`)
- **Evidence:** `screen-exercise-overview.png` showed `3.36 · Spike` ("Ramping up fast — protect your recovery") with a calm bright teal marker. `LoadGauge` computed `val tint = when { r > 1.5 -> clay ... }` but hardcoded `.background(tealBright)`.
- **Fix:** Replaced `.background(tealBright)` with `.background(tint)` and removed the unused `tealBright` local variable.

### 3. P1 — `AddMeasurementDialog` (`Log a reading`) floated unit far right away from the hero figure (`AddMeasurementDialog.kt`)
- **Evidence:** `manual-reading-live-range.png` rendered `"96"` centered and `"kg"` stranded on the far-right wall because `ManualBpValue` took `Modifier.weight(1f)`.
- **Fix:** Replaced `Modifier.weight(1f)` with `Modifier.widthIn(min = 96.dp, max = 180.dp)` inside the centered `Row` so `"96 kg"` reads together as one clinical value.

### 4. P2 — `EpisodesScreen` frequency chart used bare month digits (`04`–`09`) and lacked axis labels (`EpisodesScreen.kt`)
- **Evidence:** `screen-episodes-redesign.png` labelled the 6 bars `"04"`..`"09"` with no Y-axis or X-axis titles (contrary to `CLAUDE.md` and diverging from Web's `EpisodesPage.tsx` short month names).
- **Fix:** Added `episodeMonthShortLabel(ymKey)` formatting `"Apr"`..`"Sep"` in English and added `"Episodes"` and `"Month"` axis labels.

### 5. P2 — `UpdateRequiredScreen` button shape & uncovered Roborazzi coverage (`UpdateRequiredScreen.kt`, `VisualAuditWave2Test.kt`)
- **Fix:** Applied `ControlShape` (`12.dp`) to the primary `"Update in Google Play"` CTA per `android/CLAUDE.md` (`Radii: 18dp cards, 12dp controls, 999dp pills, 24dp sheets and dialogs`).
- **Coverage:** Added `VisualAuditWave2Test.kt` with unit tests for `isIsolatedChartPoint` and `episodeMonthShortLabel`, plus light and dark/1.8× Roborazzi goldens (`screen-update-required-light.png`, `screen-update-required-dark-large.png`).

---

## Newly Redesigned Screens Audited on `main` (`ebfd015`)
- **`SignInProtection` (`sign-in-protection*.png`, `#1390`):** Clean typography, spacing, and plain-language security hierarchy — no P1/P2 defects.
- **`Your data` (`portability-data-phone-light.png`, `#1389`):** Clear hierarchy and safety acknowledgements; disabled button contrast (`Download my archive`) remains tracked for a dedicated `Theme.kt` button-defaults wave after PR #1394 merges (to avoid global golden churn).
