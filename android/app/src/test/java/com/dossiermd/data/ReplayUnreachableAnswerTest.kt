package com.dossiermd.data

import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.ReplayOutcome
import com.dossiermd.data.offline.drainOfflineQueue
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.OfflineState
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * What the replay does with an answer that means "we could not reach DossierMD"
 * (`OfflinePolicy.isUnreachable`).
 *
 * A queued entry is the ONLY copy of what the user logged. The drain parks a 4xx as "Needs review"
 * and stops replaying it until someone taps Retry — right for DossierMD refusing the entry, wrong
 * for a hotel portal, a WAF block page or a self-hosted auth gate answering an HTML 403 in front of
 * it: that says nothing about the entry, yet it parked every queued row, fired "The server wouldn't
 * accept an entry", and left them unsent after the network came good. Such an answer must leave
 * the entry live and ask WorkManager to retry with its backoff — the same as a 5xx.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ReplayUnreachableAnswerTest {
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private val clock = com.dossiermd.MutableRetryClock()
    private lateinit var repo: DossierMDRepository

    private val entry = OfflineQueue.PendingWrite(
        idempotencyKey = "queued-key-unreachable",
        kind = "measurement",
        familyId = FAMILY,
        pathSuffix = "measurements",
        bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":71.2}""",
        capturedAtEpochMs = 1_792_152_000_000L,
    )

    @Before fun setup() {
        OfflineState.markOnline()
        val vault = OfflineVault(tmp.root, { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }, retryClock = clock)
        vault.setActiveScope("user-1", FAMILY)
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        val ctx = RuntimeEnvironment.getApplication()
        repo = DossierMDRepository(service, TokenStore(ctx), HealthConnectManager(ctx), vault = vault)
        runBlocking {
            repo.tokens.save(TokenPair("access", "refresh"))
            repo.offlineQueue()!!.enqueue(entry)
        }
    }

    @After fun teardown() {
        runBlocking { repo.tokens.clear() }
        OfflineState.markOnline()
        server.shutdown()
    }

    private fun answer(code: Int, contentType: String, body: String) {
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", contentType).setBody(body))
    }

    private suspend fun drainReportingRefusals(): Pair<ReplayOutcome, Int> {
        var refused = 0
        val outcome = drainOfflineQueue(repo) { refused += it }
        return outcome to refused
    }

    private suspend fun assertStillQueuedForALaterAttempt(result: Pair<ReplayOutcome, Int>) {
        assertEquals(ReplayOutcome.RETRY_LATER, result.first)
        assertEquals("nothing was refused by DossierMD, so nothing may be reported", 0, result.second)
        val queued = repo.offlineQueue()!!.snapshot().single()
        assertEquals(entry.idempotencyKey, queued.idempotencyKey)
        assertNull("must not be parked as 'Needs review'", queued.failureStatus)
        assertTrue(queued.willReplay)
    }

    @Test fun aCaptivePortalsHtml403LeavesTheEntryQueuedForALaterAttempt() = runBlocking {
        answer(403, "text/html", "<html><body>Sign in to Hospital Guest Wi-Fi</body></html>")
        answer(403, "text/html", "<html><body>Sign in to Hospital Guest Wi-Fi</body></html>") // `/me` too

        assertStillQueuedForALaterAttempt(drainReportingRefusals())
    }

    @Test fun aReverseProxyAuthGatesHtml401LeavesTheEntryQueued() = runBlocking {
        answer(401, "text/html; charset=utf-8", "<html><body>Authelia — please log in</body></html>")

        assertStillQueuedForALaterAttempt(drainReportingRefusals())
    }

    @Test fun aProxy502LeavesTheEntryQueued() = runBlocking {
        answer(502, "text/html", "<html><body><h1>502 Bad Gateway</h1></body></html>")
        answer(502, "text/html", "<html><body><h1>502 Bad Gateway</h1></body></html>") // `/me` too

        assertStillQueuedForALaterAttempt(drainReportingRefusals())
    }

    /**
     * A 2xx is a receipt only when DossierMD sent it. OkHttp follows redirects, so a
     * portal or WAF that answers the POST with a 302 to its own sign-in page reaches the drain as that
     * page's 200 — and a verdict by status class alone DEQUEUED an entry that never arrived.
     */
    @Test fun aRedirectToAPortalsHtml200LeavesTheEntryQueued() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(302).setHeader("Location", "/portal/login"))
        answer(200, "text/html", "<html><body>Sign in to Hotel Guest Wi-Fi</body></html>")

        assertStillQueuedForALaterAttempt(drainReportingRefusals())
    }

    @Test fun theApisOwnJson403IsStillARefusalThatNeedsReview() = runBlocking {
        // DossierMD refusing the entry (a role change, say) is exactly what "Needs review" is for.
        answer(403, "application/json", """{"detail":"You have read-only access to this family"}""")

        val (outcome, refused) = drainReportingRefusals()

        assertEquals(ReplayOutcome.DONE, outcome)
        assertEquals(1, refused)
        assertEquals(403, repo.offlineQueue()!!.snapshot().single().failureStatus)
    }

    @Test fun json_2xx_without_verified_id_keeps_capture() = runBlocking {
        // TWIN: ReplayDrainTests.testJson2xxWithoutVerifiedIdKeepsCapture. REAL raw drain.
        val vectors = listOf(201 to "", 201 to "{", 200 to "{}", 201 to "{\"id\":null}",
            201 to "{\"id\":\"\"}", 201 to "{\"id\":\" \\t\\n\"}", 201 to "{\"id\":42}",
            201 to "{\"id\":true}", 201 to "{\"id\":\"saved\",\"idempotent_replay\":\"true\"}",
            201 to "{\"id\":\"saved\",\"idempotent_replay\":null}", 204 to "")
        for (method in listOf("POST", "PUT")) for ((status, body) in vectors) {
            val root = tmp.newFolder()
            val local = MockWebServer()
            val tokens = TokenStore(RuntimeEnvironment.getApplication())
            tokens.clear(); tokens.save(TokenPair("access", "refresh"))
            val secret = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
            val vault = OfflineVault(root, { secret }, retryClock = clock)
            vault.setActiveScope("user-1", FAMILY)
            val api = Retrofit.Builder().baseUrl(local.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
            val subject = DossierMDRepository(api, tokens, HealthConnectManager(RuntimeEnvironment.getApplication()), vault = vault)
            try {
                val q = subject.offlineQueue()!!
                val original = entry.copy(method = method, kind = if (method == "PUT") "journal_entry" else "measurement",
                    pathSuffix = if (method == "PUT") "journal-entries" else "measurements")
                q.enqueue(original); q.enqueue(entry.copy(idempotencyKey = "next-eligible-key"))
                val response = MockResponse().setResponseCode(status).setBody(body)
                if (status != 204) response.setHeader("Content-Type", "application/json")
                local.enqueue(response)
                var refused = 0
                assertEquals(ReplayOutcome.RETRY_LATER, drainOfflineQueue(subject) { refused += it })
                assertEquals(0, refused); assertEquals(1, local.requestCount)
                val sent = local.takeRequest()
                assertEquals(method, sent.method); assertEquals(original.bodyJson, sent.body.readUtf8())
                assertEquals(original.idempotencyKey, sent.getHeader("Idempotency-Key"))
                val retained = q.snapshot().first()
                assertEquals(original.bodyJson, retained.bodyJson); assertEquals(original.capturedAtEpochMs, retained.capturedAtEpochMs)
                assertNull(retained.confirmedId); assertNull(retained.failureStatus); assertEquals(0, retained.serverFailures)
                assertTrue(retained.willReplay); assertTrue(subject.hasSession())
                val reopened = OfflineQueue(root, { secret }, "user-1", retryClock = clock).snapshot()
                assertEquals(2, reopened.size); assertEquals(original.bodyJson, reopened.first().bodyJson)
                assertEquals(original.idempotencyKey, reopened.first().idempotencyKey)
                assertEquals(original.capturedAtEpochMs, reopened.first().capturedAtEpochMs)
                local.enqueue(MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json").setBody("{\"id\":\"saved-1\",\"idempotent_replay\":true}"))
                local.enqueue(MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json").setBody("{\"id\":\"saved-2\"}"))
                local.enqueue(MockResponse().setResponseCode(503)) // post-drain /me only
                assertEquals(ReplayOutcome.DONE, drainOfflineQueue(subject) {})
                val retried = local.takeRequest()
                assertEquals(original.bodyJson, retried.body.readUtf8()); assertEquals(original.idempotencyKey, retried.getHeader("Idempotency-Key"))
                val ack = q.projectionSnapshot().first { it.idempotencyKey == original.idempotencyKey }
                assertEquals("saved-1", ack.confirmedId); assertEquals(false, ack.willReplay)
            } finally { tokens.clear(); local.shutdown(); OfflineState.markOnline() }
        }
    }

    @Test fun expiredAndPrunableCapturesNeverReachHttpButTheLastSafeMillisecondDoes() = runBlocking {
        val q = repo.offlineQueue()!!
        clock.wall = entry.capturedAtEpochMs + 358L * 86_400_000 - 1
        answer(201, "application/json", "{\"id\":\"saved-1\",\"idempotent_replay\":true}")
        answer(503, "text/html", "")
        assertEquals(ReplayOutcome.DONE, drainOfflineQueue(repo) {})
        val write = server.takeRequest()
        assertEquals("POST", write.method)
        for ((index, age) in listOf(358L * 86_400_000, 365L * 86_400_000 + 1).withIndex()) {
            val old = entry.copy(idempotencyKey = "expired-key-$index")
            q.enqueue(old); clock.wall = entry.capturedAtEpochMs + age
            val before = server.requestCount
            assertEquals(ReplayOutcome.DONE, drainOfflineQueue(repo) {})
            assertEquals(before, server.requestCount)
            assertEquals("expired", q.snapshot().first { it.idempotencyKey == old.idempotencyKey }.retryBlockedReason)
            assertTrue(repo.hasSession())
        }
    }

    private companion object {
        const val FAMILY = "fam-replay"
    }
}
