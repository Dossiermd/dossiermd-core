import { measurementForComputation } from "./units";
import { eligibleAsleepMinutes } from "@/lib/sleep";
import type { Measurement, SleepEntry } from "@/lib/types";
import { measurementSeriesKey } from "@/lib/schedule";
import { today } from "@/lib/utils";

/**
 * Daily readiness — "how recovered are you today, relative to your own normal".
 *
 * Deliberately NOT a proprietary black box. Every sub-signal is scored, weighted and
 * RETURNED alongside the number, so the UI can always answer "why 72?". This mirrors
 * `holisticSleepQuality` in `web/src/lib/sleep.ts` — same house style, same contract:
 * degrade to `null` rather than guess when the signal isn't there.
 *
 * Two different scoring strategies, on purpose:
 *
 *  - **HRV and resting heart rate are scored against YOUR OWN trailing baseline** (a z-score).
 *    Population bands for these are meaningless — a resting HR of 45 is excellent in a
 *    trained adult and alarming in an untrained one, and absolute HRV varies several-fold
 *    between healthy people and between measurement methods. Only deviation from your own
 *    normal carries information. This is also why `metricNormalRange` deliberately has no
 *    band for hrv/hrv_sdnn.
 *  - **Sleep duration is scored on an absolute curve.** Unlike HRV there IS a broadly valid
 *    population need (~7-9h for adults), and scoring it against a personal baseline would
 *    hand someone chronically sleeping five hours a perfect sleep score for sleeping five
 *    hours again — exactly the wrong signal.
 *
 * Everything is computed on-device from already-decrypted data; nothing here round-trips
 * to the server.
 *
 * TWIN: destined for Android `ui/Readiness.kt` and iOS `Readiness.swift`. Keep the weights,
 * the z→score mapping, the sleep curve and the band thresholds byte-for-byte identical.
 */

const clampN = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v));

/** Relative weights. Renormalised over whichever signals are actually present, so a person
 *  with no wearable still gets an honest score from sleep + how they feel. HRV carries the
 *  most weight because it carries the most day-to-day recovery information. */
export const READINESS_WEIGHTS = {
  hrv: 0.35,
  restingHr: 0.25,
  sleep: 0.25,
  subjective: 0.15,
} as const;

/** Trailing days used to build a personal baseline, and the minimum needed to use one.
 *  Below the minimum the signal is SKIPPED rather than scored against a noisy mean —
 *  a readiness score built on three days of history would be invented, not measured. */
export const BASELINE_WINDOW_DAYS = 30;
export const BASELINE_MIN_DAYS = 7;

/** The subjective `readiness_checkin` questionnaire's maximum score (5 items x 0-3). */
export const SUBJECTIVE_MAX = 15;

export type ReadinessBand = "primed" | "ready" | "steady" | "take_it_easy";

export interface ReadinessContributor {
  /** Stable key so clients can map to an icon without parsing the label. */
  key: "hrv" | "resting_hr" | "sleep" | "subjective";
  label: string;
  /** Plain-language reason, e.g. "4 bpm above your 30-day average". */
  detail: string;
  /** This signal's 0-100 sub-score. */
  score: number;
  weight: number;
  tone: "good" | "bad" | "neutral";
}

export interface Readiness {
  score: number;
  band: ReadinessBand;
  headline: string;
  contributors: ReadinessContributor[];
  /** Which signals were available, for a "based on…" line. */
  sensors: string[];
}

export interface ReadinessInput {
  /** HRV (RMSSD) readings. Legacy `other:hrv` rows are folded in via measurementSeriesKey. */
  hrv?: Measurement[];
  restingHr?: Measurement[];
  sleep?: SleepEntry[];
  /** Today's subjective readiness_checkin total (0-15), if one was taken. */
  subjective?: number | null;
  /** ISO date (YYYY-MM-DD) to score. Defaults to today. */
  on?: string;
}

const dayOf = (iso: string): string => iso.slice(0, 10);

/** Mean and population SD of a numeric list. */
function meanSd(values: number[]): { mean: number; sd: number } {
  const mean = values.reduce((a, b) => a + b, 0) / values.length;
  const sd = Math.sqrt(values.reduce((a, b) => a + (b - mean) ** 2, 0) / values.length);
  return { mean, sd };
}

/**
 * Map a z-score to 0-100. Sitting exactly ON your baseline scores 70 — "ready", not a
 * mediocre 50: being normal for you IS the healthy default state, and a scale that called
 * it average would make every ordinary day read as a warning.
 */
export function zToScore(z: number): number {
  return clampN(70 + z * 18, 0, 100);
}

/**
 * Sleep duration (hours) to 0-100 on an absolute curve. Flat 100 at/above 7h — oversleeping
 * is too weak and too confounded a signal to penalise here.
 */
export function sleepDurationScore(hours: number): number {
  if (hours >= 7) return 100;
  if (hours >= 6) return 70 + (hours - 6) * 30;
  if (hours >= 5) return 40 + (hours - 5) * 30;
  if (hours >= 4) return 15 + (hours - 4) * 25;
  return clampN(hours * 3.75, 0, 15);
}

