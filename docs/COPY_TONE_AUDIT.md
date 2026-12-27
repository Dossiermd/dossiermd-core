# Cross-Platform Plain-Language Copy, Jargon & Tone Audit

> **Target repository:** `Dossiermd/dossiermd-core` (`web/`, `android/`, `ios/`, `shared/`, `viewer/`)
> **Audit date:** 2026-12-27
> **Base commit:** `ebfd015` (`origin/main`)
> **Scope:** Systematic sweep of user-facing strings across patient web, Android, iOS twins, shared Help Center content, and the offline archive viewer against `CLAUDE.md`, `android/CLAUDE.md` ("Plain sentences, British spelling, no exclamation marks"), and `design-principles.md` ("Encryption is felt as recovery, not cryptography").

---

## Findings Resolved in This Branch (`audit/copy-jargon-tone`)

### 1. Internal `"Tier-2"` engineering taxonomy leaked to patients
- **Break-glass emergency access (`BreakGlassPanel.tsx`, `BreakGlassPanel.kt`, `BreakGlassPanel.swift`):** Removed `(Tier-2)` from *"records and documents you marked private (Tier-2)"* across all three clients so it reads in plain language.
- **Genetics processing toggle (`GeneticsPage.tsx`, `GeneticsScreen.kt`, `GeneticsScreen.swift`):** Replaced *"this variant is Tier-2"* (web) and *"Allow processing (off = Tier-2, recommended)"* (Android/iOS) with plain-English *"this variant stays private"* / *"Allow processing (off = kept private, recommended)"*.

### 2. Internal `"unit"` data-model terminology leaked instead of `"family"`
- **`web/src/components/CreateUnitDialog.tsx`:** Replaced every user-facing `"unit"` label/heading/description/toast (`New unit`, `Create a new unit`, `Unit name`, `Create unit`, `Unit created`, `Could not create the unit.`) with `"family"`, and aligned *"recovery code"* → *"recovery phrase"* to match `NEW_FAMILY_REAUTH_HINT` directly below it.
- **`web/src/components/RelationshipsCard.tsx`:** `"Add another person to this unit"` → `"Add another person to this family"`.
- **`web/src/components/SecurityCards.tsx`:** Fallback `"another unit"` → `"another family"`.
- **Family history fallback (3-way twin — `FamilyHistoryPage.tsx`, `FamilyHistory.kt`, `FamilyHistory.swift`):** `"shared by ... another unit"` → `"shared by ... another family"` (twin unit tests updated in lockstep).
- **`web/src/pages/JournalPage.tsx` & `web/src/pages/PersonPage.tsx`:** Replaced `"in this unit"` / `"belong to another unit"` with `"in this family"` / `"belong to another family"`.
- **`android/app/src/main/java/com/dossiermd/ui/AddMeasurementDialog.kt`:** Removed `"$it unit"` / `"this unit"` in the save-footer visibility caption in favour of `${unitName ?: "this family"}`.
- **`android/app/src/main/java/com/dossiermd/ui/IntegrationsScreen.kt`:** `"Add a person to this unit"` → `"Add a person to this family"`.
- **`android/app/src/main/java/com/dossiermd/ui/RecoveryPhraseScreen.kt`:** `"this unit's key"` → `"this family's key"`.
- **Weekly summary & fallback (`android/SettingsScreen.kt`, `ios/SettingsScreen.swift`):** `"Your unit"` → `"Your family"` and `"what changed in this unit"` → `"what changed in this family"`.
- *Note:* `AutoSharingCard.tsx:103`, `AuditPage.tsx:120`, and `AuditScreen.swift:33` are already addressed in draft PR #1395 and intentionally left untouched here to avoid merge conflicts.

### 3. Typographic jargon (`"em-dash"`) replaced with plain language
- **`web/src/pages/DataQualityPage.tsx` & `ios/DossierMD/Screens/DataQualityScreen.swift`:** Updated `"Most recent entry per domain — em-dash = never tracked"` to `"Most recent entry per domain — “—” means not tracked yet."` matching the Android wording already prepared in draft PR #1394.

### 4. British English spelling consistency
- **Record vocabulary & form labels (3-way twin + fixture — `RecordForm.tsx`, `web/src/lib/records.ts`, `android/Records.kt`, `ios/Records.swift`, `tests/fixtures/record_dates_v1.json`):** Standardised `"Immunization"` → `"Immunisation"` to match the rest of the app (navigation, reports, Immunisations page, and offline viewer). Rebuilt `app/export/viewer_assets/` because `web/src/lib/records.ts` is viewer-reachable.
- **Help Center (`understand-record` across `shared/src/help/content/records-documents.tsx`, `android/HelpContent.kt`, `ios/HelpContent.swift`):** Standardised `"Authorized"` / `"authorized"` → `"Authorised"` / `"authorised"`.
- *Note:* `"Standardized"` → `"Standardised"` in `AssessmentsScreen` / `TakeAssessmentDialog` is already addressed in draft PR #1394.

### 5. Action verb consistency & calm error/feedback tone
- **`web/src/pages/AcceptInvitePage.tsx` & `web/src/pages/HelpCenter.tsx`:** Standardised the last two `"Log in"` occurrences to `"Sign in"`.
- **Feedback confirmation (`android/Screens.kt`, `ios/AccountDialogs.swift`):** Removed exclamation marks (`"Thanks!"` / `"Thank you!"` → `"Thank you"` / `"Thank you."`) per `android/CLAUDE.md`.
- **`web/src/components/AddFoodDialog.tsx` & `web/src/pages/IntakeFillPage.tsx`:** Replaced vague `"Something went wrong"` fallbacks with clear, actionable copy explaining what happened and what the user can do next.

---

## Deferred / Tracked for Follow-up Waves
- **Sleep clinical labels (`"Nocturia"`, `"Avg nocturia"`, `"Latency"`):** Shared across `web/src/lib/sleep.ts`, `SleepPage.tsx`, `viewer/src/sections/Sleep.tsx`, `android/SleepScreen.kt`, and `ios/SleepScreen.swift` (with Roborazzi snapshots and stories asserting the current labels). Scheduled for the dedicated Android Waves 2–3 / cross-platform sleep UX pass.
- **`HubCopy.customize` (`"Customize"` / `"Customized"` → `"Customise"` / `"Customised"`):** Shared 3-way twin across `shared/src/hubCopy.ts`, `android/Hubs.kt`, `ios/Hubs.swift`, and Help Center with extensive test & UI assertions — clean candidate for a dedicated hubs polish commit.
- **Newly redesigned screens on `main` (`WelcomeSetup`, `FirstStepsCard`, `SignInProtection`, `DataPortabilityCopy`):** Audited; copy already follows plain-English, calm British-spelling conventions cleanly.
