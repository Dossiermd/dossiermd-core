import SwiftUI
import CoreFoundation

// Port of android ui/Roles.kt.

/// Role-based write gating — the iOS twin of `web/src/lib/roles.ts` / Android ui/Roles.kt
/// (keep in lockstep). A read-only **viewer** membership gets no write affordances anywhere:
/// EVERY trigger site (add buttons, edit/delete actions, log controls, upload, sync) checks
/// [canEdit] — never `Session.role` directly — so a future demo/"disabled" mode has this ONE
/// seam. [canManage] additionally gates family management (invites, role changes,
/// integration connect).
func canEdit(_ session: Session) -> Bool { session.canEdit }

func canManage(_ session: Session) -> Bool { session.canManage }

// Twins: web/src/lib/roles.ts ↔ Android ui/Roles.kt; server app/services/units.py.
func canManageMembership(_ actor: String?, _ target: String?) -> Bool {
    actor == "owner" || (actor == "admin" && (target == "member" || target == "viewer"))
}

// Twins: web/src/lib/roles.ts ↔ Android ui/Roles.kt; server app/services/invitations.py.
func canManageInvitation(_ actor: String?, _ target: String) -> Bool {
    actor == "owner" || (actor == "admin" && target != "owner")
}

/// Patient-friendly role names — twin of `roleLabel` in web/src/lib/roles.ts.
func roleLabel(_ role: String) -> String {
    switch role {
    case "owner": return "Owner"
    case "admin": return "Admin"
    case "member": return "Can edit"
    case "viewer": return "View only"
    default: return role.prefix(1).uppercased() + String(role.dropFirst())
    }
}

/// What a role may do, in one line. Twins: web/src/lib/roles.ts ↔ Android ui/Roles.kt.
func membershipAccessSummary(_ role: String) -> String {
    switch role {
    case "owner": return "Full access; manages this family"
    case "admin": return "Manages users and family records"
    case "member": return "Adds and changes family records"
    case "viewer": return "Reads family records"
    default: return "Family access"
    }
}

/// Shown before inviting anyone. Twins: web/src/lib/roles.ts ↔ Android ui/Roles.kt.
let INVITE_ACCESS_NOTE =
    "Everyone who joins can read all of this family's records, including ones marked private. A person's own journal stays private unless they share it."

/// The friendly line shown wherever a viewer's read-only access needs explaining
/// (and the 403 fallback in [friendlyWriteError]). Twin of the web copy.
let VIEW_ONLY_MESSAGE = "You have view-only access to this family"

/// What every form says when the write could not reach the server at all. Plain, and it never
/// claims the draft is gone — the form keeps it. Twin: Android ui/Roles.kt `OFFLINE_WRITE_MESSAGE`.
let OFFLINE_WRITE_MESSAGE = "You're offline and this needs a connection. Your details are still here."
/// The app lock came before the request was sent ([isAppLocked]). Twin: Android ui/Roles.kt.
let APP_LOCKED_WRITE_MESSAGE = "The app locked before this was sent. Your details are still here. Try again."

// Twins: web/src/components/BackgroundExports.tsx ↔ android/app/src/main/java/com/dossiermd/ui/Roles.kt.
let EXPORT_DELETE_RETRY_MESSAGE = "We couldn't delete this export yet; please try again shortly."

// Twins: web lib/targetPolicy.ts ↔ Android ui/Roles.kt. Display copy, never authority.
let POLICY_DENIED_MESSAGE = "This action is no longer available for this family."
func policyDeniedMessage(_ reason: String?) -> String? {
    reason == "policy_denied" || reason == "feature not available" || reason == POLICY_DENIED_MESSAGE ? POLICY_DENIED_MESSAGE : nil
}

/// Map an API failure to a user-facing message: no answer at all reads as
/// [OFFLINE_WRITE_MESSAGE], a 403 from a read-only (viewer) membership as a plain sentence
/// instead of "HTTP 403", and a refusal as DossierMD's own `detail` — or, when there is none (a
/// proxy's HTML 503), the caller's [fallback], never a status line. One mapper, reused by every
/// error path that surfaces the error message.
// TWIN: Android ui/Roles.kt friendlyWriteError (:44-73)
// Twins: web lib/api.ts ↔ Android ui/Roles.kt. Hub forms retain HubCopy.
func privateEgressMessage(_ status: Int, _ code: String?, action: String = "share") -> String? {
    guard status == 409 && code == "private_source" else { return nil }
    return action == "processing" ? "This document contains private information and cannot be processed."
        : "This item contains private information and cannot be shared."
}

