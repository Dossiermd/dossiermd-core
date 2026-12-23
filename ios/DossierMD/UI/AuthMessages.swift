import Foundation

// TWIN: web/src/lib/authMessages.ts ↔ Android ui/AuthMessages.kt. Exact copy, strict ASCII
// Retry-After, English HTTP dates (RFC850 receipt-year +50 rule), upward rounding and uncapped deadlines.
let INVALID_SIGNIN = "We couldn't sign you in. Check your email and password, or reset your password."
let EMAIL_ALTERNATIVE = "For your security, open a fresh sign-in link from your email, or enter its sign-in code here."
let EMAIL_LINK_REQUESTED = "If this address can receive a sign-in link, we'll email one. You can also use a passkey or reset your password."
let PASSKEY_CANCELLED = "Passkey sign-in was cancelled or no passkey was available. Try again, or use your password."
let SECURITY_STORE_UNAVAILABLE = "Sign-in checks are temporarily unavailable. Try again in 5 seconds."
// 400 reset_invalid. Reset links open on the web; the copy is shared, no native endpoint.
let RESET_INVALID = "This reset link is no longer valid. Request a new one."
// 400 totp_used: one authenticator step authorises one change, once.
let TOTP_USED = "That code was already used. Wait for a new code and try again."
// Account security notices (bell, lock screen); twin of web authMessages.ts securityNoticeCopy.
let SESSION_REUSE_TITLE = "A DossierMD session was signed out"
let SESSION_REUSE_NOTICE = "We signed out this session because its sign-in credential was used again. Sign in again and review Settings → Security if this wasn't you."
let TWOFA_ENABLED_TITLE = "Two-factor authentication turned on"
let TWOFA_ENABLED_NOTICE = "Two-factor authentication was turned on for your DossierMD account. If this wasn't you, change your password and review your signed-in devices."
let TWOFA_DISABLED_TITLE = "Two-factor authentication turned off"
let TWOFA_DISABLED_NOTICE = "Two-factor authentication was turned off for your DossierMD account. If this wasn't you, change your password and review your signed-in devices."
let TWOFA_REISSUE_TITLE = "New recovery codes created"
let TWOFA_RECOVERY_REISSUE = "New recovery codes were created for your DossierMD account. All earlier recovery codes were replaced. If this wasn't you, change your password and review your signed-in devices."
// 409 refresh_superseded: a newer owner replaced this session; queued work is kept.
let REFRESH_SUPERSEDED = "Sign in again to continue. Your saved records are safe."
// TWIN: Android, which also names a recorded route.
let UNSENT_WORK_NOT_KEPT = "Couldn't keep your unfinished workout. Sign in again to continue without it."
// The passkey step after a correct password.
let PASSKEY_FACTOR_UNAVAILABLE = "This device can't use passkeys. Sign in on a device that can, reset your password, or add an authenticator app."
let PASSKEY_FACTOR_CANCELLED = "Passkey check was cancelled. Try again."
// A passkey-only account proves it with the passkey; a held reset needs a proof.
let PASSKEY_REQUIRED = "Use your passkey to confirm it's you."
let RESET_HOLD_PROOF_REQUIRED = "Enter your password or use a passkey to cancel the reset."
let RESET_HOLD_PASSKEY_TOO_NEW = "That passkey was added after the reset was requested. Use your password or an older passkey."
/// A wrong current password in a re-auth (the server's 400 "current password is incorrect").
let REAUTH_WRONG_PASSWORD = "That password didn't match."
/// A sign-in refused because this device's clock puts the server's signed key epoch outside its
/// validity window (`epochOutsideDeviceClock`).
let DEVICE_CLOCK_WRONG = "Check your device's date and time, then try again. Sign-in needs them to be set correctly."
/// The grace either side of a signed grant epoch, the same 300 s as `TnoCrypto.verifyGrantEpoch`.
private let EPOCH_CLOCK_GRACE_SEC: Int64 = 300

