package com.dossiermd

import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.LEGACY_LINK_RETIRED
import kotlinx.coroutines.delay
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response
import java.io.IOException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.util.concurrent.TimeoutException

/**
 * The offline-resilience contract. Regression cover for the
 * "biometric unlock hangs / signs you out on a hospital network" bug: the app must treat
 * "can't reach the server" and "the server rejected you" as different things, and must never
 * wait on the network longer than the session deadline before falling back to the vault.
 *
 * iOS twin: `ios/DossierMDTests/OfflinePolicyTests.swift`.
 */
class OfflinePolicyTest {

    @Test fun retryAgeUsesElapsedTimeAndParksUntrustedClocks() {
        // TWIN: OfflinePolicyTests.testRetryAgeUsesElapsedTimeAndParksUntrustedClocks.
        val now = 1_792_152_000_000L
        val day = 86_400_000L
        assertEquals(518_400_000L, OfflinePolicy.FORM_RETRY_MAX_AGE_MS)
        assertEquals(31_449_600_000L, OfflinePolicy.QUEUE_RETRY_MAX_AGE_MS)
        assertNull(OfflinePolicy.retryBlockReason(now, now, now + 364 * day - 1))
        assertEquals("expired", OfflinePolicy.retryBlockReason(now, now, now + 364 * day))
        assertEquals("clock", OfflinePolicy.retryBlockReason(0, null, now))
        assertEquals("clock", OfflinePolicy.retryBlockReason(null, null, now))
        assertEquals("clock", OfflinePolicy.retryBlockReason(-1, null, now))
        assertEquals("clock", OfflinePolicy.retryBlockReason(Long.MAX_VALUE, null, now))
        assertEquals("clock", OfflinePolicy.retryBlockReason(now, now + 1000, now + 999))
        assertEquals("clock", OfflinePolicy.retryBlockReason(now, now, now - 1))
        assertEquals("clock", OfflinePolicy.retryBlockReason(now, now, now, -1))
        assertEquals("expired", OfflinePolicy.retryBlockReason(now, now, now + 3_600_000, 364 * day))
        assertNull(OfflinePolicy.retryBlockReason(now, now, now + 6 * day - 1, maxAgeMs = OfflinePolicy.FORM_RETRY_MAX_AGE_MS))
        assertEquals("expired", OfflinePolicy.retryBlockReason(now, now, now + 6 * day, maxAgeMs = OfflinePolicy.FORM_RETRY_MAX_AGE_MS))
        // London DST instants are elapsed milliseconds, independent of the display zone.
        for (instant in listOf("2026-03-29T00:30:00Z", "2026-10-25T01:30:00Z")) {
            val capture = java.time.Instant.parse(instant).toEpochMilli()
            assertNull(OfflinePolicy.retryBlockReason(capture, capture, capture + 364 * day - 1))
            assertEquals("expired", OfflinePolicy.retryBlockReason(capture, capture, capture + 364 * day))
        }
    }

    @Test
    fun `vault family must still be in the live memberships`() {
        // TWIN: ios/DossierMDTests/OfflinePolicyTests.swift — same vectors.
        assertTrue(OfflinePolicy.vaultFamilyStillMember(null, emptyList()))
        assertTrue(OfflinePolicy.vaultFamilyStillMember("a", listOf("a", "b")))
        assertFalse(OfflinePolicy.vaultFamilyStillMember("a", listOf("b")))
        assertFalse(OfflinePolicy.vaultFamilyStillMember("a", emptyList()))
    }

    private fun http(code: Int) =
        HttpException(Response.error<Any>(code, "".toResponseBody("text/plain".toMediaType())))

    // --- Only the server can end a session ---

    @Test
    fun `401 is a session rejection`() {
        assertTrue(OfflinePolicy.isSessionRejected(http(401)))
    }

    @Test
    fun `403 is a session rejection`() {
        assertTrue(OfflinePolicy.isSessionRejected(http(403)))
    }

