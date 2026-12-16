// TWIN: web/src/lib/useAuthRetry.ts ↔ ios/DossierMD/UI/AuthRetryState.swift.
package com.dossiermd.ui

import androidx.compose.runtime.*
import com.dossiermd.data.authRetry

/** One deadline per action. Editing a field never clears a wait or submits an action.
 *  A foreground admission 503 (kdf/zip/parser busy, parser unavailable, restore gate)
 *  shares the same per-action deadline; its kind picks the sentence. Expiry only re-enables an
 *  explicit retry. Returns whether [error] carried a wait. */
class AuthRetryState(private val clock: () -> Double = { System.currentTimeMillis() / 1_000.0 }) {
    private val waits = mutableStateMapOf<String, AuthRetry>()
    private val kinds = mutableStateMapOf<String, ForegroundRetry>()
    // A 429 person_creation_limit keeps its fixed sentence before the same wait.
    private val quotas = mutableStateMapOf<String, String>()
    private val errorKinds = mutableStateMapOf<String, Pair<Long, Boolean>>()
    private var errorSequence = 0L
    fun record(action: String, error: Throwable): Boolean {
        val foreground = foregroundRetryFromError(error, clock())
        val retry = foreground?.wait ?: authRetry(error, clock())
        errorKinds[action] = ++errorSequence to (retry != null)
        if (retry != null && retry.deadlineEpochSeconds >= (waits[action]?.deadlineEpochSeconds ?: 0.0)) {
            waits[action] = retry
            if (foreground != null) kinds[action] = foreground else kinds.remove(action)
            val quota = if (foreground == null) quotaRefusalOf(error) else null
            if (quota != null) quotas[action] = quota else quotas.remove(action)
        }
        return retry != null
    }
    fun recordRetry(action: String, retry: AuthRetry) {
        if (retry.deadlineEpochSeconds >= (waits[action]?.deadlineEpochSeconds ?: 0.0)) waits[action] = retry
        errorKinds[action] = ++errorSequence to true
    }
    fun canRetry(action: String, now: Double = clock()): Boolean = (waits[action]?.deadlineEpochSeconds ?: 0.0) <= now
    fun clear(action: String) { waits.remove(action); kinds.remove(action); quotas.remove(action); errorKinds.remove(action) }
    fun clear() { waits.clear(); kinds.clear(); quotas.clear(); errorKinds.clear() }
    fun label(action: String, normal: String, now: Double = clock()): String = if (waits.containsKey(action) && canRetry(action, now)) "Retry" else normal
    fun message(action: String, now: Double = clock()): String? {
        val retry = waits[action] ?: return null
        val remaining = remainingAuthRetry(retry, now)
        if (remaining.retryAfterSeconds == 0L) return null
        kinds[action]?.let { return foregroundWaitMessage(remainingForegroundRetry(it, now), formatAuthRetryDeadline(retry)) }
        quotas[action]?.let { return "$it ${retryWaitText(remaining, formatAuthRetryDeadline(retry))}" }
        return authWaitMessage(remaining, formatAuthRetryDeadline(retry))
    }
    /** Hide the completed countdown; a later ordinary refusal still shows its own explanation. */
    fun errorMessage(fallback: String, now: Double = clock(), vararg actions: String): String {
        val latest = errorKinds.entries.filter { it.key in actions }.maxByOrNull { it.value.first }
        return if (latest?.value?.second == true) message(latest.key, now).orEmpty() else fallback
    }
}

/** Recomposition ticks expose expiry without replaying the failed credential write. */
@Composable
internal fun rememberAuthRetryState(owner: Any?): AuthRetryState {
    val state = remember(owner) { AuthRetryState() }
    return state
}

@Composable
internal fun authRetryNow(clock: () -> Double = { System.currentTimeMillis() / 1_000.0 }): Double {
    val tick = remember { mutableStateOf(0) }
    LaunchedEffect(Unit) {
        while (true) {
            kotlinx.coroutines.delay(250)
            tick.value++
        }
    }
    // Read receipt-time state changes immediately; an older tick could show 121s for a new120s wait.
    return tick.value.let { clock() }
}

/** TWIN: iOS AuthRetryNotice. Announce the action's wait while focus stays on its button. */
@Composable
internal fun AuthRetryNotice(state: AuthRetryState, action: String, fallback: String, now: Double) {
    FormActionMessage(error = state.errorMessage(fallback, now, action).takeIf { it.isNotBlank() })
}

/** Read the fixed admission copy before any legacy one-shot body parser. */
internal fun authRetryMessage(error: Throwable): String? = quotaRefusalMessage(error, System.currentTimeMillis() / 1_000.0)
    ?: authRetry(error, System.currentTimeMillis() / 1_000.0)?.let { authWaitMessage(it, formatAuthRetryDeadline(it)) }

/** Auth copy displays the server sentence, never a serialized structured detail object. */
internal fun authDetail(error: retrofit2.HttpException): String? {
    val detail = com.dossiermd.data.peekErrorDetail(error) ?: return null
    val message = if (detail.isJsonObject) detail.asJsonObject.get("message") else detail
    return message?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString?.takeIf { it.isNotBlank() }
}
