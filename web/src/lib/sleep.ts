import { measurementForComputation } from "./units";
import { measurementSourceLabel } from "@/lib/schedule";
import type { Measurement, SleepEntry } from "@/lib/types";
import { civilNoonIso, today as todayIso, zonedHhmm } from "@/lib/utils";

// Shared sleep analytics — used by both the Sleep page and the person-page Sleep
// card so the math lives in exactly one place. Everything is computed client-side
// from a member's sleep entries.

/** A night's provenance label: none for a typed-in night (source "manual", whatever its
 *  source_app), else the shared source vocabulary with the provider — "Device · Oura".
 *  TWIN: Android ui/SleepScreen.kt `sleepSourceLabel` ↔ iOS Screens/SleepScreen.swift
 *  `sleepSourceLabel`; the offline viewer imports this one. */
export function sleepSourceLabel(entry: Pick<SleepEntry, "source" | "source_app">): string | null {
  if (entry.source === "manual") return null;
  return measurementSourceLabel({
    source: entry.source, source_label: null, source_app: entry.source_app ?? null,
  });
}

// TWIN: Android ui/SleepScreen.kt ↔ iOS Screens/SleepScreen.swift.
// Literal provenance/DST vectors: sleep.test.ts ↔ TwinLogicTest.kt ↔ TwinLogicTests.swift.
export type SleepReadInput = Omit<SleepEntry, "duration_basis" | "in_bed_min"> &
  Partial<Pick<SleepEntry, "duration_basis" | "in_bed_min">>;

/** Old caches and archives carry unqualified totals. Preserve them, never promote them. */
export function normalizeSleepEntry(e: SleepReadInput): SleepEntry {
  const known = e.duration_basis === "device" || e.duration_basis === "reported";
  return { ...e, duration_basis: known ? e.duration_basis! : "unknown",
    duration_min: known ? e.duration_min : null,
    legacy_duration_min: e.legacy_duration_min ?? (!known ? e.duration_min : null),
    in_bed_min: inBedMinutes(e),
  };
}

/** TWIN: Android/iOS SleepScreen sleepInstant. A naive legacy timestamp means UTC. */
function sleepInstant(iso: string): number {
  return Date.parse(/[zZ]|[+-]\d{2}:\d{2}$/.test(iso) ? iso : `${iso}Z`);
}

export function inBedMinutes(e: Pick<SleepEntry, "sleep_start" | "sleep_end">): number | null {
  if (!e.sleep_start || !e.sleep_end) return null;
  const span = (sleepInstant(e.sleep_end) - sleepInstant(e.sleep_start)) / 60000;
  return Number.isFinite(span) && span > 0 && span <= 1440 ? span : null;
}

export function eligibleAsleepMinutes(e: SleepEntry): number | null {
  if (e.duration_basis !== "device" && e.duration_basis !== "reported") return null;
  const v = e.duration_min;
  if (v == null || !Number.isFinite(v) || v <= 0 || v > 1440) return null;
  const span = inBedMinutes(e);
  return span == null || v <= span ? v : null;
}

export function sleepDurationLabel(e: SleepEntry): "Recorded asleep" | "Reported asleep" | null {
  return e.duration_basis === "device" ? "Recorded asleep" : e.duration_basis === "reported" ? "Reported asleep" : null;
}

/** Display a single quantity with its meaning, including an excluded imported total. */
export function sleepDurationText(e: SleepEntry): string {
  const label = sleepDurationLabel(e);
  return label && e.duration_min != null ? `${label} ${fmtDuration(e.duration_min)}` :
    inBedMinutes(e) != null ? `Time in bed ${fmtDuration(inBedMinutes(e))}` : "Asleep time not recorded";
}

/** Repair may establish asleep time while retaining an earlier total for lossless history.
 * TWIN: Android ui/SleepScreen.kt ↔ iOS Screens/SleepScreen.swift. */
export function sleepLegacyDurationText(minutes: number | null): string | null {
  return minutes == null ? null : `Earlier recorded total ${fmtDuration(minutes)}`;
}