    @Test
    fun `no network is not a session rejection`() {
        assertFalse(OfflinePolicy.isSessionRejected(UnknownHostException("api.dossiermd.com")))
        assertFalse(OfflinePolicy.isSessionRejected(IOException("Network is unreachable")))
    }

    @Test
    fun `a timeout is not a session rejection`() {
        // The hospital case: the network associates, the socket opens, nothing comes back.
        assertFalse(OfflinePolicy.isSessionRejected(SocketTimeoutException("timeout")))
        assertFalse(OfflinePolicy.isSessionRejected(TimeoutException("deadline")))
    }

    @Test
    fun `a captive portal answering HTML is not a session rejection`() {
        // Wi-Fi splash pages answer 200 with HTML; Gson then throws a parse error. Treating that
        // as "your session expired" is what used to sign the user out and wipe their vault.
        assertFalse(OfflinePolicy.isSessionRejected(com.google.gson.JsonSyntaxException("<html>")))
    }

    @Test
    fun `a server outage is not a session rejection`() {
        for (code in listOf(500, 502, 503, 504, 511)) {
            assertFalse("HTTP $code must not end the session", OfflinePolicy.isSessionRejected(http(code)))
        }
    }

    @Test
    fun `other 4xx are not session rejections`() {
        // 404/409/422 are about the request, not the session.
        for (code in listOf(400, 404, 409, 422, 429)) {
            assertFalse("HTTP $code must not end the session", OfflinePolicy.isSessionRejected(http(code)))
        }
    }

    @Test
    fun `a wrapped 401 is still a session rejection`() {
        assertTrue(OfflinePolicy.isSessionRejected(RuntimeException("wrapped", http(401))))
    }

    @Test
    fun `null is not a session rejection`() {
        assertFalse(OfflinePolicy.isSessionRejected(null))
    }

    @Test
    fun `a self-referential cause chain terminates`() {
        // Defensive: the walk is depth-capped, so a cyclic chain can't hang the unlock path.
        val a = RuntimeException("a")
        val b = RuntimeException("b", a)
        a.initCause(b)
        assertFalse(OfflinePolicy.isSessionRejected(a))
    }

    // --- "We could not reach DossierMD" (the vault/queue gate) ---

    private fun http(code: Int, contentType: String, body: String) =
        HttpException(Response.error<Any>(code, body.toResponseBody(contentType.toMediaType())))

    @Test
    fun `a proxy 503 is unreachable but a 422 is not`() {
        // The vault read and the write capture were gated on IOException, and HttpException is a
        // RuntimeException — so a proxy's 502/503 during a server restart skipped both.
        for (code in listOf(500, 502, 503, 504)) {
            assertTrue("HTTP $code", OfflinePolicy.isUnreachable(http(code, "text/html", "<html>down</html>")))
        }
        // Validation and conflict answers are DossierMD speaking; queueing them only fails later.
        for (code in listOf(400, 404, 409, 422, 429)) {
            assertFalse("HTTP $code", OfflinePolicy.isUnreachable(http(code, "application/json", "{\"detail\":\"x\"}")))
        }
    }

    @Test
    fun `a retired link does not reject the session`() {
        // TWIN: OfflinePolicyTests.testRetiredLinkDoesNotRejectTheSession. A 410
        // legacy_link_retired is about the old link, never the signed-in session: no sign-out,
        // vault wipe or queue drop, and it is not an outage to queue or retry against.
        val retired = http(
            410,
            "application/json",
            "{\"detail\":{\"code\":\"legacy_link_retired\",\"message\":\"$LEGACY_LINK_RETIRED\"}}",
        )
        assertFalse(OfflinePolicy.isSessionRejected(retired))
        assertFalse(OfflinePolicy.isApiRejection(retired))
        assertFalse(OfflinePolicy.isUnreachable(retired))
        assertEquals("This link format has expired. Ask for a new link.", LEGACY_LINK_RETIRED)
    }

