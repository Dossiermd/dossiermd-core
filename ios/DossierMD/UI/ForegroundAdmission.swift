import Foundation

// Foreground admission retries: a bounded server lane (password KDF, ZIP builds,
// the parser, or the restore gate) refused with an exact JSON 503 and a Retry-After. The
// kind is decided by the CODE, never by the wait. A 503 stays OfflinePolicy-unreachable
// (session, vault and queue untouched); only its copy and deadline come from here, and a
// mint/reparse is never captured or replayed.
// TWIN: web/src/lib/foregroundAdmission.ts ↔ Android ui/ForegroundAdmission.kt.

enum ForegroundRetryKind: Equatable, Sendable { case busy, unavailable, securityStoreUnavailable }

struct ForegroundRetry: Equatable, Sendable {
    let kind: ForegroundRetryKind
    let code: String
    let wait: AuthRetry
}

let FOREGROUND_BUSY_PREFIX = "This is busy. "
let FOREGROUND_UNAVAILABLE_PREFIX = "This is temporarily unavailable. "

// `kms_busy` is the key service's fair-admission refusal. Still a 503, so it stays
// OfflinePolicy-unreachable: never a session end, a vault wipe or a dropped capture.
private let foregroundBusyCodes: Set<String> = ["kdf_busy", "zip_busy", "parser_busy", "catalogue_busy", "kms_busy"]

/// Copy for a PERSISTED job's busy failure code — no live Retry-After, so no timer;
/// nil for any other code. TWIN: web `foregroundJobMessage` ↔ Android `foregroundJobMessage`.
let FOREGROUND_JOB_BUSY_MESSAGE = "This is busy. Try again shortly."

func foregroundJobMessage(_ code: String?) -> String? {
    guard let code, foregroundBusyCodes.contains(code) else { return nil }
    return FOREGROUND_JOB_BUSY_MESSAGE
}

/// The copy for a FAILED background export, backup or import row. The server stores a
/// fixed value (`export_failed`, `kms_busy`, `zip_busy`, `policy_denied`,
/// `export_authorization_changed`, `recovery_cancelled`, `export_too_large`, `backup_too_large`, and for an import `archive_invalid`,
/// `archive_unsupported`, `archive_too_large`, `archive_source_gone` or a quota code); anything else (an older row's exception
/// text, or no value) reads as one fixed sentence. The stored value itself is never rendered.
/// An older server stored the build-busy sentence instead of `zip_busy`; it reads
/// as the same busy copy.
/// TWIN: web `exportJobErrorMessage` ↔ Android `exportJobErrorMessage`.
let EXPORT_JOB_FAILED_MESSAGE = "This couldn't be completed. Try again."
let LEGACY_BUILD_BUSY_ERROR = "Build is busy. Try again shortly."
let EXPORT_JOB_AUTHORITY_CHANGED_MESSAGE = "Prepare a new archive."
let EXPORT_JOB_RECOVERY_CANCELLED_MESSAGE = "Cancelled during a service restore. Try again."
let EXPORT_JOB_ARCHIVE_INVALID_MESSAGE = "This archive couldn't be read. Export a new archive and try again."
let EXPORT_JOB_ARCHIVE_UNSUPPORTED_MESSAGE =
    "This isn't an archive this version of DossierMD can import. Check you chose a DossierMD archive."
let EXPORT_JOB_ARCHIVE_TOO_LARGE_MESSAGE = "This archive is too large to import here. Ask your operator to raise the limit."
let EXPORT_JOB_SOURCE_GONE_MESSAGE = "The uploaded archive is no longer available. Upload it again."
let EXPORT_JOB_TOO_LARGE_MESSAGE = "This is too large to prepare in the background. Download it directly, or ask your operator to raise the limit."
let EXPORT_JOB_BACKUP_TOO_LARGE_MESSAGE = "This family has more data than one backup can hold. Ask your operator for help."