// TWIN: web/src/lib/authMessages.ts ↔ Android ui/AuthMessages.kt epochOutsideDeviceClock.
/// True when this device's clock (`nowSec`) lies outside a signed epoch's validity window, so the
/// epoch check failed because of the clock.
func epochOutsideDeviceClock(_ nowSec: Int64, _ issuedAt: Int64, _ expiresAt: Int64) -> Bool {
    nowSec < issuedAt - EPOCH_CLOCK_GRACE_SEC || nowSec > expiresAt + EPOCH_CLOCK_GRACE_SEC
}
// Notification-bell rows for account security; twin of web NotificationsBell.tsx.
let RESET_HOLD_TITLE = "A password reset is waiting"
let RESET_HOLD_NOTICE = "It takes effect after a waiting period. If this wasn't you, cancel it in Settings → Security."
let SHARE_USED_TITLE = "Someone opened a link you shared"
let SHARE_USED_NOTICE = "If you didn't expect this, revoke the link in Sharing & access."
// A widening change to automatic family sharing tells every owner. Twin: Android AuthMessages.kt.
let SHARING_POLICY_TITLE = "Automatic family sharing changed"
let SHARING_POLICY_NOTICE = "Someone in your family let automatic sharing reach further. Check it in Settings."
// A full export tells every owner of the family. Fixed copy, no names. Twin: web NotificationsBell.tsx ↔ Android ui/AuthMessages.kt.
let EXPORT_ORDERED_TITLE = "A copy of your family's data was requested"
let EXPORT_ORDERED_NOTICE = "If you didn't expect this, change your password and review your devices in Settings → Security."
// Recovery-code step (UI/TwoFactorRecovery.swift); twin of web authMessages.ts.
let RECOVERY_SAVED_LABEL = "I saved these recovery codes somewhere safe."
let RECOVERY_FINISH = "Finish"
let RECOVERY_REPLACED = "These recovery codes were replaced. Get new recovery codes to see the ones that work."
let RECOVERY_NOT_SHOWN = "Your recovery codes were created, but they never reached you. Get new recovery codes to see the ones that work."
let RECOVERY_ACK_RETRY = "We couldn't record that you saved these codes. They still work. Press Finish again."
let RECOVERY_REISSUE_WARNING = "New codes replace all earlier recovery codes."
let RECOVERY_GET_NEW = "Get new recovery codes"
// A factor or Secret Key change whose answer was lost (DossierMDRepository.sendChange).
let CHANGE_NOT_SAVED = "The change wasn't saved. Check your connection and try again."
let SECRET_KEY_UNCONFIRMED = "We couldn't confirm the change. Keep this Secret Key: you may now need it to sign in."
let SECRET_KEY_SAVED = "I've saved this key"

let RECOVERY_HOLD_TITLE = "An account recovery is waiting"

/// The `security_reset_hold` bell row. One row serves every hold, so its copy follows `/me`'s
/// `reset_hold_kind`: `banner` is that hold's own sentence (`UI/RecoveryEscrow.swift` holdBanner).
/// TWIN: web authMessages.ts ↔ Android ui/AuthMessages.kt `resetHoldNotice`; pinned by
/// auth_messages_v1.json `resetHoldNoticeCases`.
func resetHoldNotice(_ kind: String?, _ banner: String?) -> (title: String, body: String) {
    let recovery = kind == "recovery" || kind == "recovery_ready"
    let body = (banner?.isEmpty == false ? banner : nil) ?? RESET_HOLD_NOTICE
    return (recovery ? RECOVERY_HOLD_TITLE : RESET_HOLD_TITLE, body)
}

