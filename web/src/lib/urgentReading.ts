import { metricValueOrNull } from "@/lib/units";
import type { SeriesSummary } from "@/lib/types";

/**
 * The prompt for a very high blood pressure or very low glucose reading. The server decides that a
 * person's LATEST reading is urgent (`measurement_urgency` in app/services/measurement_policy.py);
 * this only decides how long it prompts and what it says. Fixed wording, never a diagnosis.
 *
 * TWIN: Android ui/UrgentReading.kt ↔ iOS UI/UrgentReading.swift, on
 * tests/fixtures/urgent_reading_v1.json.
 */
type Urgency = NonNullable<SeriesSummary["urgency"]>;
type GlucoseUnit = "mg/dL" | "mmol/L";

/** An urgent reading older than this is history, not a prompt. */
export const URGENT_MAX_AGE_HOURS = 48;

export function urgentReadingIsFresh(observedAt: string, nowMs: number): boolean {
  // NaN (an unreadable date) is never fresh.
  return nowMs - Date.parse(observedAt) <= URGENT_MAX_AGE_HOURS * 3_600_000;
}

/** Null for a trigger this version doesn't know. */
export function urgentReadingCopy(trigger: string, glucoseUnit: GlucoseUnit): string | null {
  if (trigger === "bp_very_high") return "Very high reading (180/120 or above). If you feel unwell, get medical help.";
  if (trigger === "glucose_very_low") {
    // Below 3.0 mmol/L is below 54.05 mg/dL: 54 or below in whole mg/dL.
    const limit = glucoseUnit === "mg/dL" ? "54 mg/dL or below" : "below 3.0 mmol/L";
    return `Very low reading (${limit}). If you feel unwell, get medical help.`;
  }
  return null;
}

/** The chart the prompt opens. */
export const urgentReadingMetric = (trigger: string): string =>
  trigger === "glucose_very_low" ? "blood_glucose" : "blood_pressure";

/** The reading behind the prompt. `when` is its formatted date and time. */
export function urgentEvidence(
  u: Pick<Urgency, "trigger" | "value" | "value2">,
  glucoseUnit: GlucoseUnit,
  when: string,
): string {
  const value = u.value ?? 0;
  let reading: string;
  if (u.trigger !== "glucose_very_low") {
    reading = `${Math.round(value)}${u.value2 != null ? `/${Math.round(u.value2)}` : ""} mmHg`;
  } else if (glucoseUnit === "mg/dL") {
    reading = `${Math.round(metricValueOrNull("blood_glucose", value, "mmol/L", "mg/dL") ?? 0)} mg/dL`;
  } else {
    // Cut, not rounded: 2.997 must not read "3".
    reading = `${Math.floor(value * 100 + 1e-6) / 100} mmol/L`;
  }
  return `latest ${reading} · ${when}`;
}

export interface UrgentPrompt {
  id: string;
  memberId: string;
  urgency: Urgency;
}

/** Every prompt to show, newest reading first. `eligible` are the living people on the roster. */
export function urgentPrompts(
  summaries: readonly SeriesSummary[],
  eligible: ReadonlySet<string>,
  nowMs: number,
): UrgentPrompt[] {
  return summaries
    .flatMap(({ complete, member_id: memberId, urgency }) =>
      complete === true && memberId && eligible.has(memberId) && urgency &&
      urgentReadingCopy(urgency.trigger, "mmol/L") !== null && urgentReadingIsFresh(urgency.observed_at, nowMs)
        ? [{ id: `urgent:${memberId}:${urgency.trigger}`, memberId, urgency }]
        : [])
    .sort((a, b) => Date.parse(b.urgency.observed_at) - Date.parse(a.urgency.observed_at) || (a.id < b.id ? -1 : 1));
}