export function sleepDurationMetric(entries: SleepEntry[]): SleepMetric {
  return SLEEP_METRICS.find(m => m.key === (entries.some(e => eligibleAsleepMinutes(e) != null) ? "duration" : "in_bed"))!;
}

/** Independent stage evidence: any invalid/overlapping segment invalidates the total. */
export function deviceStageMinutes(entry: SleepEntry): number | null {
  if (inBedMinutes(entry) == null || !entry.stages?.length) return null;
  const start = sleepInstant(entry.sleep_start!), end = sleepInstant(entry.sleep_end!);
  const stages = entry.stages.map(s => ({stage:s.stage,start:sleepInstant(s.start),end:sleepInstant(s.end)}))
    .sort((a,b)=>a.start-b.start);
  let total = 0, previous = start;
  for (const s of stages) {
    if (!["light","rem","deep","awake","out_of_bed"].includes(s.stage) ||
        !Number.isFinite(s.start) || !Number.isFinite(s.end) || s.start < previous ||
        s.start < start || s.end <= s.start || s.end > end) return null;
    if (["light","rem","deep"].includes(s.stage)) total += (s.end-s.start)/60000;
    previous = s.end;
  }
  return total > 0 ? total : null;
}

/** Selectable summary/chart windows (nights). */
export const SLEEP_PERIODS: { key: number; label: string }[] = [
  { key: 7, label: "7 nights" },
  { key: 30, label: "30 nights" },
  { key: 90, label: "90 nights" },
];

/** A nightly metric the trend chart can plot. */
export type SleepMetricKey = "duration" | "in_bed" | "quality" | "awakenings" | "nocturia" | "latency";

export interface SleepMetric {
  key: SleepMetricKey;
  label: string;
  unit: string;
  /**
   * One night's value in the metric's STORAGE unit (minutes for duration/latency), or
   * null when absent. Keep this raw: `avgMetric` averages it, so baking a chart-side
   * conversion (or a rounding) in here makes the average differ from its mobile twin.
   */
  extract: (e: SleepEntry) => number | null;
  /** Storage value → the number the chart plots (duration: minutes → hours). */
  toChart: (v: number) => number;
  /**
   * Titled Y axis for the trend chart. Every metric needs one: `unit` is "" for
   * awakenings/nocturia and `MeasurementChart` guards on `(yLabel ?? unit)`, so
   * without this those two plotted with no Y title at all.
   */
  axisLabel: string;
}

const identity = (v: number): number => v;

/** Metric definitions in chip order. Duration is stored in minutes, plotted in hours. */
export const SLEEP_METRICS: SleepMetric[] = [
  {
    key: "duration",
    label: "Asleep time",
    unit: "h",
    extract: eligibleAsleepMinutes,
    toChart: (v) => Math.round((v / 60) * 100) / 100,
    axisLabel: "Asleep time (hours)",
  },
  { key: "in_bed", label: "Time in bed", unit: "h", extract: inBedMinutes,
    toChart: (v) => Math.round((v / 60) * 100) / 100, axisLabel: "Time in bed (hours)" },
  {
    key: "quality",
    label: "Quality",
    unit: "/5",
    extract: (e) => e.quality,
    toChart: identity,
    axisLabel: "Quality (1–5)",
  },
  {
    key: "awakenings",
    label: "Awakenings",
    unit: "",
    extract: (e) => e.awakenings,
    toChart: identity,
    axisLabel: "Awakenings (count)",
  },
  {
    key: "nocturia",
    label: "Times up to pee",
    unit: "",
    extract: (e) => e.nocturia,
    toChart: identity,
    axisLabel: "Times up to pee (count)",
  },
  {
    key: "latency",
    label: "Time to fall asleep",
    unit: "min",
    extract: (e) => e.latency_min,
    toChart: identity,
    axisLabel: "Time to fall asleep (minutes)",
  },
];

/** Newest-first by the night you woke. */
export function sortSleepDesc(entries: SleepEntry[]): SleepEntry[] {
  return [...entries].sort((a, b) => b.night_of.localeCompare(a.night_of));
}