func privateProcessingMessage(_ error: Error) -> String? {
    guard let api = error as? ApiError, case let .http(status, body, _, _, _) = api.httpError,
          let data = body.data(using: .utf8),
          let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let detail = object["detail"] as? [String: Any] else { return nil }
    return privateEgressMessage(status, detail["code"] as? String, action: "processing")
}

func friendlyWriteError(_ e: Error, _ fallback: String) -> String {
    // A declined sharing proof, or any other refusal that says what happened itself.
    if let refusal = e as? LocalWriteRefusal { return refusal.message }
    if e is VaultKeysChangedError { return VAULT_KEYS_CHANGED }
    // `isTransportFailure` excludes `URLError(.cancelled)`: a view that left is not offline.
    if isAppLocked(e) { return APP_LOCKED_WRITE_MESSAGE }
    if OfflinePolicy.isTransportFailure(e) { return OFFLINE_WRITE_MESSAGE }
    // An exact foreground admission 503 (busy KDF/ZIP/parser lane) says so, with its wait.
    if let busy = foregroundRetryMessage(e) { return busy }
    if let held = securityHoldMessage(e) { return held }
    // An exact quota/family/churn refusal — fixed copy, plus the server's own wait for the
    // daily person limit. Capacity, never a session end. TWIN: web api.ts ↔ Android ui/Roles.kt.
    if let quota = quotaRefusalMessage(e) { return quota }
    if let api = e as? ApiError, case let .http(status, body, _, _, _) = api.httpError {
        if let data = body.data(using: .utf8),
           let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let detail = object["detail"] as? [String: Any],
           let message = privateEgressMessage(status, detail["code"] as? String) { return message }
        if status == 409, let data = body.data(using: .utf8),
           let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let detail = object["detail"] as? [String: Any],
           detail["code"] as? String == CONDITION_EXISTS_CODE { return CONDITION_EXISTS_MESSAGE }
        if status == 422, let data = body.data(using: .utf8),
           let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let detail = object["detail"] as? [String: Any],
           detail["code"] as? String == "invalid_emergency_contact" { return EMERGENCY_CONTACT_NEEDS }
        if status == 503 && api.detail == "artifact_cleanup_deferred" { return EXPORT_DELETE_RETRY_MESSAGE }
        if status == 409 && api.detail == "export_authority_changed" { return "Prepare a new archive." }
        if api.detail?.hasPrefix("person_reserved") == true { return PERSON_RESERVED_COPY }
        if let denied = policyDeniedMessage(api.detail) { return denied }
        if status == 403 && body.contains("read-only access") { return VIEW_ONLY_MESSAGE }
        if status == 422, let refusal = measurementRefusalFromBody(body) { return measurementRefusalMessage(refusal) }
        if status == 422, refusedAsFuture(body) { return READING_CLOCK_AHEAD }
        // Malware-scan rejection on any file-ingest path (twin of the web api.ts remap).
        if body.contains("malware_detected") { return "This file failed a malware scan and was not saved." }
        if body.contains("malware_scanner_unavailable") {
            return "Couldn't scan the file for malware — please try again shortly."
        }
        // 409 file_scan_pending / 410 file_blocked: exact codes only (twin of the web api.ts remap).
        if let scan = scanErrorMessage(status, api.detail) { return scan }
        // Structured hub conflicts carry a message; httpDetail stays raw for machine-token callers.
        if let data = body.data(using: .utf8),
           let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let detail = object["detail"] as? [String: Any],
           let message = detail["message"] as? String, !message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return message.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        // A 422 list's sentences (never its `input`, which can hold what was typed).
        return api.detail ?? (status == 422 ? serverDetail(body) : nil) ?? fallback
    }
    let message = friendlyError(e)
    return message.isEmpty ? fallback : message
}

// Twins: Android ui/Roles.kt serverDetail/validationMessage. httpDetail stays raw for machine tokens.
func serverDetail(_ body: String) -> String? {
    // Typed measurement refusals also reach durable capture receipts after registry drift.
    if let refusal = measurementRefusalFromBody(body) { return measurementRefusalMessage(refusal) }
    if refusedAsFuture(body) { return READING_CLOCK_AHEAD }
    guard let data = body.data(using: .utf8),
          let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let detail = root["detail"] else { return nil }
    if let entries = detail as? [Any] {
        let lines = entries.compactMap { validationMessage($0) }
        return lines.isEmpty ? nil : lines.joined(separator: "\n")
    }
    if let object = detail as? [String: Any] { return primitiveDetail(object["message"]) }
    return primitiveDetail(detail)
}

