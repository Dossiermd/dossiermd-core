// Quota, family and person-churn refusals. Capacity, never authority: none is a
// JSON 401/403, so none may end a session, wipe the vault or drop a queued write. Exact status +
// code pairs only — the same code at another status, an unknown code, a role 403 or a proxy's
// HTML page is not a quota refusal.
// TWIN: web/src/lib/quotaMessages.ts ↔ ios/DossierMD/UI/QuotaMessages.swift; server app/schemas/quota.py.
// Vectors: tests/fixtures/quota_messages_v1.json.
package com.dossiermd.ui

const val MEMBER_LIMIT_MESSAGE =
    "This family has reached its person limit. Remove a person you no longer track, or ask your operator to raise the limit."
const val USER_LIMIT_MESSAGE = "This family has reached its login limit. Ask your operator to raise the limit."
const val STORAGE_LIMIT_MESSAGE =
    "This family has reached its storage limit. Free up space or ask your operator to raise the limit."
const val FAMILY_ALREADY_EXISTS_MESSAGE =
    "This account already belongs to a family. To join or manage a different household, use a separate login."
const val PERSON_CREATION_LIMIT_MESSAGE = "You have reached today's limit of 20 new people."

private val QUOTA_REFUSALS: Map<String, Pair<Int, String>> = mapOf(
    "member_limit_reached" to (409 to MEMBER_LIMIT_MESSAGE),
    "user_limit_reached" to (409 to USER_LIMIT_MESSAGE),
    "storage_limit_reached" to (413 to STORAGE_LIMIT_MESSAGE),
    "family_already_exists" to (409 to FAMILY_ALREADY_EXISTS_MESSAGE),
    "person_creation_limit" to (429 to PERSON_CREATION_LIMIT_MESSAGE),
)

/** The fixed sentence for an exact quota refusal, else null. */
fun quotaMessage(status: Int, code: String?): String? =
    QUOTA_REFUSALS[code]?.takeIf { it.first == status }?.second

/** The fixed message and, for the daily person limit only, the server's own wait in the shared
 *  wording. Never a hard-coded wait; nothing is resent when it ends. */
fun quotaRefusalText(status: Int, code: String?, wait: AuthRetry?, formattedDeadline: String): String? {
    val message = quotaMessage(status, code) ?: return null
    return if (status == 429 && wait != null) "$message ${retryWaitText(wait, formattedDeadline)}" else message
}

/** DossierMD's own JSON quota refusal on [error] (read from a body PEEK), else null. Nothing was
 *  stored, so a keyed form keeps its values and key: the 409s are not a spent key. */
fun quotaRefusalOf(error: Throwable?): String? {
    val http = error as? retrofit2.HttpException ?: return null
    if (!com.dossiermd.data.offline.OfflinePolicy.isApiRejection(http, setOf(409, 413, 429))) return null
    return quotaMessage(http.code(), httpDetailCode(http))
}

/** The copy for a quota refusal at [nowEpochSeconds], with the 429's remaining receipt-anchored wait. */
fun quotaRefusalMessage(error: Throwable, nowEpochSeconds: Double): String? {
    val http = error as? retrofit2.HttpException ?: return null
    quotaRefusalOf(http) ?: return null
    val wait = com.dossiermd.data.authRetry(http, nowEpochSeconds)
    return quotaRefusalText(
        http.code(), httpDetailCode(http), wait?.let { remainingAuthRetry(it, nowEpochSeconds) },
        wait?.let(::formatAuthRetryDeadline).orEmpty(),
    )
}