/**
 * The nights inside the last `days` CALENDAR days, newest-first (expects a newest-first
 * list). Inclusive of both ends: `days = 7` ending 2026-07-10 spans 07-04..07-10.
 *
 * Counting days rather than entries matters with sparse logging — slicing the last N
 * *entries* silently stretches the window (30 entries can span 46 days) and makes
 * "Nights 12 / 14" self-referential, because the denominator is the slice itself.
 * TWIN: Android `ui/SleepScreen.kt`, iOS `Screens/SleepScreen.swift`.
 */
export function sleepWindow(
  sortedDesc: SleepEntry[],
  days: number,
  today: string = todayIso(),
): SleepEntry[] {
  const cutoff = new Date(`${today}T00:00:00`);
  cutoff.setDate(cutoff.getDate() - (days - 1));
  const pad = (n: number) => String(n).padStart(2, "0");
  const cutoffIso = `${cutoff.getFullYear()}-${pad(cutoff.getMonth() + 1)}-${pad(cutoff.getDate())}`;
  return sortedDesc.filter((e) => e.night_of >= cutoffIso && e.night_of <= today);
}

/** How many distinct calendar nights these entries cover (a night logged twice counts once). */
export function distinctNights(entries: SleepEntry[]): number {
  return new Set(entries.map((e) => e.night_of)).size;
}

function average(xs: number[]): number | null {
  return xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null;
}

/** Average of a metric across the given nights (skips nights missing that metric). */
export function avgMetric(entries: SleepEntry[], metric: SleepMetric): number | null {
  const xs = entries.map(metric.extract).filter((v): v is number => v != null);
  return average(xs);
}

export interface SleepSummary {
  eligibleNights: number;
  inBedDuration: number | null;
  inBedNights: number;
  duration: number | null; // eligible asleep minutes
  quality: number | null;
  latency: number | null; // minutes
  awakenings: number | null;
  nocturia: number | null;
  nightsLogged: number;
}

/** All summary averages over a set of nights (duration/latency in minutes). */
export function summarise(entries: SleepEntry[]): SleepSummary {
  return {
    duration: avgMetric(entries, SLEEP_METRICS[0]),
    eligibleNights: distinctNights(entries.filter(e => eligibleAsleepMinutes(e) != null)),
    inBedDuration: avgMetric(entries, SLEEP_METRICS.find(m => m.key === "in_bed")!),
    inBedNights: distinctNights(entries.filter(e => inBedMinutes(e) != null)),
    quality: average(entries.filter((e) => e.quality != null).map((e) => e.quality!)),
    latency: average(entries.filter((e) => e.latency_min != null).map((e) => e.latency_min!)),
    awakenings: average(entries.filter((e) => e.awakenings != null).map((e) => e.awakenings!)),
    nocturia: average(entries.filter((e) => e.nocturia != null).map((e) => e.nocturia!)),
    // Distinct nights, not rows: a night logged twice (a double-tap, or a wearable
    // syncing a night already typed in) must not read as two nights — it inflated
    // "N of 30" past the window size and double-weighted that night in every average.
    nightsLogged: distinctNights(entries),
  };
}

/** "7h 30m" from rounded total minutes; em dash when null.
 * TWIN: Android ui/SleepScreen.kt ↔ iOS Screens/SleepScreen.swift. */
export function fmtDuration(min: number | null): string {
  if (min == null) return "—";
  const total = Math.round(min);
  const h = Math.floor(total / 60);
  const m = total % 60;
  return m ? `${h}h ${m}m` : `${h}h`;
}

/** "23:14" clock from minutes-after-midnight (wraps a day). */
export function fmtClock(minutes: number): string {
  const m = ((Math.round(minutes) % 1440) + 1440) % 1440;
  const hh = Math.floor(m / 60);
  const mm = m % 60;
  return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
}

