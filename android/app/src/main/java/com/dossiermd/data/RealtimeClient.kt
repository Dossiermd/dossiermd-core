package com.dossiermd.data

import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.sse.EventSource
import okhttp3.sse.EventSourceListener
import okhttp3.sse.EventSources
import org.json.JSONObject
import retrofit2.HttpException
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import kotlin.random.Random

/**
 * Server-Sent Events client for live updates — the "push" half of notifications while
 * the app is open. Subscribes to GET /events and forwards each change's `resource` string.
 * No polling, no Google/FCM. Tie [connect]/[close] to the foreground lifecycle.
 *
 * SSE can't set an Authorization header, so the stream credential rides the query string
 * (which a proxy may log). We never put the access token there: every connection mints a
 * one-use opaque ticket (POST /events/ticket, authed by the bearer interceptor) and opens
 * `?ticket=` with it. The server keeps only its hash and admits it once within 60 s;
 * a refused admission is a stream failure that mints again, never a sign-out. The ticket lives
 * only in this call. [connect] runs on a background thread already.
 *
 * The stream heals itself. OkHttp's SSE client never retries ("We do not auto-retry"), so a
 * server restart, a proxy 502 or TLS reset, or a half-open socket used to leave the app with no
 * live updates until the next foreground. Any drop — and a ticket mint that could not reach
 * DossierMD — now schedules a capped, jittered reconnect for the CURRENT stream only: [close]
 * moves the generation on, and a stale generation never reconnects. Twins: iOS
 * `Data/RealtimeClient.swift`, web `components/RealtimeBridge.tsx` (its `onerror` backoff).
 */
class RealtimeClient(private val api: ApiService) {
    // Long-lived but never silent: the server sends a `ping` event every 20 s. A read timeout of 0
    // disabled the only detector of a dead half-open connection — it waited for ever, and the
    // app simply stopped hearing about changes. See [STREAM_READ_TIMEOUT_MS].
    // One-use URLs: OkHttp must never resend a spent ticket by itself (a transparent retry or a
    // followed redirect would carry it to a second request or another host). Any failure goes
    // through [retryLater], which mints a fresh one. No logging interceptor on this client.
    private val client = OkHttpClient.Builder()
        .readTimeout(STREAM_READ_TIMEOUT_MS, TimeUnit.MILLISECONDS)
        .retryOnConnectionFailure(false)
        .followRedirects(false)
        .followSslRedirects(false)
        // The stream is a request to DossierMD like any other: it carries the client signal, and
        // a 426 `client_upgrade_required` is a stream failure that retries, never a sign-out.
        .addInterceptor(ClientSignalInterceptor())
        .build()
    private var source: EventSource? = null
    private var generation = 0L
    private var reconnect: ScheduledFuture<*>? = null

    /** Consecutive failed attempts in this generation — the backoff step. */
    private var failures = 0

    /** A drop or a failed attempt since the last open: the next open must resync. */
    private var missed = false

    /** The server's restore/replay floor (System.nanoTime). No open before it, not even
     *  a foreground [connect]; a new floor replaces the old one. */
    private var notBefore = 0L

    /** Blocking (it mints the ticket): call it from a background thread, never Main. */
    fun connect(onResource: (String) -> Unit) {
        val attempt = synchronized(this) { close(); failures = 0; missed = false; generation }
        open(attempt, onResource)
    }

