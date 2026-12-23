package com.dossiermd

import com.dossiermd.data.ApiService
import com.dossiermd.data.RealtimeClient
import com.dossiermd.data.SseTicket
import java.lang.reflect.Proxy
import java.util.Collections
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers
import retrofit2.HttpException

/**
 * While records are being restored the server ends the stream with ONE fixed
 * `event: recovery` frame, or refuses the ticket with the exact 503s. The client keeps the
 * session, announces no resource, and reconnects only after the server's floor. Twins: web
 * `RealtimeBridge.test.tsx` "recoveryStreamClosesAndReconnectsAfterRetryFloor" ↔ iOS
 * `RealtimeClientTests.testRecoveryStreamClosesAndReconnectsAfterRetryFloor`. Real time: the
 * reconnect runs on the client's own scheduler; no stream opens a network connection.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class RealtimeClientRecoveryTest {
    private class Tickets(private val answer: (call: Int) -> Any) {
        val calls: MutableList<Long> = Collections.synchronizedList(mutableListOf<Long>())
        val service = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, _ ->
            check(method.name == "eventTicket")
            calls += System.nanoTime()
            when (val result = answer(calls.size)) {
                is Throwable -> throw result
                else -> result
            }
        } as ApiService
    }

    /** /events answers: the first with [firstBody], later ones with a stream that stays quiet. */
    private fun streams(opened: AtomicInteger, firstBody: String) = OkHttpClient.Builder().addInterceptor { chain ->
        val body = if (opened.incrementAndGet() == 1) firstBody else ": connected\n\n"
        Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1)
            .code(200).message("OK").header("Content-Type", "text/event-stream")
            .body(body.toResponseBody("text/event-stream".toMediaType())).build()
    }.build()

    private fun refusal(code: Int, detailCode: String, retryAfter: String?): HttpException {
        val raw = Response.Builder()
            .request(Request.Builder().url("http://localhost/events/ticket").build())
            .protocol(Protocol.HTTP_1_1).code(code).message("refused")
            .apply { if (retryAfter != null) header("Retry-After", retryAfter) }
            .build()
        val body = """{"detail":{"code":"$detailCode","message":"fixed"}}"""
            .toResponseBody("application/json".toMediaType())
        return HttpException(retrofit2.Response.error<Any>(body, raw))
    }

    private fun waitFor(timeoutMs: Long, condition: () -> Boolean): Boolean {
        val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMs)
        while (!condition()) {
            if (System.nanoTime() > deadline) return false
            Thread.sleep(5)
        }
        return true
    }

    private fun ms(nanos: Long) = TimeUnit.NANOSECONDS.toMillis(nanos)

    @Test fun recoveryStreamClosesAndReconnectsAfterRetryFloor() {
        for (code in listOf("restore_replay_pending", "restore_gate_busy")) {
            val tickets = Tickets { SseTicket("t$it") }
            val opened = AtomicInteger()
            val frame = "event: recovery\ndata: {\"code\":\"$code\",\"retry_after_seconds\":2}\n\n" +
                "data: {\"resource\":\"records\",\"family_id\":\"f1\"}\n\n"
            val transport = streams(opened, frame)
            val client = RealtimeClient(tickets.service)
            ReflectionHelpers.setField(client, "client", transport)
            val resources = Collections.synchronizedList(mutableListOf<String>())
            try {
                client.connect { resources += it }
                assertTrue(waitFor(5_000) { tickets.calls.size >= 2 })
                val gap = ms(tickets.calls[1] - tickets.calls[0])
                assertTrue("no reconnect before the server's 2 s floor ($code waited $gap ms)", gap >= 2_000)
                // Exactly one reconnect at the floor; the hint after the frame was never forwarded.
                Thread.sleep(500)
                assertEquals(2, tickets.calls.size)
                assertTrue("no resource hint after the refusal", "records" !in resources)
            } finally {
                client.close()
                transport.dispatcher.executorService.shutdownNow()
            }
        }
    }

    @Test fun anUnknownFrameCodeIsIgnored() {
        val tickets = Tickets { SseTicket("t$it") }
        val opened = AtomicInteger()
        val transport = streams(opened, "event: recovery\ndata: {\"code\":\"private_source\"}\n\n: connected\n\n")
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        try {
            client.connect {}
            assertTrue(waitFor(5_000) { opened.get() == 1 })
            // The stream ends on its own (an empty body), which takes the ordinary ladder; the
            // unknown frame scheduled nothing extra and set no floor.
            assertEquals(0L, ReflectionHelpers.getField<Long>(client, "notBefore"))
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    /** Twin of iOS `RealtimeClientTests.testAnEventReachesTheCallback`. */
    @Test fun theServersPingIsIgnoredAndTheNextHintStillArrives() {
        val tickets = Tickets { SseTicket("t$it") }
        val transport = streams(
            AtomicInteger(),
            ": connected\n\nevent: ping\ndata: {}\n\ndata: {\"resource\":\"profile\"}\n\n",
        )
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        val resources = Collections.synchronizedList(mutableListOf<String>())
        try {
            client.connect { resources += it }
            assertTrue(waitFor(5_000) { resources.isNotEmpty() })
            assertEquals("profile", resources.first())
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }

    @Test fun busy503AndReplay503TicketRefusalsWaitForTheFloorAndKeepTheSession() {
        for ((status, code) in listOf(503 to "restore_gate_busy", 503 to "restore_replay_pending")) {
            val tickets = Tickets { if (it == 1) refusal(status, code, "2") else SseTicket("t$it") }
            val opened = AtomicInteger()
            val transport = streams(opened, ": connected\n\n")
            val client = RealtimeClient(tickets.service)
            ReflectionHelpers.setField(client, "client", transport)
            try {
                client.connect {}
                assertTrue("a recovery refusal is not a terminal refusal", waitFor(5_000) { tickets.calls.size >= 2 })
                val gap = ms(tickets.calls[1] - tickets.calls[0])
                assertTrue("$status $code reconnected after $gap ms, before its 2 s floor", gap >= 2_000)
            } finally {
                client.close()
                transport.dispatcher.executorService.shutdownNow()
            }
        }
    }

    @Test fun anotherConflictStillStopsTheStream() {
        val tickets = Tickets { refusal(409, "private_source", null) }
        val client = RealtimeClient(tickets.service)
        try {
            client.connect {}
            Thread.sleep(2_500)
            assertEquals(1, tickets.calls.size)
        } finally {
            client.close()
        }
    }

    @Test fun closingDuringTheFloorCancelsTheReconnect() {
        val tickets = Tickets { SseTicket("t$it") }
        val opened = AtomicInteger()
        val frame = "event: recovery\ndata: {\"code\":\"restore_replay_pending\",\"retry_after_seconds\":2}\n\n"
        val transport = streams(opened, frame)
        val client = RealtimeClient(tickets.service)
        ReflectionHelpers.setField(client, "client", transport)
        try {
            client.connect {}
            assertTrue(waitFor(5_000) { opened.get() == 1 })
            Thread.sleep(200)
            client.close()
            Thread.sleep(2_500)
            assertEquals(1, tickets.calls.size)
        } finally {
            client.close()
            transport.dispatcher.executorService.shutdownNow()
        }
    }
}
