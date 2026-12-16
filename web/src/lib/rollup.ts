/**
 * Grain routing for measurement series — WHERE a call site gets its points from.
 *
 * Routing is a property of the CALL SITE, not of the window. Three classes:
 *  - RAW   — always raw readings, at any window. These CANNOT be derived from any aggregate:
 *            time-in-range (it integrates BETWEEN consecutive readings), distribution
 *            histograms, median/IQR/percentiles, time-of-day patterns, HR zones, per-reading
 *            identity (edit/delete), per-reading provenance/notes/unit, and blood pressure
 *            pairing a systolic with ITS OWN diastolic.
 *  - DAY   — always `grain="day"`, at any window. These already fold to one value per day
 *            before doing anything (readiness/resilience, episode day-correlations, calorie
 *            day totals), so the bucket mean IS their input, exactly.
 *  - CHART — the plain metric line chart: pick the grain from the visible span so it gets
 *            roughly one point per pixel (`grainForSpan`), never more work than it needs.
 *
 * Two rules ride along with a bucketed series: the chart MUST draw the bucket's exact min–max
 * band and be labelled as aggregated (`grainLabel`) — a bare mean line hides every excursion —
 * and any statistic that can't be computed from buckets is HIDDEN, never computed over bucket
 * means (see MetricAnalyticsPanel).
 *
 * TWINS — keep the thresholds, the coverage gate and the bucket→point mapping identical:
 * Android `ui/Rollup.kt`, iOS `UI/Rollup.swift`.
 */
import { readBudgetCode } from "@/lib/readBudgetMessages";
import { rangeBounds, type MeasurementWindow, type TimeRangeSel } from "@/lib/timeRange";
import type { Measurement, MeasurementDaily, RollupCoverage, SeriesSummary } from "@/lib/types";

export type Grain = "raw" | "day" | "hour";

const DAY_MS = 86_400_000;
const HOUR_MS = 3_600_000;

/** Up to this many days the chart plots RAW readings (a fortnight is still ~1 point/pixel). */
export const RAW_MAX_DAYS = 14;
/** Up to this many days the chart plots HOUR buckets (a 90-day view = ~2160 exact buckets). */
export const HOUR_MAX_DAYS = 90;
/** Server bound on GET /measurements/daily (`Settings.rollup_max_days`) — a wider span 422s,
 *  so an "All" window must be clamped to it before fetching buckets. */
export const BUCKET_MAX_DAYS = 3660;
/** Reading-level analytics (distribution, median/IQR, time-of-day) run over a bounded RAW
 *  window — never the whole span — so a decade-wide selection stays one cheap request. */
export const RAW_ANALYTICS_DAYS = 30;
/** Time-in-range integrates between consecutive readings, so it is RAW at every window; this
 *  is the widest raw trace it will pull (matches the 90-day AGP report window). */
export const RAW_TIR_DAYS = 90;
/**
 * The widest RAW window the "Show anyway" escape will pull.
 *
 * The escape exists so a coverage fallback can never hide readings that exist — but
 * `GET /measurements` has no span cap of its own (only `max_points`, which bounds the PAYLOAD,
 * not the server's decrypt work). Uncapped, "Show anyway" on an All window over a decade of
 * CGM would decrypt hundreds of thousands of rows to answer one click. A year answers "where
 * is my history?" at a cost the server can absorb; the nightly backfill is what makes the
 * decade cheap, and it is the thing being waited on.
 */
export const RAW_ESCAPE_DAYS = 366;

/**
 * Below this many readings in the visible window a series is SPARSE: the chart spans the
 * caller's whole window instead of shrinking to the data (one reading used to render as a dot in
 * a ±12-hour void), the moving-average toggle hides, and the analytics panel shows key figures
 * only — a median, spread or distribution of three readings is noise presented as a finding.
 * A series whose known all-time total is below it also gets the "N readings so far" nudge.
 */
export const SPARSE_READINGS = 5;

/**
 * A bucketed window holding at most this many readings is fetched RAW instead.
 *
 * Buckets exist to make a DENSE window cheap. A sparse one gains nothing from them and loses a
 * lot: one mood reading at 90D rendered as "hourly mean · shaded hourly range · n = 1 hour", and
 * the analytics panel called the window "summarised". Raw over a window this small costs no more
 * than the bounded raw fallback already allows (30 days of CGM is ~2,880 readings), and the
 * figure equals the raw fetch's `max_points` cap — so a promoted payload is never decimated and
 * reading-level statistics over it stay exact.
 */
