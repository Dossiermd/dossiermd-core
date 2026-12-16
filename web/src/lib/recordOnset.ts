/*
 * Typed age at onset of a record.
 *
 * TWINS: Android `ui/RecordOnset.kt` ↔ iOS `UI/RecordOnset.swift` (server: the display copy is
 * documented in `app/services/record_onset.py`). Same names, same rules, same copy.
 *
 * The age is completed years (0–130) with a precision: `years` (exact) or `approximate`.
 * Anything else — a null age, `unknown`, a missing field (old payloads and archives), an
 * out-of-range or fractional age — reads as unknown. Never derived from a date of birth, and
 * never turned into a date. Pure: a viewer build input.
 */

export type OnsetPrecision = "years" | "approximate" | "unknown";

export interface RecordOnsetFields {
  onset_age_years?: number | null;
  onset_age_precision?: OnsetPrecision | string | null;
}

/** Exact copy shared with the native twins. */
export const ONSET_COPY = {
  field: "Age at onset",
  exact: "Exact age",
  approximate: "Approximate age",
  unknown: "I don't know",
  ageField: "Age in years",
  invalid: "Enter an age from 0 to 130, or choose unknown.",
  hereditary: "Relevant to blood relatives",
  hereditaryHint:
    "This can help blood relatives understand their family history. Keep private still controls whether it can be shared.",
} as const;

export const MAX_ONSET_AGE = 130;

/** The two reserved detail keys the server keeps the onset under. */
export const RESERVED_ONSET_KEYS = ["onset_age_years", "onset_age_precision"] as const;

const validAge = (age: unknown): age is number =>
  typeof age === "number" && Number.isInteger(age) && age >= 0 && age <= MAX_ONSET_AGE;

/** "Onset at age 42", "Onset around age 42", or "Onset age unknown". */
export function onsetAgeLabel(value: RecordOnsetFields): string {
  const age = value.onset_age_years;
  if (!validAge(age)) return "Onset age unknown";
  if (value.onset_age_precision === "years") return `Onset at age ${age}`;
  if (value.onset_age_precision === "approximate") return `Onset around age ${age}`;
  return "Onset age unknown";
}

/** A typed age: one to three ASCII digits (the server's raw rule), 0..130, nothing trimmed;
 *  else null. */
export function parseOnsetAge(text: string): number | null {
  if (!/^[0-9]{1,3}$/.test(text)) return null;
  const age = parseInt(text, 10);
  return validAge(age) ? age : null;
}

/** The editor's error copy, or null when the onset can be saved. */
export function onsetFormError(precision: OnsetPrecision, ageText: string): string | null {
  if (precision === "unknown") return null;
  return parseOnsetAge(ageText) === null ? ONSET_COPY.invalid : null;
}

/** The stored onset as the editor's precision (unknown when anything is off). */
export function onsetPrecisionOf(value: RecordOnsetFields): OnsetPrecision {
  if (!validAge(value.onset_age_years)) return "unknown";
  return value.onset_age_precision === "years" || value.onset_age_precision === "approximate"
    ? value.onset_age_precision
    : "unknown";
}

/** `details` without the reserved onset keys — clients send the typed fields instead. */
export function stripReservedOnsetKeys<V>(details: Record<string, V> | null | undefined): Record<string, V> {
  const out: Record<string, V> = {};
  for (const [k, v] of Object.entries(details ?? {})) {
    if (!(RESERVED_ONSET_KEYS as readonly string[]).includes(k)) out[k] = v;
  }
  return out;
}

/** Record types whose editor offers "Age at onset". A record of another type that already
 *  carries a known onset shows it too, so it can be corrected or cleared. */
export const ONSET_RECORD_TYPES: readonly string[] = ["condition", "family_history"];

export function showsOnsetField(type: string, existing?: RecordOnsetFields | null): boolean {
  return ONSET_RECORD_TYPES.includes(type) || (!!existing && onsetPrecisionOf(existing) !== "unknown");
}
