package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.google.gson.JsonElement
import com.google.gson.JsonParser
import com.dossiermd.ui.design.WriteError

/**
 * Role-based write gating — the Android twin of `web/src/lib/roles.ts` (keep in lockstep).
 * A read-only **viewer** membership gets no write affordances anywhere: EVERY trigger site
 * (add buttons, edit/delete actions, log controls, upload, sync) checks [canEdit] — never
 * `Session.role` directly — so a future demo/"disabled" mode has this ONE seam. [canManage]
 * additionally gates family management (invites, role changes, integration connect).
 */
fun canEdit(session: Session): Boolean = session.canEdit

fun canManage(session: Session): Boolean = session.canManage

// Twins: web/src/lib/roles.ts ↔ iOS UI/Roles.swift; server app/services/units.py.
fun canManageMembership(actor: String?, target: String?): Boolean =
    actor == "owner" || (actor == "admin" && (target == "member" || target == "viewer"))

// Twins: web/src/lib/roles.ts ↔ iOS UI/Roles.swift; server app/services/invitations.py.
fun canManageInvitation(actor: String?, target: String): Boolean =
    actor == "owner" || (actor == "admin" && target != "owner")

/** Patient-friendly role names — twin of `roleLabel` in web/src/lib/roles.ts. */
fun roleLabel(role: String): String = when (role) {
    "owner" -> "Owner"
    "admin" -> "Admin"
    "member" -> "Can edit"
    "viewer" -> "View only"
    else -> role.replaceFirstChar { it.uppercase() }
}

/** The friendly line shown wherever a viewer's read-only access needs explaining
 *  (and the 403 fallback in [friendlyWriteError]). Twin of the web copy. */
const val VIEW_ONLY_MESSAGE = "You have view-only access to this family"

/** What every form says when the write could not reach the server at all. Plain, and it
 *  never claims the draft is gone — the editor keeps it (FormWriteState). */
internal const val APP_LOCKED_WRITE_MESSAGE = "The app locked before this was sent. Your details are still here. Try again."
const val OFFLINE_WRITE_MESSAGE = "You're offline and this needs a connection. Your details are still here."

// Twins: web/src/components/BackgroundExports.tsx ↔ ios/DossierMD/UI/Roles.swift.
const val EXPORT_DELETE_RETRY_MESSAGE = "We couldn't delete this export yet; please try again shortly."

// Twins: web lib/targetPolicy.ts ↔ iOS UI/Roles.swift. Display copy, never authority.
const val POLICY_DENIED_MESSAGE = "This action is no longer available for this family."
fun policyDeniedMessage(reason: String?): String? =
    if (reason == "policy_denied" || reason == "feature not available" || reason == POLICY_DENIED_MESSAGE) POLICY_DENIED_MESSAGE else null

// Report/link availability. Twins (byte-identical): web src/lib/reportAvailability.ts
// ↔ iOS UI/Roles.swift; server report_share.REPORT_UNAVAILABLE + share_link.LINK_UNAVAILABLE.
const val REPORT_UNAVAILABLE_MESSAGE = "This report is unavailable."
const val LINK_UNAVAILABLE_MESSAGE = "This link has expired or is unavailable."
const val RESTORE_REPLAY_MESSAGE = "Your records are being restored. Please try again shortly."
const val RESTORE_GATE_BUSY_MESSAGE = "The service is busy. Please try again shortly."
const val REPORT_RETRY_LABEL = "Try again"

/** Fixed copy for a report/link operation's refusal, or null for an unrelated failure. 404/410
 *  are terminal; only the exact recovery / busy 503s are temporary; `410 file_blocked` is a
 *  scan state, never a report withdrawal. */
fun reportAvailabilityMessage(status: Int, code: String?, publicLink: Boolean): String? = when {
    status == 503 && code == com.dossiermd.data.RESTORE_REPLAY_CODE -> RESTORE_REPLAY_MESSAGE
    status == 503 && code == com.dossiermd.data.RESTORE_GATE_BUSY_CODE -> RESTORE_GATE_BUSY_MESSAGE
    status == 404 || (status == 410 && code != "file_blocked") ->
        if (publicLink) LINK_UNAVAILABLE_MESSAGE else REPORT_UNAVAILABLE_MESSAGE
    else -> null
}

/** Seconds before an explicit retry is offered (exact recovery/busy only): a positive whole
 *  delta, else 5 s replay / 1 s busy. Null for every other failure. (The header is integer
 *  delta-seconds here; web/iOS also round a fractional wait up — same outcome for the server's.) */