/** Readings for one series on a given day (mean if several), plus the trailing baseline. */
function dayValueAndBaseline(
  rows: Measurement[],
  on: string,
): { value: number; mean: number; sd: number; days: number } | null {
  const onTime = Date.parse(`${on}T00:00:00Z`);
  if (Number.isNaN(onTime)) return null;
  const windowStart = onTime - BASELINE_WINDOW_DAYS * 86_400_000;

  const todays: number[] = [];
  // Collapsed to ONE value per day before averaging. Today is already a per-day mean, so a
  // baseline over raw readings would compare unlike things — and a day that happened to sync
  // twenty readings would outvote twenty ordinary days.
  const byDay = new Map<string, number[]>();
  for (const original of rows) {
    const m = measurementForComputation(original);
    if (!m) continue;
    const v = m.value;
    if (typeof v !== "number" || !Number.isFinite(v)) continue;
    const d = dayOf(m.measured_at);
    const t = Date.parse(`${d}T00:00:00Z`);
    if (Number.isNaN(t)) continue;
    if (d === on) {
      todays.push(v);
    } else if (t < onTime && t >= windowStart) {
      // Baseline EXCLUDES the scored day, else today's value drags its own reference.
      const arr = byDay.get(d);
      if (arr) arr.push(v);
      else byDay.set(d, [v]);
    }
  }
  if (todays.length === 0 || byDay.size < BASELINE_MIN_DAYS) return null;

  const value = todays.reduce((a, b) => a + b, 0) / todays.length;
  const dailyMeans = [...byDay.values()].map((vs) => vs.reduce((a, b) => a + b, 0) / vs.length);
  const { mean, sd } = meanSd(dailyMeans);
  return { value, mean, sd, days: byDay.size };
}

/** Rows belonging to a series, tolerant of the legacy `other:<name>` spelling. */
function seriesRows(rows: Measurement[] | undefined, key: string): Measurement[] {
  return (rows ?? []).filter((m) => measurementSeriesKey(m) === key);
}

function bandFor(score: number): ReadinessBand {
  if (score >= 85) return "primed";
  if (score >= 70) return "ready";
  if (score >= 50) return "steady";
  return "take_it_easy";
}

const HEADLINE: Record<ReadinessBand, string> = {
  primed: "Primed — you're recovered and ready to push",
  ready: "Ready — a normal day for you",
  steady: "Steady — keep it moderate",
  take_it_easy: "Take it easy — your recovery signals are down",
};

const toneFor = (score: number): "good" | "bad" | "neutral" =>
  score >= 80 ? "good" : score < 55 ? "bad" : "neutral";

/** "4 bpm above your 30-day average" / "at your usual level". */
function deviationDetail(value: number, mean: number, unit: string, days: number): string {
  const delta = value - mean;
  const rounded = Math.abs(delta) >= 10 ? Math.round(Math.abs(delta)) : Math.round(Math.abs(delta) * 10) / 10;
  if (rounded === 0) return `at your ${days}-day average`;
  return `${rounded}${unit} ${delta > 0 ? "above" : "below"} your ${days}-day average`;
}

/**
 * Compute today's readiness. Returns null unless at least one OBJECTIVE signal (HRV,
 * resting heart rate or sleep) is available — a subjective check-in on its own is just the
 * questionnaire score, and dressing it up as a readiness score would overstate what we know.
 */
export function computeReadiness(input: ReadinessInput): Readiness | null {
  const on = input.on ?? today();
  const contributors: ReadinessContributor[] = [];
  const sensors: string[] = [];

  // --- HRV (RMSSD): higher than your baseline is better --------------------
  const hrv = dayValueAndBaseline(seriesRows(input.hrv, "hrv"), on);
  if (hrv && hrv.sd > 0) {
    const score = zToScore((hrv.value - hrv.mean) / hrv.sd);
    contributors.push({
      key: "hrv",
      label: "HRV",
      detail: deviationDetail(hrv.value, hrv.mean, "ms", hrv.days),
      score,
      weight: READINESS_WEIGHTS.hrv,
      tone: toneFor(score),
    });
    sensors.push("HRV");
  }

  // --- Resting heart rate: LOWER than your baseline is better (z inverted) --
  const rhr = dayValueAndBaseline(seriesRows(input.restingHr, "resting_heart_rate"), on);
  if (rhr && rhr.sd > 0) {
    const score = zToScore(-(rhr.value - rhr.mean) / rhr.sd);
    contributors.push({
      key: "resting_hr",
      label: "Resting heart rate",
      detail: deviationDetail(rhr.value, rhr.mean, " bpm", rhr.days),
      score,
      weight: READINESS_WEIGHTS.restingHr,
      tone: toneFor(score),
    });
    sensors.push("resting heart rate");
  }

  // --- Last night's sleep: absolute curve ----------------------------------
  const night = (input.sleep ?? []).find((e) => dayOf(e.night_of) === on);
  const asleep = night ? eligibleAsleepMinutes(night) : null;
  if (asleep != null) {
    const hours = asleep / 60;
    const score = sleepDurationScore(hours);
    const h = Math.floor(hours);
    const mins = Math.round((hours - h) * 60);
    contributors.push({
      key: "sleep",
      label: "Sleep",
      detail: `${h}h ${String(mins).padStart(2, "0")}m last night`,
      score,
      weight: READINESS_WEIGHTS.sleep,
      tone: toneFor(score),
    });
    sensors.push("sleep");
  }

  if (contributors.length === 0) return null; // no objective signal — say nothing

  // --- Subjective check-in: only ever ALONGSIDE an objective signal ---------
  if (input.subjective != null && Number.isFinite(input.subjective)) {
    const score = clampN((input.subjective / SUBJECTIVE_MAX) * 100, 0, 100);
    contributors.push({
      key: "subjective",
      label: "How you feel",
      detail: `${Math.round(input.subjective)}/${SUBJECTIVE_MAX} on today's check-in`,
      score,
      weight: READINESS_WEIGHTS.subjective,
      tone: toneFor(score),
    });
    sensors.push("check-in");
  }

  const totalWeight = contributors.reduce((a, c) => a + c.weight, 0);
  const score = Math.round(
    contributors.reduce((a, c) => a + c.score * c.weight, 0) / totalWeight,
  );
  const band = bandFor(score);
  return { score, band, headline: HEADLINE[band], contributors, sensors };
}

