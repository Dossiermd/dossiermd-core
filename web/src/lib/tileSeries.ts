/**
 * Where the at-a-glance measurement tiles get their data.
 *
 * A dense series used to be decrypted reading by reading just to draw a small line, which held
 * the whole Home page up. Buckets now draw the line and `GET /measurements/latest` supplies the
 * headline, because a bucket can never be a headline: it has no reading identity or timestamp
 * and cannot pair a systolic with its own diastolic.
 *
 * Anything the buckets cannot answer exactly keeps the raw 90-day read, so no one sees a worse
 * tile: an unbuilt, rebuilding or truncated cache, mixed units, and a sparse window, where
 * raw costs little and every reading stays on the line. A refused headline read is never
 * replaced by the raw one: the line stays and the headline says it is unavailable.
 */
import { bucketFetchWindow, bucketToPoint, canRenderBuckets, shouldPromoteToRaw } from "@/lib/rollup";
import { isCumulativeMetric, measurementSeriesKey } from "@/lib/schedule";
import type { Measurement, MeasurementDaily, RollupCoverage } from "@/lib/types";
import { measurementDailyForDisplay } from "@/lib/units";

/** The server's default `GET /measurements` window, which the raw tiles have always read. */
export const TILE_WINDOW_DAYS = 90;

const DAY_MS = 86_400_000;

/** One tile per series; a custom series with two units is two scales, so two tiles. */
export function tileSeriesKey(m: Pick<MeasurementDaily, "metric_type" | "custom_metric"> & { unit?: string | null }): string {
  const key = measurementSeriesKey({ metric_type: m.metric_type, custom_metric: m.custom_metric ?? null });
  return m.metric_type === "other" ? `${key}|${m.unit ?? ""}` : key;
}

/** Under `["measurements", familyId]`, so every measurement write refreshes the tiles. */
export function measurementReadsKey(familyId: string, memberId: string, index: boolean) {
  return ["measurements", familyId, memberId, index ? "index" : "tiles"] as const;
}

export interface MeasurementReads {
  /** Day buckets, empty when they cannot carry the tiles. */
  days: MeasurementDaily[];
  /** The newest reading of each series, null when it was refused or not needed. */
  latest: Measurement[] | null;
  /** The raw 90-day rows, null when the two above answered. */
  raw: Measurement[] | null;
  /** Why the raw rows an index needs are missing. The tiles do not need them. */
  rawError?: unknown;
}

export function tileFetchWindow(now: Date = new Date()): { start: string; end: string } {
  const start = new Date(now.getTime() - TILE_WINDOW_DAYS * DAY_MS).toISOString().slice(0, 10);
  return bucketFetchWindow({ start }, now);
}

/** `/measurements/daily` splits a two-scale custom series into ordinary rows, while `/measurements/latest`
 *  holds one reading per name, so buckets would lose the older scale's tile. */
function holdsTwoScales(days: MeasurementDaily[]): boolean {
  const scales = new Map<string, string>();
  for (const d of days) {
    if (d.metric_type !== "other" || d.unit == null) continue;
    const name = d.custom_metric ?? "";
    if ((scales.get(name) ?? d.unit) !== d.unit) return true;
    scales.set(name, d.unit);
  }
  return false;
}

export function tileReadSource({ coverage, days }: {
  coverage: RollupCoverage | null | undefined;
  days: MeasurementDaily[];
}): "buckets" | "raw" {
  if (!canRenderBuckets(coverage) || coverage?.truncated) return "raw";
  if (days.some(d => d.mixed_units) || holdsTwoScales(days)) return "raw";
  return shouldPromoteToRaw(days) ? "raw" : "buckets";
}

/**
 * One series' line from its day buckets. `values` follows the sparkline window; `count` and
 * `excluded` describe the whole fetched window, as a raw tile's do. A day overlapping the
 * cutoff stays on the line: a UTC bucket cannot be cut part-way through.
 */
export function bucketTileLine(days: MeasurementDaily[], latest: Measurement, { cutoffMs, unit }: {
  cutoffMs: number;
  /** The account's display unit, or null to keep the bucket's own. */
  unit: string | null;
}): { values: number[]; count: number; excluded: number } {
  const key = tileSeriesKey(latest);
  const cumulative = isCumulativeMetric(latest.metric_type, latest.custom_metric);
  const own = days.filter(d => tileSeriesKey(d) === key).sort((a, b) => a.day.localeCompare(b.day));
  const values: number[] = [];
  let count = 0;
  let excluded = 0;
  for (const d of own) {
    count += d.n_total ?? d.count;
    excluded += d.excluded_unconvertible ?? 0;
    if (Date.parse(`${d.day}T00:00:00Z`) + DAY_MS <= cutoffMs) continue;
    const shown = unit === null ? d : measurementDailyForDisplay(d, unit);
    const point = shown && bucketToPoint(shown, cumulative);
    if (point) values.push(point.value);
  }
  return { values, count, excluded };
}

/** What `BodyComposition` counts as excluded over every row, not over the newest one. */
const BODY_METRICS = ["weight", "height", "waist", "hip"];

/**
 * The newest reading of each series as a page's measurement index, or null when only the raw
 * readings can answer: a series the buckets hold is missing, a body measurement was excluded, or a
 * custom series is shown under the built-in metric it became (one series read asks for one name).
 * Series come in the order they were first logged, as the raw rows list them.
 */
export function indexFromLatest(days: MeasurementDaily[], latest: Measurement[]): Measurement[] | null {
  const held = new Set(latest.map(tileSeriesKey));
  const firstDay = new Map<string, string>();
  if ([...days, ...latest].some(r => r.metric_type === "other" && !tileSeriesKey(r).startsWith("other:"))) return null;
  for (const d of days) {
    if ((d.n_total ?? d.count) === 0) continue;
    const key = tileSeriesKey(d);
    if (!held.has(key)) return null;
    if (BODY_METRICS.includes(d.metric_type) && (d.excluded_unconvertible ?? 0) > 0) return null;
    if (d.day < (firstDay.get(key) ?? "9999")) firstDay.set(key, d.day);
  }
  const first = (m: Measurement) => firstDay.get(tileSeriesKey(m)) ?? m.measured_at.slice(0, 10);
  return [...latest].sort((a, b) => first(a).localeCompare(first(b)) || a.measured_at.localeCompare(b.measured_at));
}

/**
 * The tiles while the newest readings are refused: each series' last day stands in for its reading,
 * so the line stays and the caller shows the figure as unavailable. The day is stamped at midday,
 * as a chart's day bucket is.
 */
export function lastBucketPerSeries(days: MeasurementDaily[]): Measurement[] {
  const last = new Map<string, MeasurementDaily>();
  for (const d of days) {
    const key = tileSeriesKey(d);
    if (d.day > (last.get(key)?.day ?? "")) last.set(key, d);
  }
  return [...last.values()].map(d => ({
    id: tileSeriesKey(d),
    member_id: d.member_id,
    metric_type: d.metric_type,
    custom_metric: d.custom_metric ?? null,
    unit: d.unit ?? "",
    value: Number.NaN,
    measured_at: `${d.day}T12:00:00Z`,
  }) as Measurement);
}
