# DossierMD Patient Web App — UI & UX Visual Audit

**Scope:** Patient web app (`web/`, plus canonical web UI primitives in `shared/src/ui/`).  
**Excluded:** `admin/` console and standalone offline `viewer/` UI (though `viewer` assets are rebuilt whenever `shared/src/` or `web/src/lib/` changes).  
**Method:** Live Playwright inspection against the full Docker Compose dev stack (`db`, `redis`, `kms`, `api`, `web`) with a seeded 4-person household (*The Morgans*: Alex [self, age 37], Jordan [husband], Maya [daughter, age 5], Robert [father, age 68]) and realistic longitudinal data across vitals, medications, supplements, allergies, conditions/procedures, sleep, nutrition, workouts, episodes, assessments, immunizations, care team, calendar events, and overdue reminders.  
**Coverage:** **91 baseline screenshots** across **~48 routes** covering:
- **Public & Auth flows:** Login (Light, Dark, Mobile), Register (Desktop, Mobile), Forgot Password, Server Key Trust dialog, Privacy, Terms, Legal Notice, Help Center.
- **Desktop Light (`1366×900`):** Home, People & Family Tree, Person Detail, Calendar, Reminders, Notifications, Measurements (overview + table), Sleep, Nutrition (Today + Trends), Journal, Medications, Supplements, Exercise (Overview, Strength, Cardio, Classes, Sport), Assessments, Episodes, Cycle, Growth, Pregnancy, Newborn, Medical History, Condition Hubs, Documents, Inbox, Labs, Immunizations, Care Team, Genetics, Insurance, Allergies, Family History, Pedigree, Connections, Sharing, Users, Reports, Import Data, Your Data, Data Quality, Settings, Security, Developer, Audit Log, Assistant, plus interactive Global Search (`⌘K`) and Voice Capture modal.
- **Dark Mode (`1366×900`):** 10 representative routes across Home, People, Measurements, Medications, Exercise, Documents, Reports, Settings, Security, and Login.
- **High-Contrast Mode (`1366×900`):** Light High-Contrast and Dark High-Contrast across Home, Measurements, and Settings.
- **Mobile Web (`390×844`):** 18 key routes plus the open slide-over navigation drawer.
- **Automated DOM telemetry:** 0 uncaught page errors, 0 broken `<img>` elements, 0 horizontal overflows (`scrollWidth <= clientWidth`), 0 duplicate `<h1>` elements, and **1 verified landmark defect** (missing page `<h1>` on all 5 `/exercise/*` views).

---

## Severity Definitions

- **P0 — Critical / Blocking:** Broken flow, inaccessible control, lost data, or unreadable clinical information. *(0 found on patient web.)*
- **P1 — High Impact (Visual Collision, Broken Geometry, Accessibility Landmark):** Overlapping controls, distorted pill tracks, misaligned interactive inputs, or missing page-level `<h1>` landmarks.
- **P2 — Medium Impact (Clarity, Consistency, Mobile Affordances, Clinical Copy):** Ambiguous navigation labels, misleading alert colors on zero counts, raw data formatting in charts, missing password toggles, internal jargon leaking into user copy, or broken grid symmetry.
- **P3 — Polish / Follow-up:** Structural density improvements, secondary-vs-primary header CTA hierarchy, and contextual hints worth addressing in follow-up passes.

---

## What's Genuinely Good — Keep It

Before fixing anything, preserve these strengths:
1. **Editorial warmth & visual restraint:** The warm paper canvas (`hsl(var(--background))`), deep teal primary accent, serif display titles, and hairline card borders feel calm, trustworthy, and distinctly non-clinical-boilerplate.
2. **Dark & High-Contrast discipline:** Both Dark mode and High-Contrast (Light & Dark) maintain crisp borders, readable contrast ratios, and clear focus rings across every tested screen — including charts, dark ink hero bands, and cards.
3. **Zero horizontal overflow at `390×844`:** Every single route tested on mobile web stayed strictly within `390px` width without unintentional horizontal page scrolling.
4. **Thoughtful clinical safety copy:** Empty allergy states are withheld until reads actually succeed (`AllergiesCard`), offline/privacy disclosures are plain-spoken, and family-wide vs. individual scoping is consistently surfaced via `MemberChip`.
5. **Interactive keyboard & command palette infrastructure:** `GlobalSearch` (`⌘K`), `StickySectionNav`, and keyboard-navigable `Segmented` / `TabsList` controls already have solid ARIA wiring and focus restoration.

