import { normaliseMeasurementUnit } from "@/lib/units";

/**
 * Glucose unit conventions shared by the glucose card and the contract tests. Every
 * figure, share, target and AGP envelope is the server's complete summary (`GlucoseAnalyticsBody`
 * reads it through `summaryForDisplay`); nothing here derives figures from a response any more.
 */

/** The canonical glucose unit: what the card requests in before projecting to the account's unit. */
export const GLUCOSE_DISPLAY_UNIT = "mmol/L";

// The literal consensus cut-points, ascending, in GLUCOSE_DISPLAY_UNIT.
const BAND_THRESHOLDS = [3.0, 3.9, 10.0, 13.9];

/** Literal consensus conventions, separate from canonical value/reference conversion.
 * TWIN: Python measurement_policy.py; Android/iOS glucoseConsensusBands.
 */
export function bandThresholdsIn(unit: string): number[] | null {
  switch (normaliseMeasurementUnit("blood_glucose", unit)) {
    case "mmol/L": return [...BAND_THRESHOLDS];
    case "mg/dL": return [54, 70, 180, 250];
    default: return null;
  }
}
