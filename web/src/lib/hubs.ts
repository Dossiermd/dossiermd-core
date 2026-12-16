/**
 * DIY condition hubs — the shared client twins.
 *
 * TWIN: Android `ui/Hubs.kt` ↔ iOS `UI/Hubs.swift`. Every vector in `hubs.test.ts` appears
 * verbatim in `TwinLogicTest.kt` and `TwinLogicTests.swift` (their `// Hubs` blocks). Change
 * all three in the same unit of work.
 *
 * PURE — the offline archive viewer bundles this file and its pure helpers by source.
 */
import { HubCopy } from "@dossiermd/shared/hubCopy";
import type { SeriesRef, TileKind, TileResult } from "@/lib/hubTypes";
import { formatLabValue } from "@/lib/labs";

// --- the grid -------------------------------------------------------------------------

export type HubBreakpoint = "desktop" | "tablet" | "phone";
export type TileWidth = "quarter" | "half" | "full";

/** Desktop ≥ 1024 px, tablet ≥ 600 px, phone below. */
export function hubBreakpoint(widthPx: number): HubBreakpoint {
  if (widthPx >= 1024) return "desktop";
  if (widthPx >= 600) return "tablet";
  return "phone";
}

const GRID: Record<HubBreakpoint, { columns: number } & Record<TileWidth, number>> = {
  desktop: { columns: 4, quarter: 1, half: 2, full: 4 },
  tablet: { columns: 2, quarter: 1, half: 1, full: 2 },
  phone: { columns: 1, quarter: 1, half: 1, full: 1 },
};

/** The grid's column count at this breakpoint and how many columns one tile spans. A missing
 *  width reads as half (the server default). */
export function hubColumns(
  width: TileWidth | null | undefined,
  breakpoint: HubBreakpoint,
): { columns: number; span: number } {
  const row = GRID[breakpoint];
  return { columns: row.columns, span: row[width ?? "half"] };
}

// --- status copy ----------------------------------------------------------------------

/** The one sentence a tile shows instead of its data. `null` = render the data (`ok`), or let
 *  the in-app component speak for itself (`client`). A missing `detail` never prints
 *  "undefined of undefined": it falls back to the generic line. */
export function tileStatusMessage(
  status: string,
  reason: string | null | undefined,
  detail: { have?: number | null; need?: number | null } | null | undefined,
): string | null {
  const have = detail?.have;
  const need = detail?.need;
  const counted = have != null && need != null;
  switch (status) {
    case "ok":
    case "client":
      return null;
    case "empty":
      return "No data in this window yet.";
    case "insufficient":
      if (counted && reason === "not_enough_days") {
        return `Not enough overlapping days yet — ${have} of ${need}.`;
      }
      if (counted && reason === "not_enough_readings") {
        return `Not enough readings to compare yet — ${have} of ${need}.`;
      }
      return "Not enough data yet.";
    case "unavailable":
      if (reason === "window_too_long") return "Only available for windows up to 90 days.";
      if (reason === "too_much_data") return "Too much data for this window — choose a shorter one.";
      if (reason === "rollups_incomplete") return "Still preparing long-range data — try a shorter window.";
      if (reason === "reference_missing") {
        return "Something this tile uses no longer exists.";
      }
      if (reason === "no_reference_band") return "No reference range is set for this series.";
      return "This tile couldn't be loaded.";
    case "forbidden":
      if (reason === "journal_private") return "This journal is private.";
      if (reason === "private_item") return "Hidden because it's marked private.";
      return "You don't have access to this.";
    default:
      // An unknown status is never "fine" — a newer server must not render as an empty tile.
      return "This tile couldn't be loaded.";
  }
}

// --- correlation wording --------------------------------------------------------------

/** Fixed caption on every correlation tile (compliance wellness posture: no causal language). */
export const CORRELATION_CAPTION = "An association, not a cause.";