---

## P1 Findings — High Impact (Fix in This Branch)

### P1-1. Wrapped `Segmented`, `TabsList`, and `TimeRangeChips` pill tracks morph into giant rounded egg/oval blobs
- **Evidence:** `93-measurements-mobile.png`, `92-person-detail-mobile.png`, `94-medications-mobile.png`, `99-exercise-mobile.png`, `100-sleep-mobile.png`, `19-sleep-desktop.png`.
- **Root Cause:** `rounded-full` (`border-radius: 9999px`) is paired with `flex-wrap` on multi-row control tracks:
  - `shared/src/ui/section.tsx:276` (`Segmented`)
  - `shared/src/ui/tabs.tsx:14` (`TabsList`)
  - `web/src/components/TimeRangeChips.tsx:86` (custom date-range container)
  When chips wrap onto 2–4 rows (especially at `390px` mobile width, or on Sleep desktop where 6 metric chips wrap), CSS clamps `border-radius: 9999px` to `height / 2`, turning the container track into a huge stadium/egg shape with oversized rounded corners around rectangular rows of chips.
- **Fix:** Replace `rounded-full` with `rounded-2xl` on all three wrapping track containers while keeping the individual inner buttons/triggers `rounded-full`. *(Note: touches `shared/src/ui/`, so `@dossiermd/shared` and `viewer` assets in `app/export/viewer_assets/` must be rebuilt.)*

### P1-2. `FormattedDateInput` vertically misaligns date text ~15px above `"Today ·"` on Nutrition and Exercise
- **Evidence:** `20-nutrition-desktop.png`, `98-nutrition-mobile.png`, `26-exercise-desktop.png`, `99-exercise-mobile.png`.
- **Root Cause:** `web/src/components/ui/input.tsx:32-38` renders the outer `<div>` of `FormattedDateInput` with `className={cn("relative min-h-[44px] min-w-[44px]", className)}` without `flex items-center`. Callers such as `NutritionPage.tsx:474` and `ExercisePage.tsx:647` pass `faceClassName="block px-1"`, which overrides the inner `flex` via `cn()` and pins the formatted date string to the top edge of the `44px` hit box instead of vertically centering it alongside `"Today ·"`.
- **Fix:** Add `flex items-center` to the outer `<div>` in `FormattedDateInput` (`web/src/components/ui/input.tsx:32`) so compact inline faces and full-width form faces alike sit vertically centered inside the `44px` touch target.

### P1-3. `MedChangeCard` ("Titration tracker") `Log a change` button collides with description text and overflows its border on `390px` mobile
- **Evidence:** `94-medications-mobile.png`.
- **Root Cause:** `web/src/components/MedChangeCard.tsx:37-44` uses `<div className="flex items-center justify-between gap-3">` without `flex-wrap`, and `<Button>` without `shrink-0`. On a `390px` viewport the button compresses/clips horizontally and collides visually with the multi-line description paragraph.
- **Fix:** Add `flex-wrap` to the header flex container and `className="shrink-0"` on the `Log a change` button so it stacks cleanly onto the next line with full breathing room on narrow viewports.

### P1-4. `FamilyTreeGraph` floating zoom controls (`− ⤢ +`) overlap the top generation node on `390px` mobile
- **Evidence:** `91-people-mobile.png`.
- **Root Cause:** `web/src/components/FamilyTreeGraph.tsx:566` positions the zoom toolbar `absolute right-3 top-3 z-10` directly on top of the `p-2` scroll canvas (`line 580`). On narrow phones, the centered top-generation node (`Robert Morgan`) sits right underneath the floating buttons, obscuring the relative's name and status.
- **Fix:** Add top clearance to the scroll canvas on narrow viewports (`pt-14 sm:pt-2` on `web/src/components/FamilyTreeGraph.tsx:580`) so generation `-1` nodes always start cleanly below the floating zoom controls on mobile while preserving the desktop layout.

