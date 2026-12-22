/**
 * One measurement series, at the grain the window deserves — the offline half of web's
 * `lib/useMeasurementSeries.ts`.
 *
 * The routing rule is the app's (`@/lib/rollup`, and it is
 * binding): a window up to `RAW_MAX_DAYS` plots RAW readings, anything wider plots BUCKETS —
 * the mean line plus the bucket's exact min–max band — unless it holds few enough readings to
 * be promoted back to raw ({@link archiveGrain}), and every statistic that can't be
 * computed from buckets is hidden rather than recomputed over bucket means (that gating lives
 * in `MetricAnalyticsPanel`, which we hand the honest `grain`).
 *
 * Three things are genuinely different offline, each deliberate:
 *
 * * **There is no hour grain.** An archive carries one bucket per UTC day (`daily_buckets` in
 *   `app/export/viewer.py`), so the app's 15–90-day hourly window reads DAYS here. Saying
 *   "hourly" over day buckets would be a lie; {@link archiveGrain} folds it down.
 * * **A paired metric is always raw.** The archive's buckets aggregate `value` only, so a
 *   bucketed blood-pressure chart would silently drop the diastolic line — worse than reading
 *   more rows from a file that is already on the reader's disk.
 * * **The window is anchored on the LAST READING, not on "now".** An archive is a snapshot;
 *   "the last 30 days" of a two-year-old export is an empty chart. This matches what
 *   `MeasurementChart` already does with its own preset windows.
 *
 * Known metrics use checked canonical values and the exporting account's display preference.
 * Legacy readings first cross the checked import adapter; their entered-value daily caches
 * never become computation data. Custom units are separate scales. Affine bucket conversion
 * applies the offset once per included observation, without display rounding.
 */
import {
  bucketToPoint,
  grainForSpan,
  RAW_MAX_DAYS,
  shouldPromoteToRaw,
  type BucketEdge,
  type BucketPoint,
  type Grain,
} from "@/lib/rollup";
import {
  customMetricLabel,
  formatReading,
  isCumulativeMetric,
  measurementDisplayUnit,
  measurementSeriesKey,
  metricIsPaired,
  metricLabel,
  metricUnit,
} from "@/lib/schedule";
import { countedInDayTotal } from "@/lib/dayTotals";
import { measurementFetchBounds, type TimeRangeSel } from "@/lib/timeRange";
import type { Measurement, MeasurementDaily, MetricType } from "@/lib/types";
import { convertMetricValueChecked, metricDefinition, metricValueOrNull } from "@/lib/units";
import { effectiveTimeZone, isoDateInZone, userTempUnit } from "@/lib/utils";
import type { BootPayload } from "./contract";
import type { MeasurementDailyBucket } from "./datasets";
import { archiveMeasurementDisplay, archiveMeasurementPolicy, legacyMeasurementBuckets } from "./measurement";

const DAY_MS = 86_400_000;
/** Longer than any civil day (25 hours when the clocks go back). */
export const EDGE_DAY_MS = 26 * 3_600_000;

/** A series' identity — what the detail route's `:metric` segment names. */
export interface SeriesId {
  key: string;
  metric: MetricType;
  customMetric: string | null;
}

/**
 * One line about a series, for a list of them — derived from the DAY BUCKETS, never from the
 * readings.
 *
 * That is the whole point: an index of every metric a person tracks would otherwise have to
 * load every reading they have ever taken just to print a headline number. A bucket carries
 * its own exact `count` and the day's `last` value, so the tiles are exact and the readings
 * stay on disk until a chart actually needs them.
 */
