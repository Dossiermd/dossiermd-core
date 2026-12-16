/** Small device-local display preferences (like theme) kept in localStorage. */

const SPARKLINE_DAYS_KEY = "mm_sparkline_days";

export const SPARKLINE_PERIODS = [
  { value: 7, label: "7 days" },
  { value: 14, label: "14 days" },
  { value: 30, label: "30 days" },
  { value: 90, label: "90 days" },
  { value: 365, label: "1 year" },
  { value: 0, label: "All time" },
];

/** Days the measurement sparklines summarise (0 = all time). Default 30. */
export function getSparklineDays(): number {
  if (typeof localStorage === "undefined") return 30;
  const v = Number(localStorage.getItem(SPARKLINE_DAYS_KEY));
  return Number.isFinite(v) && v >= 0 ? v : 30;
}

export function setSparklineDays(days: number): void {
  localStorage.setItem(SPARKLINE_DAYS_KEY, String(days));
  // Let same-tab listeners (e.g. an open sparkline view) react immediately.
  window.dispatchEvent(new Event("mm-prefs"));
}

const NAV_COLLAPSED_KEY = "mm-nav-collapsed";

/** Whether the side nav starts collapsed (icon-only rail) by default. Device-local. */
export function getNavCollapsed(): boolean {
  if (typeof localStorage === "undefined") return false;
  return localStorage.getItem(NAV_COLLAPSED_KEY) === "1";
}

export function setNavCollapsed(collapsed: boolean): void {
  localStorage.setItem(NAV_COLLAPSED_KEY, collapsed ? "1" : "0");
  // Same-tab listeners (the AppShell nav) react immediately.
  window.dispatchEvent(new Event("mm-prefs"));
}

const NUTRIENT_VIEW_KEY = "mm-nutrient-view";

export type NutrientView = "cards" | "list";

/** How the Nutrients section renders. Device-local. Default cards. */
export function getNutrientView(): NutrientView {
  if (typeof localStorage === "undefined") return "cards";
  return localStorage.getItem(NUTRIENT_VIEW_KEY) === "list" ? "list" : "cards";
}

export function setNutrientView(view: NutrientView): void {
  localStorage.setItem(NUTRIENT_VIEW_KEY, view);
  window.dispatchEvent(new Event("mm-prefs"));
}

// Swept at sign-out by LOCAL_PHI_PREFIXES in lib/api.ts: keep the two in step.
const REGIMEN_OVERLAY_PREFIX = "mm-regimen-overlay:";

/**
 * Which regimen lanes are overlaid on one chart, per device.
 *
 * `scope` is "<surface>:<memberId>:<metric>" so blood pressure remembers your BP meds and
 * glucose remembers insulin, per person. Stores OPAQUE lane ids only — never a label, which
 * would put a medication name in localStorage.
 *
 * null means "never chosen" (use the default selection); an empty array means "chosen
 * nothing". These are different states and the caller relies on the difference.
 *
 * Unlike the other getters here, this pair try/catches: `localStorage` THROWS (not returns
 * null) in a private window or with site data blocked, and this is read during render.
 */
export function getRegimenOverlay(scope: string): string[] | null {
  try {
    const raw = localStorage.getItem(REGIMEN_OVERLAY_PREFIX + scope);
    if (raw === null) return null;
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return null;
    return parsed.filter((v): v is string => typeof v === "string");
  } catch {
    return null;
  }
}

export function setRegimenOverlay(scope: string, ids: string[] | null): void {
  try {
    if (ids === null) localStorage.removeItem(REGIMEN_OVERLAY_PREFIX + scope);
    else localStorage.setItem(REGIMEN_OVERLAY_PREFIX + scope, JSON.stringify(ids));
    window.dispatchEvent(new Event("mm-prefs"));
  } catch {
    // Private mode / blocked site data — the toggle simply does not persist.
  }
}
