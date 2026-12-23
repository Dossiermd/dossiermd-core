package com.dossiermd

import com.dossiermd.data.ApiService
import com.dossiermd.data.RealtimeClient
import com.dossiermd.data.SseTicket
import java.lang.ref.WeakReference
import java.lang.reflect.Proxy
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.Collections
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers
import retrofit2.HttpException

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class RealtimeRecoveryTest {
    @Test fun backgroundCloseWhileTicketIsPendingCannotReopenTheStream() {
        val started = CountDownLatch(1)
        val release = CountDownLatch(1)
        val service = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, _ ->
            check(method.name == "eventTicket")
            started.countDown()
            check(release.await(5, TimeUnit.SECONDS))
            SseTicket("isolated-test-ticket")
        } as ApiService
        val client = RealtimeClient(service)
        // Even the pre-fix failing case must never open a real network connection.
        val transport = OkHttpClient.Builder().addInterceptor { chain ->
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
                .code(200).message("OK").header("Content-Type", "text/event-stream")
                .body("".toResponseBody()).build()
        }.build()
        ReflectionHelpers.setField(client, "client", transport)
        val executor = Executors.newSingleThreadExecutor()
        try {
            val connect = executor.submit { client.connect {} }
            assertTrue(started.await(5, TimeUnit.SECONDS))
            client.close()
            release.countDown()
            connect.get(5, TimeUnit.SECONDS)
            assertNull("A late ticket must not reopen a backgrounded or replaced stream", ReflectionHelpers.getField<Any?>(client, "source"))
        } finally {
            release.countDown()
            client.close()
            executor.shutdownNow()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    // ── The stream must heal itself ─────────────────────────────────────────────
    //
    // These run in REAL time: the reconnect is scheduled on a background executor and the ticket
    // mint is a blocking call on it, so virtual time would not advance it. Every stream here is
    // answered by an in-memory interceptor — none of them opens a network connection.

    /** Every `eventTicket()` call: its wall-clock time, and what [answer] said to do with it. */
    private class Tickets(private val answer: (call: Int) -> Any) {
        val calls: MutableList<Long> = Collections.synchronizedList(mutableListOf<Long>())
        val second = CountDownLatch(2)
        val service = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, _ ->
            check(method.name == "eventTicket")
            calls += System.nanoTime()
            second.countDown()
            when (val result = answer(calls.size)) {
                is Throwable -> throw result
                else -> result
            }
        } as ApiService
    }

    /** An /events answer that opens and then ends at once — the server restarting under it. */
    private fun droppingStream(
        opened: AtomicInteger,
        openedAt: MutableList<Long>? = null,
        onRequest: (Request) -> Unit = {},
    ) =
        OkHttpClient.Builder().addInterceptor { chain ->
            onRequest(chain.request())
            opened.incrementAndGet()
            openedAt?.add(System.nanoTime())
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
                .code(200).message("OK").header("Content-Type", "text/event-stream")
                .body("".toResponseBody("text/event-stream".toMediaType())).build()
        }.build()

    private fun ms(nanos: Long) = TimeUnit.NANOSECONDS.toMillis(nanos)

    private fun httpError(code: Int, body: String, type: String) =
        HttpException(retrofit2.Response.error<Any>(code, body.toResponseBody(type.toMediaType())))

    /** Polls [condition] in real time for up to [timeoutMs]. */
    private fun waitFor(timeoutMs: Long, condition: () -> Boolean): Boolean {
        val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMs)
        while (!condition()) {
            if (System.nanoTime() > deadline) return false
            Thread.sleep(5)
        }
        return true
    }

    // Both are written under the client's monitor, so read them under it too.
    private fun pendingReconnect(client: RealtimeClient): ScheduledFuture<*>? =
        synchronized(client) { ReflectionHelpers.getField(client, "reconnect") }

    private fun failures(client: RealtimeClient): Int =
        synchronized(client) { ReflectionHelpers.getField(client, "failures") }

    /**
     * A real socket that answers GET /events with the stream's opening comment and then goes
     * silent, holding the connection open — a half-open stream, as the client sees one. The body
     * never ends, so only the read timeout can notice it.
     */
    private class SilentStreamServer : AutoCloseable {
        private val server = ServerSocket(0, 50, InetAddress.getLoopbackAddress())
        private val accepted = Collections.synchronizedList(mutableListOf<Socket>())
        val url = "http://127.0.0.1:${server.localPort}/"
        val connections get() = accepted.size

        init {
            thread(isDaemon = true, name = "silent-stream") {
                while (true) {
                    val socket = runCatching { server.accept() }.getOrNull() ?: break
                    accepted += socket
                    socket.getOutputStream().run {
                        write("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n: connected\n\n".toByteArray())
                        flush()
                    }
                }
            }
        }

        override fun close() {
            server.close()
            accepted.forEach { runCatching { it.close() } }
        }
    }

    /** Connects with a callback that owns a sizeable object — AppRoot's closes over the Activity —
     *  and hands back only a weak handle on it, so nothing in this frame keeps it alive. */
    private fun connectHolding(client: RealtimeClient): WeakReference<Any> {
        val activity = ByteArray(1 shl 20)
        client.connect { activity.size }
        return WeakReference(activity)
    }

    private fun collected(ref: WeakReference<*>): Boolean {
        repeat(20) {
            if (ref.get() == null) return true
            System.gc()
            Thread.sleep(20)
        }
        return ref.get() == null
    }

    @Test fun aDeadStreamIsDetectedByTheServerHeartbeat() {
        // app/api/events.py sends a `ping` event every _HEARTBEAT_SECONDS = 20. A read timeout of 0
        // waits for ever on a half-open socket, so the stream dies silently and never reconnects.
        val heartbeatMs = 20_000
        val client = RealtimeClient(Tickets { SseTicket("t") }.service)
        val readTimeout = ReflectionHelpers.getField<OkHttpClient>(client, "client").readTimeoutMillis
        assertTrue(
            "the stream's read timeout ($readTimeout ms) must outlive at least two heartbeats, so one late ping is not a drop",
            readTimeout >= 2 * heartbeatMs,
        )
        assertTrue(
            "…and still be a detector: a half-open stream must fail within a few heartbeats ($readTimeout ms)",
            readTimeout <= 4 * heartbeatMs,
        )
    }

    @Test fun aDroppedStreamReconnectsWithBackoff() {
        val tickets = Tickets { SseTicket("t$it") }
        val opened = AtomicInteger()
        val openedAt = Collections.synchronizedList(mutableListOf<Long>())
        val transport = droppingStream(opened, openedAt)
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        try {
            client.connect {}
            assertTrue(
                "a stream the server closed must reconnect on its own — OkHttp's SSE never retries",
                tickets.second.await(5, TimeUnit.SECONDS),
            )
            val gap = ms(tickets.calls[1] - openedAt[0])
            assertTrue(
                "the reconnect must wait out a backoff, not spin against a server that just hung up (waited ${gap} ms)",
                gap >= 900,
            )
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    // A stream that ENDS arrives as onClosed; most real drops arrive as onFailure instead — a
    // proxy's error page, a truncated chunked body, a reset, the read timeout. OkHttp's SSE
    // routes an empty 200 to onClosed, so the tests above never reach onFailure at all.

    @Test fun aStreamThatFailsReconnects() {
        // The ticket minted, then the proxy answered GET /events with its HTML 502 while the
        // server behind it restarted — onFailure(es, null, response).
        val tickets = Tickets { SseTicket("t$it") }
        val opened = AtomicInteger()
        val transport = OkHttpClient.Builder().addInterceptor { chain ->
            opened.incrementAndGet()
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
                .code(502).message("Bad Gateway")
                .body("<html>Bad Gateway</html>".toResponseBody("text/html".toMediaType())).build()
        }.build()
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        try {
            client.connect {}
            assertTrue(
                "a stream that FAILED (not merely ended) must reconnect on its own",
                tickets.second.await(5, TimeUnit.SECONDS),
            )
            assertTrue("the reconnect must reach /events again", waitFor(2_000) { opened.get() >= 2 })
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun aHalfOpenStreamTimesOutAndReconnects() {
        // End to end over a real socket: the stream opens, then nothing more ever arrives and the
        // connection is never closed. Only the read timeout can notice — and noticing is useless
        // unless the resulting failure reconnects. The real client's configuration, with the
        // 60 s window shrunk so the test does not wait out three heartbeats.
        SilentStreamServer().use { server ->
            val tickets = Tickets { SseTicket("t$it") }
            val client = RealtimeClient(tickets.service)
            val transport = ReflectionHelpers.getField<OkHttpClient>(client, "client").newBuilder()
                .readTimeout(200, TimeUnit.MILLISECONDS)
                .addInterceptor { chain ->
                    val query = chain.request().url.query
                    chain.proceed(chain.request().newBuilder().url("${server.url}events?$query").build())
                }
                .build()
            ReflectionHelpers.setField(client, "client", transport)
            try {
                client.connect {}
                assertTrue(
                    "a half-open stream must time out AND reconnect — the body never ends, so nothing else can",
                    tickets.second.await(5, TimeUnit.SECONDS),
                )
                assertTrue("the reconnect must reach the server again", waitFor(2_000) { server.connections >= 2 })
            } finally {
                client.close()
                transport.dispatcher.executorService.shutdownNow()
            }
        }
    }

    @Test fun aServerThatKeepsHangingUpIsBackedOffFurtherEachTime() {
        // GET /events answers and hangs up at once, again and again — or keeps returning 503
        // "realtime unavailable" from a server that booted without Redis. The wait must grow per
        // drop (step 0 waits 1–2 s, step 1 waits 2–4 s) and a stream that lived for under a
        // liveness window must not reset it — or every open app re-dials every 1–2 s for ever.
        val tickets = Tickets { SseTicket("t$it") }
        val opened = AtomicInteger()
        val openedAt = Collections.synchronizedList(mutableListOf<Long>())
        val transport = droppingStream(opened, openedAt)
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        try {
            client.connect {}
            assertTrue("three streams must have been tried", waitFor(10_000) { tickets.calls.size >= 3 })
            val secondGap = ms(tickets.calls[2] - openedAt[1])
            assertTrue(
                "the second reconnect must wait out the second backoff step (>= 2000 ms), waited $secondGap ms",
                secondGap >= 2_000,
            )
            // Deterministic, where the gap above is one draw of the jitter: three drops of streams
            // that each lived milliseconds are three consecutive failures.
            waitFor(2_000) { failures(client) >= 3 }
            assertEquals("a stream that hung up at once must not reset the backoff", 3, failures(client))
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    // ── The one-use ticket is an opaque string sent as ?ticket= ───────────────────────
    //
    // The server mints 43 canonical base64url characters (`-` and `_`, no dots). The client never
    // decodes it, carries its exact bytes as the only query parameter, mints a fresh one per
    // connection and keeps none. Twins: web RealtimeBridge.test.tsx / offline.test.ts, iOS
    // RealtimeClientTests.swift.
    private val opaqueFirst = "Ab-_" + "A".repeat(38) + "w"
    private val opaqueSecond = "_".repeat(42) + "8"

    @Test fun reconnectUsesFreshOpaqueTickets() {
        val tickets = Tickets { SseTicket(if (it == 1) opaqueFirst else opaqueSecond) }
        val requests = Collections.synchronizedList(mutableListOf<Request>())
        val opened = CountDownLatch(2)
        val transport = droppingStream(AtomicInteger(), onRequest = {
            requests += it
            opened.countDown()
        })
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        try {
            client.connect {}
            assertTrue(opened.await(5, TimeUnit.SECONDS))
            client.close()
            val seen = synchronized(requests) { requests.take(2) }
            // Booleans, so a failure never prints a ticket.
            assertTrue(seen.map { it.url.queryParameter("ticket") } == listOf(opaqueFirst, opaqueSecond))
            assertTrue(seen.all { it.url.queryParameterNames == setOf("ticket") })
            assertTrue(seen.all { it.header("Authorization") == null })
            val prefs = java.io.File(
                org.robolectric.RuntimeEnvironment.getApplication().applicationInfo.dataDir,
                "shared_prefs",
            )
            val stored = prefs.listFiles().orEmpty().joinToString("\n") { it.readText() }
            assertFalse(stored.contains(opaqueFirst) || stored.contains(opaqueSecond))
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun theStreamClientNeverResendsASpentTicketByItself() {
        // A transparent retry or a followed redirect would carry the one-use URL to a second
        // request (or another host): only a fresh mint may open another stream.
        val client = RealtimeClient(Tickets { SseTicket(opaqueFirst) }.service)
        val stream = ReflectionHelpers.getField<OkHttpClient>(client, "client")
        assertFalse(stream.retryOnConnectionFailure)
        assertFalse(stream.followRedirects)
        assertFalse(stream.followSslRedirects)
        // The one interceptor is the client signal (ADR-0062): build-constant headers and the
        // 426 check. It never logs, retries or redirects.
        assertTrue(
            "only the client-signal interceptor on the stream client",
            stream.interceptors.map { it.javaClass.simpleName } == listOf("ClientSignalInterceptor"),
        )
        assertTrue(stream.networkInterceptors.isEmpty())
    }

    @Test fun aRedirectedAdmissionIsNotFollowedAndMintsAgain() {
        okhttp3.mockwebserver.MockWebServer().use { elsewhere ->
            okhttp3.mockwebserver.MockWebServer().use { server ->
                server.enqueue(
                    okhttp3.mockwebserver.MockResponse().setResponseCode(302)
                        .setHeader("Location", elsewhere.url("/events").toString()),
                )
                server.enqueue(
                    okhttp3.mockwebserver.MockResponse().setResponseCode(200)
                        .setHeader("Content-Type", "text/event-stream").setBody(": connected\n\n"),
                )
                val tickets = Tickets { SseTicket(if (it == 1) opaqueFirst else opaqueSecond) }
                val client = RealtimeClient(tickets.service)
                val real = ReflectionHelpers.getField<OkHttpClient>(client, "client")
                val transport = real.newBuilder().addInterceptor { chain ->
                    val query = chain.request().url.query
                    chain.proceed(chain.request().newBuilder().url(server.url("/events?$query")).build())
                }.build()
                ReflectionHelpers.setField(client, "client", transport)
                try {
                    client.connect {}
                    assertTrue(tickets.second.await(5, TimeUnit.SECONDS))
                    assertTrue(waitFor(2_000) { server.requestCount >= 2 })
                    assertEquals("the redirect target must never see the ticket", 0, elsewhere.requestCount)
                    val first = server.takeRequest(1, TimeUnit.SECONDS)!!
                    val second = server.takeRequest(1, TimeUnit.SECONDS)!!
                    assertTrue(first.requestUrl!!.queryParameter("ticket") == opaqueFirst)
                    assertTrue(second.requestUrl!!.queryParameter("ticket") == opaqueSecond)
                } finally {
                    client.close()
                    transport.dispatcher.executorService.shutdownNow()
                }
            }
        }
    }

    @Test fun anOpaqueTicketThatLandsAfterCloseOpensNothing() {
        val started = CountDownLatch(1)
        val release = CountDownLatch(1)
        val service = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, _ ->
            check(method.name == "eventTicket")
            started.countDown()
            check(release.await(5, TimeUnit.SECONDS))
            SseTicket(opaqueFirst)
        } as ApiService
        val opened = AtomicInteger()
        val transport = droppingStream(opened)
        val client = RealtimeClient(service)
        ReflectionHelpers.setField(client, "client", transport)
        val executor = Executors.newSingleThreadExecutor()
        try {
            val connect = executor.submit { client.connect {} }
            assertTrue(started.await(5, TimeUnit.SECONDS))
            client.close() // sign-out / identity change while the mint is in flight
            release.countDown()
            connect.get(5, TimeUnit.SECONDS)
            assertEquals(0, opened.get())
            assertNull(ReflectionHelpers.getField<Any?>(client, "source"))
        } finally {
            release.countDown()
            client.close()
            executor.shutdownNow()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun aFailedTicketMintRetries() {
        // The server is restarting behind its proxy: the first mint is the proxy's HTML 502.
        val tickets = Tickets { call ->
            if (call == 1) {
                HttpException(retrofit2.Response.error<Any>(502, "<html>Bad Gateway</html>".toResponseBody("text/html".toMediaType())))
            } else {
                SseTicket("t$call")
            }
        }
        val opened = AtomicInteger()
        val transport = droppingStream(opened)
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        try {
            client.connect {}
            assertTrue(
                "a ticket mint that could not reach DossierMD must be retried, not leave the session with no stream",
                tickets.second.await(5, TimeUnit.SECONDS),
            )
            val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2)
            while (opened.get() == 0 && System.nanoTime() < deadline) Thread.onSpinWait()
            assertTrue("the retried ticket must open the stream", opened.get() >= 1)
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun aTicketMintThatDrewA401Retries() {
        // A bare 401 means the access token was rejected or superseded — a refresh that failed
        // WITHOUT ending the session fails as IOException("DossierMD is offline") (Network.kt),
        // not as a 401 — and an offline unlock mints before it has an access token. Neither is
        // DossierMD refusing the stream for good: the next attempt succeeds.
        val tickets = Tickets { call ->
            if (call == 1) {
                HttpException(
                    retrofit2.Response.error<Any>(
                        401,
                        """{"detail":"invalid token"}""".toResponseBody("application/json".toMediaType()),
                    ),
                )
            } else {
                SseTicket("t$call")
            }
        }
        val opened = AtomicInteger()
        val transport = droppingStream(opened)
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        try {
            client.connect {}
            assertTrue("a 401 on the ticket mint must be retried", tickets.second.await(5, TimeUnit.SECONDS))
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun reconnectDelaysBackOffWithJitterAndACap() {
        // Equal jitter over the recovery ladder (2 s → 30 s): each step waits between half and
        // all of its step, the step doubles per consecutive failure, and it never exceeds the cap.
        val low = kotlin.random.Random(0)
        repeat(50) {
            assertTrue(RealtimeClient.reconnectDelayMs(0, low) in 1_000L..2_000L)
            assertTrue(RealtimeClient.reconnectDelayMs(1, low) in 2_000L..4_000L)
            assertTrue(RealtimeClient.reconnectDelayMs(2, low) in 4_000L..8_000L)
            assertTrue(RealtimeClient.reconnectDelayMs(10, low) in 15_000L..30_000L)
            assertTrue(RealtimeClient.reconnectDelayMs(Int.MAX_VALUE, low) in 15_000L..30_000L)
        }
        // Jittered: many clients dropped by one server restart must not all come back at once.
        val spread = (1..50).map { RealtimeClient.reconnectDelayMs(0, low) }.toSet()
        assertTrue("reconnect delays must be jittered, got $spread", spread.size > 10)
        // And the stream's liveness detector stays tied to the server's 20 s heartbeat.
        assertTrue(RealtimeClient.STREAM_READ_TIMEOUT_MS in 40_000L..80_000L)
    }

    @Test fun aClosedClientNeverReconnects() {
        // The stream drops, a reconnect is scheduled, and then the app is backgrounded (close()).
        // A stale generation must never mint another ticket or reopen the stream.
        val tickets = Tickets { SseTicket("t$it") }
        val opened = AtomicInteger()
        val transport = droppingStream(opened)
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        try {
            client.connect {}
            // Wait for the drop to have scheduled its reconnect — the case under test — and close
            // at once, so the margin is the whole >= 1 s jitter floor rather than a fixed sleep.
            assertTrue("the drop must schedule a reconnect", waitFor(2_000) { pendingReconnect(client) != null })
            val pending = pendingReconnect(client)!!
            client.close()
            assertTrue("close() must cancel the pending reconnect", pending.isCancelled)
            Thread.sleep(2_500) // longer than any first reconnect delay
            assertEquals("a closed client must not mint another ticket", 1, tickets.calls.size)
            assertEquals("a closed client must not reopen the stream", 1, opened.get())
            assertNull(ReflectionHelpers.getField<Any?>(client, "source"))
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun aTicketDossierMDRefusedIsNotRetried() {
        // DossierMD itself answered no — the shared demo account is read-only and its POST
        // /events/ticket is a JSON 403; a server without the endpoint answers a JSON 404. Asking
        // again cannot change either answer.
        val refusals = listOf(
            httpError(403, """{"detail":"the demo account is read-only"}""", "application/json"),
            httpError(404, """{"detail":"Not Found"}""", "application/json"),
        )
        val opened = AtomicInteger()
        val transport = droppingStream(opened)
        val runs = refusals.map { refusal -> Tickets { refusal }.let { it to RealtimeClient(it.service) } }
        try {
            runs.forEach { (_, client) ->
                ReflectionHelpers.setField(client, "client", transport)
                client.connect {}
            }
            Thread.sleep(2_500) // longer than any first reconnect delay
            runs.forEachIndexed { i, (tickets, _) ->
                assertEquals("a ${refusals[i].code()} from DossierMD must not be retried", 1, tickets.calls.size)
            }
            assertEquals(0, opened.get())
        } finally {
            runs.forEach { (_, client) -> client.close() }
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun aTicketMintAskedToComeBackLaterRetries() {
        // 408 and 429 mean "ask again later" by definition, whoever sends them — and a rate-limiting
        // CDN in front of the API answers the whole fleet reconnecting after a restart with exactly
        // that, in HTML. Treating either as a refusal left the app with no stream until the next
        // foreground: the pre-fix behaviour, on this path.
        val answers = listOf(
            httpError(429, "<html>Too Many Requests</html>", "text/html"),
            httpError(429, """{"detail":"Too many requests"}""", "application/json"),
            httpError(408, "<html>Request Timeout</html>", "text/html"),
        )
        val opened = AtomicInteger()
        val transport = droppingStream(opened)
        val runs = answers.map { answer -> Tickets { answer }.let { it to RealtimeClient(it.service) } }
        try {
            runs.forEach { (_, client) ->
                ReflectionHelpers.setField(client, "client", transport)
                client.connect {}
            }
            runs.forEachIndexed { i, (tickets, _) ->
                assertTrue(
                    "a ${answers[i].code()} on the ticket mint (${answers[i].response()?.errorBody()?.contentType()}) must be retried",
                    tickets.second.await(5, TimeUnit.SECONDS),
                )
            }
        } finally {
            runs.forEach { (_, client) -> client.close() }
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun aClosedClientLetsGoOfItsCallback() {
        // AppRoot's onResource closes over the Activity, vm and Compose state. A reconnect still
        // pending when the Activity is recreated or finished must not keep it reachable: close()
        // cancels the future, and a cancelled FutureTask drops its callable at once — even while
        // the husk waits out its delay in the executor's queue (removeOnCancelPolicy is false).
        val tickets = Tickets { httpError(502, "<html>Bad Gateway</html>", "text/html") }
        val client = RealtimeClient(tickets.service)
        val callback = connectHolding(client)
        assertNotNull("the failed mint must have scheduled a retry — the case under test", pendingReconnect(client))
        client.close()
        assertTrue("a closed client must not keep its callback (and the Activity) reachable", collected(callback))
    }

    // ── T174: the server has no event ids, so a reopen after a drop must resync ─────────────────
    //
    // Nothing replays what was published between a drop and the jittered reconnect (up to 30 s),
    // so the reopened stream re-announces every resource AppRoot handles. Twins: iOS
    // `Data/RealtimeClient.swift`, web `components/RealtimeBridge.tsx` (`missed`).

    @Test fun aStreamReopenedAfterADropResyncsEveryResource() {
        val tickets = Tickets { SseTicket("t$it") }
        val opened = AtomicInteger()
        val transport = droppingStream(opened)
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        val seen = Collections.synchronizedList(mutableListOf<String>())
        try {
            client.connect { seen += it }
            assertTrue("the dropped stream must reopen", waitFor(5_000) { opened.get() >= 2 })
            assertTrue(
                "a stream reopened after a drop must resync what it may have missed, got $seen",
                waitFor(2_000) { seen.containsAll(listOf("notifications", "profile", "memberships", "shares")) },
            )
            assertTrue(
                "every resource AppRoot handles must be resynced, got $seen",
                waitFor(2_000) { seen.toSet().containsAll(RealtimeClient.RESYNC_RESOURCES) },
            )
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun theFirstOpenDoesNotResync() {
        // The foreground hook just loaded everything; the first open has missed nothing.
        val tickets = Tickets { SseTicket("t$it") }
        val opened = AtomicInteger()
        val transport = droppingStream(opened)
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        val seen = Collections.synchronizedList(mutableListOf<String>())
        try {
            client.connect { seen += it }
            // The drop that schedules the reconnect follows the first onOpen, so once it is
            // pending the first open has run — and the second cannot have (>= 1 s jitter floor).
            assertTrue("the first stream must have opened and dropped", waitFor(2_000) { pendingReconnect(client) != null })
            assertEquals(1, opened.get())
            assertTrue("the first open must not resync, got $seen", seen.isEmpty())
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun aMissedInboxTransitionIsRefreshedOnReconnectWithoutAServerEvent() {
        val tickets = Tickets { SseTicket("t$it") }
        val opened = AtomicInteger()
        val transport = droppingStream(opened)
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        val inboxRefreshes = AtomicInteger()
        try {
            // Empty stream bodies deliver no event. Only reconnect recovery can refresh Inbox.
            client.connect { if (it == "inbox") inboxRefreshes.incrementAndGet() }
            assertTrue("the dropped stream must reopen", waitFor(5_000) { opened.get() >= 2 })
            assertTrue("a missed processing-to-ready transition must refresh Inbox", waitFor(2_000) { inboxRefreshes.get() >= 1 })
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun aStreamThatLivedPastTheReadTimeoutResetsTheBackoff() {
        // T183: a stream that outlived a whole liveness window proved the server healthy, so the
        // next drop starts again from the first backoff step; one that died sooner does not.
        val window = RealtimeClient.STREAM_READ_TIMEOUT_MS
        assertTrue(RealtimeClient.shouldResetBackoff(window))
        assertTrue(RealtimeClient.shouldResetBackoff(window * 10))
        assertFalse(RealtimeClient.shouldResetBackoff(window - 1))
        assertFalse(RealtimeClient.shouldResetBackoff(0))
        assertFalse("a stream that never opened proved nothing", RealtimeClient.shouldResetBackoff(null))
    }
}
