# Offline Portable Archive Viewer & Doctor Report UX Audit

**Scope:** Track 4 of the production-readiness UI/UX audit series for `Dossiermd/dossiermd-core` (`main` @ `ebfd015`). Covers the shared/printed clinician report surface (`web/src/index.css`, `web/src/components/ReportView.tsx`, `web/src/pages/ReportPrintPage.tsx`) and the offline portable archive viewer (`viewer/src/*` and rebuilt `app/export/viewer_assets/`).

---

## Summary of Findings & Fixes

### P1 — Print Pagination, Print Color/Ink Fidelity & Unstyled Clinical/Error States

1. **Multi-page sections blocked from breaking in `@media print` (`web/src/index.css`, `web/src/components/ReportView.tsx`)**
   - **Finding:** `@media print` applied `break-inside: avoid` to `section`, `.rounded-md`, and `.rounded-lg`. Because every `ReportView` `<Section>` renders a `<Card>` (`rounded-lg`) and tall multi-row lab panels / food days / trigger packs render inside `.rounded-md`, browsers attempted to keep entire multi-page sections unbroken — creating large blank voids before long Labs, Medications, Measurements, or Food Diary sections and risking clipping when a single block exceeded one page.
   - **Fix:** Removed blanket `section` and `.rounded-lg` from `break-inside: avoid`; added `h1, h2, h3 { break-after: avoid; }` and `print:break-after-avoid` on `ReportView` `CardHeader` so headings never orphan at the bottom of a page; kept `break-inside: avoid` on atomic `.rounded-md` cards and `tr` table rows; added `print:break-inside-auto` on multi-row table containers (`LabPanelBlock`, `NutritionDayBlock`, `TriggerPackBlock`).

2. **Print ink color and background tint fidelity (`web/src/index.css`)**
   - **Finding:** `@media print { body { background: #fff; } }` did not set `color: hsl(var(--foreground))` or `print-color-adjust: exact`. On systems with OS dark mode, `viewer/src/index.css`'s `@media (prefers-color-scheme: dark)` body foreground color could bleed into print output, and browsers stripped allergy alert tint fills, abnormal lab badges, and chart reference bands during Save as PDF.
   - **Fix:** Set `color: hsl(var(--foreground))`, `-webkit-print-color-adjust: exact`, and `print-color-adjust: exact` on `body` inside `@media print`.

3. **Unstyled bare `<p>` banners for measurement exclusions, unsupported registries, and legacy document fallbacks**
   - **Finding:** Several safety/integrity notices rendered as unstyled bare `<p>` elements with zero framing, spacing, or live-region semantics:
     - `web/src/components/ReportView.tsx`: `r.measurement_counts`, `r.measurement_excluded_unconvertible`, and per-series `excluded` reading notices in `Measurements & vitals`.
     - `viewer/src/sections/Report.tsx`: `report.measurement_unavailable_reason` notice, partial archive shard read failure notice (missing `role="alert"`), and loading card `"Assembling the report…"` (missing `role="status"` and `<Spinner />`).
     - `viewer/src/components/DocumentPreview.tsx`: legacy servable `NotInArchive` branch lacked the dashed muted card framing used by the sibling `NotInArchive` branch.
     - `viewer/src/sections/Measurements.tsx`: `policy.status === "unsupported"` notice, incomplete measurement window notice, and `RawOriginalReadings` unavailable/loading notices lacked `role="alert"` / `role="status"` and visual framing.
     - `viewer/src/sections/RecordExplanations.tsx`: damaged/unsupported `unavailable` alert, loading/empty status line, card spacing, and unavailable original fallback lacked consistent styling.
   - **Fix:** Styled all notices consistently with the shared token palette (`bg-ochre-tint border-ochre/40 text-foreground` for alerts/warnings, `text-muted-foreground` for muted metadata, `role="alert"` / `role="status"` live regions) while preserving every clinical copy string verbatim.

---

### P2 — Mobile Overflow, Touch Targets, Focus Visibility & Error Recovery

4. **Horizontal table overflow in `ReportView` on narrow mobile screens (`web/src/components/ReportView.tsx`)**
   - **Finding:** `LabPanelBlock`, `NutritionDayBlock`, `SleepBlock`, and `TriggerPackBlock` rendered raw `<table>` elements without horizontal scroll containers, causing overflow on narrow (~360px) screens when clinicians or patients view a shared report on mobile.
   - **Fix:** Wrapped all report data tables in `<div className="overflow-x-auto print:overflow-visible">` so narrow screens scroll cleanly while printed output stays unclipped.

5. **Authenticated print route error recovery and touch targets (`web/src/pages/ReportPrintPage.tsx`)**
   - **Finding:** `ReadPrint` error fallback lacked `role="alert"` and had no `Try again` button; `← Back to Reports` links in `ScopedPrint` and `ReadPrint` lacked the 44px touch-target floor; the hereditary acknowledgment checkbox label lacked `cursor-pointer`.
   - **Fix:** Added `role="alert"` and a `Try again` (`report.refetch()`) button to `ReadPrint`, added `inline-flex min-h-[44px] items-center` to back links, and added `cursor-pointer` + `size-4` to the hereditary acknowledgment checkbox.

6. **Offline viewer interactive controls — 44px touch targets & keyboard focus rings (`viewer/src/*`)**
   - **Finding:**
     - `viewer/src/sections/Report.tsx`: `Build report` and `Print / Save PDF` buttons lacked `min-h-[44px]` and explicit `focus-visible:ring-2`; checkbox labels had tight touch height.
     - `viewer/src/components/DocumentPreview.tsx`: `DownloadLink` lacked `min-h-[44px]` and `focus-visible:ring-2`.
     - `viewer/src/shell/SearchDialog.tsx`: search `<input>` used `outline-none` inside a container with no `focus-within:ring-2`, leaving keyboard users with no visible focus indicator on the search field.
     - `viewer/src/sections/Documents.tsx` & `viewer/src/shell/Fallbacks.tsx`: condition filter chips and `NotFound` section links had tight vertical targets and no explicit focus rings.
   - **Fix:** Added `min-h-[44px]` + focus rings on primary action buttons/download links, `min-h-[36px]` + focus rings on compact chips/checkbox labels/fallback pills, and `focus-within:ring-2 focus-within:ring-ring focus-within:ring-offset-2` on the search input wrapper.

---

## Rebuilt Offline Viewer Assets

Because `viewer/src/index.css` imports `web/src/index.css` and `viewer/src/sections/Report.tsx` imports `web/src/components/ReportView.tsx`, the offline portable viewer bundle was rebuilt via `npm run build:viewer` and all updated files under `app/export/viewer_assets/` are committed alongside the source changes.
