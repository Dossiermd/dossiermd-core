# Persona 2 Audit — Stressed Caregiver Managing a Child & Ageing Parent

**Scope:** Net-new multi-member patient-safety, wrong-person-logging prevention, deceased-member protection, role/permission clarity, and proxy-language audit across untouched web and Android surfaces (`main` @ `35168e7`). Zero file overlap with open PRs `#1394`, `#1395`, `#1416`, `#1417`, `#1422`, `#1425`, Persona 1 (`#1441`), or Persona 3.

---

## Summary of Findings & Fixes

### P1 — Preventing Wrong-Person Logging, Deceased-Member Mix-Ups & Uninformed Family Invites

1. **Quick Add defaults (`web/src/components/QuickActions.tsx`)**
   - **Finding:** `+ → Upload a document` and `+ → New calendar event` omitted `defaultMemberId={subject?.id}`, silently defaulting to the caregiver (`is_self`) even while viewing a child's or parent's chart. `+ → Log sleep` had no person picker at all.
   - **Fix:** Passed `defaultMemberId={subject?.id}` to `UploadDocumentDialog` and `AddEventDialog`, and passed `members={local}` to `AddSleepDialog`.

2. **Canonical `MemberSelect` & live-logging deceased warnings (`web/src/components/MemberSelect.tsx`, `AddMeasurementDialog.tsx`, `QuickDoseDialog.tsx`, `AddEventDialog.tsx`, `AddReminderDialog.tsx`)**
   - **Finding:** `MemberSelect`, `AddEventDialog`, and `AddReminderDialog` listed deceased relatives identically to living family members with no `(deceased)` cue, and live-logging dialogs gave no warning before logging a "now" reading, dose, or reminder on a deceased relative.
   - **Fix:** Sorted living members before deceased and appended `(deceased)` across `MemberSelect`, `AddEventDialog`, and `AddReminderDialog`; added calm inline notices when a deceased person is selected in `AddMeasurementDialog`, `QuickDoseDialog`, `AddEventDialog`, and `AddReminderDialog`.

3. **Medication/supplement create & edit dialogs (`web/src/components/AddSupplementDialog.tsx`, `web/src/pages/SupplementsPage.tsx`)**
   - **Finding:** `AddSupplementDialog` and `EditSupplementDialog` never displayed the patient's name, and `SupplementsPage`'s header omitted the active member's name and hardcoded second-person `"Add your current medications"` copy.
   - **Fix:** Added optional `memberName` and `isDeceased` props to both dialogs (displaying `For {memberName}.` and a deceased history notice), showed `For {person.display_name}` in `SupplementsPage`'s header when 2+ members exist, and made first-run copy proxy-safe.

4. **Inviting logins — deceased relatives & family-wide privacy disclosure (`web/src/components/InviteUserDialog.tsx`, `web/src/pages/UsersPage.tsx`, `android/app/src/main/java/com/dossiermd/ui/UsersScreen.kt`)**
   - **Finding:** Both Web (`InviteUserDialog`) and Android (`UsersScreen`) offered deceased relatives as claimable login candidates (`!m.is_deceased` missing), omitted a family-wide visibility disclosure before creating an invite, only hinted about Admins on Web, and omitted the **Admin** role from `UsersPage`'s Roles card.
   - **Fix:** Excluded `is_deceased` from claimable invite targets on Web & Android; added dynamic per-role capability hints and a family-wide visibility disclosure to both invite dialogs; added **Admin** to `UsersPage`'s Roles card.

5. **Sleep dialog person picker & proxy-safe labels (`web/src/components/AddSleepDialog.tsx`)**
   - **Finding:** `AddSleepDialog` had no person picker from Quick Add and used self-only field labels (`Night of (the morning you woke up)`, `Times you woke`).
   - **Fix:** Added optional `members?: Member[]` picker via `MemberSelect` when creating from Quick Add, added a deceased-member warning, and updated field labels to proxy-safe wording (`Night of (morning woken)`, `Awakenings`).

6. **Intimacy dialog person confirmation & Quick Add active-person label (`web/src/components/LogIntimacyDialog.tsx`, `web/src/components/AppShell.tsx`)**
   - **Finding:** `LogIntimacyDialog` intentionally logs for `self` even while viewing another family member, yet never named `member.display_name` inside the dialog; Quick Add menu didn't show who was currently active.
   - **Fix:** Prefixed `LogIntimacyDialog`'s description with `For {member.display_name}.` and showed `Quick add · {active.display_name}` in `AppShell`'s Quick Add header when 2+ members exist.

### P2 — Mobile Active-Person Visibility, View-Only Clarity & Mid-Flow Person Context

7. **Mobile header member visibility (`web/src/components/AppShell.tsx`)**: Kept the active member's truncated name visible on mobile viewports when a family has 2+ members (preventing identical-initial avatar confusion) and added a `Deceased` pill when viewing an "In memory" relative.
8. **View-only clarity (`web/src/pages/InboxPage.tsx`, `web/src/pages/CyclePage.tsx`)**: Replaced Inbox's misleading `"Nothing to file"` forwarding prompt for viewers with `"View-only access"`, disabled `CyclePage`'s day-modal fieldset for viewers, hid `"Log "` in the modal title for viewers, named the active member, and showed a quiet view-only footer note.
9. **Mid-flow person context (`web/src/components/TakeAssessmentDialog.tsx`, `web/src/pages/PregnancyPage.tsx`, `web/src/pages/NewbornPage.tsx`)**: Kept `For {memberName}` visible in `TakeAssessmentDialog`'s pinned header, `PregnancyPage`'s header, and `NewbornPage`'s `BottleDialog`.
