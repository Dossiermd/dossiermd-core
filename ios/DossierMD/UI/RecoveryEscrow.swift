import Foundation

// The 72-hour recovery escrow's client rules and ALL its copy (server: `app/api/opaque_auth.py`
// `start_recovery_escrow` / `release_recovery_escrow`, `password_reset_hold.hold_kind`).
//
// TWIN: web `web/src/lib/recoveryEscrow.ts` ↔ Android `ui/RecoveryEscrow.kt` ↔ iOS this file. All
// three read ONE fixture, `tests/fixtures/recovery_escrow_v1.json` (`recoveryEscrow.test.ts` ↔
// `RecoveryEscrowTest.kt` ↔ `RecoveryEscrowTests.swift`), as does
// `tests/test_recovery_escrow_contract.py` for the server half. Pure: no I/O, no clock, no
// storage; the device record and the crypto live in `Data/RecoveryEscrowDevice.swift`.
// Keep every string byte-identical to the web copy.

/// The wait, in hours. Fixed server-side; shown, never computed from.
let RECOVERY_ESCROW_HOLD_HOURS = 72
/// How long a released grant lets the device finish (`_RECOVERY_GRANT_TTL_S`).
let RECOVERY_GRANT_MINUTES = 60
/// The device's X-Wing key seed.
let RECOVERY_DEVICE_SEED_BYTES = 32

enum RECOVERY_ESCROW_COPY {
    static let page_title = "72-hour recovery"
    static let entry_body =
        "If you've lost your recovery phrase, this device can ask for your family's keys back. The request waits 72 hours before anything is released, so the account's owner has time to stop it."
    static let start_title = "Start a 72-hour recovery"
    static let start_points: [String] = [
        "The wait is 72 hours and can't be shortened.",
        "We send a notice with a cancel link to the account's email address. Anyone who opens that link, or who signs in to this account, can cancel the request.",
        "Finish on this device, in the same browser or app. No other device can finish it.",
        "Until you finish, nothing changes: your current password and passkeys keep working.",
        "When you finish, every device is signed out and your passkeys are removed.",
        "Private items and sealed journal entries can't be recovered this way.",
        "This uses your reset link. Once the recovery starts, the same link can't also reset your password.",
    ]
    static let start_button = "Start the 72-hour recovery"
    static let start_unavailable = "72-hour recovery isn't switched on for your family, so it can't be used here."
    static let waiting_title = "Recovery requested"
    static let waiting_body = "Your family's keys can be released to this device from {release}."
    static let waiting_keep_browser =
        "Keep this browser or app. Clearing its data, closing a private window or removing the app can lose the request on this device, and you would have to start again."
    static let waiting_cancel_note =
        "Didn't ask for this? Sign in and cancel it in Settings → Security, or use the cancel link in the notice we email to the account's address."
    static let check_button = "Check again"
    static let forget_button = "Forget this request on this device"
    static let forget_confirm =
        "This device will no longer be able to finish the recovery. Forgetting it doesn't cancel the request: use the cancel link in the notice, or sign in and cancel it."
    static let ready_title = "Set your new password"
    static let ready_body = "The 72 hours have passed. Choose a new password to finish the recovery on this device."
    static let ready_retry_note =
        "If finishing fails, try again within an hour. After that you would need to start a new recovery."
    static let finish_button = "Finish recovery"
    static let ready_effect = "When you finish, every device is signed out and your passkeys are removed."
    static let forget_confirm_button = "Forget it here"
    static let help_link = "Recovery help"
    static let none_title = "No recovery is waiting on this device"
    static let none_body =
        "To start one, open the reset link from your email on the device you'll finish on, then choose \"I don't have my recovery phrase\"."
    static let closed_title = "This recovery request has ended"
    static let closed_body =
        "It was cancelled, replaced by a newer request, or it ran out of time. Nothing was released to this device. To try again, request a new reset link."
    static let signin_waiting = "A 72-hour recovery is waiting on this device."
    static let signin_continue = "Continue the recovery"
    static let banner_reset = "A password reset is waiting. It takes effect on {release}. If this wasn't you, cancel it."
    static let banner_recovery =
        "A 72-hour account recovery was requested. On {release}, your family's keys will be released to the device that asked, and it can then set a new password. If this wasn't you, cancel it."
    static let banner_recovery_ready =
        "A 72-hour account recovery has finished waiting. The device that asked can set a new password now. If this wasn't you, cancel it now."
    static let banner_cancel_reset = "Cancel reset"
    static let banner_cancel_recovery = "Cancel recovery"
    static let cancelled_reset = "Password reset cancelled"
    static let cancelled_recovery = "Recovery cancelled"
    static let cancelled_keys_released = "Recovery stopped, but the keys were already released"
    static let released_notice = "On {date}, a 72-hour recovery gave a device a copy of {family}'s keys."
    static let released_change =
        "If that wasn't you, change this family's keys now, on this page. If it was you, changing them is still the safest choice."
    static let released_switch = "Switch to {family} first."
    static let released_cannot_change =
        "This login can't change them, because it doesn't have all of the family's keys. Another owner can, or you can after you reset your password with the recovery phrase."
    static let released_change_off =
        "Changing keys is switched off on this server. Ask the person who runs it."
    static let error_disabled = "72-hour recovery isn't available on this server."
    static let error_refused =
        "A 72-hour recovery can't be started with this link. The link may already be used or expired, or recovery isn't switched on for your family. Request a new reset link to try again."
    static let error_unavailable =
        "The recovery service isn't answering right now. Nothing has changed. Try again in a few minutes."
    static let error_pending = "The recovery isn't ready yet. Try again after the time shown."
    static let error_key_required =
        "The recovery didn't return the key for every family only you can open, so your password wasn't changed."
    static let error_stale = "Your sign-in settings changed while the recovery was finishing. Try again."
    static let error_key_mismatch = "The released key didn't match your family, so nothing was changed."
    static let error_device_key =
        "This device's copy of the request can't be read, so it can't finish the recovery. Start a new recovery from a fresh reset link."
    static let error_storage =
        "This device can't keep the request here (private browsing, or storage is blocked), so nothing was started. Use a normal browser window or the app, on the device you'll finish on."
    static let ready_now = "Ready now"
    static let start_unconfirmed =
        "We couldn't confirm that the 72-hour recovery started. Try again. If the reset link no longer works, request a new one and start again on this device: a new request replaces any earlier one, and its 72 hours start again."
    static let escrow_stale =
        "Your sign-in email changed, so your 72-hour recovery needs updating before it can be used. It updates by itself the next time you sign in or unlock your vault."

