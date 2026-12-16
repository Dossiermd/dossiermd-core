/**
 * Pediatric growth-chart reference data + percentile math — client-side, plotted against the
 * child's existing weight/height/head-circumference/BMI measurements. A *curated subset* of the
 * WHO (0–5y) and CDC (2–20y BMI) growth standards: P3 / P50 / P97 bands sampled by age, with the
 * child's percentile estimated by interpolation. This is for tracking + visualisation, NOT a
 * clinical growth assessment — discuss any concern with your pediatrician.
 *
 * TWIN: Android `ui/GrowthScreen.kt` ports this (band tables + math) — keep both in sync.
 * Deferred (tracked as an issue): full LMS tables / exact z-scores, and CDC stature/weight 2–20y.
 */

export type GrowthMetric = "weight" | "height" | "head" | "bmi";
export type Sex = "male" | "female";

export interface Band {
  m: number; // age in months
  p3: number;
  p50: number;
  p97: number;
}

export interface GrowthChartDef {
  metric: GrowthMetric;
  label: string;
  unit: string;
  /** The measurement series this chart reads: metric_type, or "bmi" (derived). */
  source: "weight" | "height" | "head_circumference" | "bmi";
  minMonths: number;
  maxMonths: number;
  bands: Record<Sex, Band[]>;
}