/**
 * Minutes after midnight that an instant reads as in the user's ACCOUNT timezone, or null.
 *
 * It used to read the DEVICE zone (`new Date(iso).getHours()`), so the average bedtime — and
 * with it the consistency verdict — moved when you opened the app while travelling, even
 * though nothing about your sleep had changed. The account zone is the one the times were
 * entered in (`zonedIso`), so this is its exact inverse.
 */
function clockMinutes(iso: string | null): number | null {
  if (!iso) return null;
  const hhmm = zonedHhmm(iso);
  if (!hhmm) return null;
  const [h, m] = hhmm.split(":").map(Number);
  return Number.isFinite(h) && Number.isFinite(m) ? h * 60 + m : null;
}

export interface SleepSchedule {
  bedtime: number; // minutes after midnight (wrapped so evenings read e.g. 23:00)
  wake: number; // minutes after midnight
  consistency: string; // human label from bedtime variability
  count: number; // timed nights used
}

/**
 * Average bedtime + wake clock-time and a consistency label, from the nights that
 * have a recorded sleep_start/sleep_end. Late-evening bedtimes (e.g. 23:00) are
 * shifted past midnight (+24h) before averaging so the circular mean doesn't pull
 * a pre-/post-midnight cluster toward noon, then wrapped back for display. Returns
 * null when fewer than 3 timed nights (too few to call a pattern).
 */
export function sleepSchedule(entries: SleepEntry[]): SleepSchedule | null {
  const beds = shiftedBedtimes(entries);
  const wakes: number[] = [];
  for (const e of entries) {
    const w = clockMinutes(e.sleep_end);
    if (w != null) wakes.push(w);
  }
  if (beds.length < MIN_SCHEDULE_NIGHTS) return null;

  const meanBed = beds.reduce((a, b) => a + b, 0) / beds.length;
  const meanWake = wakes.length ? wakes.reduce((a, b) => a + b, 0) / wakes.length : meanBed;
  const sd = sdOf(beds, meanBed);
  const consistency = sd <= 30 ? "Very consistent" : sd <= 60 ? "Fairly consistent" : "Variable";

  return { bedtime: meanBed, wake: meanWake, consistency, count: beds.length };
}

/** Fewer timed nights than this and the spread isn't a pattern worth naming. */
const MIN_SCHEDULE_NIGHTS = 3;

/**
 * Recorded bedtimes on the continuous late-night axis (12:00–36:00). Afternoon-or-later
 * bedtimes belong to the previous evening, so shifting them keeps a pre-/post-midnight
 * cluster from averaging out to noon.
 */
function shiftedBedtimes(entries: SleepEntry[]): number[] {
  const beds: number[] = [];
  for (const e of entries) {
    const b = clockMinutes(e.sleep_start);
    if (b != null) beds.push(b < 12 * 60 ? b + 24 * 60 : b);
  }
  return beds;
}

function sdOf(xs: number[], mean: number): number {
  return Math.sqrt(xs.reduce((a, x) => a + (x - mean) ** 2, 0) / xs.length);
}

/**
 * Bedtime spread in minutes — the number behind the "Very consistent / Fairly consistent /
 * Variable" label, which was computed and then thrown away. Null below the same minimum
 * `sleepSchedule` uses. TWIN: Android `ui/SleepScreen.kt`, iOS `Screens/SleepScreen.swift`.
 */
export function bedtimeSdMinutes(entries: SleepEntry[]): number | null {
  const beds = shiftedBedtimes(entries);
  if (beds.length < MIN_SCHEDULE_NIGHTS) return null;
  const mean = beds.reduce((a, b) => a + b, 0) / beds.length;
  return sdOf(beds, mean);
}

/**
 * The nightly duration sleep debt is measured against — 8h, the midpoint of the 7–9h adult
 * band the verdict ladder already uses. One constant so every client reports the same debt.
 * TWIN: Android `ui/SleepScreen.kt`, iOS `Screens/SleepScreen.swift`.
 */
export const SLEEP_TARGET_MIN = 480;

