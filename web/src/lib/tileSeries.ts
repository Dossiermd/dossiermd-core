/**
 * Where the at-a-glance measurement tiles get their data.
 *
 * A dense series used to be decrypted reading by reading just to draw a small line, which held
 * the whole Home page up. Buckets now draw the line and `GET /measurements/latest` supplies the
 * headline, because a bucket can never be a headline: it has no reading identity or timestamp
 * and cannot pair a systolic with its own diastolic.
 *
 * Anything those two cannot answer exactly takes the page's shared index first. A sparse window
 * comes back whole there, so every reading stays on the line. A dense one supplies the headlines,
 * a two-scale custom series' included, while the buckets draw. Only a dense window whose buckets
 * cannot draw (an unbuilt, rebuilding or truncated cache, mixed units) keeps the raw 90-day read,
 * so no one sees a worse tile. A headline read that a
 * busy server refuses (429, 503) is never replaced by the raw one: the line stays and the figure
 * is unavailable.
 * TWIN: Android ui/TileSeries.kt ↔ iOS UI/TileSeries.swift.
 */
import { bucketFetchWindow, bucketToPoint, canRenderBuckets, shouldPromoteToRaw } from "@/lib/rollup";
import { isCumulativeMetric, measurementSeriesKey } from "@/lib/schedule";
import type { Measurement, MeasurementDaily, RollupCoverage } from "@/lib/types";
import { measurementDailyForDisplay } from "@/lib/units";
import { civilNoonIso } from "@/lib/utils";

/** The server's default `GET /measurements` window, which the raw tiles have always read. */
export const TILE_WINDOW_DAYS = 90;

const DAY_MS = 86_400_000;

/** One tile per series; a custom series with two units is two scales, so two tiles. */
export function tileSeriesKey(m: Pick<MeasurementDaily, "metric_type" | "custom_metric"> & { unit?: string | null }): string {
  const key = measurementSeriesKey({ metric_type: m.metric_type, custom_metric: m.custom_metric ?? null });
  return m.metric_type === "other" ? `${key}|${m.unit ?? ""}` : key;
}

/** Under `["measurements", familyId]`, so every measurement write refreshes the tiles. */
export function tileBucketsKey(familyId: string, memberId: string, window: { start: string; end: string }) {
  return ["measurements", familyId, memberId, "tile-buckets", window.start, window.end] as const;
}

export function tileLatestKey(familyId: string, memberId: string) {
  return ["measurements", familyId, memberId, "tile-latest", TILE_WINDOW_DAYS] as const;
}

export function tileRawKey(familyId: string, memberId: string) {
  return ["measurements", familyId, memberId, "tile-raw"] as const;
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

/** Can the buckets draw every line? */
export function tileBucketsDraw({ coverage, days }: {
  coverage: RollupCoverage | null | undefined;
  days: MeasurementDaily[];
}): boolean {
  return canRenderBuckets(coverage) && !coverage?.truncated && !days.some(d => d.mixed_units);
}

/** "index": the newest-reading read cannot head these tiles, or the window is too small to need it. */
export function tileReadSource({ coverage, days }: {
  coverage: RollupCoverage | null | undefined;
  days: MeasurementDaily[];
}): "buckets" | "index" {
  if (!tileBucketsDraw({ coverage, days }) || holdsTwoScales(days)) return "index";
  return shouldPromoteToRaw(days) ? "index" : "buckets";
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
    measured_at: civilNoonIso(d.day),
  }) as Measurement);
}