const STRENGTH_WORD: Record<string, string> = { weak: "Weak", moderate: "Moderate", strong: "Strong" };

/** likely chance or an unsupported strength/direction reads "No clear link". */
export function correlationStrengthLabel(strength: string, direction: string, likelyChance: boolean): string {
  if (likelyChance || !["weak", "moderate", "strong"].includes(strength) || !["positive", "negative"].includes(direction)) return "No clear link";
  return `${STRENGTH_WORD[strength]} ${direction} link`;
}

// --- kinds ----------------------------------------------------------------------------

export const TILE_KIND_LABELS: Record<TileKind, string> = {
  stat: "Number",
  chart: "Chart",
  adherence: "Adherence",
  lab_trend: "Lab trend",
  sleep: "Sleep",
  mood: "Mood",
  appointments: "Appointments",
  note: "Note",
  overlay: "Overlay chart",
  correlation: "Correlation",
  compare: "Compare periods",
  glucose: "Glucose (time in range)",
  insulin: "Insulin",
  carbs: "Carbs",
  triggers: "Trigger finder",
  stand_test: "Stand test",
  episodes: "Episodes",
  assessment: "Questionnaire scores",
  documents: "Documents",
  screening: "Screening",
  medications: "Medications",
};

export const TILE_KIND_GROUPS: { label: string; kinds: TileKind[] }[] = [
  {
    label: "At a glance",
    kinds: ["stat", "chart", "adherence", "lab_trend", "sleep", "mood", "appointments", "note"],
  },
  { label: "Analysis", kinds: ["overlay", "correlation", "compare"] },
  {
    label: "Condition panels",
    kinds: [
      "glucose",
      "insulin",
      "carbs",
      "triggers",
      "stand_test",
      "episodes",
      "assessment",
      "documents",
      "screening",
      "medications",
    ],
  },
];

/** Creation of these is gated by the `hub_builder` flag. */
export const ANALYSIS_KINDS: readonly TileKind[] = ["overlay", "correlation", "compare"];

export function isAnalysisKind(kind: TileKind): boolean {
  return ANALYSIS_KINDS.includes(kind);
}

// --- accessible name ------------------------------------------------------------------

const DAY_MS = 86_400_000;
const GRAIN_WORD: Record<string, string> = { raw: "readings", hour: "hourly ranges", day: "daily values" };
/** The `timeRange` preset days (`all` has none — it reads "all time"). */
const PRESET_DAYS: Record<string, number> = { "7d": 7, "14d": 14, "30d": 30, "90d": 90, "1y": 365 };

/** Half away from zero at `dp` decimals (T5 amendment: -0.425 → -0.43, 0.425 → 0.43,
 *  82.45 → 82.5). The 15-significant-digit pass strips binary noise (0.425 × 100 is
 *  42.4999…), so the tie is seen as a tie on every platform. */
export function roundHalfAway(v: number, dp: number): number {
  const f = 10 ** dp;
  const scaled = Number((Math.abs(v) * f).toPrecision(15));
  const r = (Math.sign(v) * Math.round(scaled)) / f;
  return Object.is(r, -0) ? 0 : r;
}

/** At most one decimal, trailing ".0" dropped, no grouping — "82", "8123.5". */
function oneDecimal(v: number): string {
  return String(roundHalfAway(v, 1));
}

/** Custom windows run from local midnight through local end of day. Round their elapsed
 *  duration to whole days so UTC date boundaries and 23/25-hour DST days cannot add a day. */
function windowPhrase(w: TileResult["window"]): string {
  if (w.preset === "all") return "over all time";
  const preset = w.preset ? PRESET_DAYS[w.preset] : undefined;
  const days = preset ?? Math.round((Date.parse(w.end) - Date.parse(w.start)) / DAY_MS);
  return `over ${days} days`;
}