export const RAW_PROMOTE_MAX_READINGS = 1000;

/** How many readings a bucketed window holds (Σ each bucket's own `count`). */
export function bucketReadingCount(buckets: { count: number }[]): number {
  let n = 0;
  for (const b of buckets) n += b.count;
  return n;
}

/**
 * Should this bucketed window be re-fetched as raw readings? Only when it holds any readings at
 * all (an empty window is empty either way — no second request) and no more than
 * `RAW_PROMOTE_MAX_READINGS`. The caller still applies the coverage gate first: counts from an
 * incomplete cache aren't trustworthy, and that case already falls back to raw.
 */
export function shouldPromoteToRaw(buckets: { count: number }[]): boolean {
  const n = bucketReadingCount(buckets);
  return n > 0 && n <= RAW_PROMOTE_MAX_READINGS;
}

/**
 * The line under a sparse series' chart, or null when there is nothing to say. `total` is the
 * series' ALL-TIME reading count, and only when it is known exactly — a caller that can only
 * say "at least N" passes null, because "3 readings so far" over a 400-reading history is a lie.
 */
export function sparseNudge(total: number | null): string | null {
  if (total == null || total < 1 || total >= SPARSE_READINGS) return null;
  if (total === 1) return "1 reading so far · log another to start a trend";
  return `${total} readings so far · statistics and patterns appear at ${SPARSE_READINGS}`;
}

/** The chart grain for a visible span in days. */
export function grainForSpan(spanDays: number): Grain {
  if (spanDays <= RAW_MAX_DAYS) return "raw";
  if (spanDays <= HOUR_MAX_DAYS) return "hour";
  return "day";
}

/** The chart grain for a time-range selection ("All" has no start → widest = daily buckets). */
export function grainForRange(sel: TimeRangeSel, now: number = Date.now()): Grain {
  const { start, end } = rangeBounds(sel, now);
  if (start == null) return "day";
  return grainForSpan((end - start) / DAY_MS);
}

/** How a bucketed chart must describe itself (empty for raw readings). */
export function grainLabel(g: Grain): string {
  if (g === "day") return "daily mean, shaded daily range";
  if (g === "hour") return "hourly mean, shaded hourly range";
  return "";
}

/** The bucket's unit noun, for honest counts ("12 days" instead of "12 readings"). */
export function grainNoun(g: Grain): string {
  return g === "hour" ? "hour" : "day";
}

/** The bucket adjective, for relabelled figures ("daily range", "hourly mean"); "" for raw. */
export function grainAdjective(g: Grain): string {
  if (g === "day") return "daily";
  if (g === "hour") return "hourly";
  return "";
}

/**
 * May we draw an aggregate chart at all? `complete === false` means the cache is missing or
 * being rebuilt (a restored, imported or newly-upgraded family) — rendering it would show a
 * confidently EMPTY chart over data that exists, so the caller must fall back to raw within a
 * bounded window instead.
 */
export function canRenderBuckets(coverage: RollupCoverage | null | undefined): boolean {
  return !!coverage && coverage.complete && !coverage.rebuilding;
}

/** Why a chart is not drawn at the grain its span asked for: a bucketed window that fell back to
 *  raw readings, or (`raw-too-large`) a raw window the server refused that is drawn from buckets. */
export type FallbackReason = "rebuilding" | "not-built" | "error" | "mixed-units" | "raw-too-large";

/**
 * Which fallback we're in, or null when the buckets are usable.
 *
 * These are four genuinely different situations and the UI must not conflate them
 *: the chart used to describe every one of them as
 * "Rebuilding history … while the summary is prepared", including the overwhelmingly
 * common case where nothing was rebuilding and nothing ever would — the backfill cron
 * shipped disabled, so `complete` never became true, and every 90D/1Y/All window was
 * silently clamped to 30 days behind a promise that was never going to be kept.
 *
 * TWIN: Android ui/Rollup.kt, iOS UI/Rollup.swift.
 */
export function fallbackReason({
  coverage,
  isError,
  mixedUnits,
}: {
  coverage: RollupCoverage | null | undefined;
  isError: boolean;
  mixedUnits: boolean;
}): FallbackReason | null {
  // A failed fetch outranks everything: it's the one the user (or an operator) can act on,
  // and we know nothing about the cache behind it.
  if (isError) return "error";
  if (mixedUnits) return "mixed-units";
  if (canRenderBuckets(coverage)) return null;
  return coverage?.rebuilding ? "rebuilding" : "not-built";
}

