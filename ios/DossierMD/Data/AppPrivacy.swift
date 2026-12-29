import Foundation

/// A no-lock background launch can prove its session from Keychain tokens; an armed one cannot.
func widgetSessionOnLaunch(lockArmed: Bool, hasTokens: Bool) -> Bool {
    !lockArmed && hasTokens
}

/// iOS armed copy preserves fixed notices while removing item titles and member-name bodies.
/// TWIN: Android notify/Reminders.kt `reminderDeliveryText` — byte-identical; Android also
/// posts it when lock-screen detail is off (an Android-only switch).
func reminderDeliveryText(lockArmed: Bool, kind: String? = nil, title: String, body: String) -> (title: String, body: String) {
    guard lockArmed else { return (title, body) }
    switch kind {
    case "support", "security", "security_api_token", "file_blocked",
         "session_reuse", "twofa_enable", "twofa_disable", "twofa_reissue", "security_reset_hold",
         "security_export", "key_change", "emergency_key_change", "emergency_changed", "share_used", "sharing_policy": return (title, body)
    case "family_history", "adherence_drop", "inbox", "inbox_held", "supply_low", "supply_out":
        return (title, "Open DossierMD to see it.")
    default: return ("DossierMD", "1 reminder due")
    }
}

let serverNotificationKindKey = "dossiermd_server_notification_kind"

/// New server requests carry the kind marker written only by post. Legacy NotificationOut ids
/// are UUIDs; unmarked local identifiers are untouched. A legacy server request is a reminder.
func serverNotificationPrivacyReplacement(
    identifier: String, kind: String?, title: String, body: String, subtitle: String = ""
) -> (title: String, body: String)? {
    guard kind != nil || UUID(uuidString: identifier) != nil else { return nil }
    let armed = reminderDeliveryText(lockArmed: true, kind: kind, title: title, body: body)
    guard title != armed.title || body != armed.body || !subtitle.isEmpty else { return nil }
    return armed
}
