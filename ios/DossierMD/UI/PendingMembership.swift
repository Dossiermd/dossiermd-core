import Foundation

// Twin: Android ui/PendingMembership.kt; web UsersPage renders the same sentence and owner gate.
func pendingRoleNote(_ pendingRole: String?) -> String? {
    guard let pendingRole, ["owner", "admin"].contains(pendingRole) else { return nil }
    return "Invited as \(roleLabel(pendingRole)) — waiting for an owner to confirm"
}

func canResolvePendingRole(_ actorRole: String?, _ pendingRole: String?) -> Bool {
    actorRole == "owner" && pendingRoleNote(pendingRole) != nil
}

// Twins: Android ui/PendingMembership.kt; web lib/roles.ts and UsersPage.tsx.
let PENDING_EMAIL_UNVERIFIED = "Email not verified yet. They need to verify it before you can confirm."
let PENDING_ROLE_ALREADY_RESOLVED = "This role has already been confirmed or declined. The user list has been refreshed."

// TWIN: Android ui/PendingMembership.kt canVerifyPendingRoleEmail; web/src/pages/UsersPage.tsx (inline check).
func canVerifyPendingRoleEmail(_ pendingRole: String?, _ emailStatus: String?, isSelf: Bool) -> Bool {
    isSelf && pendingRoleNote(pendingRole) != nil && emailStatus == "unverified"
}

func pendingRoleEmailNote(_ pendingRole: String?, _ emailStatus: String?, isSelf: Bool, actorRole: String?) -> String? {
    guard pendingRoleNote(pendingRole) != nil, emailStatus == "unverified" else { return nil }
    if isSelf { return "Verify your email address so an owner can confirm it." }
    return canResolvePendingRole(actorRole, pendingRole) ? PENDING_EMAIL_UNVERIFIED : "Email not verified yet."
}

func canConfirmPendingRole(_ actorRole: String?, _ pendingRole: String?, _ emailStatus: String?) -> Bool {
    canResolvePendingRole(actorRole, pendingRole) && emailStatus != "unverified"
}

func pendingRoleError(_ status: Int, _ body: String) -> String? {
    guard status == 409,
          let root = try? JSONSerialization.jsonObject(with: Data(body.utf8)) as? [String: Any],
          let detail = root["detail"] as? [String: Any],
          detail["code"] as? String == "email_unverified" else { return nil }
    return PENDING_EMAIL_UNVERIFIED
}

// An admin raising a role only asks; an owner confirms. TWIN: Android
// ui/PendingMembership.kt roleChangeMessage ↔ web UsersPage.tsx.
let ROLE_SENT_FOR_CONFIRMATION = "Sent to an owner to confirm."
func roleChangeMessage(_ pendingRole: String?) -> String? { pendingRole == nil ? nil : ROLE_SENT_FOR_CONFIRMATION }

// TWIN: Android ui/PendingMembership.kt ↔ web UsersPage.tsx. Always re-read after a
// confirm/decline: a lost reply or conflict may mean another owner already resolved it.
func pendingRoleWriteError(_ error: Error) -> String {
    if let http = error as? ApiError {
        if let message = pendingRoleError(http.status, http.body) { return message }
        if http.status == 409 { return PENDING_ROLE_ALREADY_RESOLVED }
    }
    return formWriteOutcomeUnknown(error) ? UNCONFIRMED_WRITE_MESSAGE
        : formWriteFailureMessage(error, "Could not save this change. Try again.")
}
