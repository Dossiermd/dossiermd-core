import { measurementForComputation } from "./units";
// Shared measurement analytics — generic statistics for any series, cumulative-aware.
// Twin: Android `ui/Analytics.kt` (keep the stat definitions in sync).
import { ageInYears } from "@/lib/age";
import { countedInDayTotal } from "@/lib/dayTotals";
import { SPARSE_READINGS } from "@/lib/rollup";
import { bpBandStatus, formatReadingValue, type ResolvedBand } from "@/lib/schedule";
import type { Measurement, MetricType } from "@/lib/types";

export interface SeriesStats {
  count: number; // number of readings (raw) or days (cumulative)
  latest: number | null;
  latestAt: string | null;
  min: number;
  max: number;
  mean: number;
  median: number;
  stdDev: number;
  cv: number | null; // coefficient of variation (%) = stdDev/mean·100
  p25: number;
  p75: number;
  firstAt: string | null;
  lastAt: string | null;
  // Newer-half mean − older-half mean (null when too few points).
  trend: number | null;
  cumulative: boolean;
  // Cumulative-only (daily totals): the day's total stats.
  total?: number;
  dailyMean?: number;
  bestDay?: { date: string; total: number };
  daysLogged?: number;
}

function quantile(sorted: number[], q: number): number {
  if (sorted.length === 0) return 0;
  const pos = (sorted.length - 1) * q;
  const base = Math.floor(pos);
  const rest = pos - base;
  return sorted[base + 1] !== undefined
    ? sorted[base] + rest * (sorted[base + 1] - sorted[base])
    : sorted[base];
}

