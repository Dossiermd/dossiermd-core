/**
 * New clinical free text is at most 16 KiB of UTF-8 per field. A form checks it before
 * sending, keeps the draft and shows `CLINICAL_TEXT_MESSAGE` under the field; the server refuses
 * the same with a 422 `clinical_text_too_large`.
 *
 * Twins: Android `ui/ClinicalText.kt` ↔ iOS `UI/ClinicalText.swift` ↔ server
 * `app/services/clinical_text.py` (`CLINICAL_TEXT_MAX_BYTES`, `CLINICAL_TEXT_MESSAGE`).
 */

export const CLINICAL_TEXT_MAX_BYTES = 16_384;
export const CLINICAL_TEXT_MESSAGE = "This field is too long. Use 16 KiB or less.";

const encoder = new TextEncoder();

/** True when `value` is more than 16 KiB of UTF-8 (null/empty never is). */
export function clinicalTextTooLarge(value: string | null | undefined): boolean {
  if (!value) return false;
  // Characters first (cheap: each is at least one byte), then the encoded length.
  return value.length > CLINICAL_TEXT_MAX_BYTES || encoder.encode(value).length > CLINICAL_TEXT_MAX_BYTES;
}

/** The field error for `value`, or null when it fits. */
export function clinicalTextError(value: string | null | undefined): string | null {
  return clinicalTextTooLarge(value) ? CLINICAL_TEXT_MESSAGE : null;
}

/** The field errors for a write body's free-text fields — checked at the submission boundary,
 *  so nothing is sent while any is set. Keys with no error are absent. */
export function clinicalTextFieldErrors<K extends string>(
  body: Partial<Record<K, unknown>>,
  keys: readonly K[],
): Partial<Record<K, string>> {
  const errors: Partial<Record<K, string>> = {};
  for (const key of keys) {
    const value = body[key];
    if (typeof value === "string" && clinicalTextTooLarge(value)) errors[key] = CLINICAL_TEXT_MESSAGE;
  }
  return errors;
}

/** Every free-text field an immunisation write carries; the manual-dose form exposes only
 *  provider and lot, but its submission checks all four. */
export const IMMUNIZATION_TEXT_FIELDS = ["lot", "provider", "site", "notes"] as const;
