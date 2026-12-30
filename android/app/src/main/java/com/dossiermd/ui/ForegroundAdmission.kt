package com.dossiermd.ui

import com.dossiermd.data.RESTORE_GATE_BUSY_CODE

// Foreground admission retries: a bounded server lane (password KDF, ZIP builds,
// the parser, or the restore gate) refused with an exact JSON 503 and a Retry-After. The
// kind is decided by the CODE, never by the wait. A 503 stays OfflinePolicy-unreachable
// (session, vault and queue untouched); only its copy and deadline come from here, and a
// mint/reparse is never captured or replayed.
// TWIN: web/src/lib/foregroundAdmission.ts ↔ iOS UI/ForegroundAdmission.swift.

enum class ForegroundRetryKind { BUSY, UNAVAILABLE, SECURITY_STORE_UNAVAILABLE }

data class ForegroundRetry(val kind: ForegroundRetryKind, val code: String, val wait: AuthRetry)

const val FOREGROUND_BUSY_PREFIX = "This is busy. "
const val FOREGROUND_UNAVAILABLE_PREFIX = "This is temporarily unavailable. "

// `kms_busy` is the key service's fair-admission refusal. Still a 503, so it stays
// OfflinePolicy-unreachable: never a session end, a vault wipe or a dropped capture.
private val BUSY_CODES = setOf("kdf_busy", "zip_busy", "parser_busy", "catalogue_busy", "kms_busy")

/** Copy for a PERSISTED job's busy failure code — no live Retry-After, so no timer;
 *  null for any other code (the caller keeps its own text). TWIN: web `foregroundJobMessage`
 *  ↔ iOS `foregroundJobMessage`. */
const val FOREGROUND_JOB_BUSY_MESSAGE = "This is busy. Try again shortly."

fun foregroundJobMessage(code: String?): String? =
    if (code != null && code in BUSY_CODES) FOREGROUND_JOB_BUSY_MESSAGE else null

/** The copy for a FAILED background export, backup or import row. The server stores a
 *  fixed value (`export_failed`, `kms_busy`, `zip_busy`, `policy_denied`,
 *  `export_authorization_changed`, `recovery_cancelled`, `export_too_large`, `backup_too_large`, and for an import `archive_invalid`,
 *  `archive_unsupported`, `archive_too_large`, `archive_source_gone` or a quota code); anything else (an older row's exception
 *  text, or no value) reads as one fixed sentence. The stored value itself is never rendered.
 *  An older server stored the build-busy sentence instead of `zip_busy`; it reads
 *  as the same busy copy.
 *  TWIN: web `exportJobErrorMessage` ↔ iOS `exportJobErrorMessage`. */
const val EXPORT_JOB_FAILED_MESSAGE = "This couldn't be completed. Try again."
const val LEGACY_BUILD_BUSY_ERROR = "Build is busy. Try again shortly."
const val EXPORT_JOB_AUTHORITY_CHANGED_MESSAGE = "Prepare a new archive."
const val EXPORT_JOB_RECOVERY_CANCELLED_MESSAGE = "Cancelled during a service restore. Try again."
const val EXPORT_JOB_ARCHIVE_INVALID_MESSAGE = "This archive couldn't be read. Export a new archive and try again."
const val EXPORT_JOB_ARCHIVE_UNSUPPORTED_MESSAGE =
    "This isn't an archive this version of DossierMD can import. Check you chose a DossierMD archive."
const val EXPORT_JOB_ARCHIVE_TOO_LARGE_MESSAGE = "This archive is too large to import here. Ask your operator to raise the limit."
const val EXPORT_JOB_SOURCE_GONE_MESSAGE = "The uploaded archive is no longer available. Upload it again."
const val EXPORT_JOB_TOO_LARGE_MESSAGE = "This is too large to prepare in the background. Download it directly, or ask your operator to raise the limit."
const val EXPORT_JOB_BACKUP_TOO_LARGE_MESSAGE = "This family has more data than one backup can hold. Ask your operator for help."

