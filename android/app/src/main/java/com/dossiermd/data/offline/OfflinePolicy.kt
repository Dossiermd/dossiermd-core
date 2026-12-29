package com.dossiermd.data.offline

import retrofit2.HttpException
import kotlinx.coroutines.*
import kotlin.coroutines.coroutineContext

/**
 * The ONE rule for what a failed request means for the **session**, plus the deadlines that stop
 * the app waiting on a network that isn't answering.
 *
 * Pure by design — the `widgetMode(...)` / [GlucoseBroadcast][com.dossiermd.data.GlucoseBroadcast]
 * precedent: a decision that can cost a user their account and their offline snapshot must be
 * unit-testable without a device. iOS twin: `Data/Offline/OfflinePolicy.swift` — keep the rule and
 * the deadline numbers identical (pinned in `OfflinePolicyTest` / `OfflinePolicyTests`).
 */
object OfflinePolicy {
    // TWIN: iOS OfflinePolicy.retryBlockReason; elapsed milliseconds, never medical dates.
    const val FORM_RETRY_MAX_AGE_MS = 6L * 86_400_000
    /** A week inside the year the server keeps a queued kind's receipt (`QUEUE_RETENTION_DAYS`,
     *  app/services/idempotency.py): resent after that, an entry whose answer was lost would be saved
     *  twice. Pinned by tests/test_idempotency.py. */
    const val QUEUE_RETRY_MAX_AGE_MS = 358L * 86_400_000

    /** How far the phone's clock may step back and the entry still be sent. A network time correction
     *  between two attempts is ordinary; parking an entry for it would stop a dose from ever being sent.
     *  An age can come out too low by at most this, which both limits above leave room for. */
    const val CLOCK_STEP_BACK_MS = 86_400_000L

    fun retryBlockReason(capturedAtEpochMs: Long?, lastObservedAtEpochMs: Long?, nowEpochMs: Long,
        elapsedAgeMs: Long? = null, maxAgeMs: Long = QUEUE_RETRY_MAX_AGE_MS): String? {
        if (capturedAtEpochMs == null || capturedAtEpochMs <= 0 ||
            (lastObservedAtEpochMs != null && lastObservedAtEpochMs < capturedAtEpochMs) ||
            (elapsedAgeMs != null && elapsedAgeMs < 0)) return "clock"
        val latest = lastObservedAtEpochMs ?: capturedAtEpochMs
        if (nowEpochMs < latest - CLOCK_STEP_BACK_MS) return "clock"
        return if (maxOf(nowEpochMs - capturedAtEpochMs, latest - capturedAtEpochMs, elapsedAgeMs ?: 0) >= maxAgeMs) "expired" else null
    }

    // TWIN: iOS OfflinePolicy.withDeadline. Cancel the work, never wait for its unwind.
    suspend fun <T> withDeadline(milliseconds: Long, scheduler: DeadlineScheduler = SystemDeadlineScheduler,
        work: suspend () -> T): T? {
        val context = coroutineContext.minusKey(Job)
        return suspendCancellableCoroutine { continuation ->
            val race = DeadlineRace(continuation)
            continuation.invokeOnCancellation { race.cancel() }
            val worker = CoroutineScope(context).launch(start = CoroutineStart.LAZY) {
                try { race.finish(Result.success(work())) }
                catch (error: Throwable) { race.finish(Result.failure(error)) }
            }
            race.installWorker(worker)
            race.installTimer(scheduler.schedule(milliseconds) { race.finish(Result.success(null)) })
            worker.start()
        }
    }

    /** Check only after DossierMD's successful live /me read, never a vault fallback or failure.
     *  TWIN: ios/DossierMD/Data/Offline/OfflinePolicy.swift `vaultFamilyStillMember`. */
    fun vaultFamilyStillMember(vaultFamilyId: String?, memberships: List<String>): Boolean =
        vaultFamilyId == null || vaultFamilyId in memberships

    /**
     * How long a session restore (cold start, or after a biometric/PIN unlock) waits for the
     * network before opening from the encrypted vault instead.
     *
     * This is what stops the lock screen freezing on a hospital network that associates but never
     * routes: there, no request fails fast — each one runs to its own socket timeout — so without a
     * deadline the user watches a dead screen through five of them in a row. A healthy network
     * answers well inside this, so the online path is unchanged.
     */
    const val SESSION_DEADLINE_MS = 4_000L

    /** Hard cap on ONE read at a SCREEN call site — `boundedRead`, `scopedRead` and the handful of
     *  bespoke `withTimeout`s around a read. Generous — this is a backstop against an unbounded
     *  stall, not a latency target. This is the OUTER bound; see [VAULT_ATTEMPT_DEADLINE_MS].
     *
     *  Also reused as a generic 20 s anti-stall backstop off-screen — `RealtimeClient`'s event-ticket
     *  mint and the refresh client's whole call — so retuning it retunes those too. */
    const val READ_DEADLINE_MS = 20_000L