/**
 * A person's own nightly sleep target in minutes: their `sleep_target_min` when it is a whole
 * number in 240..840 (the API's range), else the 8 h default above. Anything out of range reads
 * as "not set" so a bad stored value can never skew sleep debt.
 * TWIN: Android `ui/SleepScreen.kt`, iOS `Screens/SleepScreen.swift`.
 */
export function sleepTargetMin(member: { sleep_target_min?: number | null } | undefined): number {
  const v = member?.sleep_target_min;
  return typeof v === "number" && Number.isInteger(v) && v >= 240 && v <= 840 ? v : SLEEP_TARGET_MIN;
}

/**
 * Cumulative sleep debt in minutes over the given nights against a nightly target: the
 * shortfalls, net of any surplus, floored at zero. Null when no night has a duration.
 * TWIN: Android `ui/SleepScreen.kt`, iOS `Screens/SleepScreen.swift`.
 */
export function sleepDebt(entries: SleepEntry[], targetMin: number): number | null {
  const durations = entries
    .map(eligibleAsleepMinutes)
    .filter((v): v is number => v != null);
  if (!durations.length) return null;
  const net = durations.reduce((a, d) => a + (targetMin - d), 0);
  return Math.max(0, net);
}

/**
 * Fewest nights we'll call a personal sleep baseline from. Below this a "short night" would
 * just be "shorter than the handful you happened to log".
 */
export const MIN_BASELINE_NIGHTS = 14;

/**
 * The duration below which a night counts as short FOR THIS PERSON — their own 25th
 * percentile, never a population cutoff. Linear-interpolated to match the server's
 * `_percentile` in `app/services/triggers.py`, so the journal's on-device mood correlation
 * and the server-side trigger finder dichotomise sleep identically.
 *
 * Null until `minNights` nights carry a duration.
 * TWIN: Android `ui/SleepScreen.kt`, iOS `Screens/SleepScreen.swift`.
 */
export function shortNightThreshold(
  entries: SleepEntry[],
  minNights: number = MIN_BASELINE_NIGHTS,
): number | null {
  const s = entries
    .map(eligibleAsleepMinutes)
    .filter((v): v is number => v != null)
    .sort((a, b) => a - b);
  if (s.length < minNights) return null;
  if (s.length === 1) return s[0];
  const rank = 0.25 * (s.length - 1);
  const lo = Math.floor(rank);
  const hi = Math.ceil(rank);
  return lo === hi ? s[lo] : s[lo] + (rank - lo) * (s[hi] - s[lo]);
}

/** Device asleep total divided by the valid in-bed interval; reported totals are not exact efficiency.
 * TWIN: Android ui/SleepScreen.kt ↔ iOS Screens/SleepScreen.swift ↔ backend hubs/series.py. */
export function timedEfficiency(entry: SleepEntry): number | null {
  if (entry.duration_basis !== "device") return null;
  const asleep = eligibleAsleepMinutes(entry), inBed = inBedMinutes(entry);
  return asleep != null && inBed != null ? asleep / inBed * 100 : null;
}

// ---------------------------------------------------------------------------------------------
// Holistic (sensor-based) sleep quality. Corroborates — never replaces — the self-reported
// quality/5 using wearable readings taken DURING the sleep window: overnight heart rate, SpO2,
// and (when present) the Health-Connect stage hypnogram. Every sub-signal degrades gracefully —
// we score only the signals we have data for and report which sensors contributed. Wearable-
// gated by nature: a manual/quick-logged night with no sleep_start/sleep_end returns null.
// TWIN: Android `ui/SleepScreen.kt` (holisticSleepQuality + helpers) — keep byte-identical.

/** One overnight reading, mapped from a Measurement: epoch-ms instant + value. */
export interface OvernightSample {
  at: number;
  value: number;
}