    private fun open(attempt: Long, onResource: (String) -> Unit) {
        val waitMs = synchronized(this) {
            if (generation != attempt) return
            TimeUnit.NANOSECONDS.toMillis(notBefore - System.nanoTime())
        }
        if (waitMs > 0) {
            synchronized(this) {
                if (generation != attempt) return
                reconnect = RECONNECTS.schedule({ open(attempt, onResource) }, waitMs, TimeUnit.MILLISECONDS)
            }
            return
        }
        val ticket = try {
            // Bounded: DNS is outside the socket timeouts, and a mint that never answers must
            // become a failed attempt that reaches the retry below, not a thread parked for ever.
            runBlocking { withTimeout(OfflinePolicy.READ_DEADLINE_MS) { api.eventTicket().ticket } }
        } catch (e: Exception) {
            // A top-level runBlocking on our own thread: there is no caller coroutine to cancel,
            // so a timeout here is just another failed attempt.
            //
            // Give up only when DossierMD itself refused in a way asking again cannot change —
            // the read-only demo account's JSON 403, a server without this endpoint. Everything
            // else is transient: offline, the proxy's 502 while the server restarts, a 408 or 429
            // (they mean "ask again later" whoever sends them, and a rate-limiting CDN answers a
            // whole fleet reconnecting after a restart with one), and a 401 — a bare 401 means
            // the access token was rejected or superseded (a refresh that failed with the session
            // intact fails as IOException("DossierMD is offline"), Network.kt), and an offline
            // unlock mints with no access token until it re-mints one. A session that really
            // ended closes this client with the shell. Giving up on these used to mean no stream
            // at all for the rest of the session.
            //
            // An appliance's HTML 401/403 is retried (isUnreachable); any other HTML 4xx still
            // counts as a refusal — a proxy that does not route this path will not start to
            // mid-session, and the contract has no JSON test for statuses beyond 401/403.
            //
            // Records being restored (exact JSON 503 restore_replay_pending) or a busy gate (exact
            // 503 restore_gate_busy) keep the session and wait at least the server's floor
            // — checked before the generic rules, which would stop on any other 409.
            val floor = com.dossiermd.ui.recoveryRefusalDelaySeconds(e)
            if (floor != null) {
                retryLater(attempt, onResource, floorSeconds = floor)
                return
            }
            val refused = e is HttpException && e.code() !in setOf(401, 408, 429) &&
                !OfflinePolicy.isUnreachable(e)
            if (!refused) retryLater(attempt, onResource)
            return
        }
        val url = "${ApiEnvironment.baseUrl}events".toHttpUrl().newBuilder()
            .addQueryParameter("ticket", ticket)
            .build()
        val request = Request.Builder().url(url).build()
        synchronized(this) {
            // Ticket minting is blocking: close/replacement can happen before it returns.
            if (generation != attempt) return
            source = EventSources.createFactory(client).newEventSource(
                request,
                object : EventSourceListener() {
                    private var openedAt: Long? = null

                    override fun onOpen(es: EventSource, response: Response) {
                        openedAt = System.nanoTime()
                        // The server keeps no event ids, so whatever it published between the
                        // drop and this reopen is gone: re-announce every resource instead.
                        synchronized(this@RealtimeClient) {
                            if (generation == attempt && missed) {
                                missed = false
                                RESYNC_RESOURCES.forEach(onResource)
                            }
                        }
                    }

                    override fun onEvent(es: EventSource, id: String?, type: String?, data: String) {
                        if (type == "recovery") {
                            // One fixed frame ends the stream while records are restored: no
                            // sign-out, no resource refresh — reconnect after the floor only.
                            val floor = com.dossiermd.ui.recoveryFrameDelaySeconds(data) ?: return
                            recovering(es, attempt, floor, onResource)
                            return
                        }
                        val resource = runCatching { JSONObject(data).optString("resource") }.getOrNull()
                        synchronized(this@RealtimeClient) {
                            // `source === es`: nothing a stream sends after its recovery frame.
                            if (generation == attempt && source === es && !resource.isNullOrBlank()) {
                                onResource(resource)
                            }
                        }
                    }

                    override fun onClosed(es: EventSource) = dropped(es, attempt, openedAt, onResource)

                    override fun onFailure(es: EventSource, t: Throwable?, response: Response?) =
                        dropped(es, attempt, openedAt, onResource)
                },
            )
        }
    }