/**
 * GET /measurements refuses a raw window holding more than 100,000 candidate readings with
 * 422 `raw_window_too_large` (a fortnight of 5-second heart rate is ~240k). Such a window is charted
 * from buckets instead — hour within `HOUR_MAX_DAYS`, else day — under `rawRefusedNote`, and never
 * re-asked raw (`fallbackIsRecoverable` is false: raw is exactly what was refused). Reading-level
 * statistics stay hidden over those buckets, as for any bucketed chart.
 * TWIN: Android ui/Rollup.kt `isRawWindowRefusal`/`grainAfterRawRefusal`/`rawRefusedNote`
 * (`RAW_REFUSED_REASON`) ↔ iOS UI/Rollup.swift ↔ Python app/services/hubs/grain.py
 * (`raw_refused`/`grain_after_raw_refusal`/`RAW_REFUSED`, which the hub resolver applies).
 */
export function isRawWindowRefusal(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  const { status, detail } = error as { status?: unknown; detail?: unknown };
  return status === 422 && readBudgetCode(detail) === "raw_window_too_large";
}

/** The bucket grain a refused raw window is charted at. */
export function grainAfterRawRefusal(spanDays: number): "hour" | "day" {
  return spanDays <= HOUR_MAX_DAYS ? "hour" : "day";
}

/** The one line under a chart that fell back from a refused raw window. */
export function rawRefusedNote(grain: "hour" | "day"): string {
  return `Too many readings to chart individually — showing ${grainAdjective(grain)} summaries.`;
}

/** The one-line caveat under a fallen-back chart. Says what happened and how much is shown.
 *  `grain` is the bucket grain a `raw-too-large` chart is drawn at (ignored otherwise). */
export function fallbackNote(reason: FallbackReason, days: number, grain: Grain = "hour"): string {
  switch (reason) {
    case "raw-too-large":
      return rawRefusedNote(grain === "day" ? "day" : "hour");
    case "error":
      return `Couldn't load the summarised history — showing the last ${days} days of readings.`;
    case "mixed-units":
      return `This series mixes units, so it's charted from raw readings over the last ${days} days.`;
    case "rebuilding":
      return `Rebuilding history — showing the last ${days} days of readings while the summary is prepared.`;
    case "not-built":
      // Deliberately does NOT promise a rebuild. The readings exist and are reachable; the
      // summary that makes a wide window cheap simply hasn't been built for this account.
      return `Summarised history isn't built for this metric yet — showing the last ${days} days of readings.`;
  }
}

/**
 * May we offer a "Show anyway" escape that fetches the full window raw?
 *
 * Only where raw would actually answer the question. Widening a mixed-unit series still
 * can't chart lb and kg as one line, and when a rebuild really is running the honest advice
 * is to wait for it rather than pull a decade of readings.
 */
export function fallbackIsRecoverable(reason: FallbackReason): boolean {
  return reason === "not-built" || reason === "error";
}

/** Clamp a fetch window to at most `maxDays`, keeping its END (local calendar dates, matching
 *  `rangeFetchBounds`). Used for the server-bounded bucket fetch and for the bounded RAW
 *  windows that reading-level analytics run over. */
export function clampWindow(
  win: { start: string; end?: string },
  maxDays: number,
): { start: string; end?: string } {
  const end = win.end ? new Date(`${win.end}T00:00:00`) : new Date();
  const floor = new Date(end);
  floor.setDate(floor.getDate() - maxDays);
  const start = new Date(`${win.start}T00:00:00`);
  if (!Number.isNaN(start.getTime()) && start.getTime() >= floor.getTime()) return win;
  return { ...win, start: floor.toLocaleDateString("en-CA") };
}

/**
 * The window a BUCKET fetch must send: clamped to `BUCKET_MAX_DAYS`, with an EXPLICIT `end`.
 *
 * The end is not cosmetic. `GET /measurements/daily` measures the span it is asked for against
 * `end ?? its own today`, and the server's today is the **UTC** date while the clamp above derives
 * its floor from the device's LOCAL one. West of UTC, in the hours where the local date still
 * lags the UTC one, the two disagree by a day: an "All" window becomes 3661 days server-side —
 * one past the bound — and the whole request 422s, after which the chart silently degrades to the
 * bounded raw fallback. Sending the end the floor was computed from puts both sides on one window
 * whatever either clock says. It defaults to the UTC day, never the local one: buckets are keyed
 * by UTC day, so an end a day earlier would drop today's readings off the chart.
 *
 * TWIN: Android/iOS pass their own `winEnd` at the call site for the same reason — their
 * `clampWindowStart` takes the end as an argument, which is exactly what web was missing.
 */