fun reportRetryDelaySeconds(status: Int, code: String?, retryAfterSeconds: Long?): Long? {
    val fallback = when {
        status == 503 && code == com.dossiermd.data.RESTORE_REPLAY_CODE -> 5L
        status == 503 && code == com.dossiermd.data.RESTORE_GATE_BUSY_CODE -> 1L
        else -> return null
    }
    return if (retryAfterSeconds == null || retryAfterSeconds <= 0L) fallback else retryAfterSeconds
}

/** Retry-After as delta-seconds (ASCII digits only); an HTTP-date or anything else is absent. */
fun retryAfterHeaderSeconds(header: String?): Long? {
    val value = header?.trim().orEmpty()
    return if (value.length in 1..9 && value.all { it in '0'..'9' }) value.toLong() else null
}

/** The SSE stream's fixed recovery frame (`event: recovery`, app/api/events.py): the reconnect
 *  floor in seconds, or null for anything else. Only the two exact codes; a positive delay
 *  (a fraction rounded up), else 5 s replay / 1 s busy. Twins: web lib/reportAvailability.ts
 *  `recoveryFrameDelaySeconds` ↔ iOS UI/Roles.swift `recoveryFrameDelaySeconds`. */
fun recoveryFrameDelaySeconds(data: String): Long? {
    val frame = runCatching { org.json.JSONObject(data) }.getOrNull() ?: return null
    val code = frame.optString("code")
    val status = when (code) {
        com.dossiermd.data.RESTORE_REPLAY_CODE -> 503
        com.dossiermd.data.RESTORE_GATE_BUSY_CODE -> 503
        else -> return null
    }
    val delay: Long? = when (val raw = frame.opt("retry_after_seconds")) {
        is Int -> raw.toLong()
        is Long -> raw
        is Double -> if (raw.isFinite()) kotlin.math.ceil(raw).toLong() else null
        else -> null
    }
    return reportRetryDelaySeconds(status, code, delay)
}

/** A refused stream-ticket mint's reconnect floor in seconds: the exact recovery or busy
 *  503 only (never a session-ending answer), else null. Twin of web `recoveryRefusalDelaySeconds`. */
fun recoveryRefusalDelaySeconds(error: Throwable): Long? {
    val http = error as? retrofit2.HttpException ?: return null
    val header = retryAfterHeaderSeconds(http.response()?.headers()?.get("Retry-After"))
    return reportRetryDelaySeconds(http.code(), com.dossiermd.data.errorDetailCode(http), header)
}

/** A report refusal: fixed copy, plus the wait before "Try again" (null = terminal). */
data class ReportRefusal(val message: String, val retryAfterSeconds: Long?)

/** Read a refusal from a failed report/link request (non-consuming body peek), or null. */
fun reportRefusal(error: Throwable, publicLink: Boolean = false): ReportRefusal? {
    val http = error as? retrofit2.HttpException ?: return null
    val code = com.dossiermd.data.errorDetailCode(http)
    val message = reportAvailabilityMessage(http.code(), code, publicLink) ?: return null
    val header = retryAfterHeaderSeconds(http.response()?.headers()?.get("Retry-After"))
    return ReportRefusal(message, reportRetryDelaySeconds(http.code(), code, header))
}

/** True once [refusal]'s wait has elapsed. It only ENABLES an explicit retry — nothing is sent
 *  when the timer ends — and a new refusal or leaving the screen cancels the wait. */
@Composable
fun rememberRetryReady(refusal: ReportRefusal?): Boolean {
    var ready by remember(refusal) { mutableStateOf(refusal?.retryAfterSeconds == null) }
    LaunchedEffect(refusal) {
        val wait = refusal?.retryAfterSeconds ?: return@LaunchedEffect
        kotlinx.coroutines.delay(wait * 1000)
        ready = true
    }
    return ready
}

/** The one rendering of a report refusal: fixed copy, plus "Try again" for a temporary
 *  (recovery/busy) refusal, enabled only once [retryReady]. Twin of web `ReportRefusal`. */
@Composable
fun ReportRefusalNotice(refusal: ReportRefusal, retryReady: Boolean, onRetry: (() -> Unit)?) {
    WriteError(refusal.message)
    if (refusal.retryAfterSeconds != null && onRetry != null) {
        com.dossiermd.ui.design.TextButton(enabled = retryReady, onClick = onRetry) {
            Text(REPORT_RETRY_LABEL)
        }
    }
}

