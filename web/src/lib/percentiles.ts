/**
 * Population reference percentiles — where an adult's typical measurement sits against an
 * age/sex-stratified reference population ("≈70th percentile resting heart rate for a
 * 52-year-old woman"). The adult generalisation of the pediatric growth charts.
 *
 * This is a CURATED, APPROXIMATE reference (US NHANES-style adult distributions), sampled at
 * five percentile anchors (p5/p25/p50/p75/p95) per metric × sex × broad age band, with a
 * person's percentile estimated by piecewise-linear interpolation between the anchors. It is
 * population *context*, NOT a diagnosis or a clinical assessment — discuss any concern with a
 * healthcare professional.
 *
 * TWIN: Android `ui/Percentiles.kt` ports this (the anchor tables + `percentileFor` +
 * `medianOf`) — keep both in byte-for-byte sync. Everything here is Tier-0-independent client
 * math over the already-decrypted series; nothing is stored.
 */

export type PctSex = "male" | "female";

/** Value at each of the five sampled percentiles for one metric × sex × age band. */
export interface PctAnchors {
  p5: number;
  p25: number;
  p50: number;
  p75: number;
  p95: number;
}

export interface PctBand {
  minAge: number; // inclusive
  maxAge: number; // inclusive
  anchors: Record<PctSex, PctAnchors>;
}

export interface PctMetricDef {
  /** The measurement `metric_type` this reads. */
  metric: string;
  /** Which reading component: "value" (default) or "value2" (BP diastolic). */
  component: "value" | "value2";
  label: string;
  unit: string;
  /** Phrasing hint — for HR/BP/BMI a lower percentile reads as "lower than most". */
  bands: PctBand[];
  source: string;
}

// --- Reference tables (approximate, US adult; see module note) -------------------------------

// Resting heart rate (bpm). Distribution is fairly flat across adult age; women run a few bpm
// higher. Anchors approximate NHANES resting-HR quantiles.
const RESTING_HR: PctBand[] = [
  {
    minAge: 18,
    maxAge: 39,
    anchors: {
      male: { p5: 52, p25: 62, p50: 69, p75: 76, p95: 88 },
      female: { p5: 56, p25: 65, p50: 72, p75: 80, p95: 92 },
    },
  },
  {
    minAge: 40,
    maxAge: 59,
    anchors: {
      male: { p5: 53, p25: 62, p50: 69, p75: 77, p95: 89 },
      female: { p5: 56, p25: 65, p50: 72, p75: 79, p95: 91 },
    },
  },
  {
    minAge: 60,
    maxAge: 120,
    anchors: {
      male: { p5: 52, p25: 61, p50: 68, p75: 75, p95: 87 },
      female: { p5: 55, p25: 63, p50: 70, p75: 77, p95: 89 },
    },
  },
];

// Systolic blood pressure (mmHg). Rises with age, women overtaking men in later life.
const SYSTOLIC: PctBand[] = [
  {
    minAge: 18,
    maxAge: 39,
    anchors: {
      male: { p5: 104, p25: 114, p50: 121, p75: 129, p95: 142 },
      female: { p5: 96, p25: 105, p50: 111, p75: 119, p95: 133 },
    },
  },
  {
    minAge: 40,
    maxAge: 59,
    anchors: {
      male: { p5: 108, p25: 118, p50: 125, p75: 134, p95: 150 },
      female: { p5: 103, p25: 113, p50: 122, p75: 132, p95: 150 },
    },
  },
  {
    minAge: 60,
    maxAge: 120,
    anchors: {
      male: { p5: 114, p25: 124, p50: 133, p75: 143, p95: 160 },
      female: { p5: 115, p25: 126, p50: 136, p75: 147, p95: 166 },
    },
  },
];

// Diastolic blood pressure (mmHg). Peaks in midlife then falls in the elderly.
const DIASTOLIC: PctBand[] = [
  {
    minAge: 18,
    maxAge: 39,
    anchors: {
      male: { p5: 60, p25: 68, p50: 74, p75: 80, p95: 90 },
      female: { p5: 58, p25: 65, p50: 71, p75: 77, p95: 87 },
    },
  },
  {
    minAge: 40,
    maxAge: 59,
    anchors: {
      male: { p5: 66, p25: 74, p50: 80, p75: 86, p95: 96 },
      female: { p5: 62, p25: 70, p50: 76, p75: 82, p95: 92 },
    },
  },
  {
    minAge: 60,
    maxAge: 120,
    anchors: {
      male: { p5: 60, p25: 68, p50: 73, p75: 79, p95: 89 },
      female: { p5: 58, p25: 66, p50: 71, p75: 77, p95: 87 },
    },
  },
];

