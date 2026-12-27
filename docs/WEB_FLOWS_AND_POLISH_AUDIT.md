# Patient Web — Interactive Flows, Error States & P3 Polish Audit

> **Target repository:** `Dossiermd/dossiermd-core` (`web/`)
> **Audit date:** 2026-12-27
> **Base commit:** `ebfd015` (`origin/main`)
> **Scope:** Interactive flows (including the newly redesigned 3-question `WelcomeSetup` onboarding), error/empty/loading states, ARIA alert announcements across forms and public share pages, and remaining P3 items from `WEB_VISUAL_AUDIT.md` (with zero overlap against PR #1395's edited lines).

---

## Findings Resolved in This Branch (`audit/web-flows-and-polish`)

### 1. Newly Redesigned Onboarding (`WelcomeSetup.tsx`)
- **Silent failure on Step 2 (`AboutYouPage`):** Previously, if `api.listMembers` failed while on Step 2, `Continue` stayed permanently disabled (`!self`) with no explanation. Now surfaces an inline `role="alert"` error (`"Couldn't load your profile details. Try again, or skip this for now."`) with a `"Try again"` button.
- **Input affordance:** Added `placeholder="e.g. 1988"` to the Birth year input.

### 2. Interactive Form & Flow Accessibility (`role="alert"`)
Added missing `role="alert"` on dynamic failure messages so assistive technology announces errors immediately without requiring focus movement:
- Public password-protected recipient forms: `IntakeFillPage.tsx`, `ReportPage.tsx`, `SharedDocumentPage.tsx`.
- In-app interactive dialogs & panels: `AddFoodDialog.tsx` (meal photo estimation error), `EraseFamilyDialog.tsx` (preview load error), `ShareLinkDialog.tsx` (file list error), `VoiceReviewCard.tsx` (unmatched food error), `ReportsPage.tsx` (report preview assembly error), and `ConnectionsPage.tsx` (emergency-access decline failures).

### 3. Patient Web P3 Visual & UX Polish
- **`MemberChip.tsx` (Assistant `"Everyone in the family"`):** Synthetic family-wide option (`id === ""`) now renders a clean circular `<Users />` icon instead of a generated `"EI"` initials avatar.
- **`DeveloperPage.tsx`:** Hides the `Refresh usage` utility button when the user has zero active/revoked API keys and no read error.
- **`ReportsPage.tsx`:** Adds `<Spinner className="size-4" />` and `role="status"` to `"Assembling the report…"` to match `ReportPrintPage` and `ReportReview`.
- **`HomePage.tsx`:** Strengthened the secondary `Log a reading` hero button border (`border-foreground/30`) for Light High-Contrast legibility inside the dark hero band, and added a `·` separator between the audit action and actor name in the `Latest` ticker.
- **`NutritionPage.tsx`:** Prevented the 7-day verdict from claiming `"Nothing logged in the last 7 days."` when food entries exist without recorded calories; now explains `"Food logged without calories — add calories to see a daily average."`
- **`GrowthPage.tsx`:** Added a calm contextual banner when viewing a person aged 20+ explaining that WHO/CDC percentile curves apply to ages 0–20 (and directing to Measurements), improved ochre banner text legibility (`text-foreground` on `bg-ochre-tint`), and updated `"pediatrician"` → `"paediatrician"`.
