/**
 * The report recipient preflight and its one inline error. Pure (no API import:
 * the 422 check is structural over `ApiError`'s fields), so a schedule or doctor-flow form can
 * refuse an obviously malformed address BEFORE it starts a keyed write, and map the server's own
 * recipient field error to the same sentence afterwards. The server stays the full validator and
 * normaliser: the submitted value is never rewritten here.
 *
 * TWIN: Android ui/ReportRecipients.kt ↔ iOS UI/ReportRecipients.swift; vectors (incl. the ONE
 * whitespace set, as code points) in tests/fixtures/report_recipients_v1.json.
 */

export const REPORT_RECIPIENT_ERROR = "Enter an email address, such as doctor@example.com.";

// The fixture's `whitespace` code points — JavaScript's \s / trim set, spelled out so no platform
// substitutes its own Unicode table.
const WS = "\\t\\n\\u000b\\f\\r \\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff";
const CONTROL = /[\u0000-\u001f\u007f]/;
const TRIM = new RegExp(`^[${WS}]+|[${WS}]+$`, "g");
const WRAPPED = /^[^<>]*<([^<>]+)>$/;
const ADDRESS = new RegExp(`^[^${WS}@<>]+@[^${WS}@<>]+\\.[^${WS}@<>]+$`);

/** The inline error for [value], or null when it is plausible (or blank and optional). */
export function reportRecipientError(value: string, required: boolean): string | null {
  if (CONTROL.test(value)) return REPORT_RECIPIENT_ERROR;
  const trimmed = value.replace(TRIM, "");
  if (!trimmed) return required ? REPORT_RECIPIENT_ERROR : null;
  const address = WRAPPED.exec(trimmed)?.[1] ?? trimmed;
  return ADDRESS.test(address) ? null : REPORT_RECIPIENT_ERROR;
}

/** REPORT_RECIPIENT_ERROR only for DossierMD's own JSON 422 whose validation list holds an item
 *  located exactly at ["body", "recipient_email"]; msg/input/ctx are never read or shown. */
export function recipientValidationError(error: unknown): string | null {
  const e = error as { status?: unknown; detail?: unknown; isApiResponse?: unknown } | null;
  if (!e || e.isApiResponse !== true || e.status !== 422 || !Array.isArray(e.detail)) return null;
  const hit = e.detail.some((item) => {
    const loc = (item as { loc?: unknown } | null)?.loc;
    return Array.isArray(loc) && loc.length === 2 && loc[0] === "body" && loc[1] === "recipient_email";
  });
  return hit ? REPORT_RECIPIENT_ERROR : null;
}