// Body-mass index (kg/m²). US adult BMI is high; distribution shifts up with age.
const BMI: PctBand[] = [
  {
    minAge: 18,
    maxAge: 39,
    anchors: {
      male: { p5: 20.0, p25: 23.6, p50: 26.6, p75: 30.5, p95: 38.0 },
      female: { p5: 19.2, p25: 22.6, p50: 26.3, p75: 31.6, p95: 41.0 },
    },
  },
  {
    minAge: 40,
    maxAge: 59,
    anchors: {
      male: { p5: 21.5, p25: 25.2, p50: 28.4, p75: 32.2, p95: 39.5 },
      female: { p5: 20.6, p25: 24.3, p50: 28.4, p75: 33.6, p95: 43.0 },
    },
  },
  {
    minAge: 60,
    maxAge: 120,
    anchors: {
      male: { p5: 21.8, p25: 25.4, p50: 28.3, p75: 31.7, p95: 38.0 },
      female: { p5: 21.0, p25: 24.7, p50: 28.2, p75: 32.7, p95: 41.0 },
    },
  },
];

const SOURCE = "Approximate US adult distribution (NHANES-style).";

export const PERCENTILE_METRICS: PctMetricDef[] = [
  { metric: "heart_rate", component: "value", label: "Resting heart rate", unit: "bpm", bands: RESTING_HR, source: SOURCE },
  { metric: "blood_pressure", component: "value", label: "Systolic blood pressure", unit: "mmHg", bands: SYSTOLIC, source: SOURCE },
  { metric: "blood_pressure", component: "value2", label: "Diastolic blood pressure", unit: "mmHg", bands: DIASTOLIC, source: SOURCE },
  { metric: "bmi", component: "value", label: "Body-mass index", unit: "kg/m²", bands: BMI, source: SOURCE },
];

/** The percentile definitions that apply to a given metric_type (0, 1, or 2 — BP has two). */
export function percentileDefsFor(metric: string): PctMetricDef[] {
  return PERCENTILE_METRICS.filter((d) => d.metric === metric);
}

function bandFor(def: PctMetricDef, ageYears: number): PctBand | null {
  return def.bands.find((b) => ageYears >= b.minAge && ageYears <= b.maxAge) ?? null;
}

/**
 * Estimate the percentile (1–99) of `value` against the reference for this metric/sex/age.
 * Piecewise-linear between the five anchors; clamped to [1, 99] beyond p5/p95 (we don't claim
 * precision in the tails). Returns null when there's no band for this age or no sex.
 */
export function percentileFor(
  def: PctMetricDef,
  sex: PctSex | null,
  ageYears: number | null,
  value: number,
): number | null {
  if (sex == null || ageYears == null) return null;
  const band = bandFor(def, ageYears);
  if (!band) return null;
  const a = band.anchors[sex];
  const points: [number, number][] = [
    [a.p5, 5],
    [a.p25, 25],
    [a.p50, 50],
    [a.p75, 75],
    [a.p95, 95],
  ];
  // Strictly beyond the p5/p95 anchors we clamp to the tails; a value EXACTLY on an anchor
  // falls into the interpolation loop below, which returns that anchor's own percentile
  // (e.g. value == p5 → 5th, not 1st).
  if (value < points[0][0]) return 1;
  if (value > points[points.length - 1][0]) return 99;
  for (let i = 0; i < points.length - 1; i++) {
    const [v0, p0] = points[i];
    const [v1, p1] = points[i + 1];
    if (value >= v0 && value <= v1) {
      const frac = v1 === v0 ? 0 : (value - v0) / (v1 - v0);
      return Math.round(p0 + frac * (p1 - p0));
    }
  }
  return 50;
}

/** Median of a numeric list (used to pick the person's "typical" value), or null if empty. */
export function medianOf(values: number[]): number | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

/** Ordinal suffix for a percentile ("70th", "1st", "22nd"). */
export function ordinal(n: number): string {
  const s = ["th", "st", "nd", "rd"];
  const v = n % 100;
  return n + (s[(v - 20) % 10] ?? s[v] ?? s[0]);
}
