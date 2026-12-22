/**
 * Adapters from the hub resolver's series payload to the app's existing chart inputs. PURE
 * (the viewer bundles it). No new maths: grain, bands and counts arrive from the server
 * resolver. This only reshapes them for `MeasurementChart`/`OverlayChart` and
 * words the caveats.
 */
import type { HubTile, SeriesPayload, SeriesRef, TileResult } from "@/lib/hubTypes";
import { TILE_KIND_LABELS } from "@/lib/hubs";
import { fallbackNote, type BucketPoint, type FallbackReason } from "@/lib/rollup";
import { customMetricLabel, seriesLabel } from "@/lib/schedule";
import type { MetricType } from "@/lib/types";

const HOUR_MS = 3_600_000;
const DAY_MS = 86_400_000;
const FALLBACK_REASONS: readonly string[] = ["rebuilding", "not-built", "error", "mixed-units", "raw-too-large"];

export const MARKER_LABELS: Record<string, string> = {
  episode: "Episode",
  regimen_start: "Started",
  regimen_stop: "Stopped",
  annotation: "Note",
};

/** One resolver series as MeasurementChart points. A bucket keeps its exact min–max (the band
 *  the chart shades) unless it is a cumulative total, which has no spread. */
export function seriesToChartPoints(s: SeriesPayload, memberId: string): BucketPoint[] {
  const isMeasurement = s.ref.domain === "measurement";
  const custom = isMeasurement && s.ref.key.startsWith("other:") ? s.ref.key.slice(6) : null;
  const metric = (isMeasurement && !custom ? s.ref.key : "other") as MetricType;
  const shaded = s.grain !== "raw" && !s.cumulative;
  const out: BucketPoint[] = [];
  s.points.forEach((p, i) => {
    if (p.v == null) return;
    out.push({
      id: `${s.ref.domain}:${s.ref.key}:${i}`,
      member_id: memberId,
      metric_type: metric,
      custom_metric: custom ?? (isMeasurement ? null : s.label),
      unit: s.unit ?? null,
      measured_at: p.t,
      value: p.v,
      value2: p.v2 ?? null,
      notes: null,
      source: "device",
      source_id: null,
      source_label: null,
      ...(shaded && p.lo != null && p.hi != null ? { bucketMin: p.lo, bucketMax: p.hi } : {}),
      ...(p.n != null ? { bucketCount: p.n } : {}),
    });
  });
  return out;
}

/** Break a bucketed series where buckets are missing, so a band never bridges a period nobody
 *  recorded (the rollup honesty rule). Raw readings are never split. */
export function splitAtGaps<P extends { t: string }>(points: P[], grain: string): P[][] {
  if (points.length === 0) return [];
  const step = grain === "hour" ? HOUR_MS : grain === "day" ? DAY_MS : null;
  if (step == null) return [points];
  const runs: P[][] = [[points[0]]];
  for (let i = 1; i < points.length; i++) {
    const gap = Date.parse(points[i].t) - Date.parse(points[i - 1].t);
    if (gap > step * 1.5) runs.push([points[i]]);
    else runs[runs.length - 1].push(points[i]);
  }
  return runs;
}

export function refLabel(ref: SeriesRef): string {
  if (ref.domain === "measurement") return seriesLabel(ref.key);
  return customMetricLabel(ref.key);
}

/** A tile's heading: its own title, else what its data says it is, else its kind. */
export function tileHeading(tile: HubTile, result?: TileResult | null): string {
  if (tile.title) return tile.title;
  if (result?.stat?.label) return result.stat.label; // the stat's own series label
  const series = result?.series?.series ?? [];
  if (series.length) return series.map((s) => s.label).join(" & ");
  if (result?.correlation) return `${result.correlation.x_label} vs ${result.correlation.y_label}`;
  const rows = result?.compare?.rows ?? [];
  if (rows.length) return rows.map((r) => r.label).join(" & ");
  if ("ref" in tile && tile.ref) return refLabel(tile.ref);
  return TILE_KIND_LABELS[tile.kind];
}

export function seriesAxisTitle(series: Pick<SeriesPayload, "label" | "unit">[]): string {
  return series.map((s) => (s.unit ? `${s.label} (${s.unit})` : s.label)).join(" · ");
}

export function resultWindowMs(result: Pick<TileResult, "window">): { startMs: number; endMs: number } {
  return { startMs: Date.parse(result.window.start), endMs: Date.parse(result.window.end) };
}

/** Calendar boundaries in HubData.tz, which can differ from the reader's/device's zone.
 *  UTC string slicing shifts local midnight or end of day onto a neighbouring date. */
export function resolvedWindowDates(window: TileResult["window"], timeZone: string): { start: string; end: string } {
  const date = (instant: string) => new Date(instant).toLocaleDateString("en-CA", { timeZone });
  return { start: date(window.start), end: date(window.end) };
}

/** The day the window was read on, whose doses may still be due. A preset ends there; custom
 *  dates may reach past it or stop before it, so they use the reader's clock. */
export function windowToday(window: TileResult["window"], timeZone: string, now: Date = new Date()): string {
  return window.preset ? resolvedWindowDates(window, timeZone).end : now.toLocaleDateString("en-CA", { timeZone });
}

/** The caveats a series carries: a rollup fallback (the rollup vocabulary) and lab results
 *  dropped for an unconvertible unit (excluded AND counted). */
export function seriesCaptions(
  series: (Pick<SeriesPayload, "fallback_reason" | "excluded"> & Partial<Pick<SeriesPayload, "grain">>)[],
  windowDays: number,
): string[] {
  const out: string[] = [];
  for (const s of series) {
    const reason = s.fallback_reason;
    // `raw-too-large`: the resolver answered a refused raw window from its buckets.
    if (reason && FALLBACK_REASONS.includes(reason)) {
      out.push(fallbackNote(reason as FallbackReason, windowDays, s.grain === "day" ? "day" : "hour"));
    }
    const n = s.excluded ?? 0;
    if (n > 0) {
      out.push(
        `${n} ${n === 1 ? "result" : "results"} in a unit that couldn't be converted ${n === 1 ? "was" : "were"} left out.`,
      );
    }
  }
  return out;
}
