package com.dossiermd.ui

// Read-budget refusals: DossierMD's own JSON 422 `{"detail":{"code":…}}` for a read
// or check too large to answer. They are answers, never "offline": OfflinePolicy keeps a 422 out
// of the session-ending, vault-fallback and queue paths, and no caller retries them on its own.
// TWIN: web `web/src/lib/readBudgetMessages.ts` ↔ iOS `UI/ReadBudgetMessages.swift`.

private val READ_BUDGET_MESSAGES = mapOf(
    "raw_window_too_large" to "Choose a shorter date range or use hourly or daily views to show this data.",
    "measurement_summary_too_large" to "Choose a shorter date range to calculate this summary.",
    "import_dedup_window_too_large" to "This file spans too much existing history to check for duplicates. Split it into shorter date ranges and try again.",
    "history_page_too_large" to "Choose fewer items per page. You can download the full record from Your data.",
    "invalid_history_cursor" to "This list changed. Reload it from the start.",
    "clinical_history_too_large" to "There is too much lab history to calculate this estimate. Download the full record from Your data.",
    "clinical_text_too_large" to CLINICAL_TEXT_MESSAGE,
)

/** The exact copy for a read-budget refusal; null for anything else (only status 422 qualifies). */
fun readBudgetMessage(status: Int, code: String?): String? =
    if (status == 422 && code != null) READ_BUDGET_MESSAGES[code] else null

/** [readBudgetMessage] for a thrown Retrofit error (reads a body PEEK, so others still see it). */
fun readBudgetMessage(error: Throwable?): String? {
    val http = error as? retrofit2.HttpException ?: return null
    return readBudgetMessage(http.code(), httpDetailCode(http))
}