export interface SeriesSummary extends SeriesId {
  label: string;
  /** The unit the newest bucket carried. */
  unit: string | null;
  /** Readings, summed across the buckets' own exact counts. */
  count: number;
  /** Days that hold at least one reading. */
  days: number;
  /** The newest day's LAST reading, and the day it fell on — a bucket has no clock time. */
  latestValue: number | null;
  excludedUnconvertible: number;
  latestDay: string;
  /** True for a paired metric (blood pressure), whose buckets aggregate the FIRST value only
   *  — so a summary of one is a systolic, and must say so rather than read as a full reading. */
  paired: boolean;
  /** Every distinct unit the buckets carry, newest first. */
  units: string[];
}

/** The visible half-open window, in epoch ms; `endMs` is exclusive. */
export interface SeriesWindow {
  startMs: number;
  endMs: number;
  spanDays: number;
}

export interface SeriesView {
  points: BucketPoint[];
  grain: Grain;
  /** The unit every point is expressed in (what the chart's axis is titled with). */
  unit: string;
  status: "ready" | "recomputed" | "unsupported" | "loading" | "no_convertible_values";
  excludedUnconvertible: number;
}

/**
 * The grain an ARCHIVE can serve for a span. `grainForSpan` is the app's routing; the fold
 * from "hour" to "day" is the archive's own limit (see the module comment), and a paired
 * metric never leaves raw because the buckets carry no `value2`.
 *
 * `inWindow` — the window's own day buckets — adds the app's raw PROMOTION
 * (`shouldPromoteToRaw`): a wide window holding at most `RAW_PROMOTE_MAX_READINGS` readings
 * is drawn raw, because buckets only earn their keep on dense data. The app gates that on its
 * cache's coverage first; an archive has no such gate to pass — its buckets are exact by
 * construction and keyed per unit, so Σ count across them IS the window's reading count.
 */
export function archiveGrain(
  spanDays: number,
  metric: MetricType,
  inWindow?: { count: number }[],
): Grain {
  if (metricIsPaired(metric)) return "raw";
  if (grainForSpan(spanDays) === "raw") return "raw";
  return inWindow && shouldPromoteToRaw(inWindow) ? "raw" : "day";
}

/**
 * A series' extent from its day buckets, in WHOLE UTC days: 00:00:00.000Z of the first day to
 * midnight after the last (a bucket is a UTC day — `daily_buckets` in
 * `app/export/viewer.py`). Every reading on those days is inside it. Stamped at midday, as it
 * once was, a window clamped to the extent dropped the first day's morning and the last day's
 * evening, and a ONE-reading series became a zero-width window its own reading fell outside.
 */
export function seriesExtent(
  buckets: MeasurementDailyBucket[],
): { firstMs: number; lastMs: number } | null {
  if (buckets.length === 0) return null;
  let first = buckets[0].day;
  let last = first;
  for (const b of buckets) {
    if (b.day < first) first = b.day;
    if (b.day > last) last = b.day;
  }
  return {
    firstMs: Date.parse(`${first}T00:00:00.000Z`),
    lastMs: Date.parse(`${last}T00:00:00.000Z`) + DAY_MS,
  };
}

/** The window a selection covers, anchored on the series' own extent rather than on now. */
export function seriesWindow(
  sel: TimeRangeSel,
  extent: { firstMs: number; lastMs: number },
  observedAtMs: number,
): SeriesWindow {
  // A UTC bucket can straddle two account days; only the observation identifies its day.
  const bounds = measurementFetchBounds(sel, undefined, observedAtMs);
  const startMs = sel.preset === "all" ? extent.firstMs : bounds.startMs;
  const endMs = bounds.endExclusiveMs;
  return { startMs, endMs, spanDays: bounds.calendarDays ?? (endMs - startMs) / DAY_MS };
}

/** The requested drawing domain, including empty dates before or after the data. */
export function seriesDomain(
  sel: TimeRangeSel,
  extent: { firstMs: number; lastMs: number },
  observedAtMs: number,
): { startMs: number; endMs: number } {
  const { startMs, endMs } = seriesWindow(sel, extent, observedAtMs);
  return { startMs, endMs };
}

/** Only whole UTC days may contribute their aggregate; midday membership admits edge data
 *  outside an account-calendar selection. */