/** The text alternative for a tile (its chart's `aria-label`). */
export function tileDescription(kind: string, title: string, result: TileResult | null | undefined, seriesRef?: SeriesRef, numberLocale?: string): string {
  if (!result) return title;
  if (result.status !== "ok") {
    const message = tileStatusMessage(result.status, result.reason ?? null, result.detail ?? null);
    return message ? `${title}: ${message}` : title;
  }
  switch (kind) {
    case "stat": {
      const s = result.stat;
      if (!s || s.value == null) return title;
      const format = (v: number) => seriesRef?.domain === "lab" && s.stat !== "count" && s.stat !== "in_range_pct"
        ? formatLabValue(seriesRef.key, v, s.unit, numberLocale) : oneDecimal(v);
      const value = s.value2 != null ? `${format(s.value)}/${format(s.value2)}` : format(s.value);
      return s.unit ? `${title}: ${value} ${s.unit}` : `${title}: ${value}`;
    }
    case "correlation": {
      const c = result.correlation;
      if (!c) return title;
      const label = correlationStrengthLabel(c.strength, c.direction, c.likely_chance);
      const r = c.r != null ? `, r = ${roundHalfAway(c.r, 2).toFixed(2)}` : "";
      return `${title}: ${label}${r}, ${c.n} days.`;
    }
    case "compare":
      return `${title}: ${(result.compare?.rows ?? []).length} series compared.`;
    case "chart":
    case "overlay": {
      const series = result.series?.series ?? [];
      if (series.length === 0) return title;
      const labels = series.map((s) => s.label).join(", ");
      return `${title}: ${labels}, ${GRAIN_WORD[series[0].grain] ?? "readings"} ${windowPhrase(result.window)}.`;
    }
    default:
      return title;
  }
}

// --- Copy (ONE object, `HubCopy`, on every client) ----------------------

export { HubCopy } from "@dossiermd/shared/hubCopy";

/** Drop reason → copy, keyed like `DroppedItem.reason`. Derived: the strings live in HubCopy. */
export const DROP_REASON_COPY = {
  journal: HubCopy.dropJournal,
  private_item: HubCopy.dropPrivateItem,
} as const;

/** "Each day is paired with the next day's {y}." for a lag-1 correlation. */
export function lagSentence(y: string): string {
  return HubCopy.lagPairing.replace("{y}", y);
}

/** One muted line per series a tile had to leave out in-app, in the status copy of its
 *  reason: a private journal or item is `forbidden`, anything else `unavailable`. */
export function omittedSeriesLine(o: { label: string; reason: string }): string {
  const status = o.reason === "journal_private" || o.reason === "private_item" ? "forbidden" : "unavailable";
  return `${o.label}: ${tileStatusMessage(status, o.reason, null)}`;
}

// Capability and presentation twins: Android ui/Hubs.kt ↔ iOS UI/Hubs.swift.
export type HubReadiness = "pending" | "error" | "resolved";
export type HubTilePresentation = "loading" | "error" | "unavailable" | "empty" | "populated";

export function hubCanBuild(canEdit: boolean, builderOn: boolean, readiness: HubReadiness): boolean {
  return readiness === "resolved" && canEdit && builderOn;
}

export function hubEmptyListMessage(person: string, canEdit: boolean, canBuild: boolean): string {
  return (canBuild ? HubCopy.emptyListBuild : canEdit ? HubCopy.emptyListEdit : HubCopy.emptyListRead).replace("{person}", person);
}

export function tilePresentationState(status: string | null, loading: boolean, failed: boolean, hasContent: boolean | null): HubTilePresentation {
  if (status === "forbidden") return "unavailable";
  if (failed) return "error";
  if (status == null && loading) return "loading";
  if (status === "empty") return "empty";
  if (status === "ok" || status === "client") {
    if (hasContent != null) return hasContent ? "populated" : "empty";
    return status === "client" ? "loading" : "unavailable";
  }
  return "unavailable";
}

export function hubUsesConfiguredHeight(state: HubTilePresentation, editing: boolean): boolean {
  return editing || state === "populated";
}
