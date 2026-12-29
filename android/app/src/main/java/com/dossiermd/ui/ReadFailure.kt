package com.dossiermd.ui

import com.dossiermd.data.VAULT_KEYS_CHANGED
import com.dossiermd.data.VAULT_KEY_EPOCH_CODE
import com.dossiermd.data.VAULT_KEY_EPOCH_STATUS
import com.dossiermd.data.offline.SavedCopyUnreadableException
import com.google.gson.JsonParseException
import com.google.gson.stream.MalformedJsonException
import java.io.IOException
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.withContext
import retrofit2.HttpException

// Twins: web/src/lib/readFailure.ts ↔ ios/DossierMD/UI/ReadFailure.swift.
// SAVED_COPY is phones only: web keeps no offline copy.
internal enum class ReadFailureKind { CONNECTION, SERVER, UNAVAILABLE, DENIED, REMOVED, KEYS_CHANGED, SAVED_COPY }
internal data class ReadFailure(val kind: ReadFailureKind, val requestId: String? = null)

private val REQUEST_ID = Regex("[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
internal fun sanitizeRequestId(value: String?): String? =
    value?.takeIf { it.length == 36 && REQUEST_ID.matches(it) }

internal fun readFailure(error: Throwable?): ReadFailure {
    var current = error
    var transport = false
    var decoding = false
    // Find an HTTP answer before a wrapping IOException can classify it as unreachable.
    repeat(8) {
        val cause = current ?: return@repeat
        if (cause is SavedCopyUnreadableException) return ReadFailure(ReadFailureKind.SAVED_COPY)
        if (cause is HttpException) {
            val response = cause.response()
            val contentType = response?.raw()?.header("Content-Type")
                ?: response?.errorBody()?.contentType()?.toString()
            val status = cause.code()
            if (contentType?.contains("json", ignoreCase = true) != true) {
                return ReadFailure(if (status >= 500 || status == 401 || status == 403)
                    ReadFailureKind.CONNECTION else ReadFailureKind.UNAVAILABLE)
            }
            val kind = when {
                status >= 500 -> ReadFailureKind.SERVER
                status == 401 || status == 403 -> ReadFailureKind.DENIED
                status == 404 || status == 410 -> ReadFailureKind.REMOVED
                status == VAULT_KEY_EPOCH_STATUS && httpDetailCode(cause) == VAULT_KEY_EPOCH_CODE -> ReadFailureKind.KEYS_CHANGED
                else -> ReadFailureKind.UNAVAILABLE
            }
            val references = response?.headers()?.values("X-Request-ID")
            return ReadFailure(kind, sanitizeRequestId(references?.singleOrNull()))
        }
        // Gson's malformed-JSON exception is also an IOException.
        if (cause is MalformedJsonException || cause is JsonParseException) decoding = true
        if (cause is IOException) transport = true
        current = cause.cause
    }
    return ReadFailure(if (transport && !decoding) ReadFailureKind.CONNECTION else ReadFailureKind.UNAVAILABLE)
}

/** What to report when an attempt failed and the saved copy did not open either: DossierMD's own error,
 *  with its request ID, when it answered with one; else the unreadable copy. */
internal fun savedCopyFailure(attempt: Exception, unreadable: SavedCopyUnreadableException): Exception =
    if (readFailure(attempt).kind == ReadFailureKind.SERVER) attempt else unreadable

internal class ReadObservation : AbstractCoroutineContextElement(Key) {
    companion object Key : CoroutineContext.Key<ReadObservation>
    private val lock = Any()
    private var savedFailure: ReadFailure? = null
    private var savedAt: Long? = null
    private var leftOut = false
    val failure: ReadFailure? get() = synchronized(lock) { savedFailure }
    val syncedAt: Long? get() = synchronized(lock) { savedAt }
    /** Private entries are missing from what was read ([PrivateOmitted]). */
    val privateLeftOut: Boolean get() = synchronized(lock) { leftOut }
    fun recordPrivateLeftOut() = synchronized(lock) { leftOut = true }
    fun record(failure: ReadFailure, syncedAt: Long? = null) = synchronized(lock) {
        savedFailure = failure
        savedAt = syncedAt
    }
}

internal data class ObservedRead<T>(val value: T, val observation: ReadObservation)

internal suspend fun <T> withReadObservation(block: suspend () -> T): ObservedRead<T> {
    val observation = ReadObservation()
    return withContext(observation) { ObservedRead(block(), observation) }
}

/** The same for one person's [resource], which can lack private entries. */
internal suspend fun <T> withReadObservation(resource: String, memberId: String, block: suspend () -> T): ObservedRead<T> {
    val before = PrivateOmitted.answers(resource, memberId)
    return withReadObservation(block).also {
        if (PrivateOmitted.answers(resource, memberId) != before) it.observation.recordPrivateLeftOut()
    }
}

/** For a screen that asks for every reading: the saved copy holds about 90 days of them, thinned, so it
 *  never shows that there are none. TWIN: iOS UI/ReadFailure.swift (phones only). */
internal const val ONLY_RECENT_READINGS = "Only recent readings are saved on this device. Reconnect to see all of them."

// Fixed copy twins: web/src/lib/readState.ts ↔ iOS UI/ReadFailure.swift.
internal fun retainedReadMessage(subject: String): String =
    "Couldn't refresh $subject. Showing the last information that loaded."
internal fun readFailureMessage(failure: ReadFailure): String = when (failure.kind) {
    ReadFailureKind.CONNECTION -> "Couldn't reach DossierMD. Check your connection and try again."
    ReadFailureKind.SERVER -> "DossierMD couldn't load this information. Try again."
    ReadFailureKind.UNAVAILABLE -> "This information couldn't be loaded. Try again."
    ReadFailureKind.DENIED -> "You don't have access to this information."
    ReadFailureKind.REMOVED -> "This information is no longer available."
    ReadFailureKind.KEYS_CHANGED -> VAULT_KEYS_CHANGED
    ReadFailureKind.SAVED_COPY -> "Couldn't reach DossierMD, and the copy saved on this device can't be opened. Try again when you're online."
}