export function bucketsInWindow(
  buckets: MeasurementDailyBucket[],
  win: SeriesWindow,
): MeasurementDailyBucket[] {
  return buckets.filter((b) => {
    const start = Date.parse(`${b.day}T00:00:00.000Z`);
    return start >= win.startMs && start + DAY_MS <= win.endMs;
  });
}

/** Group a person's day buckets into per-series summaries, newest series first. */
export function summariseSeries(buckets: MeasurementDailyBucket[]): SeriesSummary[] {
  const byKey = new Map<string, { rows: MeasurementDailyBucket[]; id: SeriesId }>();
  for (const b of buckets) {
    const seriesKey = measurementSeriesKey(b);
    const key = b.metric_type === "other" ? JSON.stringify([seriesKey,(b.unit ?? "").trim()]) : seriesKey;
    const seen = byKey.get(key);
    if (seen) seen.rows.push(b);
    else {
      byKey.set(key, {
        rows: [b],
        id: { key:seriesKey, metric: b.metric_type, customMetric: b.custom_metric ?? null },
      });
    }
  }
  const out: SeriesSummary[] = [];
  for (const { rows, id } of byKey.values()) {
    const sorted = [...rows].sort((a, b) => a.day.localeCompare(b.day));
    const newest = sorted[sorted.length - 1];
    const units: string[] = [];
    for (let i = sorted.length - 1; i >= 0; i -= 1) {
      const unit = sorted[i].unit;
      if (unit && !units.includes(unit)) units.push(unit);
    }
    out.push({
      ...id,
      label: seriesTitle(id),
      unit: newest.unit ?? null,
      count: sorted.reduce((total, b) => total + b.count, 0),
      days: sorted.length,
      latestValue: newest.count > 0 && !(newest.excluded_unconvertible && newest.excluded_unconvertible > 0) && newest.last != null && Number.isFinite(newest.last) ? newest.last : null,
      excludedUnconvertible: sorted.reduce((total, b) => total + (b.excluded_unconvertible ?? 0), 0),
      latestDay: newest.day,
      paired: metricIsPaired(id.metric),
      units,
    });
  }
  return out.sort((a, b) => b.latestDay.localeCompare(a.latestDay));
}

/** A summary's headline value, in the app's own reading format ("80 kg", "5.4 mmol/L"). */
export function summaryReading(summary: SeriesSummary): string {
  if (summary.latestValue === null) return "Unavailable";
  return formatReading({
    metric_type: summary.metric,
    value: summary.latestValue,
    // A bucket has no paired second value; `paired` is how the caller labels that.
    value2: null,
    unit: summary.unit,
  });
}

/** The series' display name — a custom metric is named by its own (humanised) name. */
export function seriesTitle(id: SeriesId): string {
  return id.metric === "other" && id.customMetric
    ? customMetricLabel(id.customMetric)
    : metricLabel(id.metric);
}

/**
 * The declared display preference, or the canonical axis when no preference was exported —
 * the live clients' one rule (`measurementDisplayUnit`, shared vectors in
 * tests/fixtures/measurement_display_unit_v1.json). Temperature follows the account's own
 * °C/°F setting (module-level in web's utils, set from the archive's snapshot in main.tsx).
 */
export function displayUnit(
  metric: MetricType,
  units: string[],
  system: "metric" | "imperial" | null,
  country: string | null = null,
): string {
  const present = units.filter(Boolean);
  if (metric === "other") return present[0] ?? "";
  return measurementDisplayUnit(metric, system, country, userTempUnit()) ?? metricUnit(metric);
}

/**
 * The points a chart draws for one window at the grain the caller decided
 * ({@link archiveGrain}), and that grain — so the chart, its legend and the analytics panel
 * can never disagree about what they are looking at. The grain is an INPUT, decided once by
 * the page: it is also what decides whether the readings are loaded at all, and re-deriving it
 * here from the span alone sent a promoted window down the bucket branch.
 */