// --- Resilience (HRV coefficient of variation) --------------------------------------------

/** Nights of HRV the resilience window looks back over, and the minimum VALID nights needed. */
export const RESILIENCE_WINDOW_NIGHTS = 7;
export const RESILIENCE_MIN_NIGHTS = 5;

export type ResilienceBand = "steady" | "variable" | "erratic";

export interface Resilience {
  score: number;
  band: ResilienceBand;
  headline: string;
  /** The raw coefficient of variation, as a percentage. Shown so the number is auditable. */
  cvPercent: number;
  nights: number;
}

/**
 * How STABLE your autonomic system has been over the last week — distinct from readiness,
 * which is about today. Low night-to-night variation in HRV means your recovery is
 * consistent; a wildly swinging HRV usually means something is being fought (illness,
 * alcohol, erratic sleep, overreaching) even when any single night looks acceptable.
 *
 * The statistic is the **coefficient of variation** (SD / mean) of nightly RMSSD, which is
 * the right choice precisely because absolute HRV is not comparable between people: dividing
 * by the person's own mean makes it self-normalising, so a 20ms-HRV person and a 90ms-HRV
 * person are measured on the same scale.
 *
 * Returns null below `RESILIENCE_MIN_NIGHTS` valid nights rather than reporting a CV over
 * two readings — the SD of a tiny sample is mostly noise.
 *
 * The 0-100 mapping is OURS and deliberately documented rather than tuned: CV of 3% or less
 * reads as fully steady, 20% or more as fully erratic, linear between. Published CV bands for
 * consumer HRV don't exist, so an invented curve is stated plainly instead of implied to be
 * clinical.
 */
export function computeResilience(hrv: Measurement[] | undefined, on?: string): Resilience | null {
  const onDate = on ?? today();
  const onTime = Date.parse(`${onDate}T00:00:00Z`);
  if (Number.isNaN(onTime)) return null;
  const windowStart = onTime - (RESILIENCE_WINDOW_NIGHTS - 1) * 86_400_000;

  // One value per night, same collapse rule as the readiness baseline.
  const byDay = new Map<string, number[]>();
  for (const original of seriesRows(hrv, "hrv")) {
    const m = measurementForComputation(original);
    if (!m) continue;
    const v = m.value;
    if (typeof v !== "number" || !Number.isFinite(v) || v <= 0) continue;
    const d = dayOf(m.measured_at);
    const t = Date.parse(`${d}T00:00:00Z`);
    if (Number.isNaN(t) || t < windowStart || t > onTime) continue;
    const arr = byDay.get(d);
    if (arr) arr.push(v);
    else byDay.set(d, [v]);
  }
  if (byDay.size < RESILIENCE_MIN_NIGHTS) return null;

  const nightly = [...byDay.values()].map((vs) => vs.reduce((a, b) => a + b, 0) / vs.length);
  const { mean, sd } = meanSd(nightly);
  if (mean <= 0) return null;

  const cvPercent = (sd / mean) * 100;
  const score = Math.round(clampN(((20 - cvPercent) / 17) * 100, 0, 100));
  const band: ResilienceBand = score >= 70 ? "steady" : score >= 40 ? "variable" : "erratic";
  const headline =
    band === "steady"
      ? "Steady — your recovery has been consistent"
      : band === "variable"
        ? "Variable — some nights are recovering better than others"
        : "Erratic — your recovery is swinging night to night";
  return {
    score,
    band,
    headline,
    cvPercent: Math.round(cvPercent * 10) / 10,
    nights: byDay.size,
  };
}