### P1-5. `ExercisePage` has no `<h1>` landmark on all 5 views (`/exercise`, `/strength`, `/cardio`, `/classes`, `/sport`), plus lowercase `"strength"` activity tag and repeated baseline copy
- **Evidence:** `_audit_telemetry.json` (`h1="Health record"` shell fallback on `/exercise`, `/exercise/strength`, `/exercise/cardio`), `26-exercise-desktop.png`, `99-exercise-mobile.png`.
- **Root Cause:**
  1. `web/src/components/exercise/TrainingHero.tsx:85` hardcodes `<h2>` for the hero headline, and `ExercisePage.tsx:969` renders no `PageHeader`, leaving every Exercise view without a page `<h1>`.
  2. `web/src/lib/workouts.ts:82-84` (`activityLabel`) falls back to raw `t.replace(/_/g, " ")` without capitalizing, turning `"strength"` into `"Full Body Strength · strength"` alongside `"Morning Park Run · Cardio"`.
  3. `web/src/pages/ExercisePage.tsx:976` passes `note={load ? acwrLabel(load.ratio, load.building) : undefined}`, rendering `"Building your baseline"` directly below `LoadGauge`'s own `"Building baseline"` label (`web/src/components/exercise/LoadGauge.tsx:71`).
- **Fix:**
  1. Add `as?: "h1" | "h2"` (default `"h2"`) to `TrainingHero` (`web/src/components/exercise/TrainingHero.tsx:13-87`) and pass `as="h1"` from `ExercisePage.tsx:969`.
  2. Capitalize fallback slugs in `activityLabel` (`web/src/lib/workouts.ts:82-84`) and map `"strength"` → `"Strength"` cleanly.
  3. Omit the redundant `"Building your baseline"` sub-note in `ExercisePage.tsx:976` when `load.building` is already true (since `LoadGauge` already renders `"Building baseline"`).

---

## P2 Findings — Medium Impact (Fix in This Branch)

### P2-1. `GlobalSearch` (`⌘K`) shows ambiguous hub child labels (`Today`, `Trends`, `Overview`) without parent hub context
- **Evidence:** `64-global-search-desktop.png`.
- **Root Cause:** `web/src/components/GlobalSearch.tsx:263` attaches `parentLabel: i.label` (`"Nutrition"`, `"Exercise"`, `"Regimen"`, `"Pregnancy & baby"`) for query matching, then drops it at `line 273` instead of populating `sublabel: i.parentLabel`, even though the row renderer (`lines 468-472`) already renders `cmd.sublabel` cleanly.
- **Fix:** Pass `sublabel: i.parentLabel` in `gotoCmds` (`web/src/components/GlobalSearch.tsx:273`).

### P2-2. Mobile Settings section index rows look like static cards with no disclosure affordance
- **Evidence:** `105-settings-mobile.png`.
- **Root Cause:** `web/src/pages/SettingsPage.tsx:1132-1135` renders plain `<Link className="block rounded-md border border-border p-4">{s.label}</Link>` with no trailing chevron or card background.
- **Fix:** Style each mobile Settings index link as a tactile navigation row (`flex items-center justify-between rounded-xl border border-border bg-card p-4 font-medium transition-colors hover:bg-accent/40`) with a trailing `<ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />`.

### P2-3. `ImmunizationsPage` colors `0 Due now` in warning ochre and `0 Overdue` in destructive red
- **Evidence:** `40-immunizations-desktop.png`.
- **Root Cause:** `web/src/pages/ImmunizationsPage.tsx:219-220` unconditionally applies `tone="text-ochre"` and `tone="text-destructive"` regardless of whether the count is zero. Painting `"0 Overdue"` in alarm red creates unnecessary anxiety for patients who are completely up to date.
- **Fix:** Gate tones on non-zero counts: `tone={summary.due > 0 ? "text-ochre" : undefined}` and `tone={summary.overdue > 0 ? "text-destructive" : undefined}`.

### P2-4. `EpisodesPage` frequency chart uses raw zero-padded month digits (`07`..`12`) and hides delete behind a subtle caption
- **Evidence:** `30-episodes-desktop.png`.
- **Root Cause:** `web/src/pages/EpisodesPage.tsx:267` slices `{m.month.slice(5)}` instead of rendering readable month abbreviations (`Jul`..`Dec`). In the History list (`lines 291-310`), episodes have no visible delete affordance — users have to notice `"Tap an episode to delete it."` below the list.
- **Fix:** Format month bar labels with human-readable short month names (`Jul`, `Aug`, ..., `Dec`) using timezone-safe parsing (year/month UTC lookup), and add an explicit trailing `Trash2` icon button (`aria-label={`Delete ${episodeKindLabel(e.kind)}`}`) on each editable history row while keeping the confirmation dialog intact.

