package com.dossiermd.ui

import com.dossiermd.data.errorDetailCode
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.PendingUploads
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.delay

// Screen helpers for the background malware scan. The shared copy and the
// status predicates live in the twin file FileScan.kt; this file is the Android-only decision layer
// on top of them, kept pure so it is unit-tested without a screen.

/** What a document's open / preview / download / share / re-parse controls may do. */
enum class ScanGate {
    /** Server will serve it. */
    OPEN,

    /** Pending, but this device holds the uploader's bytes: open those locally. */
    LOCAL,

    /** Pending, no local bytes: controls disabled, [SCAN_PENDING_HINT] is the stated reason. */
    CHECKING,

    /** Blocked (or an unknown status): controls hidden, [SCAN_BLOCKED_LABEL] tag shows. */
    REMOVED,
}

fun scanGate(status: String?, hasLocalCopy: Boolean): ScanGate = when {
    isFileServable(status) -> ScanGate.OPEN
    status == "pending" -> if (hasLocalCopy) ScanGate.LOCAL else ScanGate.CHECKING
    else -> ScanGate.REMOVED
}

/** A missing original (metadata-only import) is final: controls hidden, never "checking". */
fun scanGateFor(doc: DocumentOut): ScanGate =
    if (!doc.file_available) ScanGate.REMOVED
    else scanGate(doc.scan_status, doc.scan_status == "pending" && PendingUploads.get(doc.id) != null)

/** The reason a gated control states. Null when the file is servable. A removed gate for a
 *  missing original ([fileAvailable] false) states that, not the security-check copy. */
fun scanGateHint(gate: ScanGate, fileAvailable: Boolean = true): String? = if (gate == ScanGate.REMOVED && !fileAvailable) FILE_UNAVAILABLE_ERROR else when (gate) {
    ScanGate.OPEN, ScanGate.LOCAL -> null
    ScanGate.CHECKING -> SCAN_PENDING_HINT
    ScanGate.REMOVED -> SCAN_BLOCKED_HINT
}

/**
 * Whether the picked file's bytes are exactly what the server stored, so they may be kept as the
 * uploader's local copy. Twin of web `keepsLocalCopy` (and iOS's): a single file (not a .zip by
 * name or by an `application/zip` content type, which expands), no password (the stored bytes are
 * the decrypted ones), and the stored filename equals the picked one (otherwise the server
 * transformed or renamed it).
 */
fun keepsLocalCopy(
    pickedName: String,
    stored: List<DocumentOut>,
    passwordSent: Boolean,
    contentType: String? = null,
): Boolean {
    if (passwordSent || stored.size != 1) return false
    if (pickedName.lowercase().endsWith(".zip") || contentType == "application/zip") return false
    val first = stored[0]
    return first.scan_status == "pending" && first.filename == pickedName
}

/** A collection carries no scan status of its own: it is "checking" while any slice is pending.
 *  A missing original (`file_available` false) counts as blocked — left out, never pending.
 *  Twins: web lib/fileScan.ts ↔ iOS UI/FileScanGate.swift, same vectors. */
fun collectionScanStatus(slices: List<DocumentOut>): String? {
    val statuses = slices.map { if (it.file_available) it.scan_status else "blocked" }
    return when {
        statuses.any { it == "pending" } -> "pending"
        statuses.any { isFileServable(it) } -> "clean"
        statuses.isNotEmpty() && statuses.all { it == "blocked" } -> "blocked"
        else -> null
    }
}

/** Drop the local copy of every document the server now reports as no longer pending. */
fun evictScanned(docs: List<DocumentOut>) {
    docs.forEach { if (it.scan_status != "pending") PendingUploads.evict(it.id) }
}

/**
 * Re-load on [scanPollDelayMs] while [anyPending]; stops when the cadence returns null. The clock
 * runs from the moment something is first pending and resets once nothing is (the effect restarts
 * on the key). Elapsed time is the sum of the waits, so it needs no wall clock.
 */