// WHO weight-for-age (kg)
const WHO_WEIGHT_M: Band[] = [
  { m: 0, p3: 2.5, p50: 3.3, p97: 4.4 },
  { m: 1, p3: 3.4, p50: 4.5, p97: 5.8 },
  { m: 2, p3: 4.4, p50: 5.6, p97: 7.1 },
  { m: 3, p3: 5.1, p50: 6.4, p97: 8.0 },
  { m: 6, p3: 6.4, p50: 7.9, p97: 9.8 },
  { m: 9, p3: 7.1, p50: 8.9, p97: 11.0 },
  { m: 12, p3: 7.7, p50: 9.6, p97: 11.8 },
  { m: 18, p3: 8.8, p50: 10.9, p97: 13.5 },
  { m: 24, p3: 9.7, p50: 12.2, p97: 15.3 },
  { m: 36, p3: 11.3, p50: 14.3, p97: 18.3 },
  { m: 48, p3: 12.7, p50: 16.3, p97: 21.2 },
  { m: 60, p3: 14.1, p50: 18.3, p97: 24.2 },
];
const WHO_WEIGHT_F: Band[] = [
  { m: 0, p3: 2.4, p50: 3.2, p97: 4.2 },
  { m: 1, p3: 3.2, p50: 4.2, p97: 5.5 },
  { m: 2, p3: 4.0, p50: 5.1, p97: 6.6 },
  { m: 3, p3: 4.6, p50: 5.8, p97: 7.5 },
  { m: 6, p3: 5.7, p50: 7.3, p97: 9.3 },
  { m: 9, p3: 6.5, p50: 8.2, p97: 10.5 },
  { m: 12, p3: 7.0, p50: 8.9, p97: 11.5 },
  { m: 18, p3: 8.1, p50: 10.2, p97: 13.2 },
  { m: 24, p3: 9.0, p50: 11.5, p97: 14.8 },
  { m: 36, p3: 10.8, p50: 13.9, p97: 18.1 },
  { m: 48, p3: 12.3, p50: 15.9, p97: 21.5 },
  { m: 60, p3: 13.7, p50: 18.0, p97: 24.9 },
];
// WHO length/height-for-age (cm)
const WHO_HEIGHT_M: Band[] = [
  { m: 0, p3: 46.3, p50: 49.9, p97: 53.4 },
  { m: 1, p3: 51.1, p50: 54.7, p97: 58.4 },
  { m: 2, p3: 54.7, p50: 58.4, p97: 62.2 },
  { m: 3, p3: 57.6, p50: 61.4, p97: 65.3 },
  { m: 6, p3: 63.3, p50: 67.6, p97: 71.9 },
  { m: 9, p3: 67.5, p50: 72.0, p97: 76.5 },
  { m: 12, p3: 71.0, p50: 75.7, p97: 80.5 },
  { m: 18, p3: 76.9, p50: 82.3, p97: 87.7 },
  { m: 24, p3: 81.7, p50: 87.8, p97: 93.9 },
  { m: 36, p3: 88.7, p50: 96.1, p97: 103.5 },
  { m: 48, p3: 94.9, p50: 103.3, p97: 111.7 },
  { m: 60, p3: 100.7, p50: 110.0, p97: 119.2 },
];
const WHO_HEIGHT_F: Band[] = [
  { m: 0, p3: 45.6, p50: 49.1, p97: 52.7 },
  { m: 1, p3: 50.0, p50: 53.7, p97: 57.4 },
  { m: 2, p3: 53.2, p50: 57.1, p97: 61.1 },
  { m: 3, p3: 55.8, p50: 59.8, p97: 63.9 },
  { m: 6, p3: 61.2, p50: 65.7, p97: 70.3 },
  { m: 9, p3: 65.3, p50: 70.1, p97: 75.0 },
  { m: 12, p3: 68.9, p50: 74.0, p97: 79.2 },
  { m: 18, p3: 74.9, p50: 80.7, p97: 86.5 },
  { m: 24, p3: 80.0, p50: 86.4, p97: 92.9 },
  { m: 36, p3: 87.4, p50: 95.1, p97: 102.7 },
  { m: 48, p3: 94.1, p50: 102.7, p97: 111.3 },
  { m: 60, p3: 99.9, p50: 109.4, p97: 118.9 },
];
// WHO head-circumference-for-age (cm)
const WHO_HEAD_M: Band[] = [
  { m: 0, p3: 32.1, p50: 34.5, p97: 36.9 },
  { m: 1, p3: 35.1, p50: 37.3, p97: 39.5 },
  { m: 2, p3: 36.9, p50: 39.1, p97: 41.3 },
  { m: 3, p3: 38.3, p50: 40.5, p97: 42.7 },
  { m: 6, p3: 41.5, p50: 43.3, p97: 45.2 },
  { m: 9, p3: 43.5, p50: 45.2, p97: 46.9 },
  { m: 12, p3: 44.8, p50: 46.1, p97: 47.5 },
  { m: 18, p3: 45.8, p50: 47.4, p97: 48.6 },
  { m: 24, p3: 46.6, p50: 48.3, p97: 49.5 },
  { m: 36, p3: 47.6, p50: 49.5, p97: 50.8 },
  { m: 48, p3: 48.3, p50: 50.2, p97: 51.6 },
  { m: 60, p3: 48.8, p50: 50.7, p97: 52.2 },
];
const WHO_HEAD_F: Band[] = [
  { m: 0, p3: 31.7, p50: 33.9, p97: 36.1 },
  { m: 1, p3: 34.3, p50: 36.5, p97: 38.4 },
  { m: 2, p3: 36.0, p50: 38.3, p97: 40.2 },
  { m: 3, p3: 37.4, p50: 39.5, p97: 41.7 },
  { m: 6, p3: 40.3, p50: 42.2, p97: 44.0 },
  { m: 9, p3: 42.3, p50: 44.0, p97: 45.8 },
  { m: 12, p3: 43.5, p50: 44.9, p97: 46.3 },
  { m: 18, p3: 44.6, p50: 46.2, p97: 47.7 },
  { m: 24, p3: 45.5, p50: 47.2, p97: 48.7 },
  { m: 36, p3: 46.5, p50: 48.3, p97: 49.9 },
  { m: 48, p3: 47.2, p50: 49.1, p97: 50.7 },
  { m: 60, p3: 47.7, p50: 49.6, p97: 51.3 },
];
// CDC BMI-for-age (kg/m²)
const CDC_BMI_M: Band[] = [
  { m: 24, p3: 14.7, p50: 16.6, p97: 18.4 },
  { m: 48, p3: 13.9, p50: 15.8, p97: 17.6 },
  { m: 72, p3: 13.7, p50: 15.5, p97: 18.0 },
  { m: 96, p3: 13.8, p50: 16.0, p97: 20.0 },
  { m: 120, p3: 14.2, p50: 16.8, p97: 22.6 },
  { m: 144, p3: 14.9, p50: 17.9, p97: 25.0 },
  { m: 168, p3: 15.7, p50: 19.2, p97: 27.6 },
  { m: 192, p3: 16.8, p50: 20.5, p97: 29.5 },
  { m: 216, p3: 17.7, p50: 21.5, p97: 30.9 },
  { m: 240, p3: 18.4, p50: 22.4, p97: 31.9 },
];
const CDC_BMI_F: Band[] = [
  { m: 24, p3: 14.4, p50: 16.4, p97: 18.3 },
  { m: 48, p3: 13.6, p50: 15.5, p97: 18.0 },
  { m: 72, p3: 13.5, p50: 15.3, p97: 18.8 },
  { m: 96, p3: 13.7, p50: 15.9, p97: 21.0 },
  { m: 120, p3: 14.2, p50: 16.9, p97: 23.3 },
  { m: 144, p3: 15.0, p50: 18.0, p97: 25.2 },
  { m: 168, p3: 15.9, p50: 19.0, p97: 27.0 },
  { m: 192, p3: 16.8, p50: 19.9, p97: 28.9 },
  { m: 216, p3: 17.5, p50: 20.6, p97: 30.3 },
  { m: 240, p3: 18.0, p50: 21.0, p97: 31.5 },
];