/// Fixed title and body for a projected account-security bell kind; nil for any other kind.
func securityNoticeCopy(_ kind: String) -> (title: String, body: String)? {
    switch kind {
    case "session_reuse": return (SESSION_REUSE_TITLE, SESSION_REUSE_NOTICE)
    case "twofa_enable": return (TWOFA_ENABLED_TITLE, TWOFA_ENABLED_NOTICE)
    case "twofa_disable": return (TWOFA_DISABLED_TITLE, TWOFA_DISABLED_NOTICE)
    case "twofa_reissue": return (TWOFA_REISSUE_TITLE, TWOFA_RECOVERY_REISSUE)
    case "security_reset_hold": return (RESET_HOLD_TITLE, RESET_HOLD_NOTICE)
    case "security_export": return (EXPORT_ORDERED_TITLE, EXPORT_ORDERED_NOTICE)
    case "key_change": return (KeyChangeCopy.NOTICE_TITLE, KeyChangeCopy.NOTICE)
    case "emergency_key_change": return (KeyChangeCopy.EMERGENCY_NOTICE_TITLE, KeyChangeCopy.EMERGENCY_NOTICE)
    default: return nil
    }
}

// TWIN: web SecurityCards.tsx ↔ Android ui/AuthMessages.kt. [formattedDate] is already in the
// account's format; this never decides how a date reads.
let RESET_HOLD_CANCEL = "Cancel reset"
let RESET_HOLD_CANCEL_FAILED = "Could not cancel the reset."
func resetHoldBanner(_ formattedDate: String) -> String {
    "A password reset is waiting. It takes effect on \(formattedDate). If this wasn't you, cancel it."
}

/// `detail.message` of the 403 a new device gets on a sensitive change. Only
/// DossierMD's own refusal counts, and the server's sentence is shown as it came.
/// TWIN: Android ui/AuthMessages.kt securityHoldMessage.
func securityHoldMessage(_ error: Error?) -> String? {
    guard OfflinePolicy.isSecurityHold(error), let api = error as? ApiError,
          let message = api.structuredDetail?["message"] as? String,
          !message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
    return message
}
// 503 security_store_unavailable on a /capabilities/* link route. Links open on the web.
let LINK_CHECKS_UNAVAILABLE = "Link checks are temporarily unavailable. Try again in 5 seconds."
/// A retired link format (HTTP 410 `legacy_link_retired`); the server sends the same words.
let LEGACY_LINK_RETIRED = "This link format has expired. Ask for a new link."

// TWIN: web/src/lib/authMessages.ts ↔ Android ui/AuthMessages.kt reauthFactorMessage.
// verify_reauth sends exact string details (no detail.code); never infer the failure from form input.
func reauthFactorMessage(_ error: Error) -> String? {
    guard let api = error as? ApiError, api.status == 400 else { return nil }
    // Coded cases: a spent authenticator step is 400 totp_used; the passkey cases
    // codes: mapped by detail.code, never by the server's text.
    switch api.structuredDetail?["code"] as? String {
    case "totp_used": return TOTP_USED
    case "passkey_required": return PASSKEY_REQUIRED
    case "reauth_required": return RESET_HOLD_PROOF_REQUIRED
    case "passkey_too_new": return RESET_HOLD_PASSKEY_TOO_NEW
    case "reauth_failed": return RECENT_AUTH_FAILED
    default: break
    }
    switch api.detail ?? "" {
    case "two-factor code is required": return "Enter the 6-digit code from your app or a recovery code."
    case "invalid two-factor code": return "Invalid code. Try again."
    case "current password is incorrect", "current password incorrect": return REAUTH_WRONG_PASSWORD
    default: return nil
    }
}

private let AUTH_MAX_EPOCH_SECONDS = 253402300799.0

struct AuthRetry: Equatable, Sendable {
    let retryAfterSeconds: Double
    let deadlineEpochSeconds: Double
    let afterDate: Bool
    var securityStoreUnavailable = false

    func remaining(at now: Double) -> AuthRetry {
        let seconds = max(0, ceil(deadlineEpochSeconds - now))
        return AuthRetry(retryAfterSeconds: seconds, deadlineEpochSeconds: deadlineEpochSeconds,
            afterDate: seconds > 86400, securityStoreUnavailable: securityStoreUnavailable)
    }
}

private func trimAuthHeader(_ value: String) -> String {
    value.trimmingCharacters(in: CharacterSet(charactersIn: " \t\r\n"))
}