export function buildSeries(input: {
  id: SeriesId;
  readings: Measurement[];
  buckets: MeasurementDailyBucket[];
  window: SeriesWindow;
  unit: string;
  grain: Grain;
  archive?: BootPayload | null;
  complete?: boolean;
  memberId?: string | null;
  /** The window's partial first/last UTC days, already reduced from their readings in the
   *  display unit ({@link edgeBuckets}). Whole days come from `buckets`. */
  edges?: MeasurementDaily[];
}): SeriesView {
  const { id, window: win, unit, grain } = input;
  const policy = archiveMeasurementPolicy(input.archive);
  const result = (points: BucketPoint[], excludedUnconvertible = 0): SeriesView => ({
    points, grain, unit, excludedUnconvertible,
    status: !points.length ? "no_convertible_values" : policy.status,
  });
  if (input.complete === false) return { ...result([]), status: "loading" };
  if (policy.status === "unsupported") return { ...result([]), status: "unsupported" };
  const readings = input.readings.filter(m => (input.memberId == null || m.member_id === input.memberId) &&
    measurementSeriesKey(m) === id.key &&
    (id.metric !== "other" || (m.unit ?? "").trim() === unit));
  const cumulative = isCumulativeMetric(id.metric, id.customMetric);
  if (grain === "raw") {
    const originals = readings
      .filter((m) => within(Date.parse(m.measured_at), win))
      .sort((a, b) => a.measured_at.localeCompare(b.measured_at));
    const points = originals
      .map((m) => convertReading(m, unit, policy))
      .filter((p): p is BucketPoint => p!==null);
    return result(points, originals.length - points.length);
  }
  const buckets = bucketsInWindow(policy.schema <= 3 ? legacyMeasurementBuckets(readings, policy) : input.buckets, win)
    .filter(b => (input.memberId == null || b.member_id === input.memberId) && measurementSeriesKey(b) === id.key &&
      (id.metric !== "other" || (b.unit ?? "").trim() === unit))
    .filter(b => policy.schema <= 3 || id.metric === "other" || (b.unit ?? "") === metricDefinition(b.metric_type, policy.registry)?.canonical_unit);
  const edges = input.edges ?? [];
  // Edge buckets are stamped inside the window they summarise (`bucketToPoint`'s clamp).
  const span = { startMs: win.startMs, endExclusiveMs: win.endMs };
  const points = [...buckets
    .map((b) => bucketAsDaily(b,unit, policy.registry))
    .filter((b): b is MeasurementDaily => b!==null), ...edges]
    .sort((a, b) => a.day.localeCompare(b.day))
    .map((b) => bucketToPoint(b,cumulative,span)).filter((p): p is BucketPoint => p !== null);
  return result(points, [...buckets, ...edges].reduce((n,b) => n + (b.excluded_unconvertible ?? 0), 0));
}

/**
 * The window's partial first and last UTC days, reduced from their own readings — the archive
 * half of `@/lib/rollup` `bucketPlan`. An archive bucket is a whole UTC
 * day, so an account window that starts at Kathmandu's 18:15Z or ends at New York's 04:00Z takes
 * every whole day from the buckets and only these edge days from the readings shards. Readings
 * are converted to the display unit first, exactly as the raw chart converts them; a reading
 * that can't be converted is counted as excluded, never averaged.
 */