    /// Every single-string entry by its key (the web object's keys): the refusal table names its
    /// copy by key, and the fixture test compares the whole set.
    static let text: [String: String] = [
        "page_title": page_title, "entry_body": entry_body, "start_title": start_title,
        "start_button": start_button, "start_unavailable": start_unavailable,
        "waiting_title": waiting_title, "waiting_body": waiting_body,
        "waiting_keep_browser": waiting_keep_browser, "waiting_cancel_note": waiting_cancel_note,
        "check_button": check_button, "forget_button": forget_button, "forget_confirm": forget_confirm,
        "ready_title": ready_title, "ready_body": ready_body, "ready_retry_note": ready_retry_note,
        "finish_button": finish_button, "ready_effect": ready_effect,
        "forget_confirm_button": forget_confirm_button, "help_link": help_link,
        "none_title": none_title, "none_body": none_body, "closed_title": closed_title,
        "closed_body": closed_body, "signin_waiting": signin_waiting, "signin_continue": signin_continue,
        "banner_reset": banner_reset, "banner_recovery": banner_recovery,
        "banner_recovery_ready": banner_recovery_ready, "banner_cancel_reset": banner_cancel_reset,
        "banner_cancel_recovery": banner_cancel_recovery, "cancelled_reset": cancelled_reset,
        "cancelled_recovery": cancelled_recovery, "cancelled_keys_released": cancelled_keys_released,
        "released_notice": released_notice, "released_change": released_change, "released_switch": released_switch, "released_cannot_change": released_cannot_change, "released_change_off": released_change_off,
        "error_disabled": error_disabled,
        "error_refused": error_refused, "error_unavailable": error_unavailable,
        "error_pending": error_pending, "error_key_required": error_key_required,
        "error_stale": error_stale, "error_key_mismatch": error_key_mismatch,
        "error_device_key": error_device_key, "error_storage": error_storage, "ready_now": ready_now,
        "start_unconfirmed": start_unconfirmed, "escrow_stale": escrow_stale,
    ]
}

/// Fill `{release}` in a copy template (the first occurrence, like JS `String.replace`).
func withRelease(_ template: String, _ release: String) -> String {
    guard let range = template.range(of: "{release}") else { return template }
    return template.replacingCharacters(in: range, with: release)
}