/**
 * Map an API failure to a user-facing message. One mapper, reused by every form and every
 * error path, and the whole point of it is that a status code never reaches a user: no reply
 * at all reads as [OFFLINE_WRITE_MESSAGE], a read-only 403 as [VIEW_ONLY_MESSAGE], and a
 * rejection as the server's own `detail` — or, when there is none, the caller's own plain
 * sentence. Never Retrofit's "HTTP 422 Client Error".
 */
// Twins: web lib/api.ts ↔ iOS UI/Roles.swift. Parse status and code, never body substrings.
fun privateEgressMessage(status: Int, code: String?, action: String = "share"): String? =
    if (status != 409 || code != "private_source") null
    else if (action == "processing") "This document contains private information and cannot be processed."
    else "This item contains private information and cannot be shared."

// Peek so an unrelated error remains readable by the existing scan/offline error mapper.
fun privateProcessingMessage(error: Throwable): String? {
    val http = error as? retrofit2.HttpException ?: return null
    return privateEgressMessage(http.code(), httpDetailCode(http), "processing")
}

/** The structured ``detail.code`` of an HTTP refusal, read from a PEEK of the body so other
 *  readers still see it; null for a string detail or a non-JSON body. */
fun httpDetailCode(http: retrofit2.HttpException): String? =
    runCatching { http.response()?.errorBody()?.source()?.peek()?.readUtf8() }.getOrNull()?.let(::refusalCode)

/** `detail.code` of a refusal body, as read live or kept by the offline queue. */
internal fun refusalCode(body: String): String? = runCatching {
    JsonParser.parseString(body).asJsonObject.getAsJsonObject("detail")
        ?.get("code")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
}.getOrNull()

fun friendlyWriteError(e: Throwable, fallback: String): String {
    // A transport failure means "we couldn't reach DossierMD" — never OkHttp's "failed to connect
    // to … after 10000ms" or the known-offline sentinel. It must be a REAL transport failure
    // though: a plain IOException from local work (launching a viewer, reading a file) is not
    // evidence of being offline, and saying so to a user with full signal is a lie.
    if (e is com.dossiermd.data.offline.AppLockedException) return APP_LOCKED_WRITE_MESSAGE
    if (OfflinePolicy.isTransportFailure(e)) return OFFLINE_WRITE_MESSAGE
    // AppGson's "DocumentOut.id is missing" names our own fields: it is for a log, not a person.
    if (e is com.google.gson.JsonParseException) return fallback
    val http = e as? retrofit2.HttpException ?: return e.message ?: fallback
    // An exact foreground admission 503 (busy KDF/ZIP/parser lane) says so, with its
    // wait — read from a body PEEK before the body is consumed below.
    foregroundRetryMessage(http, System.currentTimeMillis() / 1000.0)?.let { return it }
    securityHoldMessage(http)?.let { return it }
    // An exact quota/family/churn refusal — fixed copy, plus the server's own wait for the
    // daily person limit. Capacity, never a session end. TWIN: web api.ts ↔ iOS UI/Roles.swift.
    quotaRefusalMessage(http, System.currentTimeMillis() / 1000.0)?.let { return it }
    // A PEEK, so a form can still act on the refusal itself after its message was made.
    // Read-safe: an error body, not a read; blank falls back to the general message.
    val body = runCatching { http.response()?.errorBody()?.source()?.peek()?.readUtf8() }.getOrNull().orEmpty()
    val detail = serverDetail(body)
    val code = runCatching {
        JsonParser.parseString(body).asJsonObject.getAsJsonObject("detail")
            ?.get("code")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
    }.getOrNull()
    privateEgressMessage(http.code(), code)?.let { return it }
    if (http.code() == 409 && code == CONDITION_EXISTS_CODE) return CONDITION_EXISTS_MESSAGE
    if (http.code() == 422 && code == "invalid_emergency_contact") return EMERGENCY_CONTACT_NEEDS
    if (http.code() == 503 && detail == "artifact_cleanup_deferred") return EXPORT_DELETE_RETRY_MESSAGE
    if (http.code() == 409 && detail == "export_authority_changed") return "Prepare a new archive."
    if (detail?.startsWith("person_reserved") == true) return PERSON_RESERVED_COPY
    policyDeniedMessage(detail)?.let { return it }
    if (http.code() == 403 && body.contains("read-only access")) return VIEW_ONLY_MESSAGE
    if (http.code() == 422) measurementRefusalFromBody(body)?.let { return measurementRefusalMessage(it) }
    // Malware-scan rejection on any file-ingest path (twin of the web api.ts remap).
    if (body.contains("malware_detected")) return "This file failed a malware scan and was not saved."
    if (body.contains("malware_scanner_unavailable")) {
        return "Couldn't scan the file for malware — please try again shortly."
    }
    // 409 file_scan_pending / 410 file_blocked: exact codes only (twin of the web api.ts remap).
    scanErrorMessage(http.code(), detail)?.let { return it }
    // The server said why; Retrofit's own `e.message` is "HTTP 422 Client Error", which is a
    // status code rather than a reason and tells the user nothing they can act on. When there is
    // no usable detail the caller's own plain sentence stands in — never the status line.
    return detail ?: fallback
}