private func primitiveDetail(_ value: Any?) -> String? {
    let text: String
    if let string = value as? String { text = string }
    else if let number = value as? NSNumber {
        text = CFGetTypeID(number) == CFBooleanGetTypeID()
            ? (number.boolValue ? "true" : "false") : number.stringValue
    } else { return nil }
    let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
    return trimmed.isEmpty ? nil : trimmed
}

private func validationMessage(_ item: Any) -> String? {
    guard let entry = item as? [String: Any] else { return primitiveDetail(item) }
    guard let message = primitiveDetail(entry["msg"]) else { return nil }
    guard let field = (entry["loc"] as? [Any])?.last as? String,
          !["body", "query", "path", "header", "cookie"].contains(field) else { return message }
    let label = field.replacingOccurrences(of: "_", with: " ")
    return "\(label.prefix(1).uppercased())\(label.dropFirst()): \(message)"
}

// Report/link availability. Twins (byte-identical): web src/lib/reportAvailability.ts
// ↔ Android ui/Roles.kt + data/Network.kt; server report_share.REPORT_UNAVAILABLE + share_link.LINK_UNAVAILABLE.
let REPORT_UNAVAILABLE_MESSAGE = "This report is unavailable."
let LINK_UNAVAILABLE_MESSAGE = "This link has expired or is unavailable."
let RESTORE_REPLAY_MESSAGE = "Your records are being restored. Please try again shortly."
let RESTORE_GATE_BUSY_MESSAGE = "The service is busy. Please try again shortly."
let REPORT_RETRY_LABEL = "Try again"
let RESTORE_REPLAY_CODE = "restore_replay_pending"
let RESTORE_GATE_BUSY_CODE = "restore_gate_busy"

/// Fixed copy for a report/link operation's refusal, or nil for an unrelated failure. 404/410 are
/// terminal; only the exact recovery / busy 503s are temporary; `410 file_blocked` is a scan state.
func reportAvailabilityMessage(_ status: Int, _ code: String?, publicLink: Bool) -> String? {
    if status == 503 && code == RESTORE_REPLAY_CODE { return RESTORE_REPLAY_MESSAGE }
    if status == 503 && code == RESTORE_GATE_BUSY_CODE { return RESTORE_GATE_BUSY_MESSAGE }
    if status == 404 || (status == 410 && code != "file_blocked") {
        return publicLink ? LINK_UNAVAILABLE_MESSAGE : REPORT_UNAVAILABLE_MESSAGE
    }
    return nil
}

/// Seconds before an explicit retry is offered (exact recovery/busy only): a finite positive delta
/// rounded up, else 5 s replay / 1 s busy. nil for every other failure.
func reportRetryDelaySeconds(_ status: Int, _ code: String?, _ retryAfterSeconds: Double?) -> Int? {
    let fallback: Int
    if status == 503 && code == RESTORE_REPLAY_CODE { fallback = 5 }
    else if status == 503 && code == RESTORE_GATE_BUSY_CODE { fallback = 1 }
    else { return nil }
    guard let seconds = retryAfterSeconds, seconds.isFinite, seconds > 0 else { return fallback }
    return Int(seconds.rounded(.up))
}

/// Retry-After as delta-seconds (ASCII digits only); an HTTP-date or anything else is absent.
func retryAfterHeaderSeconds(_ header: String?) -> Double? {
    let value = (header ?? "").trimmingCharacters(in: .whitespaces)
    guard (1...9).contains(value.count), value.unicodeScalars.allSatisfy({ ("0"..."9").contains($0) }),
          let seconds = Int(value) else { return nil }
    return TimeInterval(seconds)
}

/// The structured `detail.code`, or a bare string detail token.
func errorDetailCode(_ error: ApiError) -> String? {
    error.structuredDetail?["code"] as? String ?? {
        guard let data = error.body.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return object["detail"] as? String
    }()
}

/// Exactly the recovery or busy 503 — matched before generic 5xx/unreachable handling.
func isRestoreRefusal(_ error: ApiError) -> Bool {
    let code = errorDetailCode(error)
    return (error.status == 503 && code == RESTORE_REPLAY_CODE) || (error.status == 503 && code == RESTORE_GATE_BUSY_CODE)
}