/// One family whose keys a recovery gave out (`/me` `keys_released`), told until they change.
/// `active`: it is the family the page's key change acts on.
func keysReleasedNotice(date: String, family: String, active: Bool, canChange: Bool, changeOff: Bool) -> String {
    var sentences = [
        RECOVERY_ESCROW_COPY.released_notice.replacingOccurrences(of: "{date}", with: date),
        changeOff ? RECOVERY_ESCROW_COPY.released_change_off
            : canChange ? RECOVERY_ESCROW_COPY.released_change : RECOVERY_ESCROW_COPY.released_cannot_change,
    ]
    if !active && canChange && !changeOff { sentences.append(RECOVERY_ESCROW_COPY.released_switch) }
    return sentences.map { $0.replacingOccurrences(of: "{family}", with: family) }.joined(separator: " ")
}

/// What the screens do with a refusal:
///  - `wait`: not ready; keep the request and show the release time;
///  - `retry`: nothing changed; the same action may be tried again;
///  - `closed`: the request is over (cancelled, replaced, used, expired); forget it on this device;
///  - `new_link`: a start was refused; only a fresh reset link can try again;
///  - `unavailable`: this server has no 72-hour recovery;
///  - `failed`: the finish was refused for a reason a retry can't fix; keep the request.
enum RecoveryEscrowOutcome: String {
    case wait, retry, closed, new_link, unavailable, failed
}

struct RecoveryEscrowRefusal: Equatable {
    /// The copy key (`RECOVERY_ESCROW_COPY.text`).
    let copy: String
    let message: String
    let outcome: RecoveryEscrowOutcome
}

/// The ONE table: `(status, detail.code)` → copy + outcome. Anything else is nil (the caller's
/// generic network/auth handling owns it).
private let RECOVERY_ESCROW_REFUSALS: [(Int, String, String, RecoveryEscrowOutcome)] = [
    (404, "recovery_escrow_disabled", "error_disabled", .unavailable),
    (400, "recovery_escrow_refused", "error_refused", .new_link),
    (503, "recovery_escrow_unavailable", "error_unavailable", .retry),
    (425, "recovery_hold_pending", "error_pending", .wait),
    (404, "recovery_hold_not_found", "closed_body", .closed),
    (409, "recovery_hold_closed", "closed_body", .closed),
    (409, "recovery_hold_superseded", "closed_body", .closed),
    // At the finish: the grant is spent, expired, or its hold was cancelled after the release.
    (400, "reset_unavailable", "closed_body", .closed),
    (409, "recovery_key_required", "error_key_required", .failed),
    (409, "stale_credential_version", "error_stale", .retry),
    (400, "possession_proof_invalid", "error_key_mismatch", .failed),
]

/// `detail.code` when `detail` is a JSON object with a string code, else nil.
private func recoveryDetailCode(_ detail: Any?) -> String? {
    (detail as? [String: Any])?["code"] as? String
}

/// A DossierMD refusal of a recovery-escrow call, by `detail.code` only (never its words).
/// `detail` is the decoded JSON `detail` (`ApiError.structuredDetail`, or a fixture value).
func recoveryEscrowRefusal(_ status: Int, _ detail: Any?) -> RecoveryEscrowRefusal? {
    guard let code = recoveryDetailCode(detail),
          let row = RECOVERY_ESCROW_REFUSALS.first(where: { $0.0 == status && $0.1 == code }),
          let message = RECOVERY_ESCROW_COPY.text[row.2] else { return nil }
    return RecoveryEscrowRefusal(copy: row.2, message: message, outcome: row.3)
}

/// The same, read off a thrown error: only DossierMD's own JSON answer counts.
func recoveryEscrowRefusal(_ error: Error) -> RecoveryEscrowRefusal? {
    guard let api = error as? ApiError, api.status > 0 else { return nil }
    return recoveryEscrowRefusal(api.status, api.structuredDetail)
}

/// The release time a 425 `recovery_hold_pending` names (epoch seconds), else nil. Only a JSON
/// integer counts (web `Number.isInteger`): not a string, not a fraction, not a boolean.
func pendingReleaseAt(_ detail: Any?) -> Int? {
    guard recoveryDetailCode(detail) == "recovery_hold_pending",
          let at = (detail as? [String: Any])?["release_at"] else { return nil }
    guard let number = at as? NSNumber else { return nil }
    // A JSON `true` decodes as an NSNumber of type char; it is not a time.
    if String(cString: number.objCType) == "c" { return nil }
    let value = number.doubleValue
    guard value.isFinite, value.rounded() == value, abs(value) < 9_007_199_254_740_992 else { return nil }
    return Int(value)
}

enum RecoveryEscrowPhase: String { case waiting, ready }

