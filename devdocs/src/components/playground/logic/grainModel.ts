/**
 * Glue for the chart-grain widget. Nothing here decides a product rule: every grain, reason,
 * note and promotion comes from web/src/lib/rollup.ts, and every window from timeRange.ts. This
 * file only builds their inputs and calls them in the order web/src/lib/useMeasurementSeries.ts
 * does (span grain, then the coverage gate, then promotion). grain.test.ts runs it.
 */
import {
  BUCKET_MAX_DAYS,
  RAW_ANALYTICS_DAYS,
  canRenderBuckets,
  fallbackIsRecoverable,
  fallbackNote,
  fallbackReason,
  grainForSpan,
  shouldPromoteToRaw,
  sparseNudge,
  type FallbackReason,
  type Grain,
} from "@/lib/rollup";
import { clampMeasurementWindow, measurementFetchBounds, type MeasurementWindow, type TimeRangeSel } from "@/lib/timeRange";
import type { RollupCoverage } from "@/lib/types";
import { addDays } from "./model";

/** The lab's fixed "now", so every reader sees the same window dates. */
export const LAB_NOW = Date.parse("2026-09-30T12:00:00Z");
/** The lab's fixed account zone, as elsewhere on the page. */
export const LAB_ZONE = "UTC";

export type CoverageState = "complete" | "rebuilding" | "not-built";

/** The coverage envelope GET /measurements/daily would send for each state. */
export function coverageOf(state: CoverageState): RollupCoverage {
  return {
    version: 3,
    complete: state === "complete",
    rebuilding: state === "rebuilding",
    built_through: state === "complete" ? "2026-09-29" : null,
    built_at: state === "complete" ? "2026-09-30T02:00:00Z" : null,
    truncated: false,
  };
}

/** A window of the last `days` account days, built the way a custom range is. */
export function lastDays(days: number): TimeRangeSel {
  const end = new Date(LAB_NOW).toISOString().slice(0, 10);
  return { preset: "custom", start: addDays(end, -(days - 1)), end };
}

/** The real measurement window for a selection, or the RangeError message it throws. */
export function windowFor(sel: TimeRangeSel): MeasurementWindow | string {
  try {
    return measurementFetchBounds(sel, LAB_ZONE, LAB_NOW);
  } catch (e) {
    return e instanceof Error ? e.message : String(e);
  }
}

export type GrainInputs = {
  sel: TimeRangeSel;
  coverage: CoverageState;
  fetchFailed: boolean;
  mixedUnits: boolean;
  /** Readings in the visible window. */
  readings: number;
  /** The series' all-time total, only when it is known exactly. */
  total: number | null;
};

export type GrainRoute = {
  win: MeasurementWindow;
  /** What grainForSpan was given: the window's calendar days, or Infinity for All. */
  spanDays: number;
  /** grainForSpan(spanDays): the grain the span asks for. */
  asked: Grain;
  /** Buckets are fetched only when the span asks for them. */
  bucketed: boolean;
  bucketWindow: MeasurementWindow | null;
  coverage: RollupCoverage | null;
  canRender: boolean | null;
  usable: boolean;
  reason: FallbackReason | null;
  note: string | null;
  recoverable: boolean;
  /** The raw window a fallback reads instead (clamped to RAW_ANALYTICS_DAYS). */
  fallbackWindow: MeasurementWindow | null;
  /** The bucket counts promotion sums; the lab passes one bucket, since only the sum matters. */
  buckets: { count: number }[];
  promoted: boolean | null;
  /** The grain the chart actually draws. */
  grain: Grain;
  nudge: string | null;
};

export function routeChart(i: GrainInputs): GrainRoute | string {
  const win = windowFor(i.sel);
  if (typeof win === "string") return win;
  // useMeasurementSeries: `const spanDays = win?.calendarDays ?? Infinity`.
  const spanDays = win.calendarDays ?? Infinity;
  const asked = grainForSpan(spanDays);
  const nudge = sparseNudge(i.total);
  const buckets = i.readings > 0 ? [{ count: i.readings }] : [];
  if (asked === "raw") {
    return {
      win, spanDays, asked, bucketed: false, bucketWindow: null, coverage: null, canRender: null, usable: false,
      reason: null, note: null, recoverable: false, fallbackWindow: null, buckets, promoted: null, grain: "raw", nudge,
    };
  }
  // A failed fetch has no envelope. The buckets are usable exactly when fallbackReason finds no
  // reason not to use them (useMeasurementSeries spells the same test out as `usable`).
  const coverage = i.fetchFailed ? null : coverageOf(i.coverage);
  const canRender = canRenderBuckets(coverage);
  const reason = fallbackReason({ coverage, isError: i.fetchFailed, mixedUnits: i.mixedUnits });
  const usable = reason === null;
  const promoted = usable && shouldPromoteToRaw(buckets);
  return {
    win,
    spanDays,
    asked,
    bucketed: true,
    bucketWindow: clampMeasurementWindow(win, BUCKET_MAX_DAYS),
    coverage,
    canRender,
    usable,
    reason,
    note: reason ? fallbackNote(reason, RAW_ANALYTICS_DAYS) : null,
    recoverable: reason ? fallbackIsRecoverable(reason) : false,
    fallbackWindow: reason ? clampMeasurementWindow(win, RAW_ANALYTICS_DAYS) : null,
    buckets,
    promoted,
    grain: usable && !promoted ? asked : "raw",
    nudge,
  };
}