func exportJobErrorMessage(_ error: String?) -> String {
    if let known = foregroundJobMessage(error) ?? policyDeniedMessage(error) { return known }
    if error == LEGACY_BUILD_BUSY_ERROR { return FOREGROUND_JOB_BUSY_MESSAGE }
    if error == "export_authorization_changed" { return EXPORT_JOB_AUTHORITY_CHANGED_MESSAGE }
    if error == "recovery_cancelled" { return EXPORT_JOB_RECOVERY_CANCELLED_MESSAGE }
    if error == "archive_invalid" { return EXPORT_JOB_ARCHIVE_INVALID_MESSAGE }
    if error == "archive_unsupported" { return EXPORT_JOB_ARCHIVE_UNSUPPORTED_MESSAGE }
    if error == "archive_too_large" { return EXPORT_JOB_ARCHIVE_TOO_LARGE_MESSAGE }
    if error == "archive_source_gone" { return EXPORT_JOB_SOURCE_GONE_MESSAGE }
    if error == "export_too_large" { return EXPORT_JOB_TOO_LARGE_MESSAGE }
    if error == "backup_too_large" { return EXPORT_JOB_BACKUP_TOO_LARGE_MESSAGE }
    // Only the quota refusals an import can raise (QuotaMessages.swift holds the sentences).
    if error == "member_limit_reached" { return MEMBER_LIMIT_MESSAGE }
    if error == "storage_limit_reached" { return STORAGE_LIMIT_MESSAGE }
    if error == "person_creation_limit" { return PERSON_CREATION_LIMIT_MESSAGE }
    return EXPORT_JOB_FAILED_MESSAGE
}

/// Exact status + code only; anything else is not a foreground retry.
func foregroundRetry(_ status: Int, _ code: String?, _ retryAfter: String?, _ responseDate: String?,
                     _ nowEpochSeconds: Double) -> ForegroundRetry? {
    guard status == 503, let code else { return nil }
    if foregroundBusyCodes.contains(code) {
        return ForegroundRetry(kind: .busy, code: code,
            wait: parseAuthRetry(retryAfter, responseDate, nowEpochSeconds, fallbackSeconds: 1))
    }
    switch code {
    case "parser_unavailable":
        return ForegroundRetry(kind: .unavailable, code: code,
            wait: parseAuthRetry(retryAfter, responseDate, nowEpochSeconds, fallbackSeconds: 5))
    case "security_store_unavailable":
        // The fixed five-second wait and sentence, whatever an incidental header says.
        var wait = parseAuthRetry("5", nil, nowEpochSeconds)
        wait.securityStoreUnavailable = true
        return ForegroundRetry(kind: .securityStoreUnavailable, code: code, wait: wait)
    case RESTORE_GATE_BUSY_CODE:
        // Positive delta-seconds, else 1 second (an HTTP-date or invalid header included).
        let seconds = reportRetryDelaySeconds(status, code, retryAfterHeaderSeconds(retryAfter)) ?? 1
        return ForegroundRetry(kind: .busy, code: code, wait: parseAuthRetry(String(seconds), nil, nowEpochSeconds))
    default:
        return nil
    }
}

func foregroundWaitMessage(_ retry: ForegroundRetry, _ formattedDeadline: String) -> String {
    if retry.kind == .securityStoreUnavailable { return SECURITY_STORE_UNAVAILABLE }
    if retry.code == RESTORE_GATE_BUSY_CODE { return RESTORE_GATE_BUSY_MESSAGE }
    let prefix = retry.kind == .busy ? FOREGROUND_BUSY_PREFIX : FOREGROUND_UNAVAILABLE_PREFIX
    return prefix + retryWaitText(retry.wait, formattedDeadline)
}

/// Remaining time from the ORIGINAL receipt deadline; kind and code never change.
func remainingForegroundRetry(_ retry: ForegroundRetry, _ nowEpochSeconds: Double) -> ForegroundRetry {
    ForegroundRetry(kind: retry.kind, code: retry.code, wait: retry.wait.remaining(at: nowEpochSeconds))
}

/// Only DossierMD's own JSON 503 qualifies; the deadline captured at receipt (authHTTPError
/// retains it) is kept instead of re-deriving it from the read time.
func foregroundRetryFromError(_ error: Error, _ nowEpochSeconds: Double) -> ForegroundRetry? {
    guard let api = error as? ApiError, case let .http(status, _, contentType, _, seconds) = api.httpError,
          contentType?.range(of: "json", options: .caseInsensitive) != nil,
          var retry = foregroundRetry(status, errorDetailCode(api), nil, nil, nowEpochSeconds) else { return nil }
    if retry.kind != .securityStoreUnavailable, let seconds, let deadline = api.retryDeadlineEpochSeconds {
        retry = ForegroundRetry(kind: retry.kind, code: retry.code,
            wait: AuthRetry(retryAfterSeconds: seconds, deadlineEpochSeconds: deadline, afterDate: seconds > 86400))
    }
    return retry
}

/// The copy for a recognized foreground refusal at `nowEpochSeconds`, else nil.
func foregroundRetryMessage(_ error: Error, _ nowEpochSeconds: Double = Date().timeIntervalSince1970) -> String? {
    guard let retry = foregroundRetryFromError(error, nowEpochSeconds) else { return nil }
    return foregroundWaitMessage(remainingForegroundRetry(retry, nowEpochSeconds),
        formatAuthDeadline(retry.wait.deadlineEpochSeconds))
}