@Composable
fun ScanPolling(anyPending: Boolean, reload: () -> Unit) {
    val current = rememberUpdatedState(reload)
    LaunchedEffect(anyPending) {
        if (!anyPending) return@LaunchedEffect
        var elapsed = 0L
        while (true) {
            val wait = scanPollDelayMs(elapsed) ?: break
            delay(wait)
            elapsed += wait
            current.value()
        }
    }
}

/**
 * Whether replacing a member photo should bump the avatar's refetch key. A photo the server
 * answered "pending" must NOT: the avatar would re-compose on the old (clean) status while the
 * member reload is in flight, evict the local copy just stored and ask /photo, which 409s.
 */
fun bumpsPhotoVersion(uploadAnswerStatus: String?, currentStatus: String? = null): Boolean =
    // Already pending: the avatar is on its local-copy branch, so a re-key just re-reads the new bytes.
    uploadAnswerStatus != "pending" || currentStatus == "pending"

/**
 * Disabled-while-checking controls state their reason to a screen reader too. A LOCAL file is still
 * pending, so its disabled controls (Download, Share) state it as well; pass [localEnabled] = true on
 * a control that stays enabled for LOCAL (Open), which has nothing to explain.
 */
fun Modifier.scanGated(gate: ScanGate, localEnabled: Boolean = false): Modifier =
    if (gate == ScanGate.CHECKING || (gate == ScanGate.LOCAL && !localEnabled)) {
        semantics { stateDescription = SCAN_PENDING_HINT }
    } else this

/**
 * The copy for a failed file fetch: the mapped scan sentence on an exact 409 `file_scan_pending` /
 * 410 `file_blocked`, else the caller's own [fallback] (never a status line, never a raw body).
 */
fun scanFailureMessage(e: Throwable, fallback: String): String {
    val http = e as? retrofit2.HttpException ?: return fallback
    if (http.code() != 409 && http.code() != 410) return fallback
    // No readable error body is no detail, so the caller's fallback.
    val detail = runCatching { http.response()?.errorBody()?.string() }.getOrNull()?.let(::serverDetail)
    return scanErrorMessage(http.code(), detail) ?: fallback
}

/**
 * The copy for a failed document read: unreachable (a transport failure, 5xx, an appliance's
 * non-JSON 401/403) keeps the existing offline sentence, then the exact scan 409/410 sentence, else
 * the caller's [fallback]. Twin of iOS `readFailureMessage`.
 */
fun readFailureMessage(e: Throwable, fallback: String): String =
    // A busy/unavailable foreground lane is not "can't reach DossierMD".
    foregroundRetryMessage(e, System.currentTimeMillis() / 1000.0)
        ?: readRetryLaterMessage(e)
        ?: if (OfflinePolicy.isUnreachable(e)) EXPLANATION_UNREACHABLE else scanFailureMessage(e, fallback)

/** An attachment download's own budget refusal — 429, or a JSON 503 `resource_busy` —
 *  is a "try again" in the server's words, never "can't reach DossierMD" or "this is gone".
 *  Null otherwise. Twin of iOS `readRetryLaterMessage`. */
fun readRetryLaterMessage(e: Throwable): String? {
    val http = e as? retrofit2.HttpException ?: return null
    if (http.code() != 429 && !(http.code() == 503 && errorDetailCode(http) == "resource_busy")) return null
    if (!OfflinePolicy.isApiRejection(http, setOf(429, 503))) return null
    val detail = com.dossiermd.data.peekErrorDetail(http) ?: return null
    return when {
        detail.isJsonPrimitive && detail.asJsonPrimitive.isString -> detail.asString
        detail.isJsonObject -> detail.asJsonObject.get("message")?.takeIf { it.isJsonPrimitive }?.asString
        else -> null
    }?.trim()?.takeIf { it.isNotEmpty() }
}