/// Whole seconds until `releaseAt` (epoch seconds), rounded up, never negative.
func remainingSeconds(_ releaseAt: Int, _ nowMs: Int64) -> Int {
    let diff = Int64(releaseAt) * 1000 - nowMs
    return diff <= 0 ? 0 : Int((diff + 999) / 1000)
}

/// `waiting` before the release time, `ready` from it (the server still decides: a release can
/// answer 425 after it, e.g. while its warning mail is undelivered).
func recoveryEscrowPhase(_ releaseAt: Int, _ nowMs: Int64) -> RecoveryEscrowPhase {
    remainingSeconds(releaseAt, nowMs) > 0 ? .waiting : .ready
}

private func recoveryPlural(_ n: Int, _ one: String) -> String { "\(n) \(one)\(n == 1 ? "" : "s")" }

/// "2 days 5 hours left" / "5 hours 12 minutes left" / "12 minutes left" / "Ready now".
/// A day or more: whole hours rounded UP; under a day: whole minutes rounded UP. Never shows less
/// time than is left.
func timeRemainingLabel(_ seconds: Int) -> String {
    if seconds <= 0 { return RECOVERY_ESCROW_COPY.ready_now }
    if seconds >= 86_400 {
        let hours = (seconds + 3599) / 3600
        let days = hours / 24
        let rest = hours % 24
        return "\(recoveryPlural(days, "day"))\(rest != 0 ? " \(recoveryPlural(rest, "hour"))" : "") left"
    }
    let minutes = (seconds + 59) / 60
    if minutes < 60 { return "\(recoveryPlural(minutes, "minute")) left" }
    let hours = minutes / 60
    let rest = minutes % 60
    return "\(recoveryPlural(hours, "hour"))\(rest != 0 ? " \(recoveryPlural(rest, "minute"))" : "") left"
}

/// Offer the 72-hour recovery only when the server runs it (`vault-epoch`
/// `recovery_escrow_enabled`) AND a family in the reset says its key can come back that way.
func recoveryEscrowOffered(_ serverEnabled: Bool, _ families: [Bool?]) -> Bool {
    serverEnabled && families.contains { $0 == true }
}

/// The signed-in banner for `/me` `reset_hold_kind`: its sentence and its cancel button. A kind
/// that needs a release time and has none, or an unknown kind, shows nothing.
func holdBanner(_ kind: String?, _ release: String?) -> (text: String, button: String)? {
    let when = release.flatMap { $0.isEmpty ? nil : $0 }
    if kind == "reset", let when {
        return (withRelease(RECOVERY_ESCROW_COPY.banner_reset, when), RECOVERY_ESCROW_COPY.banner_cancel_reset)
    }
    if kind == "recovery", let when {
        return (withRelease(RECOVERY_ESCROW_COPY.banner_recovery, when), RECOVERY_ESCROW_COPY.banner_cancel_recovery)
    }
    if kind == "recovery_ready" {
        return (RECOVERY_ESCROW_COPY.banner_recovery_ready, RECOVERY_ESCROW_COPY.banner_cancel_recovery)
    }
    return nil
}

/// The reset token in a pasted reset link: the fragment's `token=` (a mailed capability link),
/// else the query's `token=` (the older link form), else a bare token. Nil when nothing fits.
/// A `+` stays a `+`; a token holding whitespace or a control character is refused.
/// TWIN: Android `ui/RecoveryEscrowScreen.kt` `resetTokenFromLink` (web reads its own URL instead).
func resetTokenFromLink(_ text: String) -> String? {
    let raw = text.trimmingCharacters(in: .whitespacesAndNewlines)
    if raw.isEmpty || raw.unicodeScalars.contains(where: { $0.properties.isWhitespace }) { return nil }
    func param(_ part: String?) -> String? {
        guard let part else { return nil }
        for pair in part.split(separator: "&", omittingEmptySubsequences: false) where pair.hasPrefix("token=") {
            if let decoded = String(pair.dropFirst("token=".count)).removingPercentEncoding { return decoded }
        }
        return nil
    }
    let token: String?
    if raw.contains("://") {
        guard let parts = URLComponents(string: raw) else { return nil }
        token = param(parts.percentEncodedFragment) ?? param(parts.percentEncodedQuery)
    } else if raw.contains(where: { "/#?&=".contains($0) }) {
        token = nil
    } else {
        token = raw
    }
    guard let token, !token.isEmpty,
          !token.unicodeScalars.contains(where: { $0.properties.isWhitespace || $0.properties.generalCategory == .control })
    else { return nil }
    return token
}