export interface HolisticSleepQuality {
  score: number; // 0–100 composite over the present sub-signals
  band: "restful" | "fair" | "restless";
  /**
   * Share of the full sensor set that actually contributed (0–1): heart rate carries 0.5
   * (dip + arousals), SpO2 0.3, stages 0.2. The score is a weighted mean over the signals
   * PRESENT, so a stages-only night resolves to 100 × 0.2 / 0.2 = 100 — a perfect score
   * from one saturated signal. Coverage is what stops that reading as the whole picture.
   */
  coverage: number;
  /** Fewer than two independent signals — the score is indicative, not a composite. */
  partial: boolean;
  headline: string;
  contributors: string[]; // plain-language chips ("HR dipped 14% overnight")
  sensors: string[]; // which sensors fed the score ("heart rate", "SpO2", "stages")
  hrMin: number | null;
  hrDipPct: number | null;
  spo2Min: number | null;
  spo2TimeBelow90Pct: number | null;
  disturbances: number | null;
  efficiencyPct: number | null;
  /** True when SpO2 spent a notable fraction of the night below 90% — surfaces a gentle,
   *  non-diagnostic "worth mentioning to a doctor" note (never an apnea/AHI claim). */
  concern: boolean;
}

const clampN = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v));

/** The absolute [start,end] instant window of one night, or null for an untimed (manual) night. */
export function nightWindow(entry: SleepEntry): { start: number; end: number } | null {
  if (!entry.sleep_start || !entry.sleep_end) return null;
  const s = sleepInstant(entry.sleep_start);
  const e = sleepInstant(entry.sleep_end);
  if (Number.isNaN(s) || Number.isNaN(e) || e <= s) return null;
  return { start: s, end: e };
}

/** Readings whose instant falls inside the night window, oldest-first. */
export function samplesInWindow(
  readings: Measurement[],
  win: { start: number; end: number },
): OvernightSample[] {
  return readings
    .flatMap((r) => measurementForComputation(r) ?? [])
    .map((r) => ({ at: new Date(r.measured_at).getTime(), value: r.value ?? NaN }))
    .filter((s) => !Number.isNaN(s.at) && !Number.isNaN(s.value) && s.at >= win.start && s.at <= win.end)
    .sort((a, b) => a.at - b.at);
}

/** Count arousal "runs" — contiguous stretches of samples above a spike threshold (so a dense
 *  cluster above threshold counts once, not per reading). */
function countArousals(samples: OvernightSample[], threshold: number): number {
  let runs = 0;
  let inRun = false;
  for (const s of samples) {
    if (s.value > threshold) {
      if (!inRun) runs += 1;
      inRun = true;
    } else {
      inRun = false;
    }
  }
  return runs;
}

/** Sleep efficiency % = asleep time (light+rem+deep stages) / time in bed. Null without stages. */
function stageEfficiency(entry: SleepEntry, _win: { start: number; end: number }): number | null {
  if (entry.duration_basis !== "device" || eligibleAsleepMinutes(entry) == null) return null;
  const asleep = deviceStageMinutes(entry), inBed = inBedMinutes(entry);
  return asleep != null && inBed != null ? asleep / inBed * 100 : null;
}

/**
 * A composite recovery/quality read for one night from its overnight sensors. Each sub-signal
 * is scored 0–100 against wellness bands and averaged over the ones present (weighted). Returns
 * null when the night has no window or no usable sensor data.
 */