    /**
     * Hard cap on the network attempt made INSIDE [OfflineFallbackApi] before the encrypted
     * snapshot answers instead — and therefore strictly shorter than [READ_DEADLINE_MS].
     *
     * The ordering is the whole point, not the number. These two were once the same constant, and
     * because the screen's timer is installed first a tie always went to the screen: its timeout
     * cancelled the fallback mid-attempt, and `fallback`'s `catch (e: IOException)` never saw the
     * resulting `CancellationException`. So on a network that associates but never routes — the one
     * condition the vault exists for — the snapshot on disk was never read, `markOffline` never
     * ran, nothing short-circuited, and every subsequent read paid the full deadline again.
     *
     * `readMeasurements` (ui/MeasurementsRead.kt) — the one read with a cache fallback of its own,
     * outside [OfflineFallbackApi] — uses this same bound for its network attempt inside
     * `scopedRead`, for the same reason. Pinned by `OfflineFallbackDeadlineTest` and
     * `MeasurementsReadDeadlineTest`.
     *
     * The GAP matters too: after this fires, the snapshot still has to be read and decrypted
     * inside what is left of the outer bound, and AndroidKeyStore may process a large blob (90
     * days of CGM readings) in slow secure-element chunks behind other readers on the vault
     * monitor. 12 s leaves 8 s under the screen bound — and is still above the 10 s socket read
     * timeout, so an answer that is merely slow gets its chance.
     */
    const val VAULT_ATTEMPT_DEADLINE_MS = 12_000L

    /**
     * Hard cap on ONE user-blocking write that is not a quick-log — every `FormWriteState.run`,
     * the intake submit, voice apply. A backstop against a write that never answers behind a
     * dialog that (deliberately) cannot be dismissed while busy; not a latency target.
     *
     * Strictly longer than [WRITE_DEADLINE_MS], so a form that saves through `quickLog` still
     * lets the quick-log capture win the race and queue the entry instead of reporting a failure.
     */
    const val FORM_WRITE_DEADLINE_MS = 20_000L

    /**
     * Hard cap on a request that legitimately moves a lot of bytes or does real server-side work:
     * document uploads and downloads. Twin of web `LONG_REQUEST_TIMEOUT_MS` (`web/src/lib/api.ts`).
     * The per-read socket timeout never fires on a slow-but-progressing upload, so without this a
     * one-bar connection holds the upload sheet for hours.
     */
    const val LONG_REQUEST_DEADLINE_MS = 5 * 60_000L

    /**
     * Hard cap on the network-first attempt of ONE quick-log write before it is captured into
     * the offline queue instead.
     *
     * The socket timeouts (10 s connect / 10 s read, DNS unbounded) don't bound a write on a
     * network that associates but never routes, so "Saving…" used to sit for 10–20 s before the
     * entry was queued — and a dialog that dismissed on completion lost it. Below the socket
     * timeout by design; a healthy network answers well inside it.
     */
    const val WRITE_DEADLINE_MS = 6_000L

    // Background recovery may finish a slow session after the 4s startup UI budget.
    // TWIN: iOS OfflinePolicy recoveryDeadline/recoveryRetryInitial/recoveryRetryMax.
    // RECOVERY_RETRY_INITIAL_MS/MAX_MS also drive the event stream's reconnect backoff
    // (RealtimeClient.reconnectDelayMs) — changing them changes that ladder too.
    const val RECOVERY_DEADLINE_MS = 20_000L
    const val RECOVERY_RETRY_INITIAL_MS = 2_000L
    const val RECOVERY_RETRY_MAX_MS = 30_000L

    /**
     * True only when the SERVER said this session is no longer valid (HTTP 401/403).
     *
     * Everything else — no network, DNS failure, a socket timeout, a 5xx, a captive portal
     * answering HTML that fails to parse — means "we couldn't reach DossierMD right now" and must
     * NEVER clear tokens or wipe the offline vault. Offline is precisely when that snapshot
     * matters, and a signed-out user with no signal cannot sign back in.
     */
    fun isSessionRejected(e: Throwable?): Boolean {
        var cur = e
        var depth = 0
        // Guard the walk: Retrofit/OkHttp wrap shallowly, and a self-referential cause chain
        // (rare, but constructible) must not spin here.
        while (cur != null && depth++ < 8) {
            if (cur is HttpException && (cur.code() == 401 || cur.code() == 403)) return !isSecurityHold(cur)
            cur = cur.cause
        }
        return false
    }