    @Test
    fun `a captive portal's HTML 403 is unreachable`() {
        assertTrue(OfflinePolicy.isUnreachable(http(403, "text/html", "<html>Sign in to Wi-Fi</html>")))
        assertTrue(OfflinePolicy.isUnreachable(http(401, "text/html; charset=utf-8", "<html>Authelia</html>")))
    }

    @Test
    fun `the API's own JSON 403 is not unreachable`() {
        assertFalse(OfflinePolicy.isUnreachable(http(403, "application/json", "{\"detail\":\"Forbidden\"}")))
        assertFalse(OfflinePolicy.isUnreachable(http(401, "application/json", "{\"detail\":\"x\"}")))
    }

    @Test
    fun `a transport failure is unreachable and ordinary local work is not`() {
        // TWIN: Swift OfflinePolicyTests; the pre-dispatch sentinel never ends the session.
        val offline = com.dossiermd.data.offline.KnownOfflineException()
        assertTrue(OfflinePolicy.isTransportFailure(offline))
        assertTrue(OfflinePolicy.isUnreachable(offline))
        assertFalse(OfflinePolicy.isApiRejection(offline))
        assertFalse(OfflinePolicy.isSessionRejected(offline))
        assertTrue(OfflinePolicy.isUnreachable(SocketTimeoutException("timeout")))
        assertTrue(OfflinePolicy.isUnreachable(UnknownHostException("api.dossiermd.com")))
        assertFalse(OfflinePolicy.isUnreachable(IOException("No app can open this file")))
        assertFalse(OfflinePolicy.isUnreachable(null))
    }

    @Test
    fun `a connection dropped mid-restart is a transport failure`() {
        // What a server or proxy restart looks like from OkHttp: the socket closes before or during
        // the response. These used to read as "DossierMD answered" and skip the vault and the queue.
        val endOfStream = IOException("unexpected end of stream on https://api.dossiermd.com/...", java.io.EOFException("\\n not found"))
        assertTrue(OfflinePolicy.isTransportFailure(endOfStream))
        assertTrue(OfflinePolicy.isUnreachable(endOfStream))
        assertTrue(OfflinePolicy.isUnreachable(okhttp3.internal.http2.StreamResetException(okhttp3.internal.http2.ErrorCode.REFUSED_STREAM)))
        assertTrue(OfflinePolicy.isUnreachable(okhttp3.internal.http2.ConnectionShutdownException()))
    }

    @Test
    fun explicitClientRefusalsStillRequireTheApisJsonResponse() {
        val refusalCodes = (400..499).toSet()
        assertTrue(OfflinePolicy.isApiRejection(http(422, "application/json", "{}"), refusalCodes))
        assertFalse(OfflinePolicy.isApiRejection(http(403, "text/html", "<html>Sign in</html>"), refusalCodes))
        assertFalse(OfflinePolicy.isApiRejection(http(422, "application/json", "{}")))
    }

    // --- The deadlines that stop the hang ---

    @Test
    fun `session deadline is short enough to be a UI budget and read deadline is a backstop`() {
        // Pinned so the twins can't drift and so nobody quietly raises them back into a hang.
        assertEquals(4_000L, OfflinePolicy.SESSION_DEADLINE_MS)
        assertEquals(20_000L, OfflinePolicy.READ_DEADLINE_MS)
        assertEquals(20_000L, OfflinePolicy.RECOVERY_DEADLINE_MS)
        assertEquals(2_000L, OfflinePolicy.RECOVERY_RETRY_INITIAL_MS)
        assertEquals(30_000L, OfflinePolicy.RECOVERY_RETRY_MAX_MS)
        assertTrue(OfflinePolicy.SESSION_DEADLINE_MS < OfflinePolicy.READ_DEADLINE_MS)
    }