/// Do not use the platform's permissive date parser: malformed dates must have the same fallback
/// on every client. Proleptic Gregorian arithmetic rejects overflow rather than normalizing it.
private func authHTTPDate(_ raw: String?, _ now: Double) -> Double? {
    guard let raw else { return nil }
    let value = trimAuthHeader(raw)
    let patterns = [
        "^(Sun|Mon|Tue|Wed|Thu|Fri|Sat), ([0-9]{2}) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) ([0-9]{4}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) (?:GMT|UTC)$",
        "^(Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday), ([0-9]{2})-(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)-([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) (?:GMT|UTC)$",
        "^(Sun|Mon|Tue|Wed|Thu|Fri|Sat) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) ( [1-9]|[0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) ([0-9]{4})$",
    ]
    for (index, pattern) in patterns.enumerated() {
        guard let regex = try? NSRegularExpression(pattern: pattern),
              let match = regex.firstMatch(in: value, range: NSRange(value.startIndex..., in: value)),
              match.range.length == value.utf16.count else { continue }
        let parts = (1..<match.numberOfRanges).map { n -> String in
            Range(match.range(at: n), in: value).map { String(value[$0]) } ?? ""
        }
        let months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        let monthText = parts[index == 2 ? 1 : 2]
        guard let monthIndex = months.firstIndex(of: monthText),
              let day = Int(trimAuthHeader(parts[index == 2 ? 2 : 1])),
              var year = Int(parts[index == 2 ? 6 : 3]),
              let hour = Int(parts[index == 2 ? 3 : 4]),
              let minute = Int(parts[index == 2 ? 4 : 5]),
              let second = Int(parts[index == 2 ? 5 : 6]) else { continue }
        if index == 1 {
            var utc = Calendar(identifier: .gregorian)
            utc.timeZone = TimeZone(secondsFromGMT: 0)!
            let receiptYear = utc.component(.year, from: Date(timeIntervalSince1970: now))
            year += (receiptYear / 100) * 100
            if year > receiptYear + 50 { year -= 100 }
        }
        guard (1...9999).contains(year), (1...31).contains(day), hour < 24, minute < 60, second < 60 else { continue }
        let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)
        let monthDays = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
        guard day <= monthDays[monthIndex] else { continue }
        let priorYear = year - 1
        let priorDays = 365 * priorYear + priorYear / 4 - priorYear / 100 + priorYear / 400
        let days = priorDays - 719162 + monthDays.prefix(monthIndex).reduce(0, +) + day - 1
        return Double(days * 86400 + hour * 3600 + minute * 60 + second)
    }
    return nil
}

/// `fallbackSeconds` (default 60, the unchanged auth meaning) applies only to an absent or
/// invalid header; the report-password admission passes 1 for a busy lane and 5 for an unavailable one.
func parseAuthRetry(_ retryAfter: String?, _ responseDate: String?, _ nowEpochSeconds: Double,
                    fallbackSeconds: Double = 60) -> AuthRetry {
    let header = trimAuthHeader(retryAfter ?? "")
    var seconds = fallbackSeconds
    if !header.isEmpty, header.utf8.allSatisfy({ (48...57).contains($0) }),
       let integer = Double(header), integer > 0 {
        seconds = integer
    } else if let date = authHTTPDate(header, nowEpochSeconds) {
        seconds = max(1, ceil(date - (authHTTPDate(responseDate, nowEpochSeconds) ?? nowEpochSeconds)))
    }
    // Calendar's shared representable endpoint, not a policy cap. Never truncate a real wait.
    if !seconds.isFinite || !nowEpochSeconds.isFinite || seconds > AUTH_MAX_EPOCH_SECONDS - nowEpochSeconds {
        seconds = fallbackSeconds
    }
    return AuthRetry(retryAfterSeconds: seconds, deadlineEpochSeconds: nowEpochSeconds + seconds,
        afterDate: seconds > 86400)
}