export function edgeBuckets(input: {
  /** Also the rest of each edge's local day where the archive has it: a day total takes one
   *  source, which may have reported outside the slice (ADR-0075). */
  id: SeriesId;
  readings: Measurement[];
  edges: BucketEdge[];
  unit: string;
  archive?: BootPayload | null;
  memberId?: string | null;
}): MeasurementDaily[] {
  const policy = archiveMeasurementPolicy(input.archive);
  const out: MeasurementDaily[] = [];
  const zone = effectiveTimeZone() || "UTC";
  const cumulative = isCumulativeMetric(input.id.metric, input.id.customMetric);
  const pad = cumulative ? EDGE_DAY_MS : 0;
  for (const edge of input.edges) {
    const inside = (m: Measurement) => { const at = Date.parse(m.measured_at); return at >= edge.startMs && at < edge.endMs; };
    const near = input.readings.filter((m) => {
      const at = Date.parse(m.measured_at);
      return (input.memberId == null || m.member_id === input.memberId) && measurementSeriesKey(m) === input.id.key &&
        (input.id.metric !== "other" || (m.unit ?? "").trim() === input.unit) &&
        Number.isFinite(at) && at >= edge.startMs - pad && at < edge.endMs + pad;
    }).sort((a, b) => a.measured_at.localeCompare(b.measured_at));
    const rows = near.filter(inside);
    if (!rows.length) continue;
    const usable = near.flatMap((m) => {
      const value = convertReading(m, input.unit, policy)?.value ?? null;
      return value !== null && Number.isFinite(value)
        ? [{ value, inside: inside(m), day: isoDateInZone(m.measured_at, zone) ?? "", source: m.source, source_app: m.source_app }] : [];
    });
    const values = usable.filter((r) => r.inside).map((r) => r.value);
    const sum = values.reduce((n, v) => n + v, 0);
    const total = cumulative
      ? countedInDayTotal(usable, (r) => r.day).filter((r) => r.inside).reduce((n, r) => n + r.value, 0) : sum;
    out.push({
      member_id: rows[0].member_id, metric_type: input.id.metric, custom_metric: input.id.customMetric,
      unit: input.unit, day: edge.day, grain: "day", hour: -1, count: values.length,
      n_total: rows.length, excluded_unconvertible: rows.length - values.length,
      mean: values.length ? sum / values.length : null,
      min: values.length ? values.reduce((a, b) => Math.min(a, b)) : null,
      max: values.length ? values.reduce((a, b) => Math.max(a, b)) : null,
      first: values[0] ?? null, last: values[values.length - 1] ?? null,
      total: values.length ? total : null, mixed_units: false,
    });
  }
  return out;
}

function within(ms: number, win: SeriesWindow): boolean {
  return Number.isFinite(ms) && ms >= win.startMs && ms < win.endMs;
}

/** Checked scalar conversion; originals remain in the archive's detail datasets. */
export function convertReading(m:Measurement,unit:string,policy=archiveMeasurementPolicy()):BucketPoint|null {
  return archiveMeasurementDisplay(m,unit,policy);
}

/** Exact affine bucket adapter. Offset contributes once per observation to totals. */
export function bucketAsDaily(b:MeasurementDailyBucket,unit:string=b.unit ?? "",registry=archiveMeasurementPolicy().registry):MeasurementDaily|null {
  if (!Number.isFinite(b.count) || b.count <= 0 ||
      b.total == null || !Number.isFinite(b.total) ||
      b.min == null || !Number.isFinite(b.min) || b.max == null || !Number.isFinite(b.max) ||
      b.first == null || !Number.isFinite(b.first) || b.last == null || !Number.isFinite(b.last)) return null;
  const total=convertMetricValueChecked(b.metric_type,b.total,b.unit,unit,"total",b.count,registry);
  const values=[b.total/b.count,b.min,b.max,b.first,b.last].map(v=>metricValueOrNull(b.metric_type,v,b.unit,unit,"value",undefined,registry));
  const [mean,min,max,first,last]=values;
  if(total.status==="unsupported" || mean===null || min===null || max===null || first===null || last===null) return null;
  return {member_id:b.member_id,metric_type:b.metric_type,custom_metric:b.custom_metric,unit,day:b.day,grain:"day",hour:-1,count:b.count,mean,min,max,first,last,total:total.value,mixed_units:false};
}

export { RAW_MAX_DAYS };
