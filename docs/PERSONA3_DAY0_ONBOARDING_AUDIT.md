# Persona 3 UX, Onboarding & Trust Audit — First-Time Non-Technical User (Day 0)

**Persona:** Anxious, non-technical patient opening DossierMD on Day 0 — signing up, uploading their first lab PDF or scan folder, importing health readings from a file, recovering a forgotten password, confirming an email-in sender, reviewing background exports/shares, or asking the assistant their first question.

**Scope:** Standalone wave across **Web** and **Android** with **zero file overlap** against open audit draft PRs `#1394`, `#1395`, `#1416`, `#1417`, `#1422`, `#1425`, `#1441` (Persona 1), and `#1442` (Persona 2).

---

## Summary of Resolved Findings

### P1 — High-Impact Onboarding, Trust & Accidental-Loss Safeguards

1. **DocumentsPage filtered empty state & active-member upload defaults (`web/src/pages/DocumentsPage.tsx`)**
   - **Finding:** Filtering by type, year, or condition to zero results rendered `<BlurredPreview title="No documents yet">` with sample rows and no `"Clear filters"` escape hatch — making a new user think their uploaded documents had disappeared. Upload dialogs also ignored the currently selected member filter (`?member=`).
   - **Fix:** Added a clear filtered empty state (`"No documents match your filters"`) with a one-click `"Clear filters"` button resetting type, year, and condition chips; passed `defaultMemberId={memberId || undefined}` into `UploadDocumentDialog` and `UploadCollectionDialog`.

2. **Accurate encryption promise, plain copy, inline validation & pluralisation (`web/src/components/UploadCollectionDialog.tsx`, `web/src/components/UploadDocumentDialog.tsx`)**
   - **Finding:** `UploadCollectionDialog` claimed files were `"encrypted before upload"` (inaccurate — `api.uploadCollection` uploads over TLS and encrypts before storage, whereas `UploadDocumentDialog` accurately states `"encrypted before it's stored"`), used `"DICOM slices"` jargon, showed robotic `"1 file(s)"`, lacked `defaultMemberId` / `pickedId` reset, and reported validation errors only in transient toasts. `UploadDocumentDialog` did not reset `pickedId` on close and omitted `autoComplete="off"` on the one-time PDF/ZIP unlock password field.
   - **Fix:** Aligned `UploadCollectionDialog` copy to `"encrypted before they're stored"` and plain `"scan images"`, fixed singular/plural (`1 file` / `2 files`), added `defaultMemberId` and `pickedId` reset, surfaced persistent inline errors (`<FormError>` / `<Field error>` alongside existing toast notifications), and added `autoComplete="off"` on `#doc-password`.

3. **Confirmation before deleting health data sources — Web & Android (`web/src/pages/ImportDataPage.tsx`, `android/app/src/main/java/com/dossiermd/ui/ImportDataScreen.kt`)**
   - **Finding:** Tapping the trash / remove button on a registered health data source immediately deleted it without confirmation or reassurance about whether already-imported readings would be erased. Android also exposed raw `"HTTP 503"` text on load failure and rendered remove errors without assertive live-region semantics.
   - **Fix:** Added a `ConfirmDialog` on both Web and Android explaining `"This removes <source> from your sources list. Readings already imported stay in your record."`, disabled the button while pending, switched Android errors to `WriteError`, and replaced the raw HTTP status prefix with a calm `"Last checked <time>"` note.

4. **Confirmation before deleting prepared background exports — Web & Android (`web/src/components/BackgroundExports.tsx`, `android/app/src/main/java/com/dossiermd/ui/BackgroundExports.kt`)**
   - **Finding:** Tapping the delete icon on a prepared archive or backup deleted it immediately with one click — risking accidental loss of an export that took minutes to build and leaving users anxious about whether their records were affected.
   - **Fix:** Added a `ConfirmDialog` on both Web and Android (`"Delete this <kind>?"`, `"This removes the downloadable file from the list. Your records in DossierMD aren't affected."`) and disabled the trigger while deletion is in flight. Updated `BackgroundExports.test.tsx` and `DataExportPage.test.tsx` to confirm the dialog.