/// "Try again in 7 seconds." / "Try again after <deadline>." — shared by auth and the
/// report-password admission
/// foreground retries. TWIN: web authMessages.ts ↔ Android ui/AuthMessages.kt `retryWaitText`.
func retryWaitText(_ wait: AuthRetry, _ formattedDeadline: String) -> String {
    if wait.afterDate { return "Try again after \(formattedDeadline)." }
    let seconds = Int(max(0, ceil(wait.retryAfterSeconds)))
    if seconds < 60 { return "Try again in \(seconds) \(seconds == 1 ? "second" : "seconds")." }
    let minutes = Int(ceil(Double(seconds) / 60))
    return "Try again in \(minutes) \(minutes == 1 ? "minute" : "minutes")."
}

func authWaitMessage(_ retry: AuthRetry, _ formattedDeadline: String) -> String {
    if retry.securityStoreUnavailable { return SECURITY_STORE_UNAVAILABLE }
    if retry.afterDate { return retryWaitText(retry, formattedDeadline) }
    return "Too many attempts. " + retryWaitText(retry, formattedDeadline)
}

func formatAuthDeadline(_ epoch: Double) -> String {
    fmtInstant(Int64((epoch * 1000).rounded(.up)))
}

private func authDetailCode(_ error: ApiError) -> String? {
    guard let object = try? JSONSerialization.jsonObject(with: Data(error.body.utf8)) as? [String: Any],
          let detail = object["detail"] as? [String: Any] else { return nil }
    return detail["code"] as? String
}

private func authBodyRetryAfter(_ error: ApiError) -> String? {
    guard let object = try? JSONSerialization.jsonObject(with: Data(error.body.utf8)) as? [String: Any],
          let detail = object["detail"] as? [String: Any],
          let number = detail["retry_after_seconds"] as? NSNumber,
          String(cString: number.objCType) != "c" else { return nil }
    let seconds = number.doubleValue
    guard seconds.isFinite, seconds > 0, seconds.rounded(.down) == seconds,
          seconds <= AUTH_MAX_EPOCH_SECONDS else { return nil }
    return String(format: "%.0f", locale: Locale(identifier: "en_US_POSIX"), seconds)
}

func authRetry(_ error: Error, _ nowEpochSeconds: Double = Date().timeIntervalSince1970) -> AuthRetry? {
    if let retry = (error as? URLError)?.userInfo["AuthRetry"] as? AuthRetry { return retry }
    guard let http = error as? ApiError else { return nil }
    if http.status == 503, http.contentType?.lowercased().contains("json") == true,
       authDetailCode(http) == "security_store_unavailable" {
        return AuthRetry(retryAfterSeconds: 5, deadlineEpochSeconds: http.retryDeadlineEpochSeconds ?? nowEpochSeconds + 5,
            afterDate: false, securityStoreUnavailable: true)
    }
    guard http.status == 429 else { return nil }
    if let seconds = http.retryAfterSeconds {
        return AuthRetry(retryAfterSeconds: seconds,
            deadlineEpochSeconds: http.retryDeadlineEpochSeconds ?? nowEpochSeconds + seconds, afterDate: seconds > 86400)
    }
    return parseAuthRetry(authBodyRetryAfter(http), nil, nowEpochSeconds)
}

func authErrorMessage(_ error: Error, _ now: Double = Date().timeIntervalSince1970) -> String? {
    if let quota = quotaRefusalMessage(error, now) { return quota }
    guard let retry = authRetry(error, now) else { return nil }
    return authWaitMessage(retry.remaining(at: now), formatAuthDeadline(retry.deadlineEpochSeconds))
}

