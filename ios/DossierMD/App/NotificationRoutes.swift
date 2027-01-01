import Foundation

// TWIN: web NotificationsBell ↔ Android NotificationsScreen/Reminders. Shared by bell and OS delivery.
let API_TOKEN_NOTIFICATION_TITLE = "API token added"
let API_TOKEN_NOTIFICATION_DETAIL = "Review your API tokens in Settings → Advanced → API keys."

// Twin: Android ui/PersonNavigation.kt. Routes open a surface; they never submit data.
private let assessmentRoutePattern = "^assessments/[A-Za-z0-9-]+\\?take=[A-Za-z0-9_-]+$"

private func matchesRoute(_ route: String, _ pattern: String) -> Bool {
    guard let range = route.range(of: pattern, options: .regularExpression) else { return false }
    return range == route.startIndex..<route.endIndex
}

func assessmentReminderRoute(_ memberId: String?, _ questionnaireKey: String?) -> String? {
    guard let memberId, let questionnaireKey else { return nil }
    let route = "assessments/\(memberId)?take=\(questionnaireKey)"
    return matchesRoute(route, assessmentRoutePattern) ? route : nil
}

/// Advance only on a new explicit survey navigation action, never a redraw or data refresh.
/// Authorization and catalog readiness remain the assessment entry policy's responsibility.
func nextAssessmentRequestGeneration(for route: String, current: Int) -> Int {
    matchesRoute(route, assessmentRoutePattern) ? current + 1 : current
}

/// Canonical action destinations shared by the in-app notification centre and OS notifications.
/// This is pure: consumers apply any transient UI state after resolving the route.
func notificationActionRoute(_ n: NotificationOut) -> String? {
    // Inbox mail opens the item, never the notification's person.
    if n.kind == "inbox" || n.kind == "inbox_held" {
        if let itemId = n.inbound_message_id, !itemId.isEmpty { return "inbox/\(itemId)" }
        return "inbox"
    }
    if n.kind == "support", let ticketId = n.ticket_id, !ticketId.isEmpty {
        return "support/\(ticketId)"
    }
    if n.kind == "security" { return "security" }
    // The other family's new safety code is confirmed in Connections, and emergency access is there.
    if n.kind == "emergency_key_change" || n.kind == "emergency_changed" { return "connections" }
    // Account security notices (session reuse, two-factor changes) → Settings → Security.
    if securityNoticeCopy(n.kind) != nil { return "security" }
    if n.kind == "security_api_token" { return "api-keys" }
    // Where the person's links are listed, and revoked.
    if n.kind == "share_used" { return "sharing" }
    // Automatic family sharing lives on the Sharing screen.
    if n.kind == "sharing_policy" { return "sharing" }
    // A removed document opens its page; a removed member photo has none, so the row stays on the list.
    if n.kind == "file_blocked" {
        guard let documentId = n.document_id,
              !documentId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        return "document/\(documentId)"
    }
    if n.kind == "adherence_drop" { return "caregiver" }
    // A supply alert's OS-notification tap: only a route the return-destination allowlist
    // admits EXACTLY ("medications" is one; "supplements" is not, so a supplement's alert opens the app
    // normally). The allowlist is not widened for it. The bell opens the ITEM instead (`destinationFor`).
    if isSupplyAlert(n.kind) { return supplyAlertDestination(n.regimen_kind) }

    switch n.event_type {
    case "measurement":
        return n.event_id.map { "log/\($0)" }
    case "sleep":
        return "\(memberScopedRoute("sleep", memberId: n.member_id))?log=true"
    case "journal":
        return memberScopedRoute("journal", memberId: n.member_id)
    case "cycle":
        return memberScopedRoute("cycle", memberId: n.member_id)
    case "assessment":
        return assessmentReminderRoute(n.member_id, n.questionnaire_key)
    case "checkin":
        guard let recordId = n.record_id, !recordId.isEmpty else { return nil }
        return "condition/\(recordId)?do=checkin"
    default:
        return nil
    }
}

/// The supply alert kinds. TWIN: Android
/// ui/NotificationsScreen.kt `isSupplyAlert`.
func isSupplyAlert(_ kind: String?) -> Bool { kind == "supply_low" || kind == "supply_out" }

/// Where a supply alert's OS-notification tap opens: "medications" for a medication (a
/// missing kind is one, as web's `regimen_kind ?? "medication"`), "supplements" only while the allowlist
/// admits it exactly, else nil — the app opens normally. Never the Notifications list.
/// TWIN: Android ui/PersonNavigation.kt `supplyAlertDestination`.
func supplyAlertDestination(_ regimenKind: String?) -> String? {
    let page = (regimenKind ?? "medication") == "medication" ? "medications" : "supplements"
    return pendingNavDestination(page) == page ? page : nil
}

/// Where a supply alert opens IN THE APP: its item, through the route Home's "Running
/// low" rows use (`regimenSearchRoute`), on the alert's OWN person (`member_id`, never the person
/// shown), so a caregiver lands on the right one. Nil when the alert names no person or item — the row
/// then stays on the list. TWIN: Android ui/PersonNavigation.kt `supplyAlertItemRoute`.
func supplyAlertItemRoute(_ n: NotificationOut) -> String? {
    guard let member = n.member_id, !member.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
          let item = n.supplement_id, !item.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
    return regimenSearchRoute(n.regimen_kind ?? "medication", member, item)
}

/// Pure construction of the payload persisted in `UNNotificationContent.userInfo`.
func notificationUserInfo(_ n: NotificationOut, familyId: String) -> [String: String] {
    var info: [String: String] = [:]
    if let route = notificationActionRoute(n) { info["route"] = route }
    if let supplementId = n.supplement_id, n.event_type == "supplement" {
        info["family_id"] = familyId
        info["member_id"] = n.member_id // whose due doses a tap shows
        info["supplement_id"] = supplementId
        info["due_on"] = n.due_on // the day a "✓ Taken" files the dose on
        info["reminder_time"] = n.scheduled_time // and the reminder it answers
    }
    return info
}