/// An exact JSON foreground-admission 503, kept typed so a dialog shows its deadline,
/// never Offline. Twin: Android `data/Network.kt` `isForegroundRefusal`.
func isForegroundRefusal(_ error: ApiError) -> Bool {
    guard error.status == 503, let code = errorDetailCode(error) else { return false }
    return ["kdf_busy", "zip_busy", "parser_busy", "parser_unavailable", "security_store_unavailable",
            "kms_busy"]
        .contains(code)
}

/// The SSE stream's fixed recovery frame (`event: recovery`, app/api/events.py): the reconnect
/// floor in seconds, or nil for anything else. Only the two exact codes; a finite positive delay
/// rounded up, else 5 s replay / 1 s busy. Twins: web lib/reportAvailability.ts
/// `recoveryFrameDelaySeconds` ↔ Android ui/Roles.kt `recoveryFrameDelaySeconds`.
func recoveryFrameDelaySeconds(_ data: String) -> Int? {
    guard let bytes = data.data(using: .utf8),
          let frame = try? JSONSerialization.jsonObject(with: bytes) as? [String: Any],
          let code = frame["code"] as? String else { return nil }
    let status: Int
    if code == RESTORE_REPLAY_CODE { status = 503 }
    else if code == RESTORE_GATE_BUSY_CODE { status = 503 }
    else { return nil }
    // A JSON string ("9") is not a number: NSNumber only, never a Bool.
    var delay: Double?
    if let number = frame["retry_after_seconds"] as? NSNumber,
       CFGetTypeID(number) != CFBooleanGetTypeID() {
        delay = number.doubleValue
    }
    return reportRetryDelaySeconds(status, code, delay)
}

/// A refused stream-ticket mint's reconnect floor in seconds: the exact recovery or busy
/// 503 only (never a session-ending answer), else nil. Twin of web/Android `recoveryRefusalDelaySeconds`.
func recoveryRefusalDelaySeconds(_ error: Error) -> Int? {
    guard let api = error as? ApiError else { return nil }
    return reportRetryDelaySeconds(api.status, errorDetailCode(api), api.retryAfterSeconds)
}

/// A report refusal: fixed copy, plus the wait before "Try again" (nil = terminal).
struct ReportRefusal: Equatable {
    let message: String
    let retryAfterSeconds: Int?
}

/// Read a refusal from a failed report/link request, or nil (cancellation and transport
/// failures are never report refusals).
func reportRefusal(_ error: Error, publicLink: Bool = false) -> ReportRefusal? {
    guard let api = error as? ApiError else { return nil }
    let code = errorDetailCode(api)
    guard let message = reportAvailabilityMessage(api.status, code, publicLink: publicLink) else { return nil }
    return ReportRefusal(message: message, retryAfterSeconds: reportRetryDelaySeconds(api.status, code, api.retryAfterSeconds))
}

/// The one rendering of a report refusal: fixed copy, plus "Try again" for a temporary refusal,
/// enabled only once [ready] (owned by the dialog, which also gates its Create button). The wait
/// only ENABLES the control — nothing is sent when it ends. Twin: web `ReportRefusal`,
/// Android `ReportRefusalNotice` + `rememberRetryReady`.
struct ReportRefusalNotice: View {
    let refusal: ReportRefusal
    @Binding var ready: Bool
    var busy = false
    let onRetry: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(refusal.message).font(.footnote).foregroundStyle(Color.brandDestructive)
            if refusal.retryAfterSeconds != nil {
                Button(REPORT_RETRY_LABEL, action: onRetry).disabled(!ready || busy)
            }
        }
        .task(id: refusal) {
            ready = refusal.retryAfterSeconds == nil
            guard let seconds = refusal.retryAfterSeconds else { return }
            try? await Task.sleep(nanoseconds: UInt64(seconds) * 1_000_000_000)
            if !Task.isCancelled { ready = true }
        }
    }
}

/// Small "View only" chip shown in the top bar chrome when the caller is a viewer.
/// Twin of the web header badge.
struct ViewOnlyBadge: View {
    var body: some View {
        Text("View only")
            .font(.caption2)
            .fontWeight(.semibold)
            .foregroundStyle(Color.brandMutedFg)
            .padding(.horizontal, 8)
            .padding(.vertical, 2)
            .background(Capsule().fill(Color.brandMuted))
            .accessibilityLabel("View only — you can browse but not edit this family")
    }
}
