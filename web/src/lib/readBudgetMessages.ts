/**
 * Read-budget refusals: the server's exact JSON 422s for a read or check that would
 * cost too much, and the one sentence each client shows for them. They are answers, never an
 * outage: none may sign out, raise the offline banner or be retried on their own.
 *
 * Twins: Android `ui/ReadBudgetMessages.kt` ↔ iOS `UI/ReadBudgetMessages.swift`; server codes
 * in `app/services/read_budgets.py` / `app/services/clinical_text.py`. The busy 503
 * `catalogue_busy` is not here: it goes through `foregroundAdmission.ts`.
 */

export const READ_BUDGET_MESSAGES: Readonly<Record<string, string>> = {
  raw_window_too_large: "Choose a shorter date range or use hourly or daily views to show this data.",
  measurement_summary_too_large: "Choose a shorter date range to calculate this summary.",
  import_dedup_window_too_large:
    "This file spans too much existing history to check for duplicates. Split it into shorter date ranges and try again.",
  history_page_too_large: "Choose fewer items per page. You can download the full record from Your data.",
  invalid_history_cursor: "This list changed. Reload it from the start.",
  clinical_history_too_large:
    "There is too much lab history to calculate this estimate. Download the full record from Your data.",
  clinical_text_too_large: "This field is too long. Use 16 KiB or less.",
};

/** The sentence for an exact 422 read-budget refusal, else null. */
export function readBudgetMessage(status: number, code: string | null | undefined): string | null {
  if (status !== 422 || !code) return null;
  return Object.prototype.hasOwnProperty.call(READ_BUDGET_MESSAGES, code) ? READ_BUDGET_MESSAGES[code] : null;
}

/** The refusal code carried by an error's `detail`: `{code}` (session API), `{error: {code}}`
 *  (`/api/v1`), or a pydantic list item's `type` (e.g. `clinical_text_too_large`). */
export function readBudgetCode(detail: unknown): string | null {
  if (Array.isArray(detail)) {
    for (const item of detail) {
      const type = item && typeof item === "object" ? (item as { type?: unknown }).type : undefined;
      if (typeof type === "string" && type in READ_BUDGET_MESSAGES) return type;
    }
    return null;
  }
  if (!detail || typeof detail !== "object") return null;
  const obj = detail as { code?: unknown; error?: unknown };
  if (typeof obj.code === "string") return obj.code;
  if (obj.error && typeof obj.error === "object") {
    const code = (obj.error as { code?: unknown }).code;
    if (typeof code === "string") return code;
  }
  return null;
}

/** `readBudgetMessage` for a thrown error (an `ApiError`-shaped `{status, detail}`), else null. */
export function readBudgetErrorMessage(error: unknown): string | null {
  if (!error || typeof error !== "object") return null;
  const { status, detail } = error as { status?: unknown; detail?: unknown };
  return typeof status === "number" ? readBudgetMessage(status, readBudgetCode(detail)) : null;
}