/// Every URLSession HTTP error keeps the receipt-time deadline, including streams and refresh.
func authHTTPError(_ response: HTTPURLResponse, _ data: Data,
                   nowEpochSeconds: Double = Date().timeIntervalSince1970) -> ApiError {
    let body = String(data: data, encoding: .utf8) ?? ""
    let contentType = response.value(forHTTPHeaderField: "Content-Type")
    let initial = ApiError.http(status: response.statusCode, body: body, contentType: contentType, requestId: nil, retryAfterSeconds: nil)
    let retry: AuthRetry?
    if response.statusCode == 429 {
        retry = parseAuthRetry(response.value(forHTTPHeaderField: "Retry-After") ?? authBodyRetryAfter(initial),
            response.value(forHTTPHeaderField: "Date"), nowEpochSeconds)
    } else { retry = authRetry(initial, nowEpochSeconds) }
    // The exact recovery / busy 503s keep the server's delta-seconds wait.
    let reportWait = isRestoreRefusal(initial)
        ? retryAfterHeaderSeconds(response.value(forHTTPHeaderField: "Retry-After")) : nil
    // An exact JSON foreground 503 keeps its receipt-anchored wait (kind comes from
    // the code later; the deadline must not be re-derived from the time it is read). A restore
    // refusal (restore_gate_busy) is anchored at receipt the same way, as on web and Android.
    let foreground = retry == nil
        && contentType?.range(of: "json", options: .caseInsensitive) != nil
        ? foregroundRetry(response.statusCode, errorDetailCode(initial),
            response.value(forHTTPHeaderField: "Retry-After"),
            response.value(forHTTPHeaderField: "Date"), nowEpochSeconds)
        : nil
    let http = ApiError.http(status: response.statusCode, body: body, contentType: contentType,
        requestId: contentType?.range(of: "json", options: .caseInsensitive) != nil
            ? sanitizeRequestId(response.value(forHTTPHeaderField: "X-Request-ID")) : nil,
        retryAfterSeconds: retry?.retryAfterSeconds ?? reportWait ?? foreground?.wait.retryAfterSeconds)
    return http.retainingAuthRetry(retry ?? foreground?.wait)
}

// TWIN: web/src/lib/authMessages.ts ↔ Android ui/AuthMessages.kt.
// Copy/interpretation only: the server owns password screening.
struct PasswordPolicyIssue {
    let field: String
    let message: String
}

enum AuthMessages {
    // TWIN: web authMessages.ts / Android AuthMessages.kt; whole-input ASCII only.
    static func normalizeSigninCode(_ input: String) -> String? {
        var bytes: [UInt8] = []
        for byte in input.utf8 {
            if byte == 32 || byte == 45 { continue }
            guard byte < 128 else { return nil }
            bytes.append((97...122).contains(byte) ? byte - 32 : byte)
        }
        let alphabet = Array("0123456789ABCDEFGHJKMNPQRSTVWXYZ".utf8)
        guard bytes.count == 26, let first = bytes.first, (48...55).contains(first),
              bytes.allSatisfy({ alphabet.contains($0) }) else { return nil }
        return String(bytes: bytes, encoding: .utf8)
    }

    // TWIN: Android reset-request UI; inbox evidence has its own protected retry lane.
    static func resetRequestAction(_ priorCode: String) -> String {
        normalizeSigninCode(priorCode) == nil ? "reset" : "resetOwner"
    }

    static let PASSWORD_HINT = "Use at least 12 characters. Several unrelated words work well. Avoid common passwords and personal details."
    static let PASSWORD_PREDICTABLE_MESSAGE = "Choose a less predictable password. Avoid common passwords, your name, your email address and DossierMD."
    static let PASSWORD_LENGTH_MESSAGE = "Use 12 to 256 characters."

    static func passwordPolicyError(_ status: Int, _ detail: Any?) -> PasswordPolicyIssue? {
        guard status == 422, let detail = detail as? [String: Any],
              let field = detail["field"] as? String, ["password", "new_password"].contains(field),
              let code = detail["code"] as? String,
              ["password_too_common", "password_contains_context", "password_length"].contains(code) else { return nil }
        return PasswordPolicyIssue(field: field, message: code == "password_length" ? PASSWORD_LENGTH_MESSAGE : PASSWORD_PREDICTABLE_MESSAGE)
    }

    static func passwordPolicyError(_ error: Error) -> PasswordPolicyIssue? {
        guard let http = error as? ApiError, http.status == 422,
              let data = http.body.data(using: .utf8),
              let body = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return passwordPolicyError(http.status, body["detail"])
    }
}
