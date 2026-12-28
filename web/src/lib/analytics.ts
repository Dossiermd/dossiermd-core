import { measurementForComputation } from "./units";
// Shared measurement analytics — generic statistics for any series, cumulative-aware.
// Twin: Android `ui/Analytics.kt` (keep the stat definitions in sync).
import { ageInYears } from "@/lib/age";
import { countedInDayTotal } from "@/lib/dayTotals";
import { SPARSE_READINGS } from "@/lib/rollup";
import { formatReadingValue } from "@/lib/schedule";
import type { Measurement } from "@/lib/types";
import { effectiveTimeZone, isoDateInZone } from "@/lib/utils";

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

/**
 * Outlier-robust display: one typo (260 kg among 82s) must not dominate the chart's
 * axis or the plain-language average. A reading is EXTREME when it lies beyond Tukey's
 * "far out" fences — more than EXTREME_IQR_K spreads outside the box — where the spread is the
 * IQR floored at EXTREME_SPREAD_FLOOR of |median|, so a series that barely moves (82, 82, 82, …)
 * doesn't flag 82.1. Strict inequalities: a reading ON a fence is ordinary.
 *
 * TWIN: Android `ui/Analytics.kt` / iOS `UI/Analytics.swift` (`extremeIqrK`/`extremeSpreadFloor`,
 * `fencesFromQuartiles`, `extremeReadings`, `offAxisCaption`) — keep the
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

/** Blood-pressure category from a systolic/diastolic pair (ACC/AHA-style). */
export function bpCategory(sys: number, dia: number): { label: string; tone: string } {
  if (sys >= 180 || dia >= 120) return { label: "Hypertensive crisis", tone: "text-destructive" };
  if (sys >= 140 || dia >= 90) return { label: "Stage 2 hypertension", tone: "text-destructive" };
  if (sys >= 130 || dia >= 80) return { label: "Stage 1 hypertension", tone: "text-ochre" };
  if (sys >= 120) return { label: "Elevated", tone: "text-ochre" };
  return { label: "Normal", tone: "text-success" };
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

/** BMI category on the adult cut-points 18.5/25/30. Null for a KNOWN child (`isKnownMinor`): a healthy
 *  4-year-old's BMI of 16 is not "Underweight". An unknown age keeps the adult category.
 *  TWIN: Android `ui/Analytics.kt` ↔ iOS `UI/Analytics.swift` `bmiCategory`. */
export function bmiCategory(
  bmi: number,
  minor = false,
): { label: string; tone: string } | null {
  if (minor) return null;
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
  minor = false,
): { label: string; tone: string } | null {
  if (minor) return null;
  if (whtr < 0.4) return { label: "Lean", tone: "text-ochre" };
  if (whtr < 0.5) return { label: "Healthy", tone: "text-success" };
  if (whtr < 0.6) return { label: "Increased risk", tone: "text-ochre" };
  return { label: "High risk", tone: "text-destructive" };
}

/** Waist-to-hip ratio band — WHO abdominal-obesity cutoffs (>0.90 men, >0.85 women). */
export function whrCategory(
  whr: number,
  sex: string | null | undefined,
  minor = false,
): { label: string; tone: string } | null {
  if (minor) return null;
  const cutoff = sex === "female" ? 0.85 : 0.9;
  if (whr < cutoff) return { label: "Healthy", tone: "text-success" };
  if (whr < cutoff + 0.1) return { label: "Abdominal obesity", tone: "text-ochre" };
  return { label: "High risk", tone: "text-destructive" };
}

/** Body Roundness Index band — coarse visceral-adiposity quintiles (Thomas et al.). */
export function briCategory(
  bri: number,
  minor = false,
): { label: string; tone: string } | null {
  if (minor) return null;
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

/** Day (YYYY-MM-DD, in the account's zone like `episodeDay`) → value for a series: mean of the
 *  day's readings, or the day's SUM for cumulative tallies. Twin: Android `ui/Analytics.kt` ↔ iOS
 *  `UI/Analytics.swift` `dailySeriesMap`. */
export function dailySeriesMap(series: Measurement[], cumulative = false, tz = effectiveTimeZone()): Map<string, number> {
  const checked = series.flatMap(m => measurementForComputation(m) ?? []);
  if (new Set(checked.map(m => m.unit ?? "")).size > 1) return new Map();
  const sums = new Map<string, { total: number; count: number }>();
  // Worked out once per reading: a glucose sensor alone has 26,000 in 90 days.
  const days = new Map(checked.map((m) => [m, isoDateInZone(m.measured_at, tz) ?? ""]));
  const dayOf = (m: Measurement) => days.get(m)!;
  const usable = checked.filter((m) => m.value != null && dayOf(m) !== "");
  for (const m of cumulative ? countedInDayTotal(usable, dayOf) : usable) {
    const day = dayOf(m);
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
