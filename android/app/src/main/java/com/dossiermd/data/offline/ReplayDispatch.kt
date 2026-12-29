package com.dossiermd.data.offline

import com.dossiermd.data.ApiService
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.ResponseBody
import retrofit2.HttpException
import retrofit2.Response

/** True when a queued write replays as a PUT (the per-day journal upsert). Everything else the
 *  queue holds is a create and replays as a POST — including entries persisted before
 *  [OfflineQueue.PendingWrite.method] existed, which [OfflineQueue] reads back as `POST`. */
internal fun replayIsPut(method: String): Boolean = method.equals("PUT", ignoreCase = true)

/**
 * Sends ONE queued write verbatim — `families/<familyId>/<pathSuffix>` with its
 * `Idempotency-Key` — dispatching on [OfflineQueue.PendingWrite.method].
 * `Response<>` rather than a DTO so the caller can tell
 * 2xx / 401 / 4xx / 5xx apart without exceptions; a transport failure still throws.
 * Extracted from [ReplayWorker] so the dispatch decision is testable without WorkManager.
 */
internal suspend fun sendReplay(api: ApiService, entry: OfflineQueue.PendingWrite): Response<ResponseBody> {
    val body = entry.sentBodyJson.toRequestBody("application/json".toMediaType())
    return if (replayIsPut(entry.method)) {
        api.replayQuickLogPut(entry.familyId, entry.pathSuffix, entry.idempotencyKey, body)
    } else {
        api.replayQuickLog(entry.familyId, entry.pathSuffix, entry.idempotencyKey, body)
    }
}

/** [sendReplay], and once more when DossierMD refused a reading's time because this phone's clock runs
 *  fast. [current]: whether the drain still holds its session and queue; a lock ends it. TWIN: iOS ReplayWorker `sendPuttingTimeRight`. */
internal suspend fun sendReplayPuttingTimeRight(api: ApiService, queue: OfflineQueue, entry: OfflineQueue.PendingWrite,
    current: suspend () -> Boolean): Response<ResponseBody> {
    val answer = sendReplay(api, entry)
    val serverMs = futureReadingServerMs(answer)?.takeIf { current() } ?: return answer
    // When it can't be stored the refusal stands: left waiting, the wrong time would be accepted once it is past.
    val corrected = try { queue.putTimeRight(entry.idempotencyKey, serverMs) } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled
    } catch (_: Exception) { null } ?: return answer
    answer.errorBody()?.close()
    return sendReplay(api, corrected)
}

/**
 * True when a replay's answer means "we could not reach DossierMD" ([OfflinePolicy.isUnreachable])
 * and therefore says nothing about the entry: a 5xx, or a 4xx that is not our API's own JSON (any
 * 4xx page is an appliance's: a proxy's HTML 413 as much as a portal's 403).
 *
 * The drain parks any 4xx as "Needs review" and stops sending it until someone taps Retry — right
 * when DossierMD refuses the entry, wrong for a captive portal, a WAF block page or a self-hosted
 * auth gate answering an HTML 403 in front of it: that parked every queued row and told the user
 * the server wouldn't accept them. Read BEFORE the body is closed; the verdict needs its headers.
 *
 * A 2xx counts only when it is DossierMD's own answer — JSON, or a body-less 204.
 * OkHttp follows redirects, so a portal or WAF that answers the POST with a redirect to its sign-in
 * page reaches here as that page's `200 text/html`, and a verdict by status class alone dequeued an
 * entry that never reached DossierMD — the queue holds the only copy. Our API (FastAPI) answers
 * every body as JSON, so the content type is the discriminator, as in [OfflinePolicy.isApiRejection].
 * TWIN: iOS Data/Offline/WorkoutSubmission.swift `replayUnreachable`.
 */
internal fun replayUnreachable(response: Response<*>): Boolean {
    val json = response.headers()["Content-Type"]?.contains("json", ignoreCase = true) == true
    if (response.isSuccessful) return response.code() != 204 && !json
    return OfflinePolicy.isUnreachable(HttpException(response)) || (response.code() in 400..499 && !json)
}

/**
 * Whether an answer that [replayUnreachable] calls unreachable may still be about the one entry: a
 * 5xx, or the page a proxy or firewall gives for this body (an HTML 403, 404, 405 or 413). The drain
 * then finds out which, instead of stopping at that entry for ever. A 401, a 408 and a 429 are about
 * the session or the moment, and a 2xx page is a portal's.
 * TWIN: iOS Data/Offline/WorkoutSubmission.swift `replayMayBlameEntry`.
 */
internal fun replayMayBlameEntry(status: Int): Boolean = status >= 400 && status !in setOf(401, 408, 429)

/**
 * Whether [later] may be sent ahead of [earlier] — which a drain does when [earlier] got a 5xx and it
 * tries the next entry to learn whether the server or the entry is at fault.
 *
 * Two creates may: each POST carries its own capture time and makes its own row, so their order on
 * the server means nothing. A PUT may not pass, or be passed by, a write to the same path: the
 * journal's whole-day upsert keeps whichever body is sent LAST, so the older save replaying after
 * the newer one would leave the older text as the day's entry.
 */
internal fun replayIndependent(earlier: OfflineQueue.PendingWrite, later: OfflineQueue.PendingWrite): Boolean =
    earlier.pathSuffix != later.pathSuffix || (!replayIsPut(earlier.method) && !replayIsPut(later.method))

/**
 * The 428 codes a keyed request gets when this device did not send the family keys it needs.
 * The auth interceptor already re-sends once with keys when it holds
 * them, so one that reaches the drain means the keys are not on hand right now (app locked, vault
 * not yet unlocked, an epoch this device has not caught up with). That is never a verdict on the
 * entry: the drain stops with every entry live, as for the restore 503, and the next
 * SESSION_READY drain (unlock, foreground) sends it again. Never a session end.
 * TWIN: iOS Data/Offline/WorkoutSubmission.swift `VAULT_KEY_REFUSAL_CODES` / `replayAwaitsVaultKeys`.
 */
internal val VAULT_KEY_REFUSAL_CODES = setOf(
    "vault_locked", "vault_grant_stale", "vault_private_key_required", "vault_pending_batches",
    "vault_key_epoch_mismatch",
)

/** True when a replay's answer is DossierMD's JSON 428 asking for vault keys ([VAULT_KEY_REFUSAL_CODES]),
 *  read from the error body the drain already buffered. */
internal fun replayAwaitsVaultKeys(status: Int, body: String?): Boolean {
    if (status != 428 || body == null) return false
    val code = runCatching {
        com.google.gson.JsonParser.parseString(body).asJsonObject.get("detail")
            ?.takeIf { it.isJsonObject }?.asJsonObject?.get("code")
            ?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
    }.getOrNull()
    return code in VAULT_KEY_REFUSAL_CODES
}

/** True when a read was refused because this phone holds no key for the family, or an old one. */
internal fun lacksFamilyKey(refused: retrofit2.HttpException): Boolean =
    refused.code() == 428 && com.dossiermd.ui.httpDetailCode(refused) in setOf("vault_locked", "vault_key_epoch_mismatch")