    /**
     * The server ended the stream, or it failed. Our own [close] lands here too (OkHttp reports
     * a cancel as a failure), but only after it has moved the generation on — which is exactly
     * what stops a backgrounded or replaced stream from reconnecting.
     */
    private fun dropped(es: EventSource, attempt: Long, openedAt: Long?, onResource: (String) -> Unit) {
        synchronized(this) {
            if (generation != attempt) return
            // A stream already ended by a recovery frame has its reconnect scheduled.
            if (source !== es) return
            source = null
            // Only a stream that outlived a whole liveness window proved the server healthy. A
            // server that accepts and hangs up at once must keep backing off, not reconnect every
            // second for as long as the app is open.
            val lived = openedAt?.let { TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - it) }
            if (shouldResetBackoff(lived)) failures = 0
        }
        retryLater(attempt, onResource)
    }

    /** The server's recovery frame: close this stream, then reconnect after the floor. */
    private fun recovering(es: EventSource, attempt: Long, floorSeconds: Long, onResource: (String) -> Unit) {
        synchronized(this) {
            if (generation != attempt || source !== es) return
            source = null
        }
        es.cancel()
        retryLater(attempt, onResource, floorSeconds)
    }

    private fun retryLater(attempt: Long, onResource: (String) -> Unit, floorSeconds: Long = 0L) {
        synchronized(this) {
            if (generation != attempt) return
            missed = true
            val floorMs = floorSeconds * 1000
            if (floorMs > 0) notBefore = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(floorMs)
            reconnect = RECONNECTS.schedule(
                { open(attempt, onResource) },
                maxOf(reconnectDelayMs(failures++), floorMs),
                TimeUnit.MILLISECONDS,
            )
        }
    }

    @Synchronized fun close() {
        generation++
        reconnect?.cancel(false)
        reconnect = null
        source?.cancel()
        source = null
    }

    internal companion object {
        /**
         * The stream's read timeout: three server heartbeats (`app/api/events.py`
         * `_HEARTBEAT_SECONDS = 20`). Long enough that one ping delayed by a proxy is not a drop;
         * short enough that a half-open connection surfaces as a failure — and reconnects —
         * within a minute rather than never.
         */
        const val STREAM_READ_TIMEOUT_MS = 60_000L

        /** Whether a stream that lived [livedMs] (null: it never opened) resets the backoff. */
        fun shouldResetBackoff(livedMs: Long?) = livedMs != null && livedMs >= STREAM_READ_TIMEOUT_MS

        /**
         * Every resource AppRoot's realtime handler reacts to, re-announced on the first open
         * after a drop — nothing replays what was published while the stream was down. AppRoot
         * already coalesces "measurements" (60 s). Twins: iOS `Data/RealtimeClient.swift` (same
         * list except Android-only "devices"), web `components/RealtimeBridge.tsx`
         * (`missed` → invalidate everything on reopen). Memberships refreshes only login access;
         * profile reloads /me. Neither refreshes people.
         */
        val RESYNC_RESOURCES = listOf(
            "notifications", "supplements", "support", "exports", "import-runs", "devices", "profile", "measurements", "inbox", "memberships", "shares",
        )

        /**
         * Capped exponential backoff with equal jitter, on the recovery loop's 2 s → 30 s ladder.
         * Never below half the step, so a stream that fails instantly cannot spin; spread across
         * the other half, so every open app does not reconnect in the same instant after a
         * server restart drops them all at once.
         */
        fun reconnectDelayMs(failures: Int, random: Random = Random.Default): Long {
            val step = (OfflinePolicy.RECOVERY_RETRY_INITIAL_MS shl failures.coerceIn(0, 16))
                .coerceAtMost(OfflinePolicy.RECOVERY_RETRY_MAX_MS)
            return step / 2 + random.nextLong(step / 2 + 1)
        }

        /** One daemon thread for every client. A reconnect's ticket mint blocks — it must do so
         *  here, never on Main, and a scheduled wait holds no thread at all. */
        private val RECONNECTS = Executors.newSingleThreadScheduledExecutor { runnable ->
            Thread(runnable, "realtime-reconnect").apply { isDaemon = true }
        }
    }
}