export function bucketFetchWindow(
  win: { start: string; end?: string },
  now: Date = new Date(),
): { start: string; end: string } {
  const end = win.end ?? now.toISOString().slice(0, 10);
  return { ...clampWindow({ ...win, end }, BUCKET_MAX_DAYS), end };
}

/** A first or last UTC bucket that an account window covers only in part: the bucket's own UTC
 *  `day`/`hour` (-1 for a day bucket) and the exact half-open slice of the window inside it. */
export interface BucketEdge {
  day: string;
  hour: number;
  startMs: number;
  endMs: number;
}

/** How a bucketed chart reads an exact account window from UTC-keyed buckets: the inclusive UTC
 *  dates to ask `/measurements/daily` for, and the 0–2 partial edge buckets to read exactly. */
export interface BucketPlan {
  start: string;
  end: string;
  edges: BucketEdge[];
}

type InstantWindow = Pick<MeasurementWindow, "startMs" | "endExclusiveMs">;

const utcDay = (ms: number) => new Date(ms).toISOString().slice(0, 10);

/**
 * Interior UTC buckets plus exact edge slices — the rule `app/services/hubs/series.py`
 * `window_buckets` already uses, so every zone gets the whole window at bucket resolution with
 * exact membership at both edges. A bucket the
 * window holds whole is drawn from the cache; the partial first and last ones (Kathmandu's
 * 18:15Z midnight, New York's 04:00Z one, a London BST midnight) are read from the readings
 * inside the window only. A whole-hour zone needs no edge at hour grain; UTC needs none at all.
 * TWIN: Android ui/Rollup.kt ↔ iOS UI/Rollup.swift; vectors tests/fixtures/measurement_bucket_plans_v1.json.
 */
export function bucketPlan(win: InstantWindow, grain: "day" | "hour"): BucketPlan {
  const step = grain === "hour" ? HOUR_MS : DAY_MS;
  const first = Math.floor(win.startMs / step) * step;
  const last = Math.floor((win.endExclusiveMs - 1) / step) * step;
  const edges = [...new Set([first, last])]
    .filter((b) => b < win.startMs || b + step > win.endExclusiveMs)
    .map((b) => ({
      day: utcDay(b),
      hour: grain === "hour" ? new Date(b).getUTCHours() : -1,
      startMs: Math.max(b, win.startMs),
      endMs: Math.min(b + step, win.endExclusiveMs),
    }));
  return { start: utcDay(first), end: utcDay(last), edges };
}

function bucketSpan(d: Pick<MeasurementDaily, "day" | "grain" | "hour">): [number, number] {
  const start = Date.parse(`${d.day}T00:00:00.000Z`);
  return d.grain === "hour" && d.hour >= 0
    ? [start + d.hour * HOUR_MS, start + (d.hour + 1) * HOUR_MS]
    : [start, start + DAY_MS];
}

/** Does the window hold this bucket WHOLE? Only those may contribute their cached aggregate. */
export function bucketWithin(d: Pick<MeasurementDaily, "day" | "grain" | "hour">, win: InstantWindow): boolean {
  const [start, end] = bucketSpan(d);
  return start >= win.startMs && end <= win.endExclusiveMs;
}

/** One edge slice's bucket, from `/measurements/summary` over exactly that slice — exact at any
 *  density, where a `max_points` read would decimate a dense day. */
export function edgeBucket(s: SeriesSummary, edge: BucketEdge, grain: "day" | "hour"): MeasurementDaily {
  return {
    member_id: s.member_id ?? "",
    metric_type: s.metric_type,
    custom_metric: s.custom_metric ?? null,
    day: edge.day,
    grain,
    hour: edge.hour,
    count: s.n,
    n_total: s.n_total ?? s.n,
    excluded_unconvertible: s.excluded_unconvertible ?? 0,
    unavailable_reason: s.unavailable_reason ?? null,
    mean: s.mean ?? null,
    min: s.min ?? null,
    max: s.max ?? null,
    first: s.first ?? null,
    last: s.last ?? null,
    total: s.daily_totals?.total ?? (s.mean == null ? null : s.mean * s.n),
    unit: s.unit ?? null,
    mixed_units: s.mixed_units ?? false,
    value2_mean: s.value2?.mean ?? null,
    value2_min: s.value2?.min ?? null,
    value2_max: s.value2?.max ?? null,
  };
}