### P2-5. `MetricAnalyticsPanel` duplicates Average Blood Pressure (`127/81 Average BP` directly above `127/81 mmHg Average`) and cramps `Range` onto 3 lines
- **Evidence:** `17-measurements-desktop.png`, `73-measurements-dark.png`, `93-measurements-mobile.png`.
- **Root Cause:** For `blood_pressure`, `<Insights>` (`web/src/components/MetricAnalyticsPanel.tsx:616`) already renders a prominent `Average BP` stat tile (`127/81`) alongside its clinical category badge, and then `lines 248-259` immediately render a 3-column grid containing `Latest`, `Average` (duplicate!), and `Range` — forcing the long BP range (`124/79–130/84 mmHg`) to wrap awkwardly across 3 lines.
- **Fix:** When `bp` has a computed `s.mean != null` (so `<Insights>` already shows `Average BP`), omit the redundant `Average` tile in the base row and use a clean `grid-cols-2` layout (`Latest` + `Range`), eliminating the repetition and giving `Range` room to display cleanly.

### P2-6. `ArchiveContents` leaves an empty grey border cell at the bottom-right of its 2-column grid on Your Data
- **Evidence:** `55-your-data-desktop.png`.
- **Root Cause:** `web/src/components/ArchiveContents.tsx:83-91` uses `grid gap-px bg-border sm:grid-cols-2` with 1 full-width lead item (`sm:col-span-2`) followed by 7 regular items (an odd number), leaving the 8th cell blank and exposing raw `bg-border` grey.
- **Fix:** When the number of non-lead items is odd, span the final summary item (`manifest.json`) across `sm:col-span-2` so the grid closes symmetrically with zero empty grey rectangle.

### P2-7. `GrowthPage` lowercases the `BMI` acronym to `"No bmi-for-age readings in range yet."`
- **Evidence:** `32-growth-desktop.png`.
- **Root Cause:** `web/src/pages/GrowthPage.tsx:236` calls `chart.label.toLowerCase()` unconditionally on `"BMI-for-age"`.
- **Fix:** Preserve `"BMI"` casing (`chart.label.startsWith("BMI") ? chart.label : chart.label.toLowerCase()`).

### P2-8. `NewPasswordField` lacks a Show/Hide password toggle (inconsistent with `LoginPage`)
- **Evidence:** `02-register-desktop.png`, `02b-register-mobile.png`, `59-security-desktop.png`.
- **Root Cause:** `web/src/components/NewPasswordField.tsx:30-42` renders a plain `<Input type="password" />` with no visibility button, making it harder for users creating a 14+ character passphrase to verify what they typed without typos.
- **Fix:** Wrap `<Input>` in `<div className="relative">` with an `Eye`/`EyeOff` toggle button (`aria-label={show ? "Hide password" : "Show password"}`, `type={show ? "text" : "password"}`, `className="pr-10"`) matching `LoginPage.tsx:200-218`, while preserving `useLayoutEffect`'s `field.current?.querySelector("p")` hint/error association.

### P2-9. `OwnerCodeFields` links (`Email me a sign-in link` / `Enter sign-in code`) sit awkwardly left-aligned inside the centered `LoginPage` card
- **Evidence:** `01-login-desktop.png`, `01b-login-dark-desktop.png`, `01c-login-mobile.png`.
- **Root Cause:** `web/src/components/OwnerCodeFields.tsx:15` uses `flex flex-wrap gap-x-5` with no alignment prop, leaving two underlined links flush-left beneath the full-width centered `Sign in` button.
- **Fix:** Add an optional `centered?: boolean` prop to `OwnerCodeFields` (applying `justify-center` when true) and pass `centered` from `LoginPage.tsx:253`.