    /**
     * True for the 403 `{code:"security_hold"}` a session on a new device gets from a sensitive
     * change. It says "not yet", about that one change: the session is valid,
     * so a screen must keep its form and show `detail.message`, and [isSessionRejected] is false.
     * It stays an [isApiRejection]: DossierMD answered, so nothing queues and no vault answers.
     * Reads a peek of the body, so the caller's own parse still works. iOS twin: same name.
     */
    fun isSecurityHold(e: Throwable?): Boolean {
        if (e !is HttpException || e.code() != 403 || !isApiRejection(e)) return false
        val detail = com.dossiermd.data.peekErrorDetail(e)?.takeIf { it.isJsonObject }?.asJsonObject ?: return false
        return detail.get("code")?.takeIf { it.isJsonPrimitive }?.asString == "security_hold"
    }

    /** DossierMD itself said the person asked for is gone (404) or not this login's to see (403).
     *  iOS twin: same name. */
    fun isPersonRefusal(e: Throwable?): Boolean = isApiRejection(e, setOf(403, 404)) && !isSecurityHold(e)

    /**
     * True when a rejection came from DossierMD ITSELF rather than from a network appliance
     * sitting in front of it.
     *
     * Hotel, hospital and airport captive portals answer an unauthenticated request with a
     * `403` carrying their own sign-in page — `text/html`, no `detail`. Treating that as proof
     * the server ended the session destroys the offline vault and the queued writes at the one
     * moment they matter, and the user cannot sign back in until they clear the portal. Our API
     * (FastAPI) always answers an error as JSON, so the content type is the discriminator.
     *
     * Required wherever a rejection DESTROYS the session — the OkHttp authenticator's failed
     * refresh (`Network.kt`), `refreshAccess`, and the recovery loop's direct 403. An appliance's
     * HTML 401/403 there used to clear the tokens, and the rejection path then wiped the offline
     * vault and the un-replayed write queue with it. [isSessionRejected] stays the plain rule for
     * the many read sites that only decide what to RENDER.
     *
     * iOS twin: `Data/Offline/OfflinePolicy.swift`.
     */
    fun isApiRejection(e: Throwable?, statusCodes: Set<Int> = setOf(401, 403)): Boolean {
        var cur = e
        var depth = 0
        while (cur != null && depth++ < 8) {
            if (cur is HttpException && cur.code() in statusCodes) {
                val response = cur.response() ?: return false
                val contentType = response.raw().header("Content-Type")
                    ?: response.errorBody()?.contentType()?.toString()
                    ?: return false
                return contentType.contains("json", ignoreCase = true)
            }
            cur = cur.cause
        }
        return false
    }

    /**
     * True when this failure really is "we could not reach DossierMD" — a socket, DNS, TLS or
     * timeout failure, or one of our own offline sentinels.
     *
     * `IOException` is NOT a synonym for "offline". Plenty of local work raises it: launching an
     * external viewer, reading a file, decoding a download. Treating every `IOException` as a
     * transport failure makes the UI tell a user with four bars of signal that they are offline —
     * which is exactly what happened to the document viewer's "Viewer unavailable" error, caught
     * by `DocumentHealthLaunchFailureTest` only in a full-suite run.
     *
     * Deliberately type-based, not message-based, apart from the sentinels we raise ourselves
     * ([OFFLINE_SENTINELS]). `IOException("DossierMD is offline")` is thrown by `KnownOfflineApi`
     * (the known-offline short-circuit, twice) and `Network.kt`'s `TokenAuthenticator` (a refresh
     * that failed without DossierMD ending the session), and built — not thrown — as the error
     * `OfflineUnavailableRoute` (OfflineState.kt) renders; the write-deadline one by
     * `DossierMDRepository.quickLog`. They should become a dedicated `OfflineIOException`; every
     * throw site is essential for the queue.
     */
    fun isTransportFailure(e: Throwable?): Boolean {
        if (e !is java.io.IOException || isSessionRejected(e)) return false
        var cur: Throwable? = e
        var depth = 0
        while (cur != null && depth++ < 8) {
            when (cur) {
                // SocketException covers Connect/NoRouteToHost/PortUnreachable;
                // InterruptedIOException covers SocketTimeoutException and OkHttp's own timeouts.
                is java.net.SocketException,
                is java.net.UnknownHostException,
                is java.io.InterruptedIOException,
                is javax.net.ssl.SSLException,
                // A server or proxy dropping the connection before or during the response — what a
                // restart looks like from the client. OkHttp raises it as IOException("unexpected
                // end of stream …") caused by an EOFException, or as an HTTP/2 stream reset or
                // connection shutdown. Without these, a restart read as "DossierMD answered" and
                // skipped both the vault and the write queue.
                is java.io.EOFException,
                is okhttp3.internal.http2.StreamResetException,
                is okhttp3.internal.http2.ConnectionShutdownException,
                // DossierMD could not be reached and the saved copy did not open either.
                is SavedCopyUnreadableException,
                -> return true
            }
            if (cur is java.io.IOException && cur.message in OFFLINE_SENTINELS) return true
            cur = cur.cause
        }
        return false
    }