function localDay(m: Measurement): string {
  const d = new Date(m.measured_at);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(
    d.getDate(),
  ).padStart(2, "0")}`;
}

/** Collapse a series to one total per local day (for cumulative metrics like steps), from one
 *  source per day. */
export function dailyTotals(series: Measurement[]): { date: string; total: number }[] {
  const byDay = new Map<string, number>();
  for (const m of countedInDayTotal(series.filter((m) => m.value != null), localDay)) {
    const key = localDay(m);
    byDay.set(key, (byDay.get(key) ?? 0) + (m.value ?? 0));
  }
  return [...byDay.entries()].map(([date, total]) => ({ date, total })).sort((a, b) =>
    a.date < b.date ? -1 : 1,
  );
}

export function analyzeSeries(
  series: Measurement[],
  cumulative: boolean,
): SeriesStats | null {
  if (series.length === 0) return null;
  const sorted = [...series].sort(
    (a, b) => new Date(a.measured_at).getTime() - new Date(b.measured_at).getTime(),
  );

  if (cumulative) {
    const days = dailyTotals(sorted);
    if (days.length === 0) return null;
    const totals = days.map((d) => d.total);
    const asc = [...totals].sort((a, b) => a - b);
    const mean = totals.reduce((s, v) => s + v, 0) / totals.length;
    const best = days.reduce((a, b) => (b.total > a.total ? b : a), days[0]);
    return {
      count: days.length,
      latest: days[days.length - 1].total,
      latestAt: sorted[sorted.length - 1].measured_at,
      min: asc[0],
      max: asc[asc.length - 1],
      mean,
      median: quantile(asc, 0.5),
      stdDev: stdev(totals, mean),
      cv: mean !== 0 ? (stdev(totals, mean) / mean) * 100 : null,
      p25: quantile(asc, 0.25),
      p75: quantile(asc, 0.75),
      firstAt: days[0].date,
      lastAt: days[days.length - 1].date,
      trend: trendOf(totals),
      cumulative: true,
      total: totals.reduce((s, v) => s + v, 0),
      dailyMean: mean,
      bestDay: best,
      daysLogged: days.length,
    };
  }

  const values = sorted.map((m) => m.value).filter((v): v is number => v != null);
  const asc = [...values].sort((a, b) => a - b);
  const mean = values.reduce((s, v) => s + v, 0) / values.length;
  return {
    count: values.length,
    latest: sorted[sorted.length - 1].value ?? null,
    latestAt: sorted[sorted.length - 1].measured_at,
    min: asc[0],
    max: asc[asc.length - 1],
    mean,
    median: quantile(asc, 0.5),
    stdDev: stdev(values, mean),
    cv: mean !== 0 ? (stdev(values, mean) / mean) * 100 : null,
    p25: quantile(asc, 0.25),
    p75: quantile(asc, 0.75),
    firstAt: sorted[0].measured_at,
    lastAt: sorted[sorted.length - 1].measured_at,
    trend: trendOf(values),
    cumulative: false,
  };
}

/**
 * How much of the analytics panel a window can honestly support.
 *
 *  - `hidden` (n < 2): nothing — "Range 4–4 · spread ±0 · consistency 0%" is arithmetic on one
 *    reading presented as a finding; the headline and chart already say everything true.
 *  - `sparse` (n < SPARSE_READINGS): key figures + the plain-language insight only. A median,
 *    IQR, spread, time-in-range share or distribution of 2–4 readings is noise.
 *  - `full`: everything.
 *
 * TWIN: Android `ui/Analytics.kt` analyticsTier, iOS `UI/Analytics.swift` analyticsTier.
 */
export type AnalyticsTier = "hidden" | "sparse" | "full";

export function analyticsTier(n: number): AnalyticsTier {
  if (n < 2) return "hidden";
  if (n < SPARSE_READINGS) return "sparse";
  return "full";
}

/**
 * The count a tier is decided on: READINGS — or DAYS for a cumulative metric, whose figures are
 * per-day totals (five water readings on one day are one day of data). Prefers the server's
 * summary count (every reading in the window) over a payload that may be decimated.
 * TWIN: Android/iOS `analyticsTierCount`.
 */
export function analyticsTierCount(stats: SeriesStats | null, summaryN?: number | null): number {
  if (!stats) return 0;
  if (!stats.cumulative && summaryN != null) return summaryN;
  return stats.count;
}

/** The one line a `sparse` panel shows where the statistics would be. */
export function sparseStatsHint(cumulative: boolean): string {
  return cumulative
    ? `Spread and patterns appear once there are ${SPARSE_READINGS} days in this window.`
    : `Median, spread and patterns appear once there are ${SPARSE_READINGS} readings in this window.`;
}

/**
 * Outlier-robust display: one typo (260 kg among 82s) must not dominate the chart's
 * axis or the plain-language average. A reading is EXTREME when it lies beyond Tukey's
 * "far out" fences — more than EXTREME_IQR_K spreads outside the box — where the spread is the
 * IQR floored at EXTREME_SPREAD_FLOOR of |median|, so a series that barely moves (82, 82, 82, …)
 * doesn't flag 82.1. Strict inequalities: a reading ON a fence is ordinary.
 *
 * TWIN: Android `ui/Analytics.kt` / iOS `UI/Analytics.swift` (`extremeIqrK`/`extremeSpreadFloor`,
 * `fencesFromQuartiles`, `extremeReadings`, `extremeAverageNote`, `offAxisCaption`) — keep the
 * constants, the inclusion rule, the n ≥ SPARSE_READINGS gate and the copy identical.
 */
export const EXTREME_IQR_K = 3;
export const EXTREME_SPREAD_FLOOR = 0.05;

export function fencesFromQuartiles(
  p25: number,
  p75: number,
  median: number,
): { low: number; high: number } | null {
  const s = Math.max(p75 - p25, EXTREME_SPREAD_FLOOR * Math.abs(median));
  if (!Number.isFinite(s) || !(s > 0)) return null;
  return { low: p25 - EXTREME_IQR_K * s, high: p75 + EXTREME_IQR_K * s };
}

export interface ExtremeReadings {
  low: number;
  high: number;
  below: number;
  above: number;
  /** The mean of the readings inside the fences — "the average without them". */
  fencedMean: number;
  /** The extent of the readings inside the fences — what a focused axis is fitted to. */
  typicalMin: number;
  typicalMax: number;
}

/** The readings outside the fences of `values`, or null when there are none — or fewer than
 *  SPARSE_READINGS values, whose quartiles are noise. Order-independent. */
export function extremeReadings(values: number[]): ExtremeReadings | null {
  if (values.length < SPARSE_READINGS) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const fences = fencesFromQuartiles(
    quantile(sorted, 0.25),
    quantile(sorted, 0.75),
    quantile(sorted, 0.5),
  );
  if (!fences) return null;
  const inliers = sorted.filter((v) => v >= fences.low && v <= fences.high);
  const below = sorted.filter((v) => v < fences.low).length;
  const above = sorted.filter((v) => v > fences.high).length;
  if (below + above === 0) return null;
  return {
    ...fences,
    below,
    above,
    fencedMean: inliers.reduce((a, b) => a + b, 0) / inliers.length,
    typicalMin: inliers[0],
    typicalMax: inliers[inliers.length - 1],
  };
}

/** "1 extreme reading pulls this average up. Without it: 82.5 kg." — `without` arrives formatted
 *  with its unit. */
export function extremeAverageNote(
  below: number,
  above: number,
  pullsUp: boolean,
  without: string,
): string {
  const k = below + above;
  const one = k === 1;
  return `${k} extreme reading${one ? "" : "s"} ${one ? "pulls" : "pull"} this average ${
    pullsUp ? "up" : "down"
  }. Without ${one ? "it" : "them"}: ${without}.`;
}

/** What a chart focused on the usual readings leaves off its axis. `noun` is "point" when the
 *  plotted series is a decimated sample, so the count never claims to be of readings. */
export function offAxisCaption(above: number, below: number, noun = "reading"): string {
  const counted = (n: number) => `${n} ${noun}${n === 1 ? "" : "s"}`;
  const parts =
    above > 0 && below > 0
      ? `${counted(above)} above and ${below} below`
      : above > 0
        ? `${counted(above)} above`
        : `${counted(below)} below`;
  return `Focused on usual readings: ${parts} the axis`;
}

function stdev(values: number[], mean: number): number {
  if (values.length < 2) return 0;
  return Math.sqrt(values.reduce((s, v) => s + (v - mean) ** 2, 0) / (values.length - 1));
}

/** Newer-half mean − older-half mean (positive = rising). Null when < 4 points. */
function trendOf(values: number[]): number | null {
  if (values.length < 4) return null;
  const mid = Math.floor(values.length / 2);
  const older = values.slice(0, mid);
  const newer = values.slice(mid);
  const m = (a: number[]) => a.reduce((s, v) => s + v, 0) / a.length;
  return m(newer) - m(older);
}

/** % of readings whose value sits within [low, high] (null when no band). */
export function pctInRange(
  series: Measurement[],
  low: number | null | undefined,
  high: number | null | undefined,
): number | null {
  if (low == null && high == null) return null;
  const vals = series.map((m) => m.value).filter((v): v is number => v != null);
  if (vals.length === 0) return null;
  const ok = vals.filter((v) => (low == null || v >= low) && (high == null || v <= high)).length;
  return Math.round((ok / vals.length) * 100);
}

/** The values to analyse for a series — daily totals for cumulative metrics, else raw. */
export function seriesValues(series: Measurement[], cumulative: boolean): number[] {
  if (!cumulative) return series.map((m) => m.value).filter((v): v is number => v != null);
  return dailyTotals(series).map((d) => d.total);
}

/** Frequency histogram over `buckets` equal-width bins. Returns [] for < 3 values. */
export function histogram(
  values: number[],
  buckets = 10,
): { x0: number; x1: number; count: number }[] {
  if (values.length < 3) return [];
  const min = Math.min(...values);
  const max = Math.max(...values);
  if (min === max) return [{ x0: min, x1: max, count: values.length }];
  const width = (max - min) / buckets;
  const bins = Array.from({ length: buckets }, (_, i) => ({
    x0: min + i * width,
    x1: min + (i + 1) * width,
    count: 0,
  }));
  for (const v of values) {
    const idx = Math.min(buckets - 1, Math.floor((v - min) / width));
    bins[idx].count += 1;
  }
  return bins;
}

/** % of values below / within / above the reference band (null when no band). */
export function rangeDistribution(
  values: number[],
  low: number | null,
  high: number | null,
): { below: number; within: number; above: number } | null {
  if ((low == null && high == null) || values.length === 0) return null;
  let below = 0;
  let above = 0;
  let within = 0;
  for (const v of values) {
    if (low != null && v < low) below += 1;
    else if (high != null && v > high) above += 1;
    else within += 1;
  }
  const n = values.length;
  return {
    below: Math.round((below / n) * 100),
    within: Math.round((within / n) * 100),
    above: Math.round((above / n) * 100),
  };
}

export interface Bucket {
  label: string;
  mean: number;
  count: number;
}

const PART_OF_DAY = ["Night", "Morning", "Afternoon", "Evening"]; // 0–6, 6–12, 12–18, 18–24
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

// --- Server-summary adapters -------------------------
//
// The panel's reading-level blocks used to reduce whatever points the CHART was given —
// which are `max_points`-decimated, so SD/CV/median/histogram were computed over a
// min/max-decimated sample that keeps both extremes of every bucket and drops the middle.
// `GET /measurements/summary` aggregates over every reading instead; these adapt its shape
// to what the existing components already render, so nothing below them had to change.

/** Part-of-day buckets from the summary's per-hour means, weighted by each hour's count. */
export function partOfDayFromSummary(
  byHour: { hour: number; n: number; mean: number }[],
): Bucket[] {
  const sums = [0, 0, 0, 0];
  const counts = [0, 0, 0, 0];
  for (const h of byHour) {
    const b = Math.min(3, Math.floor(h.hour / 6));
    // Weight by n: an hour holding 288 CGM readings must not count the same as one holding 1.
    sums[b] += h.mean * h.n;
    counts[b] += h.n;
  }
  return PART_OF_DAY.map((label, i) => ({
    label,
    mean: counts[i] ? sums[i] / counts[i] : 0,
    count: counts[i],
  }));
}

/** Weekday buckets from the summary. `weekday` is 0=Monday, matching WEEKDAYS. */
export function weekdayFromSummary(
  byWeekday: { weekday: number; n: number; mean: number }[],
): Bucket[] {
  const byIdx = new Map(byWeekday.map((w) => [w.weekday, w]));
  return WEEKDAYS.map((label, i) => {
    const w = byIdx.get(i);
    return { label, mean: w?.mean ?? 0, count: w?.n ?? 0 };
  });
}

/** The summary's histogram in the shape `Histogram` already draws. */
export function histogramFromSummary(
  bins: { lo: number; hi: number; count: number }[],
): { x0: number; x1: number; count: number }[] {
  return bins.map((b) => ({ x0: b.lo, x1: b.hi, count: b.count }));
}

/** Average value by part-of-day (raw readings only — meaningless for cumulative metrics). */
export function partOfDayAverages(series: Measurement[]): Bucket[] {
  const sums = [0, 0, 0, 0];
  const counts = [0, 0, 0, 0];
  for (const m of series) {
    if (m.value == null) continue;
    const h = new Date(m.measured_at).getHours();
    const b = Math.min(3, Math.floor(h / 6));
    sums[b] += m.value;
    counts[b] += 1;
  }
  return PART_OF_DAY.map((label, i) => ({
    label,
    mean: counts[i] ? sums[i] / counts[i] : 0,
    count: counts[i],
  }));
}

/** Average by weekday (Mon→Sun). Cumulative metrics average each weekday's daily total. */
export function dayOfWeekAverages(series: Measurement[], cumulative: boolean): Bucket[] {
  // Collapse to one number per day first (total for cumulative, mean for raw), then by weekday.
  const byDay = new Map<string, { sum: number; n: number; dow: number }>();
  const usable = series.filter((m) => m.value != null);
  for (const m of cumulative ? countedInDayTotal(usable, localDay) : usable) {
    const d = new Date(m.measured_at);
    const key = localDay(m);
    const dow = (d.getDay() + 6) % 7; // JS Sun=0 → Mon=0
    const e = byDay.get(key) ?? { sum: 0, n: 0, dow };
    e.sum += m.value;
    e.n += 1;
    byDay.set(key, e);
  }
  const sums = Array(7).fill(0);
  const counts = Array(7).fill(0);
  for (const { sum, n, dow } of byDay.values()) {
    sums[dow] += cumulative ? sum : sum / n;
    counts[dow] += 1;
  }
  return WEEKDAYS.map((label, i) => ({
    label,
    mean: counts[i] ? sums[i] / counts[i] : 0,
    count: counts[i],
  }));
}

/** Blood-pressure category from a systolic/diastolic pair (ACC/AHA-style). */
export function bpCategory(sys: number, dia: number): { label: string; tone: string } {
  if (sys >= 180 || dia >= 120) return { label: "Hypertensive crisis", tone: "text-destructive" };
  if (sys >= 140 || dia >= 90) return { label: "Stage 2 hypertension", tone: "text-destructive" };
  if (sys >= 130 || dia >= 80) return { label: "Stage 1 hypertension", tone: "text-ochre" };
  if (sys >= 120) return { label: "Elevated", tone: "text-ochre" };
  return { label: "Normal", tone: "text-success" };
}

/** ↔ Python measurement_summary / Android/iOS bpMeanSufficient: mean verdicts need both samples. */
export function bpMeanSufficient(systolicCount: number, diastolicCount: number): boolean {
  return systolicCount >= SPARSE_READINGS && diastolicCount >= SPARSE_READINGS;
}

// --- Blood pressure as a PAIRED series ------------------------------------------
//
// Every BP statistic is about both values, never systolic alone, and never two halves taken from
// different readings. TWIN: Android `ui/Analytics.kt` / iOS `UI/Analytics.swift` (`diastolicSeries`,
// `bpFigures`, `bpBelowStage1Pct`, `bpRangeDistribution`, `bpRangeCaption`) — keep the rules, the
// half-up rounding and the caption copy identical.

/** The diastolic half of a paired series as its own single-value series (value2 → value), so the
 *  existing histogram / time-of-day / weekday reductions run on it unchanged. Readings without a
 *  diastolic are dropped. */
export function diastolicSeries<T extends Measurement>(series: T[]): T[] {
  return series.flatMap((m) => (m.value2 == null ? [] : [{ ...m, value: m.value2, value2: null }]));
}

export interface BpFigures {
  latestSys: number;
  /** The newest reading's OWN diastolic — null when it has none, never an older reading's. */
  latestDia: number | null;
  meanSys: number; // whole mmHg
  meanDia: number; // whole mmHg
  minSys: number;
  maxSys: number;
  minDia: number;
  maxDia: number;
}

/** Latest / average / range of a BP series, both values. Null without a single diastolic. The
 *  extremes are per component — the lowest systolic and the lowest diastolic may come from
 *  different readings. */
export function bpFigures(series: Measurement[]): BpFigures | null {
  // Array.prototype.sort is stable, so readings at the same moment keep their input order.
  const rows = series
    .filter((m) => m.value != null)
    .sort((a, b) => new Date(a.measured_at).getTime() - new Date(b.measured_at).getTime());
  const sys = rows.map((m) => m.value);
  const dia = rows.map((m) => m.value2).filter((v): v is number => v != null);
  if (rows.length === 0 || dia.length === 0) return null;
  const newest = rows[rows.length - 1];
  const mean = (a: number[]) => a.reduce((s, v) => s + v, 0) / a.length;
  // Reduces, not Math.min(...a) — a long raw series would overflow the argument list.
  const min = (a: number[]) => a.reduce((x, v) => Math.min(x, v), Infinity);
  const max = (a: number[]) => a.reduce((x, v) => Math.max(x, v), -Infinity);
  return {
    latestSys: newest.value,
    latestDia: newest.value2 ?? null,
    meanSys: Math.round(mean(sys)),
    meanDia: Math.round(mean(dia)),
    minSys: min(sys),
    maxSys: max(sys),
    minDia: min(dia),
    maxDia: max(dia),
  };
}

/** % of readings below the stage 1 threshold — systolic < 130 AND diastolic < 80, i.e. exactly
 *  bpCategory Normal or Elevated. Only readings holding BOTH values count, in the numerator and
 *  the denominator: a missing diastolic is not "below". Null when no reading has both. */
export function bpBelowStage1Pct(series: Measurement[]): number | null {
  const pairs = series.filter((m) => m.value != null && m.value2 != null);
  if (pairs.length === 0) return null;
  const below = pairs.filter((m) => m.value < 130 && (m.value2 as number) < 80).length;
  return Math.round((below / pairs.length) * 100);
}

/** % of readings below / within / above the chart's two bands, per reading via `bpBandStatus`:
 *  above if EITHER value is above its band (high wins a split), below if either is below, within
 *  when both are inside. Only complete pairs enter the denominator; null without pairs or a
 *  systolic band. ↔ Android/iOS bpRangeDistribution, Python measurement_summary paired counts. */
export function bpRangeDistribution(
  series: Measurement[],
  band: {
    low?: number | null;
    high?: number | null;
    value2Low?: number | null;
    value2High?: number | null;
  },
): { below: number; within: number; above: number } | null {
  // The caller's explicit numbers as a resolved band: a supplied edge is available, an
  // omitted one absent (open) — classified by the one server-policy port.
  const state = (v: number | null | undefined) => (v == null ? "absent" : "available") as "absent" | "available";
  const b: ResolvedBand = {
    unit: null, low: band.low ?? null, high: band.high ?? null, target: null,
    value2_low: band.value2Low ?? null, value2_high: band.value2High ?? null,
    sources: { low: "none", high: "none", target: "none", value2_low: "none", value2_high: "none" },
    states: { low: state(band.low), high: state(band.high), target: "absent", value2_low: state(band.value2Low), value2_high: state(band.value2High) },
    lo_inclusive: band.low != null, hi_inclusive: band.high != null, lo2_inclusive: band.value2Low != null, hi2_inclusive: band.value2High != null,
    label: "No reference",
  };
  if (band.low == null && band.high == null) return null;
  const rows = series.filter((m) => m.value != null && m.value2 != null);
  if (rows.length === 0) return null;
  let below = 0;
  let above = 0;
  let within = 0;
  for (const m of rows) {
    const status = bpBandStatus(m.value, m.value2, b);
    if (status == null) return null;
    if (status === "high") above += 1;
    else if (status === "low") below += 1;
    else within += 1;
  }
  const n = rows.length;
  return {
    below: Math.round((below / n) * 100),
    within: Math.round((within / n) * 100),
    above: Math.round((above / n) * 100),
  };
}

/** The line under a BP range bar naming both bands and the either-value rule. Null unless both
 *  systolic limits are known. */
export function bpRangeCaption(
  low: number | null | undefined,
  high: number | null | undefined,
  low2: number | null | undefined,
  high2: number | null | undefined,
  unit: string | null | undefined,
): string | null {
  if (low == null || high == null) return null;
  const n = formatReadingValue;
  const dia = low2 != null && high2 != null ? ` · diastolic ${n(low2)}–${n(high2)}` : "";
  return `Systolic ${n(low)}–${n(high)}${dia}${unit ? ` ${unit}` : ""}. A reading counts as above or below if either value is.`;
}

/** The age from which the adult BMI and body-shape cut-points apply. TWIN: Android `ui/Analytics.kt` ↔ iOS
 *  `UI/Analytics.swift` `ADULT_BMI_MIN_AGE`. */
export const ADULT_BMI_MIN_AGE = 18;
/** Whether the stored birth date or year makes this person under 18 on `day`, or at their death.
 *  Either one is enough, because an edit can leave the other stale. TWIN: server `is_known_minor`
 *  (`app/services/measurement_summary.py`) ↔ Android `ui/Percentiles.kt` ↔ iOS `UI/Percentiles.swift`. */
export function isKnownMinor(
  m: { birth_date?: string | null; birth_year?: number | null; is_deceased?: boolean; deceased_on?: string | null },
  day: string,
): boolean {
  const on = (m.is_deceased && m.deceased_on) || day;
  return [{ birth_date: m.birth_date }, { birth_year: m.birth_year }].some((born) => {
    const age = ageInYears({ birth_date: null, birth_year: null, ...born }, on);
    return age != null && age.years < ADULT_BMI_MIN_AGE;
  });
}

/** Shown in place of the BMI category for a known child — byte-identical on Android/iOS
 *  (`BMI_CHILD_NOTE`). A child's BMI is read against growth centiles, never adult bands. */
export const BMI_CHILD_NOTE = "Adult BMI bands don't apply under 18 — see Growth for centiles";

/** BMI category on the adult cut-points 18.5/25/30. Null for a KNOWN child (age < 18): a healthy
 *  4-year-old's BMI of 16 is not "Underweight". An unknown age keeps the adult category.
 *  TWIN: Android `ui/Analytics.kt` ↔ iOS `UI/Analytics.swift` `bmiCategory`. */
export function bmiCategory(
  bmi: number,
  ageYears?: number | null,
): { label: string; tone: string } | null {
  if (ageYears != null && ageYears < ADULT_BMI_MIN_AGE) return null;
  if (bmi < 18.5) return { label: "Underweight", tone: "text-ochre" };
  if (bmi < 25) return { label: "Healthy weight", tone: "text-success" };
  if (bmi < 30) return { label: "Overweight", tone: "text-ochre" };
  return { label: "Obese", tone: "text-destructive" };
}

/** Shown once under the body-shape figures of a known child, which carry no category —
 *  byte-identical on Android/iOS (`SHAPE_CHILD_NOTE`). */
export const SHAPE_CHILD_NOTE = "Adult waist and body-shape categories don't apply under 18.";

// Category bands for the BMI-alternative shape indices: adult cut-points, so null for a KNOWN
// child, like `bmiCategory`. Twin: Android `ui/Analytics.kt` ↔ iOS `UI/Analytics.swift`
// whtrCategory/whrCategory/briCategory — keep thresholds in sync.

/** Waist-to-height ratio band — the widely-used "keep your waist under half your
 *  height" guidance (Ashwell). Sex-independent. */
export function whtrCategory(
  whtr: number,
  ageYears?: number | null,
): { label: string; tone: string } | null {
  if (ageYears != null && ageYears < ADULT_BMI_MIN_AGE) return null;
  if (whtr < 0.4) return { label: "Lean", tone: "text-ochre" };
  if (whtr < 0.5) return { label: "Healthy", tone: "text-success" };
  if (whtr < 0.6) return { label: "Increased risk", tone: "text-ochre" };
  return { label: "High risk", tone: "text-destructive" };
}

/** Waist-to-hip ratio band — WHO abdominal-obesity cutoffs (>0.90 men, >0.85 women). */
export function whrCategory(
  whr: number,
  sex: string | null | undefined,
  ageYears?: number | null,
): { label: string; tone: string } | null {
  if (ageYears != null && ageYears < ADULT_BMI_MIN_AGE) return null;
  const cutoff = sex === "female" ? 0.85 : 0.9;
  if (whr < cutoff) return { label: "Healthy", tone: "text-success" };
  if (whr < cutoff + 0.1) return { label: "Abdominal obesity", tone: "text-ochre" };
  return { label: "High risk", tone: "text-destructive" };
}

/** Body Roundness Index band — coarse visceral-adiposity quintiles (Thomas et al.). */
export function briCategory(
  bri: number,
  ageYears?: number | null,
): { label: string; tone: string } | null {
  if (ageYears != null && ageYears < ADULT_BMI_MIN_AGE) return null;
  if (bri < 3.41) return { label: "Very lean", tone: "text-ochre" };
  if (bri < 5.46) return { label: "Healthy", tone: "text-success" };
  if (bri < 6.91) return { label: "Elevated", tone: "text-ochre" };
  return { label: "High", tone: "text-destructive" };
}

/**
 * Pearson correlation over paired values. Returns null with fewer than 3 pairs or a
 * zero-variance side. Twin: Android `ui/Analytics.kt` `pearson` — keep in sync.
 * (These are the correlation primitives the correlation tiles rely on; CLAUDE.md described
 * them aspirationally before this — they now exist.)
 */
export function pearson(xs: number[], ys: number[]): number | null {
  const n = Math.min(xs.length, ys.length);
  if (n < 3) return null;
  const mean = (a: number[]) => a.reduce((s, v) => s + v, 0) / a.length;
  const mx = mean(xs.slice(0, n));
  const my = mean(ys.slice(0, n));
  let num = 0;
  let dx = 0;
  let dy = 0;
  for (let i = 0; i < n; i++) {
    const a = xs[i] - mx;
    const b = ys[i] - my;
    num += a * b;
    dx += a * a;
    dy += b * b;
  }
  if (dx === 0 || dy === 0) return null;
  return num / Math.sqrt(dx * dy);
}

/** Day (YYYY-MM-DD) → value for a series: mean of the day's readings, or the day's
 *  SUM for cumulative tallies. Twin: Android `ui/Analytics.kt` `dailySeriesMap`. */
export function dailySeriesMap(series: Measurement[], cumulative = false): Map<string, number> {
  const checked = series.flatMap(m => measurementForComputation(m) ?? []);
  if (new Set(checked.map(m => m.unit ?? "")).size > 1) return new Map();
  const sums = new Map<string, { total: number; count: number }>();
  const utcDay = (m: Measurement) => m.measured_at.slice(0, 10);
  const usable = checked.filter((m) => m.value != null);
  for (const m of cumulative ? countedInDayTotal(usable, utcDay) : usable) {
    const day = utcDay(m);
    const cur = sums.get(day) ?? { total: 0, count: 0 };
    cur.total += m.value;
    cur.count += 1;
    sums.set(day, cur);
  }
  const out = new Map<string, number>();
  for (const [day, { total, count }] of sums) out.set(day, cumulative ? total : total / count);
  return out;
}

/** Pair two day-keyed maps on their shared days. Twin: Android `alignByDay`. */
export function alignByDay(
  a: Map<string, number>,
  b: Map<string, number>,
): { xs: number[]; ys: number[]; n: number } {
  const xs: number[] = [];
  const ys: number[] = [];
  for (const [day, x] of a) {
    const y = b.get(day);
    if (y !== undefined) {
      xs.push(x);
      ys.push(y);
    }
  }
  return { xs, ys, n: xs.length };
}

/** Plain-language strength for a correlation coefficient. Twin: Android `correlationLabel`. */
export function correlationLabel(r: number): string {
  const a = Math.abs(r);
  if (a >= 0.7) return "strong";
  if (a >= 0.4) return "moderate";
  if (a >= 0.2) return "weak";
  return "very weak";
}

/** Which metrics get a bespoke insight block (others get the generic stats only). */
export function hasBespokeInsight(metric: MetricType): boolean {
  return [
    "blood_pressure",
    "heart_rate",
    "weight",
    "bmi",
    "temperature",
    "oxygen_saturation",
    "respiratory_rate",
    "peak_flow",
    "inr",
  ].includes(metric);
}

/**
 * Time in Therapeutic Range by the Rosendaal method: linear interpolation between
 * consecutive INR results, fraction of interpolated time spent inside [low, high].
 * Segments with more than `maxGapDays` between tests are excluded entirely (the
 * standard clinic convention — interpolating across a huge gap is meaningless).
 * Returns null with fewer than 2 usable points. Twin: Android `ui/Analytics.kt`
 * `rosendaalTTR` — keep in sync.
 */
export function rosendaalTTR(
  series: Measurement[],
  low: number,
  high: number,
  maxGapDays = 56,
): { pct: number; days: number } | null {
  const pts = series
    .filter((m) => m.value != null)
    .map((m) => ({ t: new Date(m.measured_at).getTime(), v: m.value as number }))
    .sort((a, b) => a.t - b.t);
  if (pts.length < 2) return null;
  const maxGap = maxGapDays * 86_400_000;
  let total = 0;
  let inRange = 0;
  for (let i = 1; i < pts.length; i++) {
    const T = pts[i].t - pts[i - 1].t;
    if (T <= 0 || T > maxGap) continue;
    total += T;
    const v1 = pts[i - 1].v;
    const v2 = pts[i].v;
    if (v1 === v2) {
      if (v1 >= low && v1 <= high) inRange += T;
      continue;
    }
    // v(t) is linear, so the in-band time is one interval: clip [t(low), t(high)] to [0, T].
    const tAt = (y: number) => ((y - v1) / (v2 - v1)) * T;
    let a = tAt(low);
    let b = tAt(high);
    if (a > b) [a, b] = [b, a];
    inRange += Math.max(0, Math.min(T, b) - Math.max(0, a));
  }
  if (total <= 0) return null;
  return { pct: Math.round((inRange / total) * 100), days: Math.round(total / 86_400_000) };
}
