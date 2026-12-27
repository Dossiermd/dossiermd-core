/**
 * The offline archive's COMPLETE measurement summary — a port of the server reducer
 * (`app/services/measurement_summary.py` `reduce_measurement_summary`, with
 * `app/services/measurement_policy.py` `measurement_range_code`/`measurement_urgency`).
 *
 * The viewer has no server, so it reduces the archive's own delivered originals here, against
 * the RESOLVED policy the exporter wrote (`resolved_measurement_ranges`). It
 * never resolves a condition or a personal target itself, never reduces drawing points or day
 * buckets, and never presents a partial window as complete: an undelivered shard throws
 * `MeasurementSummaryIncomplete`, an unknown policy/registry `UnsupportedMeasurementPolicy`.
 *
 * Pinned to the server by the golden cases: `tests/fixtures/measurement_summary_reducer_inputs_v1.json`
 * (what the server reducer was GIVEN) ↔ `measurement_summary_contract_v1.json` (what it RETURNED).
 * Arithmetic mirrors CPython: `sum()` over floats is Neumaier-compensated (`pySum`), `int()` truncates.
 */
import {
  classifyComponent, classifyRange, componentBandComplete, componentReferenceReason, SUMMARY_CANONICAL_VERSION,
  SUMMARY_POLICY_VERSION, SUMMARY_SPARSE, SUMMARY_UNAVAILABLE, SUMMARY_UNSUPPORTED,
  type ResolvedRange, type SummaryState,
} from "@/lib/measurementSummary";
import { ageInYears } from "@/lib/age";
import { ADULT_BMI_MIN_AGE } from "@/lib/analytics";
import { countedInDayTotal } from "@/lib/dayTotals";
import { convertMetricValueChecked, metricDefinition, MEASUREMENT_REGISTRY_VERSION } from "@/lib/units";
import type { Measurement, MetricType, SeriesSummary } from "@/lib/types";
import type { ArchivePolicyBand, ArchiveResolvedPolicy, ResolvedMeasurementPolicySnapshot } from "./contract";
import { archiveMeasurement, type ArchiveMeasurementPolicy } from "./measurement";

export class MeasurementSummaryIncomplete extends Error {
  constructor() { super("Measurement summary incomplete"); this.name = "MeasurementSummaryIncomplete"; }
}
export class UnsupportedMeasurementPolicy extends Error {
  constructor() { super("Unsupported measurement policy"); this.name = "UnsupportedMeasurementPolicy"; }
}

/** `TIR_MAX_GAP_SECONDS`: each interval contributes at most 30 minutes. */
export const TIR_MAX_GAP_SECONDS = 1800;

/** One complete reader item projected through measurement_computation; a null value retains an excluded original. */
export interface SummaryReading { id: string; atMs: number; value: number | null; value2: number | null; source?: string | null; source_app?: string | null }
export interface SummarySeriesKey { memberId: string; metric: MetricType; customMetric: string | null; unit: string | null }
/** A half-open window; a null edge is open (a whole-archive report). */
export interface SummaryWindow { startMs: number | null; endExclusiveMs: number | null; tz: string; assumedUtc?: boolean }

type Band = ArchivePolicyBand;
type BandStat = Band & { count: number; seconds: number };
type Json = Record<string, unknown>;

// --- CPython-faithful arithmetic -------------------------------------------------------

/**
 * CPython ≥3.12 `sum()` over floats: Neumaier compensation, added once at the end.
 * Python's `min(gap, TIR_MAX_GAP_SECONDS)` yields the INT 1800 for a capped gap, so the server
 * sums a mix of ints and floats; CPython's float path converts each int to a double and applies
 * the same compensated step, so treating every term as a number here gives the same result.
 */
export function pySum(values: readonly number[]): number {
  let total = 0;
  let c = 0;
  for (const x of values) {
    const t = total + x;
    c += Math.abs(total) >= Math.abs(x) ? (total - t) + x : (x - t) + total;
    total = t;
  }
  return c !== 0 && Number.isFinite(c) ? total + c : total;
}