    @Test
    fun `write deadline is pinned below the socket timeout so an offline capture never pays it`() {
        // Network.kt's connect/read timeouts are 10 s each and
        // DNS is unbounded, so without this a quick-log on a network that associates but never
        // routes sat on "Saving…" for 10–20 s before the entry was captured. Pinned so the iOS
        // twin (OfflinePolicy.swift) cannot drift and nobody quietly raises it back into a hang.
        assertEquals(6_000L, OfflinePolicy.WRITE_DEADLINE_MS)
        assertTrue(OfflinePolicy.WRITE_DEADLINE_MS < 10_000L)
        assertTrue(OfflinePolicy.WRITE_DEADLINE_MS < OfflinePolicy.READ_DEADLINE_MS)
    }

    @Test
    fun `a form write outlasts a nested quick-log so the capture wins the race`() {
        // FormWriteState bounds a whole form save; a form that saves through quickLog must still
        // let the quick-log's own attempt time out and capture the entry, or a queued entry would be
        // reported as a failure. The headroom is also what NutritionScreen's createFood pre-step
        // leaves for the logFood quick-log behind it.
        assertTrue(OfflinePolicy.FORM_WRITE_DEADLINE_MS > OfflinePolicy.WRITE_DEADLINE_MS)
        assertTrue(OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2 * OfflinePolicy.WRITE_DEADLINE_MS > 0)
        assertTrue(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS < OfflinePolicy.READ_DEADLINE_MS)
        assertEquals(12_000L, OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS)
        assertEquals(20_000L, OfflinePolicy.FORM_WRITE_DEADLINE_MS)
        assertEquals(5 * 60_000L, OfflinePolicy.LONG_REQUEST_DEADLINE_MS)
    }

    @OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
    @Test
    fun `a request that never answers gives up at the session deadline`() = runTest {
        // The bug, in miniature: a server that accepts the connection and never replies. The
        // caller must come back at the deadline instead of blocking on the socket timeout.
        val started = testScheduler.currentTime
        val result = withTimeoutOrNull(OfflinePolicy.SESSION_DEADLINE_MS) {
            delay(10 * 60_000L) // a stalled call, far beyond any socket timeout
            "live"
        }
        assertNull(result)
        assertEquals(OfflinePolicy.SESSION_DEADLINE_MS, testScheduler.currentTime - started)
    }

    @Test
    fun `a healthy request is unaffected by the deadline`() = runTest {
        val result = withTimeoutOrNull(OfflinePolicy.SESSION_DEADLINE_MS) {
            delay(120)
            "live"
        }
        assertEquals("live", result)
    }

    /** iOS twin: `testASecurityHoldIsAnAnswerAboutTheChangeNotTheSession`. */
    @Test fun aSecurityHoldIsAnAnswerAboutTheChangeNotTheSession() {
        val hold = http(403, "application/json",
            """{"detail":{"code":"security_hold","message":"Later.","retry_after_seconds":60}}""")
        assertTrue(OfflinePolicy.isSecurityHold(hold))
        assertFalse(OfflinePolicy.isSessionRejected(hold))
        assertTrue(OfflinePolicy.isApiRejection(hold))
        assertFalse(OfflinePolicy.isUnreachable(hold))
        // Only DossierMD's own 403 with exactly that code.
        val forbidden = http(403, "application/json", """{"detail":"not allowed"}""")
        assertFalse(OfflinePolicy.isSecurityHold(forbidden))
        assertTrue(OfflinePolicy.isSessionRejected(forbidden))
        val portal = http(403, "text/html", """{"detail":{"code":"security_hold"}}""")
        assertFalse(OfflinePolicy.isSecurityHold(portal))
        assertTrue(OfflinePolicy.isSessionRejected(portal))
        val refused = http(401, "application/json", """{"detail":{"code":"security_hold"}}""")
        assertFalse(OfflinePolicy.isSecurityHold(refused))
        assertTrue(OfflinePolicy.isSessionRejected(refused))
    }
}

// Shared fixed clock for real queue/repository/drain fixtures; no device-time assertions.
class MutableRetryClock(var wall: Long = 1_792_152_000_000L, var mono: Long = 1000L) : com.dossiermd.data.offline.RetryClock {
    override fun wallMs() = wall
    override fun monotonicMs() = mono
}