### P2-10. Internal jargon `"unit"` leaks on `AuditPage` and `AutoSharingCard`
- **Evidence:** `61-audit-desktop.png` (`"Every action in this unit..."`), `50-sharing-desktop.png` (`"Only with relatives in connected, linked units."`).
- **Root Cause:** Internal multi-tenant model terminology (`unit`) remained in user-facing descriptions at `web/src/pages/AuditPage.tsx:120` (and its iOS twin `ios/DossierMD/Screens/AuditScreen.swift:33`) and `web/src/components/AutoSharingCard.tsx:103`.
- **Fix:** Replace `"this unit"` → `"this family"` in `AuditPage.tsx:120` (and sync `ios/DossierMD/Screens/AuditScreen.swift:33` in the same commit per `shared/TWINS.md`), and `"linked units"` → `"linked families"` in `AutoSharingCard.tsx:103`.

### P2-11. `PedigreePage` completeness dots use hardcoded Tailwind palette colors instead of semantic design tokens
- **Evidence:** `47-pedigree-desktop.png`.
- **Root Cause:** `web/src/pages/PedigreePage.tsx:389-395` uses raw `bg-green-500`, `bg-amber-400`, and `bg-red-400` instead of the app's semantic palette (`bg-sage`, `bg-ochre`, `bg-clay`), causing visual clash with Light, Dark, and High-Contrast themes.
- **Fix:** Replace with `bg-sage`, `bg-ochre`, and `bg-clay`.

### P2-12. `AllergiesCard` shows a redundant bare `"Allergies"` link right above the allergy rows when `"Manage allergies"` sits right below
- **Evidence:** `12-person-detail-desktop.png`, `92-person-detail-mobile.png`.
- **Root Cause:** `web/src/components/AllergiesCard.tsx:53` renders `<Link to="/allergies?member=...">Allergies</Link>` inside the card body even though the card already displays `"Allergies & intolerances"` in its header and a `"Manage allergies"` / `"Add on the Allergies page"` link inside the body.
- **Fix:** Move the compact `"Manage"` / `"Allergies"` link cleanly into the card header action row (or avoid duplicating it when `"Manage allergies"` is already shown below — verify `PersonReadCards.test.tsx` / `AllergiesCard` tests before editing).

### P2-13. Server Key Trust dialog (`AuthProvider`) has an extra blank vertical gap above its body text
- **Evidence:** `05a-server-key-trust-dialog.png`.
- **Root Cause:** `web/src/providers/AuthProvider.tsx:728-735` places `<p role="status" className="text-sm font-medium empty:hidden">` as the first child of `<div className="space-y-4">`. Because Tailwind's `space-y-4` applies `margin-top: 1rem` to every `:not([hidden]) ~ :not([hidden])` sibling, an empty `display: none` `<p>` still triggers `margin-top: 1rem` on the following `<p>`, adding unintended empty space at the top of the dialog.
- **Fix:** Replace `space-y-4` with `flex flex-col gap-4` on `web/src/providers/AuthProvider.tsx:728` — CSS flex `gap` automatically ignores `display: none` (`empty:hidden`) children!

---

## P3 Findings — Polish & Follow-up Candidates

These items were verified in screenshots and are documented here for review / follow-up (fixing only those that are low-risk and test-safe in this pass, and leaving larger structural refactors clearly scoped for follow-up):

1. **Person Detail collapsible card double-headings & `Procedure` repetition (`12-person-detail-desktop.png`):**
   - Several `Disclosure` sections on `PersonPage.tsx` show a heading inside the disclosure toggle (`Measurements`, `Medications`, `Allergies`) and then immediately repeat the same title inside the inner `CardHeader`.
   - Undated procedure rows can display `"Procedure · Date unknown · Procedure"` when both record type badge and subtitle include the category.
   - `StickySectionNav` (`12-person-detail-desktop.png`) has right-edge fade logic (`showRightFade`), which can look slightly abrupt when a chip like `"Supplements"` lands right on the viewport fold on `1366px` desktop.
2. **Calendar duplicate `"Reminders"` buttons (`14-calendar-desktop.png`):**
   - `SchedulePage` header has a `"Reminders"` link to `/reminders`, while `CalendarWidget` toolbar also has a `"Reminders"` toggle chip. Clarifying the toolbar toggle (e.g., `"Show reminders"` or a calendar-filter tooltip) would remove the ambiguity.