function quantile(sorted: readonly number[], q: number): number | null {
  if (!sorted.length) return null;
  if (sorted.length === 1) return sorted[0];
  const pos = q * (sorted.length - 1);
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  if (lo === hi) return sorted[Math.trunc(pos)];
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

function spread(values: readonly number[]): { mean: number | null; sd: number | null; sd_population: number | null } {
  const n = values.length;
  if (!n) return { mean: null, sd: null, sd_population: null };
  const mean = pySum(values) / n;
  if (n < 2) return { mean, sd: null, sd_population: 0 };
  const m2 = pySum(values.map((v) => (v - mean) ** 2));
  return { mean, sd: Math.sqrt(m2 / (n - 1)), sd_population: Math.sqrt(m2 / n) };
}

function histogram(values: readonly number[], bins: number): { lo: number; hi: number; count: number }[] {
  if (!values.length || bins < 1) return [];
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  if (hi === lo) return [{ lo, hi, count: values.length }];
  const width = (hi - lo) / bins;
  const counts = new Array<number>(bins).fill(0);
  for (const v of values) counts[Math.min(Math.trunc((v - lo) / width), bins - 1)] += 1;
  return counts.map((count, i) => ({ lo: lo + i * width, hi: lo + (i + 1) * width, count }));
}

function descriptive(values: readonly number[]) {
  const ordered = [...values].sort((a, b) => a - b);
  return {
    ...spread(values),
    min: values.length ? Math.min(...values) : null,
    max: values.length ? Math.max(...values) : null,
    first: values.length ? values[0] : null,
    last: values.length ? values[values.length - 1] : null,
    median: quantile(ordered, 0.5),
    p25: quantile(ordered, 0.25),
    p75: quantile(ordered, 0.75),
  };
}

// --- the person's own clock ----------------------------------------------------------------

/** A fixed-locale parts formatter for bucketing in `tz` — arithmetic only, never display. */
function partsFormatter(tz: string) {
  return new Intl.DateTimeFormat("en-US", {
    timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    weekday: "short", hourCycle: "h23", calendar: "gregory", numberingSystem: "latn",
  });
}

const formatters = new Map<string, ReturnType<typeof partsFormatter>>();
const WEEKDAYS: Record<string, number> = { Mon: 0, Tue: 1, Wed: 2, Thu: 3, Fri: 4, Sat: 5, Sun: 6 };

/** Wall-clock parts of an instant in `tz` (Python `astimezone(tz)`; weekday Monday = 0). */
export function zonedParts(ms: number, tz: string): { date: string; hour: number; minute: number; weekday: number } {
  let f = formatters.get(tz);
  if (!f) {
    f = partsFormatter(tz);
    formatters.set(tz, f);
  }
  const p = Object.fromEntries(f.formatToParts(ms).map((x) => [x.type, x.value]));
  return { date: `${p.year}-${p.month}-${p.day}`, hour: Number(p.hour) % 24, minute: Number(p.minute), weekday: WEEKDAYS[p.weekday] };
}

/** Pydantic's UTC rendering: whole seconds without a fraction. */
function iso(ms: number | null): string | null {
  if (ms === null) return null;
  return new Date(ms).toISOString().replace(".000Z", "Z");
}

// --- bands -------------------------------------------------------------------------------

export function bandIndex(value: number, bands: readonly Band[]): number {
  for (let i = 0; i < bands.length; i += 1) {
    const b = bands[i];
    const aboveLow = b.lo == null || value > b.lo || (!!b.lo_inclusive && value === b.lo);
    const belowHigh = b.hi == null || value < b.hi || (!!b.hi_inclusive && value === b.hi);
    if (aboveLow && belowHigh) return i;
  }
  throw new Error("value outside band partition");
}

function bandOut(b: Band): Band {
  return { key: b.key, unit: b.unit, lo: b.lo ?? null, hi: b.hi ?? null, lo_inclusive: !!b.lo_inclusive, hi_inclusive: !!b.hi_inclusive };
}

export function integrateBands(points: readonly [number, number][], bands: readonly Band[]): BandStat[] {
  const counts = new Array<number>(bands.length).fill(0);
  const seconds = new Array<number>(bands.length).fill(0);
  for (const [, v] of points) counts[bandIndex(v, bands)] += 1;
  const ordered = [...points].sort((a, b) => a[0] - b[0]);
  for (let i = 0; i + 1 < ordered.length; i += 1) {
    const [t0, v0] = ordered[i];
    const [t1, v1] = ordered[i + 1];
    const gap = Math.min((t1 - t0) / 1000, TIR_MAX_GAP_SECONDS);
    if (gap <= 0) continue;
    if (v0 === v1) { seconds[bandIndex(v0, bands)] += gap; continue; }
    const low = Math.min(v0, v1);
    const high = Math.max(v0, v1);
    bands.forEach((b, j) => {
      const overlap = Math.min(b.hi ?? Infinity, high) - Math.max(b.lo ?? -Infinity, low);
      if (overlap > 0) seconds[j] += overlap / (high - low) * gap;
    });
  }
  return bands.map((b, i) => ({ ...bandOut(b), count: counts[i], seconds: seconds[i] }));
}

function targetBands(range: ResolvedRange): Band[] {
  // A "within" band needs both of the person's own edges: one edge alone is no band.
  if (!componentBandComplete(range, "value")) return [];
  const low = range.low ?? null;
  const high = range.high ?? null;
  const unit = range.unit ?? "";
  const bands: Band[] = [];
  if (low !== null) bands.push({ key: "below", unit, lo: null, hi: low, lo_inclusive: false, hi_inclusive: false });
  bands.push({ key: "within", unit, lo: low, hi: high, lo_inclusive: low !== null, hi_inclusive: high !== null });
  if (high !== null) bands.push({ key: "above", unit, lo: high, hi: null, lo_inclusive: false, hi_inclusive: false });
  return bands;
}

function agpProfile(points: readonly [number, number][], slots: number, tz: string): Json[] {
  if (slots < 1) return [];
  const width = 1440 / slots;
  const buckets = new Map<number, number[]>();
  const days = new Map<number, Set<string>>();
  for (const [t, v] of points) {
    const local = zonedParts(t, tz);
    const slot = Math.min(slots - 1, Math.trunc((local.hour * 60 + local.minute) / width));
    const list = buckets.get(slot) ?? [];
    list.push(v);
    buckets.set(slot, list);
    days.set(slot, (days.get(slot) ?? new Set<string>()).add(local.date));
  }
  return [...buckets.keys()].sort((a, b) => a - b).map((slot) => {
    const vals = [...buckets.get(slot)!].sort((a, b) => a - b);
    return {
      slot, from_minute: Math.trunc(slot * width), to_minute: Math.trunc((slot + 1) * width), n: vals.length,
      days_observed: days.get(slot)!.size,
      p5: quantile(vals, 0.05), p25: quantile(vals, 0.25), p50: quantile(vals, 0.5), p75: quantile(vals, 0.75), p95: quantile(vals, 0.95),
    };
  });
}

function timeBreakdown(points: readonly [number, number][], tz: string): [Json[], Json[]] {
  const byHour = new Map<number, number[]>();
  const byWeekday = new Map<number, number[]>();
  for (const [t, v] of points) {
    const local = zonedParts(t, tz);
    byHour.set(local.hour, [...(byHour.get(local.hour) ?? []), v]);
    byWeekday.set(local.weekday, [...(byWeekday.get(local.weekday) ?? []), v]);
  }
  const rows = (m: Map<number, number[]>, key: string) => [...m.keys()].sort((a, b) => a - b)
    .map((k) => ({ [key]: k, n: m.get(k)!.length, mean: pySum(m.get(k)!) / m.get(k)!.length }));
  return [rows(byHour, "hour"), rows(byWeekday, "weekday")];
}

type Counts = { below: number; within: number; above: number; denominator: number; basis: string };

function rangeCounts(categories: readonly (string | null)[], basis: string): Counts | null {
  if (!categories.length || categories.some((c) => c === null)) return null;
  const count = (c: string) => categories.filter((x) => x === c).length;
  return { below: count("low"), within: count("normal"), above: count("high"), denominator: categories.length, basis };
}

function rangePercentages(counts: Counts | null, minimum: number, bands?: BandStat[] | null): Json | null {
  if (counts === null || counts.denominator < minimum) return null;
  const seconds = bands?.length ? pySum(bands.map((b) => b.seconds)) : 0;
  if (seconds > 0 && bands?.length) {
    const byKey = new Map(bands.map((b) => [b.key, b.seconds]));
    return {
      below: 100 * (byKey.get("below") ?? 0) / seconds, within: 100 * (byKey.get("within") ?? 0) / seconds,
      above: 100 * (byKey.get("above") ?? 0) / seconds, denominator: seconds, denominator_unit: "seconds",
    };
  }
  return {
    below: 100 * counts.below / counts.denominator, within: 100 * counts.within / counts.denominator,
    above: 100 * counts.above / counts.denominator, denominator: counts.denominator,
    denominator_unit: counts.basis === "daily_total" ? "account_days" : "readings",
  };
}

function trendOf(values: readonly number[], basis: string, minimum: number): { delta: number; older_count: number; newer_count: number; basis: string } | null {
  if (values.length < minimum) return null;
  const split = Math.trunc(values.length / 2);
  const older = values.slice(0, split);
  const newer = values.slice(split);
  return { delta: pySum(newer) / newer.length - pySum(older) / older.length, older_count: older.length, newer_count: newer.length, basis };
}

function canonicalUnitOf(metric: string): string | null {
  return metricDefinition(metric)?.canonical_unit ?? null;
}

function convert(metric: string, value: number, from: string | null, to: string | null): number | null {
  const r = convertMetricValueChecked(metric, value, from, to);
  return r.status === "ok" ? r.value : null;
}

function pointsInUnit(points: readonly [number, number][], metric: string, unit: string, definitions: readonly Band[]): [number, number][] {
  // Undo round-trip error only for an EXACT canonical representation of a supplied edge.
  const canonical = canonicalUnitOf(metric);
  const roundTrips = new Map<number, number>();
  for (const band of definitions) for (const edge of [band.lo, band.hi]) {
    if (edge == null) continue;
    const back = convert(metric, edge, unit, canonical);
    if (back !== null) roundTrips.set(back, edge);
  }
  return points.map(([at, value]) => {
    const native = convert(metric, value, canonical, unit);
    if (native === null) throw new Error("measurement threshold unit invalid");
    return [at, roundTrips.has(value) ? roundTrips.get(value)! : native];
  });
}

/** Whether the stored birth date or year makes this person under 18 on `day`, or at their death.
 *  Either one is enough, because an edit can leave the other stale. TWIN: `is_known_minor` in
 *  `app/services/measurement_summary.py`. */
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

/** `measurement_range_code`: reading/mean assertions; BP stages have fixed canonical edges, and are
 *  adults' cut-points: a minor's blood pressure is judged only against their own range. */
export function measurementRangeCode(
  metric: string, value: number, value2: number | null, range: ResolvedRange, minor = false,
): string | null {
  const bp = metric === "blood_pressure";
  if (bp && !minor) {
    if (value >= 140 || (value2 !== null && value2 >= 90)) return "stage_2_range";
    if (value >= 130 || (value2 !== null && value2 >= 80)) return "stage_1_range";
    if (value2 === null) return null;
    if (value >= 120 && value2 < 80) return "elevated_range";
    return "normal_range";
  }
  const result = classifyRange(value, value2, range, bp || undefined);
  return result !== null ? `${result}_range` : null;
}

/** `measurement_urgency`: fixed canonical triggers on the newest included reading. */
function urgencyOf(metric: string, latest: { id: string; measured_at: string | null; value: number; value2: number | null }): Json | null {
  let trigger: string | null = null;
  if (metric === "blood_glucose" && latest.value < 3.0) trigger = "glucose_very_low";
  else if (metric === "blood_pressure" && (latest.value >= 180 || (latest.value2 !== null && latest.value2 >= 120))) trigger = "bp_very_high";
  return trigger ? {
    guidance_key: "urgent_result", guidance_version: 1, trigger, basis: "latest_reading",
    observation_id: latest.id, observed_at: latest.measured_at, value: latest.value, value2: latest.value2,
  } : null;
}

// --- the reducer -------------------------------------------------------------------------

export interface ReduceOptions {
  key: SummarySeriesKey;
  policy: ArchiveResolvedPolicy;
  window: SummaryWindow;
  generatedAt: string;
  complete: boolean;
  histBins?: number;
  agpSlots?: number;
  /** Withholds the adult blood-pressure stages and the below-130/80 share. */
  minor?: boolean;
}

/** `reduce_measurement_summary`, field for field. Throws on partial input or an unknown policy. */
export function reduceSummaryReadings(readings: readonly SummaryReading[], options: ReduceOptions): SeriesSummary {
  const { key, policy, window } = options;
  const histBins = options.histBins ?? 12;
  const agpSlots = options.agpSlots ?? 0;
  if (!options.complete) throw new MeasurementSummaryIncomplete();
  if (policy.policy_version !== SUMMARY_POLICY_VERSION || policy.canonical_version !== MEASUREMENT_REGISTRY_VERSION)
    throw new UnsupportedMeasurementPolicy();
  const range = policy.resolved_range as unknown as ResolvedRange;
  if (!sameSeriesUnit(key.metric, key.unit, range.unit) || (key.metric !== "other" && key.unit !== canonicalUnitOf(key.metric)))
    throw new Error("summary policy unit mismatch");
  const zone = window.tz;
  const originals = readings
    .filter((r) => (window.startMs === null || r.atMs >= window.startMs) && (window.endExclusiveMs === null || r.atMs < window.endExclusiveMs))
    .sort((a, b) => a.atMs - b.atMs || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  const included = originals.filter((r) => r.value !== null);
  const points: [number, number][] = included.map((r) => [r.atMs, r.value as number]);
  const values = points.map(([, v]) => v);
  const secondary: [number, number][] = included.filter((r) => r.value2 !== null).map((r) => [r.atMs, r.value2 as number]);
  const pairs = included.filter((r) => r.value2 !== null);
  const minimum = policy.sparse_readings;
  const suppressed: Json[] = policy.suppressed.map((s) => ({ feature: s.feature, reason: s.reason, component: s.component ?? null, message: s.message ?? null }));
  const suppress = (feature: string, reason: string, component = "value", message: string | null = null) => {
    const item = { feature, reason, component, message };
    if (!suppressed.some((s) => JSON.stringify(s) === JSON.stringify(item))) suppressed.push(item);
  };

  let daily: Json | null = null;
  let analyticsValues = values;
  if (policy.cumulative && values.length) {
    const dates = new Map<string, number>();
    const dayOf = (r: SummaryReading) => zonedParts(r.atMs, zone).date;
    // Chosen from every reading given, so a window that cuts a day short still sees its source.
    const counted = new Set(countedInDayTotal(readings.filter((r) => r.value !== null), dayOf));
    for (const r of included) if (counted.has(r)) dates.set(dayOf(r), (dates.get(dayOf(r)) ?? 0) + r.value!);
    const days = [...dates.keys()].sort();
    const dailyValues = days.map((d) => dates.get(d)!);
    const weekdays = new Map<number, number[]>();
    for (const [day, value] of dates) {
      const weekday = (new Date(`${day}T12:00:00Z`).getUTCDay() + 6) % 7;
      weekdays.set(weekday, [...(weekdays.get(weekday) ?? []), value]);
    }
    daily = {
      basis: "daily_total", days_logged: dates.size, total: pySum(dailyValues),
      // Hours that hold only readings another source replaces add up to nothing.
      ...descriptive(dailyValues.length ? dailyValues : [0]),
      histogram: dates.size >= minimum ? histogram(dailyValues, histBins) : [],
      by_weekday: dates.size >= minimum
        ? [...weekdays.keys()].sort((a, b) => a - b).map((w) => ({ weekday: w, n: weekdays.get(w)!.length, mean: pySum(weekdays.get(w)!) / weekdays.get(w)!.length }))
        : [],
    };
    analyticsValues = dailyValues;
  }
  const analyticsCount = analyticsValues.length;
  const tier = analyticsCount < 2 ? "hidden" : analyticsCount < minimum ? "sparse" : "full";
  for (const [component, count] of [["value", analyticsCount], ["value2", secondary.length], ["paired", pairs.length]] as const) {
    if (component !== "value" && key.metric !== "blood_pressure") continue;
    if (count < minimum) {
      const sparseReason = count ? "sparse_readings" : component === "paired" && values.length ? "missing_pair" : "no_eligible_values";
      for (const feature of ["range_shares", "distributions", "patterns", "trend"]) suppress(feature, sparseReason, component, count ? SUMMARY_SPARSE : null);
      if (component === "value") suppress("estimates", sparseReason, component, count ? SUMMARY_SPARSE : null);
    }
    let reason = componentReferenceReason(range, component === "value" ? "value" : "value2");
    if (component === "paired") {
      const primaryReason = componentReferenceReason(range, "value");
      reason = primaryReason === "reference_unavailable" || reason === "reference_unavailable" ? "reference_unavailable" : primaryReason ?? reason;
    }
    if (reason) for (const feature of ["range_shares", "distributions", "verdicts"]) suppress(feature, reason, component);
    // One personal edge only: the outside direction may still be reported, but a share "within"
    // needs both edges.
    else if (!(component === "paired" ? (["value", "value2"] as const) : [component]).every((f) => componentBandComplete(range, f)))
      suppress("range_shares", "no_reference", component);
  }

  // Counts/shares need a COMPLETE personal band: with one edge a series wholly outside it would
  // otherwise read "0% within / 100% above", a share the person never defined.
  const primaryCounts = componentBandComplete(range, "value")
    ? rangeCounts(analyticsValues.map((v) => classifyComponent(v, range, "value")), policy.cumulative ? "daily_total" : "per_reading") : null;
  const definitions = targetBands(range);
  const glucose = key.metric === "blood_glucose";
  let targetBandStats: BandStat[] = [];
  if (definitions.length && analyticsValues.length) {
    if (glucose) targetBandStats = integrateBands(points, definitions);
    else {
      const indices = analyticsValues.map((v) => bandIndex(v, definitions));
      targetBandStats = definitions.map((b, i) => ({ ...bandOut(b), count: indices.filter((x) => x === i).length, seconds: 0 }));
    }
  }
  const covered = glucose
    ? pySum(points.slice(1).flatMap((b, i) => (b[0] > points[i][0] ? [Math.min((b[0] - points[i][0]) / 1000, TIR_MAX_GAP_SECONDS)] : [])))
    : 0;
  const primaryPercentages = rangePercentages(primaryCounts, minimum, glucose ? targetBandStats : null);
  let method = primaryCounts === null ? "unavailable" : policy.cumulative ? "per_account_day"
    : glucose && covered > 0 ? "time_weighted_linear_gap_capped_30m" : "per_reading";

  let paired: Json | null = null;
  if (secondary.length) {
    const secondaryValues = secondary.map(([, v]) => v);
    const [hours, weekdays] = secondary.length >= minimum ? timeBreakdown(secondary, zone) : [[], []];
    const secondaryCounts = componentBandComplete(range, "value2")
      ? rangeCounts(secondaryValues.map((v) => classifyComponent(v, range, "value2")), "per_reading") : null;
    paired = {
      n: secondary.length, ...descriptive(secondaryValues),
      histogram: secondary.length >= minimum ? histogram(secondaryValues, histBins) : [],
      by_hour: hours, by_weekday: weekdays, counts: secondaryCounts,
      percentages: rangePercentages(secondaryCounts, minimum),
      range_method: secondaryCounts ? "per_reading" : "unavailable",
      trend: trendOf(secondaryValues, "per_reading", minimum),
    };
  }
  let counts = primaryCounts;
  let percentages = primaryPercentages;
  let bpBelow: Json | null = null;
  if (key.metric === "blood_pressure") {
    counts = componentBandComplete(range, "value") && componentBandComplete(range, "value2")
      ? rangeCounts(pairs.map((r) => classifyRange(r.value as number, r.value2, range, true)), "paired_reading") : null;
    percentages = rangePercentages(counts, minimum);
    method = counts ? "per_reading" : "unavailable";
    if (!options.minor) {
      const numerator = pairs.filter((r) => (r.value as number) < 130 && (r.value2 as number) < 80).length;
      bpBelow = { numerator, denominator: pairs.length, percentage: pairs.length >= minimum ? 100 * numerator / pairs.length : null };
    }
  }
  const consensus: Record<string, Json> = {};
  if (glucose && values.length >= minimum) {
    for (const [unit, defs] of Object.entries(policy.consensus_bands)) {
      const bands = integrateBands(pointsInUnit(points, key.metric, unit, defs), defs);
      const seconds = pySum(bands.map((b) => b.seconds));
      const denominator = seconds > 0 ? seconds : values.length;
      consensus[unit] = {
        label: "Consensus bands", unit, bands, covered_seconds: seconds, denominator,
        denominator_unit: seconds > 0 ? "seconds" : "readings",
        range_method: seconds > 0 ? "time_weighted_linear_gap_capped_30m" : "per_reading",
        percentages: bands.map((b) => 100 * (seconds > 0 ? b.seconds : b.count) / denominator),
      };
    }
  }
  const bands = analyticsCount >= minimum ? targetBandStats : [];
  const spreadAll = spread(values);
  let estimates: Json | null = null;
  if (glucose && values.length >= minimum) {
    const mean = spreadAll.mean as number;
    const mgdl = convert(key.metric, mean, key.unit, "mg/dL");
    estimates = {
      gmi_percent: mgdl === null ? null : 3.31 + 0.02392 * mgdl,
      cv_population_percent: mean > 0 ? 100 * (spreadAll.sd_population as number) / mean : null,
      observed_days: new Set(points.map(([at]) => zonedParts(at, zone).date)).size,
      coverage_note: "Estimate from logged readings",
    };
  }
  const trend = trendOf(analyticsValues, policy.cumulative ? "daily_total" : "per_reading", minimum);
  const newest = originals.length ? originals[originals.length - 1] : null;
  const latest = newest && newest.value !== null
    ? { id: newest.id, measured_at: iso(newest.atMs), value: newest.value, value2: newest.value2 }
    : null;
  if (newest && latest === null) suppress("latest", "latest_unit_needs_review");
  const urgency = latest ? urgencyOf(key.metric, latest) : null;
  const verdicts: Json[] = [];
  const verdict = (code: string, basis: string, value: number | null = null, value2: number | null = null,
    observation: typeof latest = null, rangeMethod = "per_reading") => {
    verdicts.push({
      code,
      severity: observation && urgency ? "urgent" : ["normal_range", "range_share", "increasing", "decreasing", "stable"].includes(code) ? "info" : "warning",
      basis, value, value2, window_start: iso(window.startMs), window_end_exclusive: iso(window.endExclusiveMs),
      method: rangeMethod, observation_id: observation ? observation.id : null, observed_at: observation ? observation.measured_at : null,
    });
  };
  // Cumulative targets describe a logged day's total, never the newest increment.
  if (latest && !policy.cumulative) {
    const code = measurementRangeCode(key.metric, latest.value, latest.value2, range, options.minor);
    if (code) verdict(code, "latest_reading", latest.value, latest.value2, latest);
  }
  if (analyticsCount >= minimum) {
    const mean = pySum(analyticsValues) / analyticsCount;
    const value2Mean = paired ? (paired.mean as number) : null;
    const code = key.metric !== "blood_pressure" || (paired && (paired.n as number) >= minimum)
      ? measurementRangeCode(key.metric, mean, value2Mean, range, options.minor) : null;
    if (code) verdict(code, "window_mean", mean, value2Mean, null, policy.cumulative ? "per_account_day" : "per_reading");
    if (percentages) verdict("range_share", "window_range_share", null, null, null, method);
    if (trend && code)
      verdict(trend.delta > 0 ? "increasing" : trend.delta < 0 ? "decreasing" : "stable", "window_trend", trend.delta, null, null,
        policy.cumulative ? "per_account_day" : "per_reading");
  }
  const [hours, weekdays] = values.length >= minimum ? timeBreakdown(points, zone) : [[], []];
  return {
    member_id: key.memberId, metric_type: key.metric, custom_metric: key.customMetric, unit: key.unit,
    mixed_units: false, policy_version: policy.policy_version, canonical_version: policy.canonical_version,
    window_start: iso(window.startMs), window_end_exclusive: iso(window.endExclusiveMs), tz: zone,
    assumed_utc: window.assumedUtc ?? false, generated_at: options.generatedAt, complete: true,
    n: values.length, n_total: originals.length, excluded_unconvertible: originals.length - values.length,
    unavailable_reason: values.length ? null : "no_convertible_values",
    start: included.length ? iso(included[0].atMs) : null, end: included.length ? iso(included[included.length - 1].atMs) : null,
    ...descriptive(values),
    histogram: values.length >= minimum ? histogram(values, histBins) : [],
    by_hour: hours, by_weekday: weekdays, bands,
    profile: values.length >= minimum && !policy.cumulative ? agpProfile(points, agpSlots, zone) : [],
    // Pure pass-through (server parity): an archive never carries a suggestion, so this is null there.
    value2: paired, resolved_range: range, suggested_range: policy.suggested_range ?? null, prompts: policy.prompts, suppressed,
    analytics_count: analyticsCount, analytics_tier: tier, range_method: method, covered_seconds: covered,
    counts, percentages, primary_counts: primaryCounts, primary_percentages: primaryPercentages,
    consensus_distributions: consensus, glucose_estimates: estimates, trend, daily_totals: daily,
    bp_below_stage1: bpBelow, latest, latest_observation_excluded: !!(newest && latest === null), urgency, verdicts,
    histogram_basis: "per_reading", patterns_basis: "per_reading",
  } as unknown as SeriesSummary;
}

// --- archive adapters --------------------------------------------------------------------

/** The archive scope a summary is reduced for (half-open window, exact series). */
export interface ArchiveSummaryScope {
  key: SummarySeriesKey;
  window: SummaryWindow;
  histBins?: number;
  agpSlots?: number;
}

/** True when `m` belongs to exactly this series (a custom series by its trimmed unit). */
export function inSeries(m: Pick<Measurement, "member_id" | "metric_type" | "custom_metric" | "unit">, key: SummarySeriesKey): boolean {
  return m.member_id === key.memberId && m.metric_type === key.metric && (m.custom_metric ?? null) === key.customMetric &&
    (key.metric !== "other" || (m.unit ?? "").trim() === (key.unit ?? ""));
}

/**
 * Reduce the archive's delivered ORIGINAL rows for one scope. Every row of the series inside
 * the window must already be delivered (`complete`); rows excluded by retain their identity
 * as null values. Never feed drawing points, buckets or a thinned list.
 */
export function reduceMeasurementSummary(
  rows: readonly Measurement[],
  options: { scope: ArchiveSummaryScope; policy: ArchiveResolvedPolicy; generatedAt: string; complete: boolean; archive: ArchiveMeasurementPolicy;
    /** `isKnownMinor` of the series' person. */ minor: boolean },
): SeriesSummary {
  if (!options.complete) throw new MeasurementSummaryIncomplete();
  if (options.archive.status === "unsupported") throw new UnsupportedMeasurementPolicy();
  const readings = rows.filter((m) => inSeries(m, options.scope.key)).map((m) => {
    const checked = archiveMeasurement(m, options.archive);
    return { id: m.id, atMs: Date.parse(m.measured_at), value: checked ? checked.value : null, value2: checked ? checked.value2 ?? null : null, source: m.source, source_app: m.source_app };
  });
  return reduceSummaryReadings(readings, {
    key: options.scope.key, policy: options.policy, window: options.scope.window, generatedAt: options.generatedAt,
    complete: true, histBins: options.scope.histBins, agpSlots: options.scope.agpSlots, minor: options.minor,
  });
}

/** The same reduction as a presentation state: incomplete → unavailable, unknown policy → unsupported. */
export function archiveSummaryState(reduce: () => SeriesSummary): SummaryState {
  try {
    return { status: "ready", summary: reduce() };
  } catch (error) {
    if (error instanceof UnsupportedMeasurementPolicy) return { status: "unsupported", message: SUMMARY_UNSUPPORTED };
    return { status: "unavailable", message: SUMMARY_UNAVAILABLE };
  }
}

// --- the exported policy snapshot --------------------------------------------------------

export type ArchivePolicies =
  | { status: "ready"; app: ResolvedMeasurementPolicySnapshot[]; report: ResolvedMeasurementPolicySnapshot[] }
  | { status: "absent" | "unsupported" };

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

/**
 * The archive's resolved policies, or why there are none. An archive written
 * before them is `absent` (its labels and bands stay unavailable — the viewer never rebuilds a
 * condition policy); a future version is `unsupported`, never interpreted.
 */
export function archivePolicies(boot: { manifest?: { measurement_policy_version?: number; resolved_measurement_ranges?: unknown }; measurement_policy_version?: number; resolved_measurement_ranges?: unknown } | null): ArchivePolicies {
  const version = boot?.measurement_policy_version ?? boot?.manifest?.measurement_policy_version;
  const raw = boot?.resolved_measurement_ranges ?? boot?.manifest?.resolved_measurement_ranges;
  if (version === undefined && raw === undefined) return { status: "absent" };
  if (version !== 1 || !isObject(raw) || raw.policy_version !== SUMMARY_POLICY_VERSION || !Array.isArray(raw.app) || !Array.isArray(raw.report))
    return { status: "unsupported" };
  const valid = (s: unknown): s is ResolvedMeasurementPolicySnapshot =>
    isObject(s) && typeof s.member_id === "string" && typeof s.metric_type === "string" && isObject(s.policy) && isObject(s.policy.resolved_range);
  return { status: "ready", app: raw.app.filter(valid), report: raw.report.filter(valid) };
}

/** One series' policy in a scope; null when the archive carries none for it. */
export function policyFor(snapshots: readonly ResolvedMeasurementPolicySnapshot[], key: SummarySeriesKey): ArchiveResolvedPolicy | null {
  return snapshots.find((s) => s.member_id === key.memberId && s.metric_type === key.metric &&
    (s.custom_metric ?? null) === key.customMetric && sameSeriesUnit(key.metric, s.unit, key.unit))?.policy ?? null;
}

/** A known series' unit is exact (canonical); a custom series' unit compares trimmed, no unit as "". */
function sameSeriesUnit(metric: string, a: string | null | undefined, b: string | null | undefined): boolean {
  return metric === "other" ? (a ?? "").trim() === (b ?? "").trim() : (a ?? null) === (b ?? null);
}

/** The series key of an archive row (known metrics by canonical unit, custom by trimmed unit). */
export function seriesKeyOf(m: Pick<Measurement, "member_id" | "metric_type" | "custom_metric" | "unit">): SummarySeriesKey {
  return {
    memberId: m.member_id, metric: m.metric_type, customMetric: m.custom_metric ?? null,
    unit: m.metric_type === "other" ? (m.unit ?? "").trim() : canonicalUnitOf(m.metric_type),
  };
}

export { SUMMARY_CANONICAL_VERSION };
