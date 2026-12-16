import Foundation

// Quota, family and person-churn refusals. Capacity, never authority: none is a
// JSON 401/403, so none may end a session, wipe the vault or drop a queued write. Exact status +
// code pairs only — the same code at another status, an unknown code, a role 403 or a proxy's
// HTML page is not a quota refusal.
// TWIN: web/src/lib/quotaMessages.ts ↔ android/app/src/main/java/com/dossiermd/ui/QuotaMessages.kt;
// server app/schemas/quota.py. Vectors: tests/fixtures/quota_messages_v1.json.

let MEMBER_LIMIT_MESSAGE =
    "This family has reached its person limit. Remove a person you no longer track, or ask your operator to raise the limit."
let USER_LIMIT_MESSAGE = "This family has reached its login limit. Ask your operator to raise the limit."
let STORAGE_LIMIT_MESSAGE =
    "This family has reached its storage limit. Free up space or ask your operator to raise the limit."
let FAMILY_ALREADY_EXISTS_MESSAGE =
    "This account already belongs to a family. To join or manage a different household, use a separate login."
let PERSON_CREATION_LIMIT_MESSAGE = "You have reached today's limit of 20 new people."

private let QUOTA_REFUSALS: [String: (status: Int, message: String)] = [
    "member_limit_reached": (409, MEMBER_LIMIT_MESSAGE),
    "user_limit_reached": (409, USER_LIMIT_MESSAGE),
    "storage_limit_reached": (413, STORAGE_LIMIT_MESSAGE),
    "family_already_exists": (409, FAMILY_ALREADY_EXISTS_MESSAGE),
    "person_creation_limit": (429, PERSON_CREATION_LIMIT_MESSAGE),
]

/// The fixed sentence for an exact quota refusal, else nil.
func quotaMessage(_ status: Int, _ code: String?) -> String? {
    guard let code, let entry = QUOTA_REFUSALS[code], entry.status == status else { return nil }
    return entry.message
}

/// The fixed message and, for the daily person limit only, the server's own wait in the shared
/// wording. Never a hard-coded wait; nothing is resent when it ends.
func quotaRefusalText(_ status: Int, _ code: String?, _ wait: AuthRetry?, _ formattedDeadline: String) -> String? {
    guard let message = quotaMessage(status, code) else { return nil }
    guard status == 429, let wait else { return message }
    return "\(message) \(retryWaitText(wait, formattedDeadline))"
}

/// DossierMD's own JSON quota refusal on `error`, else nil. Nothing was stored, so a keyed form
/// keeps its values and key: the 409s are not a spent key.
func quotaRefusalOf(_ error: Error?) -> String? {
    guard let api = (error as? ApiError)?.httpError,
          OfflinePolicy.isApiRejection(api, statusCodes: [409, 413, 429]) else { return nil }
    return quotaMessage(api.status, api.structuredDetail?["code"] as? String)
}

/// The copy for a quota refusal at `now`, with the 429's remaining receipt-anchored wait.
func quotaRefusalMessage(_ error: Error, _ now: Double = Date().timeIntervalSince1970) -> String? {
    guard quotaRefusalOf(error) != nil, let api = (error as? ApiError)?.httpError else { return nil }
    let wait = authRetry(error, now)
    return quotaRefusalText(api.status, api.structuredDetail?["code"] as? String, wait?.remaining(at: now),
                            wait.map { formatAuthDeadline($0.deadlineEpochSeconds) } ?? "")
}