3. **Reports page header wrap & plain-text loading state (`52-reports-desktop.png`):**
   - At `1366px`, the 3 header action buttons (`Share with doctor`, `Save as template`, `Print / Save PDF`) wrap onto two uneven lines, the report preview shows plain text `"Assembling the report…"` with no `<Spinner>`, and `Email schedules` contains two slightly overlapping explanatory paragraphs.
4. **Assistant `"Everyone in the family"` avatar initials (`62-assistant-desktop.png`):**
   - `AssistantPage.tsx:121` passes synthetic `EVERYONE_MEMBER` (`display_name: "Everyone in the family"`) into `MemberChip`, generating a literal `"EI"` initials circle next to `"Everyone"`. A subtle family/group icon (`Users`) for `member.id === ""` would read much more naturally.
5. **Developer page `Refresh usage` button when 0 API keys exist (`60-developer-desktop.png`):**
   - `DeveloperPage.tsx:588` shows `Refresh usage` even when the user has zero keys.
6. **Home page light/HC hero outline button & ticker punctuation (`10-home-desktop.png`, `80-home-hc-light.png`):**
   - Inside the dark ink hero band on Home, the secondary `Log a reading` button border is very faint in Light High-Contrast mode (`80-home-hc-light.png`), and the `LATEST` activity ticker joins event label and member name without a separator (`Trigger analysis Alex Morgan`).
7. **Header CTA visual hierarchy on `MedicalHistoryPage`, `LabsPage`, `AllergiesPage` (`35-medical-history-desktop.png`, `39-labs-desktop.png`, `45-allergies-desktop.png`):**
   - Primary add actions use `variant="outline"` instead of solid primary teal, making the top-right primary CTA blend into secondary utility controls.
8. **`HelpCenter` `"Log in"` vs `"Sign in"` (`08-help-desktop.png`):**
   - `HelpCenter.tsx:107` uses `"Log in"` while the rest of the app standardizes on `"Sign in"` (currently pinned by `HelpCenter.policy.test.tsx:49`).
9. **Nutrition 7-day empty verdict & Growth pediatric hint (`20-nutrition-desktop.png`, `32-growth-desktop.png`):**
   - `NutritionPage` says `"Nothing logged in the last 7 days"` when logged food entries omit `calories` (macros logged without kcal).
   - `GrowthPage` displays 4 empty pediatric charts for adult members (age 20+) without a brief banner noting that WHO/CDC growth percentiles apply to ages 0–20.
10. **Data Quality copy (`56-data-quality-desktop.png`):**
    - `DataQualityPage.tsx:169` explains `"em-dash = never tracked"` — typographic jargon (`em-dash`) instead of plain language (`"— = never tracked"`). Kept as P3 here because it shares a twin with Android (`DataQualityScreen.kt`) guarded by Android Roborazzi screenshot tests.

---

## Verification & Handoff Checklist

When implementing and reviewing fixes on `fix/web-visual-audit`:
- [ ] All P1 findings (`P1-1` through `P1-5`) and P2 findings (`P2-1` through `P2-13`, as test-compatible) resolved cleanly with minimal, surgical diffs.
- [ ] Regression unit tests added in `web/src/test/visualAuditFixes.test.tsx`.
- [ ] Cross-platform twins kept in sync (`ios/DossierMD/Screens/AuditScreen.swift:33`).
- [ ] `@dossiermd/shared` rebuilt (`cd shared && npm run build`) and offline `viewer` rebuilt (`npm run build:viewer`) with updated `app/export/viewer_assets/` committed.
- [ ] Full web verification gates pass:
  - `cd web && npm run build` (help check, `check-contrast.mjs`, TypeScript strict check, Vite build, browser policy)
  - `cd web && npm test`
  - `cd web && npm run lint:css`
  - `cd web && npm run check:formatting`
  - `cd web && npm run lint:decimal`
  - `npm run lint:js` (repo root)
  - `cd viewer && npm test`
- [ ] Live Playwright **After** screenshots captured and visually verified across Desktop Light, Dark, High-Contrast, and Mobile `390×844`, plus side-by-side **Before & After** comparison report generated.
- [ ] Branch `fix/web-visual-audit` committed cleanly and **NOT merged** (ready for independent agent review).
