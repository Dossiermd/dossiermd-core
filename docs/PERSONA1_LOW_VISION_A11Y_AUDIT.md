# Persona 1 Audit — 72-Year-Old Low-Vision & Keyboard-Only Patient

**Scope:** Net-new accessibility, low-vision (200% zoom, 360px phone, Android `1.8×` font scale), keyboard navigation, ARIA, colour-only-cue, and touch-target audit across untouched web and Android surfaces (`main` @ `35168e7`). Zero file overlap with open PRs `#1394`, `#1395`, `#1416`, `#1417`, `#1422`, `#1425`.

---

## Summary of Findings & Fixes

### P1 — Keyboard Reachability, Colour-Only Status, Crushed Touch Targets & 1.8× Clinical Clipping

1. **`NotificationsBell` (`web/src/components/NotificationsBell.tsx`)**
   - **Finding:** Nested a bare `<button>` ("Snooze 1 hour", 24×24px) inside a Radix `<DropdownMenuItem>` (ARIA `nested-interactive`, completely unreachable by keyboard Arrow/Enter), placed `"Mark all read"` outside `DropdownMenuItem`, and rendered unread state as a bare colour dot with no screen-reader cue.
   - **Fix:** Promoted `"Mark all read"` to a `<DropdownMenuItem>`, moved Snooze to a sibling 44×44px `<DropdownMenuItem aria-label="Snooze {heading} for 1 hour">`, and added `<span className="sr-only">Unread: </span>` beside the `aria-hidden` unread dot.

2. **`MeasurementsTablePage` (`web/src/pages/MeasurementsTablePage.tsx`)**
   - **Finding:** Attached `onClick` directly to bare `<TH>` headers (keyboard users could never sort by Date & time or Value, with no `aria-sort` or `scope="col"`), and omitted an accessible label on the `"Search notes…"` `<Input>`.
   - **Fix:** Added `scope="col"` to all `<TH>` headers, wrapped sortable headers in native 44px `<button type="button">` controls with `aria-sort`, added `aria-label="Search notes"`, and added contextual `title` descriptions to Edit/Delete buttons.

3. **`SchedulePage` (`web/src/pages/SchedulePage.tsx`)**
   - **Finding:** `"Mark done"` and `"Delete event"` row buttons used `opacity-0 ... group-hover:opacity-100`, making them invisible on mobile/touch screens and to low-vision users scanning visually.
   - **Fix:** Removed hover-only `opacity-0` hiding so action controls remain visibly rendered alongside contextual titles naming each event.

4. **`RecentReadingRow` (`web/src/components/RecentReadingRow.tsx`)**
   - **Finding:** Rendered range status as a colour-only 8px `<Dot>` with a hover `title` tooltip (WCAG 1.4.1 — unusable on mobile, keyboard, or screen readers).
   - **Fix:** Rendered the verbal verdict (`rangeVerdictLabel(status)`) beside the decorative `aria-hidden` dot while keeping `title` intact.

5. **`AssessmentsPage` (`web/src/pages/AssessmentsPage.tsx`)**
   - **Finding:** Daily Mood/Stress/Energy 0–10 buttons used `sm:grid-cols-3` + `grid-cols-11` + `aspect-square`, crushing buttons to ~23px on 360px phones and ~13px at 200% desktop zoom.
   - **Fix:** Stacked the three scales single-column below `xl:grid-cols-3` and used a wrapping `flex flex-wrap gap-1.5` layout with `min-h-[44px] min-w-[44px]` focus-ringed buttons.

6. **`AddLabPanelDialog` (`web/src/components/AddLabPanelDialog.tsx`)**
   - **Finding:** `"Remove analyte"` rendered as a 14×14px bare `<button>` with zero padding.
   - **Fix:** Replaced with canonical 44×44px `<Button variant="ghost" size="icon">` and contextual title naming the analyte.

7. **Android `LabsScreen.kt` (`LabPanelRow`)**
   - **Finding:** Neither `panel.panel_name` nor `labelOf(res.analyte)` carried `Modifier.weight(1f)`, pushing clinical lab values and Edit/Remove buttons off-screen at `1.8×` font scale. Abnormal flags used punctuation (`↑`/`↓`/`‼`) + error text colour instead of `StatusTag`.
   - **Fix:** Weighted panel title + analyte labels cleanly, stacked analyte above value + `StatusTag` at `fontScale >= 1.5f`, and replaced punctuation/error-text flags with `StatusTag` (`High`, `Low`, `Critical`, `Abnormal`) so TalkBack speaks clear clinical words.

8. **Android `MeasurementsScreen.kt` (Sparkline tiles)**
   - **Finding:** `tile.headline` used `maxLines = 1` (hard-clipping paired BP/glucose readings at `1.8×` font scale — violating `android/CLAUDE.md` number-clipping rules), `tile.label` hard-clipped without ellipsis, and `singleReadingTileLine` used fixed `Modifier.height(28.dp)`.
   - **Fix:** Removed `maxLines = 1` from `tile.headline`, allowed 2-line ellipsised `tile.label`, and replaced fixed `height(28.dp)` with `heightIn(min = 28.dp)`.

### P2 — Secondary Touch Targets, Screen-Reader Table Labels & Popover Focus Restoration

9. **`SupplyPanel` (`web/src/components/SupplyPanel.tsx`)**: Upgraded 24×24px stock-entry remove button to a 44×44px target with focus-visible ring.
10. **`LabResultsCard` & `DosesCard` (`web/src/components/LabResultsCard.tsx`, `web/src/components/DosesCard.tsx`)**: Added `scope="col"` to lab table headers and contextual panel/dose `aria-label`s naming the panel/date or dose/time.
11. **`MonthGrid` (`web/src/components/MonthGrid.tsx`)**: Restored keyboard focus to the month/year trigger button on Escape or month selection, moved focus into the jump popover on open, closed on blur outside, and removed `size-7` overrides on Previous/Next year buttons.
12. **Android `SupplementsScreen.kt`**: Scaled `AdherenceRing` with `fontScale` + merged `contentDescription` (`"30-day adherence X%"`), and wrapped `SourceUrlLink` in a 44dp `Space.hitTarget` clickable container with `Role.Button`.