fun exportJobErrorMessage(error: String?): String =
    foregroundJobMessage(error) ?: policyDeniedMessage(error) ?: when (error) {
        LEGACY_BUILD_BUSY_ERROR -> FOREGROUND_JOB_BUSY_MESSAGE
        "export_authorization_changed" -> EXPORT_JOB_AUTHORITY_CHANGED_MESSAGE
        "recovery_cancelled" -> EXPORT_JOB_RECOVERY_CANCELLED_MESSAGE
        "archive_invalid" -> EXPORT_JOB_ARCHIVE_INVALID_MESSAGE
        "archive_unsupported" -> EXPORT_JOB_ARCHIVE_UNSUPPORTED_MESSAGE
        "archive_too_large" -> EXPORT_JOB_ARCHIVE_TOO_LARGE_MESSAGE
        "archive_source_gone" -> EXPORT_JOB_SOURCE_GONE_MESSAGE
        "export_too_large" -> EXPORT_JOB_TOO_LARGE_MESSAGE
        "backup_too_large" -> EXPORT_JOB_BACKUP_TOO_LARGE_MESSAGE
        // Only the quota refusals an import can raise (QuotaMessages.kt holds the sentences).
        "member_limit_reached" -> MEMBER_LIMIT_MESSAGE
        "storage_limit_reached" -> STORAGE_LIMIT_MESSAGE
        "person_creation_limit" -> PERSON_CREATION_LIMIT_MESSAGE
        else -> EXPORT_JOB_FAILED_MESSAGE
    }

/** Exact status + code only; anything else is not a foreground retry. */
fun foregroundRetry(
    status: Int,
    code: String?,
    retryAfter: String?,
    responseDate: String?,
    nowEpochSeconds: Double,
): ForegroundRetry? {
    if (status != 503 || code == null) return null
    return when (code) {
        in BUSY_CODES -> ForegroundRetry(
            ForegroundRetryKind.BUSY, code, parseAuthRetry(retryAfter, responseDate, nowEpochSeconds, 1L),
        )
        "parser_unavailable" -> ForegroundRetry(
            ForegroundRetryKind.UNAVAILABLE, code, parseAuthRetry(retryAfter, responseDate, nowEpochSeconds, 5L),
        )
        // The fixed five-second wait and sentence, whatever an incidental header says.
        "security_store_unavailable" -> ForegroundRetry(
            ForegroundRetryKind.SECURITY_STORE_UNAVAILABLE,
            code,
            parseAuthRetry("5", null, nowEpochSeconds).copy(securityStoreUnavailable = true),
        )
        // Positive delta-seconds, else 1 second (HTTP-date or invalid header included).
        RESTORE_GATE_BUSY_CODE -> {
            val seconds = reportRetryDelaySeconds(status, code, retryAfterHeaderSeconds(retryAfter)) ?: 1L
            ForegroundRetry(ForegroundRetryKind.BUSY, code, parseAuthRetry(seconds.toString(), null, nowEpochSeconds))
        }
        else -> null
    }
}

fun foregroundWaitMessage(retry: ForegroundRetry, formattedDeadline: String): String = when {
    retry.kind == ForegroundRetryKind.SECURITY_STORE_UNAVAILABLE -> SECURITY_STORE_UNAVAILABLE
    retry.code == RESTORE_GATE_BUSY_CODE -> RESTORE_GATE_BUSY_MESSAGE
    else -> (if (retry.kind == ForegroundRetryKind.BUSY) FOREGROUND_BUSY_PREFIX else FOREGROUND_UNAVAILABLE_PREFIX) +
        retryWaitText(retry.wait, formattedDeadline)
}

/** Remaining time from the ORIGINAL receipt deadline; kind and code never change. */
fun remainingForegroundRetry(retry: ForegroundRetry, nowEpochSeconds: Double): ForegroundRetry =
    retry.copy(wait = remainingAuthRetry(retry.wait, nowEpochSeconds))

/** Only DossierMD's own JSON 503 qualifies; the wait is anchored at the response's receipt
 *  time when OkHttp recorded it. Reads a PEEK of the body, so other readers still see it. */
fun foregroundRetryFromError(error: Throwable, nowEpochSeconds: Double): ForegroundRetry? {
    val http = error as? retrofit2.HttpException ?: return null
    val response = http.response() ?: return null
    if (response.errorBody()?.contentType()?.subtype?.equals("json", ignoreCase = true) != true) return null
    val receivedAt = response.raw().receivedResponseAtMillis.takeIf { it > 0 }?.let { it / 1000.0 }
        ?: nowEpochSeconds
    return foregroundRetry(
        http.code(),
        httpDetailCode(http),
        response.headers()["Retry-After"],
        response.headers()["Date"],
        receivedAt,
    )
}

/** The copy for a recognized foreground refusal at `nowEpochSeconds`, else null. */
fun foregroundRetryMessage(error: Throwable, nowEpochSeconds: Double): String? {
    val retry = foregroundRetryFromError(error, nowEpochSeconds) ?: return null
    return foregroundWaitMessage(remainingForegroundRetry(retry, nowEpochSeconds), formatAuthRetryDeadline(retry.wait))
}