    /**
     * True when this failure means "we could not ask DossierMD", whatever shape it arrived in —
     * the ONE gate for answering a read from the vault snapshot and for capturing a write into
     * the offline queue.
     *
     * Three shapes: a transport failure ([isTransportFailure]); any 5xx, which is a proxy or load
     * balancer saying the server behind it is down or restarting (502/503/504) or the server
     * failing mid-request; and a 401/403 that did NOT come from our API ([isApiRejection] false)
     * — a captive portal, a WAF block page, or a self-hosted reverse-proxy auth gate answering
     * HTML.
     *
     * Everything else — 400/404/409/422, and a JSON 401/403 — is DossierMD answering, and must
     * surface at the moment it happens: a validation error queued for replay only fails again
     * later, out of sight. This used to be decided by exception TYPE (`catch (e: IOException)`),
     * so a proxy's 502 during a server restart skipped both the vault and the write queue.
     *
     * A JSON 5xx counts too, deliberately, and web's gate (`web/src/lib/api.ts`) deliberately
     * differs: web has no snapshot and no queue, so a JSON 5xx there stays an `ApiError` the page
     * can explain. Here our own API answering 500 for everything is what a database outage looks
     * like, which is exactly when the snapshot and the queue are worth having; a single endpoint
     * failing deterministically is bounded by the offline dwell and by replay parking an entry
     * after repeated server failures.
     */
    fun isUnreachable(e: Throwable?): Boolean {
        if (isTransportFailure(e)) return true
        var cur = e
        var depth = 0
        while (cur != null && depth++ < 8) {
            if (cur is HttpException) {
                val code = cur.code()
                return code >= 500 || ((code == 401 || code == 403) && !isApiRejection(cur))
            }
            cur = cur.cause
        }
        return false
    }

    /** The two `IOException` messages this app raises itself to mean "offline". */
    val OFFLINE_SENTINELS = setOf(
        "DossierMD is offline",
        "write timed out after $WRITE_DEADLINE_MS ms",
    )
}

/** TWIN: iOS RetryClock. Uptime cannot be substituted with a person's reading timestamp. */
interface RetryClock {
    fun wallMs(): Long
    fun monotonicMs(): Long
    companion object {
        val SYSTEM: RetryClock = object : RetryClock {
            override fun wallMs() = System.currentTimeMillis()
            // Counts the time the phone sleeps: a reading can wait hours in a pocket.
            override fun monotonicMs() = android.os.SystemClock.elapsedRealtime()
        }
    }
}

// TWIN: ios/DossierMD/Data/Offline/OfflinePolicy.swift. Scheduling carries no session data.
fun interface DeadlineCancellation { fun cancel() }
fun interface DeadlineScheduler {
    fun schedule(afterMillis: Long, fire: () -> Unit): DeadlineCancellation
}
object SystemDeadlineScheduler : DeadlineScheduler {
    private val timer = java.util.concurrent.Executors.newSingleThreadScheduledExecutor { task ->
        Thread(task, "session-deadline").apply { isDaemon = true }
    }
    override fun schedule(afterMillis: Long, fire: () -> Unit): DeadlineCancellation {
        val handle = timer.schedule({ fire() }, afterMillis, java.util.concurrent.TimeUnit.MILLISECONDS)
        return DeadlineCancellation { handle.cancel(false) }
    }
}
private class DeadlineRace<T>(private val continuation: CancellableContinuation<T?>) {
    private val lock = Any()
    private var settled = false
    private var worker: Job? = null
    private var timer: DeadlineCancellation? = null
    fun installWorker(value: Job) {
        val cancel = synchronized(lock) { if (settled) true else { worker = value; false } }
        if (cancel) value.cancel()
    }
    fun installTimer(value: DeadlineCancellation) {
        val cancel = synchronized(lock) { if (settled) true else { timer = value; false } }
        if (cancel) value.cancel()
    }
    fun cancel() = finish(Result.failure(CancellationException()))
    fun finish(result: Result<T?>) {
        val handles = synchronized(lock) {
            if (settled) return
            settled = true
            (worker to timer).also { worker = null; timer = null }
        }
        handles.first?.cancel()
        handles.second?.cancel()
        continuation.resumeWith(result)
    }
}