export function holisticSleepQuality(
  entry: SleepEntry,
  hr: OvernightSample[],
  spo2: OvernightSample[],
): HolisticSleepQuality | null {
  const win = nightWindow(entry);
  if (!win) return null;

  const parts: { score: number; weight: number }[] = [];
  const contributors: string[] = [];
  const sensors: string[] = [];
  let hrMin: number | null = null;
  let hrDipPct: number | null = null;
  let disturbances: number | null = null;
  let spo2Min: number | null = null;
  let spo2TimeBelow90Pct: number | null = null;
  let efficiencyPct: number | null = null;

  // Heart rate: nocturnal dip (min vs mean) + arousal count.
  if (hr.length >= 10) {
    const vals = hr.map((s) => s.value);
    const mean = vals.reduce((a, b) => a + b, 0) / vals.length;
    const sd = Math.sqrt(vals.reduce((a, b) => a + (b - mean) ** 2, 0) / vals.length);
    hrMin = Math.min(...vals);
    hrDipPct = mean > 0 ? ((mean - hrMin) / mean) * 100 : null;
    // Dip 2% → 0, 18% → 100 (a healthy nocturnal HR trough sits well below the night mean).
    parts.push({ score: clampN((((hrDipPct ?? 0) - 2) / 16) * 100, 0, 100), weight: 0.3 });
    disturbances = countArousals(hr, mean + 1.5 * sd);
    parts.push({ score: clampN(100 - disturbances * 12, 0, 100), weight: 0.2 });
    sensors.push("heart rate");
    if (hrDipPct != null) contributors.push(`HR dipped ${Math.round(hrDipPct)}% overnight`);
    if (disturbances > 0) contributors.push(`${disturbances} HR arousal${disturbances === 1 ? "" : "s"}`);
  }

  // SpO2: nadir + time below 90% (the disturbance / desaturation signal).
  if (spo2.length >= 10) {
    const vals = spo2.map((s) => s.value);
    spo2Min = Math.min(...vals);
    spo2TimeBelow90Pct = (vals.filter((v) => v < 90).length / vals.length) * 100;
    parts.push({
      score: clampN(100 - spo2TimeBelow90Pct * 2 - Math.max(0, 94 - spo2Min) * 8, 0, 100),
      weight: 0.3,
    });
    sensors.push("SpO2");
    contributors.push(`SpO₂ low of ${Math.round(spo2Min)}%`);
  }

  // Stage composition → sleep efficiency (strongest signal when present).
  efficiencyPct = stageEfficiency(entry, win);
  if (efficiencyPct != null) {
    parts.push({ score: clampN(((efficiencyPct - 60) / 35) * 100, 0, 100), weight: 0.2 });
    sensors.push("stages");
    contributors.push(`${Math.round(efficiencyPct)}% sleep efficiency`);
  }

  if (parts.length === 0) return null; // no usable sensor signal this night

  const totalWeight = parts.reduce((a, p) => a + p.weight, 0);
  const score = Math.round(parts.reduce((a, p) => a + p.score * p.weight, 0) / totalWeight);
  const band = score >= 75 ? "restful" : score >= 55 ? "fair" : "restless";
  // TOTAL_SENSOR_WEIGHT: HR dip 0.3 + HR arousals 0.2 + SpO2 0.3 + stages 0.2.
  const coverage = totalWeight / 1.0;
  const partial = sensors.length < 2;
  const headline = partial
    ? `${
        band === "restful" ? "Looks restful" : band === "fair" ? "Looks fair" : "Looks restless"
      } — based on ${sensors.join(" · ")} only`
    : band === "restful"
      ? "Restful — strong recovery signals"
      : band === "fair"
        ? "Fairly restful"
        : "Restless — disturbed recovery signals";
  const concern = spo2TimeBelow90Pct != null && spo2TimeBelow90Pct >= 5;

  return {
    score,
    band,
    coverage,
    partial,
    headline,
    contributors,
    sensors,
    hrMin,
    hrDipPct,
    spo2Min,
    spo2TimeBelow90Pct,
    disturbances,
    efficiencyPct,
    concern,
  };
}

/**
 * Build a MeasurementChart series for one nightly metric over the given nights
 * (any order in → emitted oldest-first). Nights missing the metric are dropped.
 */
export function sleepChartData(entries: SleepEntry[], metric: SleepMetric): Measurement[] {
  return [...entries]
    .sort((a, b) => a.night_of.localeCompare(b.night_of))
    .map((e) => ({ e, v: metric.extract(e) }))
    .filter((x): x is { e: SleepEntry; v: number } => x.v != null)
    .map(({ e, v }) => ({
      id: e.id,
      member_id: e.member_id,
      metric_type: "other" as const,
      custom_metric: `sleep_${metric.key}`,
      unit: metric.unit,
      measured_at: civilNoonIso(e.night_of),
      value: metric.toChart(v),
      value2: null,
      notes: null,
      source: e.source,
      source_id: null,
      source_label: null,
    }));
}
