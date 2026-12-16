package com.dossiermd.ui

// Twin: iOS UI/PendingMembership.swift; web UsersPage renders the same sentence and owner gate.
fun pendingRoleNote(pendingRole: String?): String? =
    if (pendingRole == "owner" || pendingRole == "admin") "Invited as ${roleLabel(pendingRole)} — waiting for an owner to confirm" else null

fun canResolvePendingRole(actorRole: String?, pendingRole: String?): Boolean =
    actorRole == "owner" && pendingRoleNote(pendingRole) != null

// TWIN: iOS UI/PendingMembership.swift canVerifyPendingRoleEmail; web/src/pages/UsersPage.tsx (inline check).
fun canVerifyPendingRoleEmail(pendingRole: String?, emailStatus: String?, isSelf: Boolean): Boolean =
    isSelf && pendingRoleNote(pendingRole) != null && emailStatus == "unverified"

// Twins: iOS UI/PendingMembership.swift; web lib/roles.ts and UsersPage.tsx.
const val PENDING_EMAIL_UNVERIFIED = "Email not verified yet. They need to verify it before you can confirm."

fun pendingRoleEmailNote(pendingRole: String?, emailStatus: String?, isSelf: Boolean, actorRole: String?): String? =
    if (pendingRoleNote(pendingRole) != null && emailStatus == "unverified") {
        if (isSelf) "Verify your email address so an owner can confirm it."
        else if (canResolvePendingRole(actorRole, pendingRole)) PENDING_EMAIL_UNVERIFIED
        else "Email not verified yet."
    } else null

fun canConfirmPendingRole(actorRole: String?, pendingRole: String?, emailStatus: String?): Boolean =
    canResolvePendingRole(actorRole, pendingRole) && emailStatus != "unverified"

fun pendingRoleError(status: Int, body: String): String? = runCatching {
    if (status != 409) return@runCatching null
    val detail = com.google.gson.JsonParser.parseString(body).asJsonObject.getAsJsonObject("detail")
    if (detail?.get("code")?.asString == "email_unverified") PENDING_EMAIL_UNVERIFIED else null
}.getOrNull()

// An admin raising a role only asks; an owner confirms. TWIN: web UsersPage.tsx ↔
// iOS UI/PendingMembership.swift roleChangeMessage.
const val ROLE_SENT_FOR_CONFIRMATION = "Sent to an owner to confirm."
fun roleChangeMessage(pendingRole: String?): String? = if (pendingRole != null) ROLE_SENT_FOR_CONFIRMATION else null

// TWIN: web UsersPage.tsx ↔ iOS UI/PendingMembership.swift.
const val PENDING_ROLE_ALREADY_RESOLVED = "This role has already been confirmed or declined. The user list has been refreshed."
internal fun pendingRoleWriteError(error: Throwable): String {
    val http = error as? retrofit2.HttpException
    if (http?.code() == 409) {
        val body = http.response()?.errorBody()?.source()?.peek()?.readUtf8().orEmpty()
        return pendingRoleError(409, body) ?: PENDING_ROLE_ALREADY_RESOLVED
    }
    if (error is com.dossiermd.data.offline.KnownOfflineException) return OFFLINE_WRITE_MESSAGE
    if (passwordWriteOutcomeUnknown(error)) return UNCONFIRMED_WRITE_MESSAGE
    return friendlyWriteError(error, "Could not save this change. Try again.")
}
