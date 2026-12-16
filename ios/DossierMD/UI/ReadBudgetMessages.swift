import Foundation

// Read-budget refusals: DossierMD's own JSON 422 `{"detail":{"code":…}}` for a read
// or check too large to answer. They are answers, never "offline": OfflinePolicy keeps a 422 out
// of the session-ending, vault-fallback and queue paths, and no caller retries them on its own.
// TWIN: web `web/src/lib/readBudgetMessages.ts` ↔ Android `ui/ReadBudgetMessages.kt`.

private let readBudgetMessages: [String: String] = [
    "raw_window_too_large": "Choose a shorter date range or use hourly or daily views to show this data.",
    "measurement_summary_too_large": "Choose a shorter date range to calculate this summary.",
    "import_dedup_window_too_large": "This file spans too much existing history to check for duplicates. Split it into shorter date ranges and try again.",
    "history_page_too_large": "Choose fewer items per page. You can download the full record from Your data.",
    "invalid_history_cursor": "This list changed. Reload it from the start.",
    "clinical_history_too_large": "There is too much lab history to calculate this estimate. Download the full record from Your data.",
    "clinical_text_too_large": CLINICAL_TEXT_MESSAGE,
]

/// The exact copy for a read-budget refusal; nil for anything else (only status 422 qualifies).
func readBudgetMessage(_ status: Int, _ code: String?) -> String? {
    guard status == 422, let code else { return nil }
    return readBudgetMessages[code]
}

/// `readBudgetMessage` for a thrown error.
func readBudgetMessage(_ error: Error?) -> String? {
    guard let api = error as? ApiError else { return nil }
    return readBudgetMessage(api.status, api.structuredDetail?["code"] as? String)
}

/// A settled `LoadState.failed` message that IS a read-budget refusal (`friendlyError` maps them
/// first), so a screen can offer a shorter range instead of a retry that would only repeat it.
func readBudgetRefusal(_ message: String?) -> String? {
    guard let message, readBudgetMessages.values.contains(message) else { return nil }
    return message
}