export const GROWTH_CHARTS: GrowthChartDef[] = [
  {
    metric: "weight",
    label: "Weight-for-age",
    unit: "kg",
    source: "weight",
    minMonths: 0,
    maxMonths: 60,
    bands: { male: WHO_WEIGHT_M, female: WHO_WEIGHT_F },
  },
  {
    metric: "height",
    label: "Length/height-for-age",
    unit: "cm",
    source: "height",
    minMonths: 0,
    maxMonths: 60,
    bands: { male: WHO_HEIGHT_M, female: WHO_HEIGHT_F },
  },
  {
    metric: "head",
    label: "Head circumference-for-age",
    unit: "cm",
    source: "head_circumference",
    minMonths: 0,
    maxMonths: 60,
    bands: { male: WHO_HEAD_M, female: WHO_HEAD_F },
  },
  {
    metric: "bmi",
    label: "BMI-for-age",
    unit: "kg/m²",
    source: "bmi",
    minMonths: 24,
    maxMonths: 240,
    bands: { male: CDC_BMI_M, female: CDC_BMI_F },
  },
];

/**
 * Months between a DOB and a later date (both ISO), as a month difference plus a SIGNED day
 * fraction — e.g. 2024-03-20 → 2024-05-10 is 2 + (10-20)/30 = 1.667 months (true age 51 days).
 *
 * Do NOT reintroduce a `if (t.getDate() < b.getDate()) m -= 1` line above the fraction: that
 * removes the partial month TWICE, and the resulting ~1-month age error moves an infant's
 * percentile by tens of points where the WHO curves are steepest. A p50 5.24 kg boy at 1.68
 * months was reported as ~94th. Twin of Android/iOS `monthsBetween`.
 */
export function monthsBetween(birthIso: string, atIso: string): number {
  const b = new Date(`${birthIso}T00:00:00`);
  const t = new Date(`${atIso}T00:00:00`);
  const m = (t.getFullYear() - b.getFullYear()) * 12 + (t.getMonth() - b.getMonth());
  return Math.max(0, m + (t.getDate() - b.getDate()) / 30);
}

function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * t;
}

/** Interpolate a band {p3,p50,p97} at an arbitrary age (months), clamped to the table range. */
export function bandAt(bands: Band[], months: number): Band {
  if (months <= bands[0].m) return bands[0];
  if (months >= bands[bands.length - 1].m) return bands[bands.length - 1];
  for (let i = 1; i < bands.length; i++) {
    if (months <= bands[i].m) {
      const lo = bands[i - 1];
      const hi = bands[i];
      const t = (months - lo.m) / (hi.m - lo.m);
      return {
        m: months,
        p3: lerp(lo.p3, hi.p3, t),
        p50: lerp(lo.p50, hi.p50, t),
        p97: lerp(lo.p97, hi.p97, t),
      };
    }
  }
  return bands[bands.length - 1];
}

/**
 * A rough percentile (0–100) for `value` at `months`, interpolating between the P3/P50/P97
 * bands (treating them as 3rd/50th/97th). Approximate — for a precise z-score we'd need the LMS
 * parameters (a follow-up). Returns null if age is outside the chart range.
 */
export function estimatePercentile(
  chart: GrowthChartDef,
  sex: Sex,
  months: number,
  value: number,
): number | null {
  if (months < chart.minMonths || months > chart.maxMonths) return null;
  const b = bandAt(chart.bands[sex], months);
  if (value <= b.p3) return Math.max(1, Math.round((value / b.p3) * 3));
  if (value >= b.p97) return Math.min(99, 97 + Math.round(((value - b.p97) / b.p97) * 3));
  if (value < b.p50) return Math.round(lerp(3, 50, (value - b.p3) / (b.p50 - b.p3)));
  return Math.round(lerp(50, 97, (value - b.p50) / (b.p97 - b.p50)));
}

export function percentileLabel(p: number | null): string {
  if (p == null) return "—";
  const suffix =
    p % 10 === 1 && p % 100 !== 11
      ? "st"
      : p % 10 === 2 && p % 100 !== 12
        ? "nd"
        : p % 10 === 3 && p % 100 !== 13
          ? "rd"
          : "th";
  return `${p}${suffix} percentile`;
}