/**
 * The server's own reason out of a FastAPI error body, as a sentence the user can read, or null
 * when the body carries nothing worth showing.
 *
 * Three shapes reach us: a plain string (`raise HTTPException(400, "…")`), a validation list from
 * a 422 (`[{"loc": […], "msg": "…"}]`), and an object carrying a `message` (`app/api/sleep.py`'s
 * 409). Anything else — an empty body, a proxy's HTML, `{}` — is not a reason, so the caller's
 * fallback sentence is used instead. NEVER return the raw body.
 *
 * This is the user-facing twin of [httpDetail] (`ui/PersonScreen.kt`), which deliberately returns
 * the RAW detail because its callers match machine tokens (`archive_already_imported`) rather than
 * showing the text. Keep them apart.
 */
fun serverDetail(body: String): String? = runCatching {
    // Typed measurement refusals also reach durable capture receipts after registry drift.
    // TWIN: iOS UI/Roles.swift serverDetail.
    measurementRefusalFromBody(body)?.let { return@runCatching measurementRefusalMessage(it) }
    if (com.dossiermd.data.offline.refusedAsFuture(body)) return@runCatching com.dossiermd.data.offline.READING_CLOCK_AHEAD
    val root = JsonParser.parseString(body)
    if (!root.isJsonObject) return@runCatching null
    val detail = root.asJsonObject.get("detail")
    when {
        detail == null -> null
        detail.isJsonPrimitive -> detail.asString.trim().takeIf { it.isNotBlank() }
        detail.isJsonArray -> detail.asJsonArray.mapNotNull { validationMessage(it) }
            .takeIf { it.isNotEmpty() }
            ?.joinToString("\n")
        detail.isJsonObject -> detail.asJsonObject.get("message")
            ?.takeIf { it.isJsonPrimitive }?.asString?.trim()?.takeIf { it.isNotBlank() }
        else -> null
    }
}.getOrNull()

/** One entry of a 422 body: its `msg`, named by the field it came from — "Field required" on its
 *  own does not say which field. The `body`/`query`/`path` envelope is not a field. */
private fun validationMessage(item: JsonElement): String? {
    if (item.isJsonPrimitive) return item.asString.trim().takeIf { it.isNotBlank() }
    if (!item.isJsonObject) return null
    val entry = item.asJsonObject
    val message = entry.get("msg")?.takeIf { it.isJsonPrimitive }?.asString?.trim()
        ?.takeIf { it.isNotBlank() } ?: return null
    val field = entry.get("loc")?.takeIf { it.isJsonArray }?.asJsonArray
        ?.lastOrNull()?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
        ?.takeIf { it !in LOCATION_ENVELOPE }
        ?: return message
    return "${field.replace('_', ' ').replaceFirstChar { it.uppercase() }}: $message"
}

/** The wrappers FastAPI puts in front of a field in `loc` — not field names. */
private val LOCATION_ENVELOPE = setOf("body", "query", "path", "header", "cookie")

/** Small "View only" chip shown in the top bar chrome when the caller is a viewer.
 *  Twin of the web header badge. */
@Composable
fun ViewOnlyBadge() {
    Text(
        "View only",
        style = MaterialTheme.typography.labelSmall,
        fontWeight = FontWeight.SemiBold,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier
            .semantics { contentDescription = "View only — you can browse but not edit this family" }
            .clip(RoundedCornerShape(50))
            .background(MaterialTheme.colorScheme.surfaceVariant)
            .padding(horizontal = 8.dp, vertical = 2.dp),
    )
}

/** What a role may do, in one line. Twins: web/src/lib/roles.ts ↔ iOS UI/Roles.swift. */
internal fun membershipAccessSummary(role: String): String = when (role) {
    "owner" -> "Full access; manages this family"
    "admin" -> "Manages users and family records"
    "member" -> "Adds and changes family records"
    "viewer" -> "Reads family records"
    else -> "Family access"
}

/** Shown before inviting anyone. Twins: web/src/lib/roles.ts ↔ iOS UI/Roles.swift. */
internal const val INVITE_ACCESS_NOTE =
    "Everyone who joins can read all of this family's records, including ones marked private. A person's own journal stays private unless they share it."