/** The window's buckets: every cached bucket it holds whole, plus its edge buckets, in order. */
export function windowBuckets(days: MeasurementDaily[], win: InstantWindow, edges: MeasurementDaily[]): MeasurementDaily[] {
  return [...days.filter((d) => bucketWithin(d, win)), ...edges]
    .sort((a, b) => bucketSpan(a)[0] - bucketSpan(b)[0]);
}

/** A chart point that came from a bucket: the mean, plus the bucket's EXACT extremes so the
 *  chart can shade the range behind the mean line. Plain readings simply omit them.
 *  `bucketCount`/`bucketTotal` are the bucket's own n and Σ — they are what makes the window's
 *  exact mean OF READINGS computable (`bucketWeightedMean`); the mean of the bucket means is a
 *  different number whenever the buckets hold unequal numbers of readings. */
export interface BucketPoint extends Measurement {
  bucketMin?: number;
  bucketMax?: number;
  bucketCount?: number;
  bucketTotal?: number;
}

/**
 * The window's exact mean OF READINGS across a bucketed series: Σ(bucket totals) / Σ(bucket
 * counts). Averaging the bucket MEANS instead weights a day holding 2 readings the same as a day
 * holding 288 — a different statistic reported under the same name. Null when no point carries a
 * count (nothing to weight by), so the caller falls back to what it does have.
 * TWIN: Android `bucketWeightedMean` (which reads the same total/count off the raw buckets).
 */
export function bucketWeightedMean(points: (BucketPoint | MeasurementDaily)[]): number | null {
  let total = 0;
  let count = 0;
  for (const p of points) {
    const n = "count" in p ? p.count : p.bucketCount;
    const sum = "count" in p ? p.total : p.bucketTotal;
    if (n == null || n === 0) continue;
    if (sum == null || !Number.isFinite(sum)) return null;
    total += sum;
    count += n;
  }
  return count > 0 ? total / count : null;
}

/**
 * Map one bucket to a chart point. CHART ONLY — never feed these to reading-level analytics
 * (a bucket is not a reading; see MetricAnalyticsPanel's gating). An hour bucket is stamped at
 * its own UTC hour, a day bucket at midday so it can't slide onto the neighbouring calendar
 * day; the bucket's unit rides along, and a cumulative metric (steps/distance/calories) plots
 * the bucket's exact SUM instead of its mean, with no range band (a total has no spread).
 * `within` (the window the buckets were planned over) clamps the stamp into it: an edge bucket's
 * midday or hour can fall outside the slice it summarises (Kathmandu's first UTC day starts at
 * 18:15Z), and a chart that keeps only in-window points would drop it. Whole buckets never move.
 */
export function bucketToPoint(d: MeasurementDaily, cumulative = false, within?: InstantWindow): BucketPoint | null {
  if (d.count <= 0 || d.unavailable_reason || d.mixed_units) return null;
  const total = d.total;
  const { mean, min, max } = d;
  if (total == null || !Number.isFinite(total)) return null;
  if (!cumulative && (
    mean == null || min == null || max == null || ![mean, min, max].every(Number.isFinite)
  )) return null;
  const value = cumulative ? total : mean;
  if (value == null) return null;
  const nominal =
    d.grain === "hour" && d.hour >= 0
      ? `${d.day}T${String(d.hour).padStart(2, "0")}:00:00.000Z`
      : `${d.day}T12:00:00.000Z`;
  const nominalMs = Date.parse(nominal);
  const clampedMs = within
    ? Math.min(Math.max(nominalMs, within.startMs), within.endExclusiveMs - 1)
    : nominalMs;
  const at = clampedMs === nominalMs ? nominal : new Date(clampedMs).toISOString();
  return {
    id: `rollup:${d.member_id}:${d.metric_type}:${d.custom_metric ?? ""}:${d.day}:${d.hour}`,
    member_id: d.member_id,
    metric_type: d.metric_type,
    custom_metric: d.custom_metric ?? null,
    unit: d.unit ?? null,
    measured_at: at,
    value,
    value2: cumulative ? null : (d.value2_mean ?? null),
    notes: null,
    source: "device",
    source_id: null,
    source_label: null,
    ...(cumulative || min == null || max == null ? {} : { bucketMin: min, bucketMax: max }),
    bucketCount: d.count,
    bucketTotal: total,
  };
}