5. **Password reset clarity, autofill & live confirmation (`web/src/pages/ForgotPasswordPage.tsx`, `web/src/pages/RegisterPage.tsx`, `web/src/pages/RecoverAccountPage.tsx`)**
   - **Finding:** `ForgotPasswordPage` displayed `"Prior sign-in code (optional)"` with zero explanation (confusing first-time users who wonder where to find a code), omitted `autoComplete="email"`, and omitted `role="status"` on the confirmation message. `RegisterPage` (`#display_name`) and `RecoverAccountPage` (`#rec-email`) also lacked browser autofill hints.
   - **Fix:** Added plain-English hint `"Only needed if you've been asked to wait after too many reset requests — leave this blank otherwise."`, `autoComplete="email"`, and `role="status"` on `ForgotPasswordPage`; added `autoComplete="name"` on `RegisterPage` and `autoComplete="email"` on `RecoverAccountPage`.

6. **Android sign-up consent targets, resend cooldown & autofill (`android/app/src/main/java/com/dossiermd/ui/SignUpScreen.kt`)**
   - **Finding:** Legal/consent rows (`AcceptanceRow`) only toggled when tapping the small checkbox box itself rather than the full statement row; `"Resend code"` stayed permanently disabled once tapped (`resent = true` with no timer), trapping users if the first resend did not arrive; name, email, and new password inputs omitted `ContentType` autofill hints.
   - **Fix:** Made `AcceptanceRow` full-row `.toggleable(..., role = Role.Checkbox)` with `48.dp` min height and `onCheckedChange = null` on the inner `Checkbox`; added a 30-second cooldown (`LaunchedEffect(resent)`) with a polite live-region announcement (`"Code sent. You can request another in 30 seconds."`); declared `ContentType.PersonFullName`, `ContentType.EmailAddress`, and `ContentType.NewPassword` (+ `KeyboardType.Password`).

---

### P2 — Dead Ends, Jargon, Error Recovery & Destructive Clarity

7. **Assistant error handling, retry & keyboard reachability (`web/src/pages/AssistantPage.tsx`)**
   - Mapped `NetworkError` to plain-English connectivity guidance while preserving the established transient failure copy (including HTTP 429).
   - Rendered failed assistant replies with `role="alert"` and a `"Try again"` button that resends the preceding user question; suppressed contextual follow-up chips when the last reply failed.
   - Added `focus-visible:opacity-100` to the conversation delete icon and an `onError` toast when deleting a conversation fails.

8. **Post-action next steps (`web/src/components/ImportPreviewCard.tsx`, `web/src/pages/ImportDataPage.tsx`, `web/src/pages/ConfirmSenderPage.tsx`)**
   - Added a `"View readings"` primary button after a committed file import (navigating to `/measurements/:memberId`).
   - Added clear next-step links on `ConfirmSenderPage` (`"Go to inbox"` / `"Back to sign in"` when confirmed; `"Manage email-in settings"` / `"Back to sign in"` when expired).

9. **Plain-English emergency recovery & specific destructive confirmations (`web/src/pages/RecoveryCancelPage.tsx`, `web/src/components/SharingAccessCard.tsx`, `web/src/pages/DocumentPage.tsx`)**
   - Replaced `"isolated recovery service"` / `"keys"` jargon in `RecoveryCancelPage` body copy with plain-English privacy reassurance.
   - Added a `ConfirmDialog` before `"Clear all"` past shares in `SharingAccessCard`, and named the specific share/link in the revoke confirmation description.
   - Named the specific document (`display_name ?? filename`) in `DocumentPage`'s delete confirmation dialog title.

10. **Android recovery, upload error & erase preview retry (`android/app/src/main/java/com/dossiermd/ui/UploadDialog.kt`, `ResetPasswordScreen.kt`, `DeleteFamilyDialog.kt`)**
    - Upgraded `UploadDialog` `transferError` to `WriteError` (assertive live region).
    - Added `ContentType.EmailAddress` and `ContentType.NewPassword` to `ResetPasswordScreen`, and `ContentType.Password` + `KeyboardType.Password` to `DeleteFamilyDialog`.
    - Added a `"Try again"` button to `DeleteFamilyDialog` when the erase preview fails to load, instead of stranding the user with only `"Cancel"`.

---

## Deferred Findings (Zero-Overlap Respect)

- **`android/app/src/main/java/com/dossiermd/ui/AuthScreens.kt`** (already modified in open Draft PR `#1394`):
  - Replace engineering jargon in `PinSetupDialog` (`"biometric hardware"`, `"filler blob"`, `"on disk"`, `"armed"`) with plain English and re-record `pin-setup-*` / `screen-pin-setup-redesign*` Roborazzi goldens once `#1394` merges.
  - Upgrade lock-screen error lines (`vm.lockError`, `vm.pinError`) to `WriteError` and add `ContentType.SmsOtpCode` on `SecondFactorStep`'s `Authentication code` field.
