package com.dossiermd

import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.replayIsPut
import com.dossiermd.data.offline.replayUnreachable
import com.dossiermd.data.offline.sendReplay
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * The replay worker's ONE dispatch decision: a queued write is sent
 * verbatim with its `Idempotency-Key`, as a PUT when the entry says so (the per-day journal
 * upsert) and as a POST otherwise. The worker itself needs WorkManager; this pins the pure
 * helper it delegates to, over a real Retrofit client and MockWebServer.
 */
class ReplayDispatchTest {
    private val server = MockWebServer()

    private fun api(): ApiService = Retrofit.Builder()
        .baseUrl(server.url("/"))
        .addConverterFactory(GsonConverterFactory.create(AppGson))
        .build()
        .create(ApiService::class.java)

    @After fun stop() = server.shutdown()

    private val putEntry = OfflineQueue.PendingWrite(
        idempotencyKey = "k-put-aaaaaaaa",
        kind = "journal_entry",
        familyId = "fam-1",
        pathSuffix = "journal-entries",
        bodyJson = """{"member_id":"m1","entry_date":"2026-09-18","text":"Slept badly","mood":2}""",
        capturedAtEpochMs = 1L,
        method = "PUT",
    )

    @Test
    fun aPutEntryReplaysAsPutWithItsKeyAndBodyVerbatim() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(200).setBody("""{"id":"j1","idempotent_replay":true}"""))
        val response = sendReplay(api(), putEntry)
        assertEquals(200, response.code())
        response.body()?.close()
        val recorded = server.takeRequest()
        assertEquals("PUT", recorded.method)
        assertEquals("/families/fam-1/journal-entries", recorded.path)
        assertEquals("k-put-aaaaaaaa", recorded.getHeader("Idempotency-Key"))
        assertEquals(putEntry.bodyJson, recorded.body.readUtf8())
    }

    @Test
    fun aCreateEntryReplaysAsPostAndKeepsItsEncodedPath() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(201).setBody("""{"id":"i1"}"""))
        val post = putEntry.copy(idempotencyKey = "k-post-aaaaaaaa", kind = "supplement_intake", pathSuffix = "supplements/s1/log", method = "POST")
        val response = sendReplay(api(), post)
        assertEquals(201, response.code())
        response.body()?.close()
        val recorded = server.takeRequest()
        assertEquals("POST", recorded.method)
        // `encoded = true` on the path: the slash inside the suffix must not become %2F.
        assertEquals("/families/fam-1/supplements/s1/log", recorded.path)
        assertEquals("k-post-aaaaaaaa", recorded.getHeader("Idempotency-Key"))
        assertEquals(post.bodyJson, recorded.body.readUtf8())
    }

    @Test
    fun aRejectionComesBackAsAStatusNotAnException() = runBlocking {
        // The worker distinguishes 2xx / 401 / 4xx / 5xx by code; a thrown HttpException here
        // would turn every rejection into a "retry later".
        server.enqueue(MockResponse().setResponseCode(422).setBody("""{"detail":"bad"}"""))
        val response = sendReplay(api(), putEntry)
        response.errorBody()?.close()
        assertEquals(422, response.code())
    }

    /** Whether a replay's answer says anything about the ENTRY. Only DossierMD's own refusal does;
     *  an outage or an appliance in front of it must leave the entry live for a later attempt. */
    private fun unreachableWhenAnswered(code: Int, contentType: String, body: String): Boolean {
        server.enqueue(MockResponse().setResponseCode(code).setHeader("Content-Type", contentType).setBody(body))
        val response = runBlocking { sendReplay(api(), putEntry) }
        return replayUnreachable(response).also { response.body()?.close(); response.errorBody()?.close() }
    }

    @Test
    fun anOutageOrAnAppliancesAnswerIsUnreachableButTheApisOwnRefusalIsNot() {
        assertTrue(unreachableWhenAnswered(403, "text/html", "<html>Sign in to Wi-Fi</html>"))
        assertTrue(unreachableWhenAnswered(401, "text/html; charset=utf-8", "<html>Authelia</html>"))
        assertTrue(unreachableWhenAnswered(404, "text/html", "<html>Not here</html>"))
        assertTrue(unreachableWhenAnswered(413, "text/html", "<html>Too large</html>"))
        assertTrue(unreachableWhenAnswered(502, "text/html", "<html>502 Bad Gateway</html>"))
        assertTrue(unreachableWhenAnswered(503, "application/json", """{"detail":"down"}"""))
        assertFalse(unreachableWhenAnswered(403, "application/json", """{"detail":"Forbidden"}"""))
        assertFalse(unreachableWhenAnswered(422, "application/json", """{"detail":"bad"}"""))
        assertFalse(unreachableWhenAnswered(200, "application/json", """{"id":"j1","idempotent_replay":true}"""))
        assertFalse(unreachableWhenAnswered(201, "application/json; charset=utf-8", """{"id":"i1"}"""))
    }

    /** A 2xx that is not DossierMD's JSON is someone else's page — a portal the POST was redirected
     *  to (OkHttp follows it) — and says nothing about the entry. */
    @Test
    fun aSuccessThatIsNotTheApisJsonIsUnreachable() {
        assertTrue(unreachableWhenAnswered(200, "text/html", "<html>Sign in to Wi-Fi</html>"))
        server.enqueue(MockResponse().setResponseCode(200).setBody("plain"))
        val untyped = runBlocking { sendReplay(api(), putEntry) }
        assertTrue("a 2xx with no content type is not our API's answer", replayUnreachable(untyped))
        untyped.body()?.close()
        // 204 No Content has no body to type; it stays a success.
        server.enqueue(MockResponse().setResponseCode(204))
        val empty = runBlocking { sendReplay(api(), putEntry) }
        assertFalse(replayUnreachable(empty))
        empty.body()?.close()
    }

    @Test
    fun theMethodDecisionIsCaseInsensitiveAndDefaultsToPost() {
        assertTrue(replayIsPut("PUT"))
        assertTrue(replayIsPut("put"))
        assertFalse(replayIsPut("POST"))
        assertFalse(replayIsPut(""))
        assertEquals("POST", OfflineQueue.PendingWrite("k-aaaaaaaa", "measurement", "f", "measurements", "{}", 0L).method)
    }
}
