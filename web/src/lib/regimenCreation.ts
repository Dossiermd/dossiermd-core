import { parseNumber } from "@/lib/utils";

/**
 * What the medication and supplement forms check before they save: the dose pair and a course's
 * length. TWIN: Android `ui/RegimenCreation.kt` ↔ iOS `UI/RegimenCreation.swift`, on the same
 * literal vectors (`regimenCreation.test.ts` ↔ `RegimenCreationTest.kt` ↔
 * `RegimenCreationTests.swift`). The dose rule is the server's `validate_regimen_dose`
 * (`app/services/supplement.py`).
 */

export const DOSE_NOT_KNOWN = "Dose not known";
/** The server's own sentence for a half-filled pair (422 `regimen_dose_invalid`). */
export const REGIMEN_DOSE_PROMPT = "Enter an amount and unit, or choose Dose not known.";
export const COURSE_DAYS_REQUIRED = "Enter how many days the course lasts.";

export type RegimenDose = { dose: number | null; dose_unit: string | null };

/** The pair to save: a positive amount with a unit, or two nulls when the dose isn't known. Null
 *  when it is neither, which holds Save. */
export function regimenDose(amount: string, unit: string, unknown: boolean): RegimenDose | null {
  if (unknown) return { dose: null, dose_unit: null };
  const dose = parseNumber(amount);
  const dose_unit = unit.trim();
  return dose !== null && Number.isFinite(dose) && dose > 0 && dose_unit ? { dose, dose_unit } : null;
}

/** A course's length in whole days, 1 to 9999: ASCII digits only. Null for anything else. */
export function parseCourseDays(raw: string): number | null {
  const text = raw.trim();
  return /^[0-9]{1,4}$/.test(text) && Number(text) > 0 ? Number(text) : null;
}

/** The day a course's length counts from: the start of its latest period, so a course started
 *  again counts from that day and not from its first start. ISO dates; null when none is known. */
export function courseStart(startedOn: string | null, spans: { started_on: string }[] | null | undefined): string | null {
  return (spans ?? []).reduce<string | null>((last, s) => (last === null || s.started_on > last ? s.started_on : last), null) ?? startedOn;
}
