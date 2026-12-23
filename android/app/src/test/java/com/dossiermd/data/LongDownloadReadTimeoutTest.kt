package com.dossiermd.data

import com.dossiermd.data.offline.OfflinePolicy
import java.net.SocketTimeoutException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ExecutionException
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Before
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * GET /families/{id}/backup and GET /families/{id}/archive build the WHOLE zip before they send a
 * byte (app/api/data.py), so on any sizeable unit the main client's 10 s read timeout fired while
 * the server was still building it: the download failed on a working connection, and each attempt
 * still spent one of the six exports an hour.
 *
 * POST /families/{id}/archive/import is the same shape: it answers only once the whole merge has
 * committed, so the 10 s timeout failed an import the server went on to finish, and the retry got
 * 409 `archive_already_imported` and offered "Import anyway", a second copy.
 *
 * The global timeouts stay as they are (spec section 6: that one client also carries every
 * ordinary read, which must still give up after 10 s). Batch ingest also waits for all rows to
 * commit. Only these routes wait longer, sized
 * from [OfflinePolicy.LONG_REQUEST_DEADLINE_MS], and only for the answer to START: once the
 * headers are in, the body is back on the ordinary read timeout.
 *
 * Robolectric only because [TokenStore] takes a Context.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class LongDownloadReadTimeoutTest {
    private val server = MockWebServer()
    private val tokens = TokenStore(RuntimeEnvironment.getApplication())

    // An earlier test in the same process may have left the app known-offline, which refuses every call.
    @Before fun setup() = com.dossiermd.ui.OfflineState.markOnline()

    @After fun teardown() {
        runBlocking { tokens.clear() }
        server.shutdown()
    }

    private fun request(path: String, method: String = "GET") = Request.Builder()
        .url(server.url(path))
        .method(method, if (method == "GET") null else ByteArray(0).toRequestBody())
        .build()

    /** Fast and exact: the read timeout each route actually runs with, seen from a network
     *  interceptor added to the real client. */
    @Test fun onlyWholeZipMeasurementBatchAndInboxScanRoutesGetTheLongReadTimeout() {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = MockResponse().setBody("ok")
        }
        val api = Network.build(tokens).api
        // Spec section 6: the global client is unchanged, and still has no whole-call bound.
        assertEquals(10_000, api.readTimeoutMillis)
        assertEquals(0, api.callTimeoutMillis)
        val seen = ConcurrentHashMap<String, Int>()
        val client = api.newBuilder()
            .addNetworkInterceptor { chain ->
                val url = chain.request().url
                val path = url.encodedPath + url.encodedQuery?.let { "?$it" }.orEmpty()
                seen["${chain.request().method} $path"] = chain.readTimeoutMillis()
                chain.proceed(chain.request())
            }
            .build()
        val routes = listOf(
            "GET" to "/api/families/f1/backup",
            "GET" to "/api/families/f1/archive",
            "GET" to "/api/me",
            "GET" to "/api/families/f1/members",
            // A stored export job is already built: it streams at once, so the default applies.
            "GET" to "/api/families/f1/exports/j1/download",
            "POST" to "/api/families/f1/archive/import",
            "POST" to "/api/families/f1/measurements/batch",
            "POST" to "/api/families/f1/inbox/i1/file",
            "GET" to "/api/families/f1/inbox/i1/parts/p1",
            "GET" to "/api/families/f1/inbox/i1",
            "GET" to "/api/families/f1/inbox/i1/file",
            "POST" to "/api/families/f1/inbox/i1/parts/p1",
            "GET" to "/api/families/f1/documents/d1/content",
            "GET" to "/api/families/f1/documents/d1/content?for_sharing=true",
            "POST" to "/api/families/f1/food-estimate",
            "GET" to "/api/families/f1/food-estimate/status",
            "POST" to "/api/families/f1/record-explanations",
            "GET" to "/api/families/f1/record-explanations/capability",
            "GET" to "/api/families/f1/record-explanations/sources/record/r1",
            "GET" to "/api/families/f1/record-explanations/e1",
            "GET" to "/api/families/f1/record-explanations/saved-questions",
            "GET" to "/api/families/f1/record-explanations/cache-status",
            "DELETE" to "/api/families/f1/record-explanations/e1",
        )
        routes.forEach { (method, path) -> client.newCall(request(path, method)).execute().use { it.body.string() } }

        val long = OfflinePolicy.LONG_REQUEST_DEADLINE_MS.toInt()
        assertEquals("the backup download", long, seen["GET /api/families/f1/backup"])
        assertEquals("the archive download", long, seen["GET /api/families/f1/archive"])
        assertEquals("an ordinary read", 10_000, seen["GET /api/me"])
        assertEquals("an ordinary read", 10_000, seen["GET /api/families/f1/members"])
        assertEquals("a pre-built export job", 10_000, seen["GET /api/families/f1/exports/j1/download"])
        assertEquals("an archive import waits for the whole merge", long, seen["POST /api/families/f1/archive/import"])
        assertEquals("a batch waits for all readings to commit", long, seen["POST /api/families/f1/measurements/batch"])
        assertEquals("Inbox filing waits for its scans", long, seen["POST /api/families/f1/inbox/i1/file"])
        assertEquals("private preview waits for its scan", long, seen["GET /api/families/f1/inbox/i1/parts/p1"])
        assertEquals("ordinary Inbox reads stay bounded normally", 10_000, seen["GET /api/families/f1/inbox/i1"])
        assertEquals("a different filing verb stays ordinary", 10_000, seen["GET /api/families/f1/inbox/i1/file"])
        assertEquals("a different preview verb stays ordinary", 10_000, seen["POST /api/families/f1/inbox/i1/parts/p1"])
        assertEquals("a file's own download streams at once", 10_000, seen["GET /api/families/f1/documents/d1/content"])
        assertEquals("a photo waits for its location to be removed", long, seen["GET /api/families/f1/documents/d1/content?for_sharing=true"])
        assertEquals("a meal-photo estimate waits for a CPU vision model", long, seen["POST /api/families/f1/food-estimate"])
        assertEquals("the estimate status probe stays ordinary", 10_000, seen["GET /api/families/f1/food-estimate/status"])
        val explanations = "/api/families/f1/record-explanations"
        for (route in listOf("POST $explanations", "GET $explanations/capability"))
            assertEquals("$route waits for the AI provider", OfflinePolicy.FORM_WRITE_DEADLINE_MS.toInt(), seen[route])
        for (route in listOf("GET $explanations/sources/record/r1", "GET $explanations/e1", "GET $explanations/saved-questions", "GET $explanations/cache-status", "DELETE $explanations/e1"))
            assertEquals("$route stays ordinary", 10_000, seen[route])
    }

    /** The behaviour itself, in real time: every route answers its headers after 11 s. The
     *  three calls run side by side, so this costs one delay, not three. */
    @Test fun aZipWhoseHeadersArriveAfterTenSecondsStillDownloadsWhileAnOrdinaryReadTimesOut() {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) =
                MockResponse().setHeadersDelay(11, TimeUnit.SECONDS).setBody("PK-zip-bytes")
        }
        val client: OkHttpClient = Network.build(tokens).api
        val pool = Executors.newFixedThreadPool(3)
        try {
            fun start(path: String) = pool.submit<Pair<String, Long>> {
                val began = System.nanoTime()
                val body = client.newCall(request(path)).execute().use { it.body.string() }
                body to TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - began)
            }
            val backup = start("/api/families/f1/backup")
            val archive = start("/api/families/f1/archive")
            val ordinary = start("/api/me")

            listOf("backup" to backup, "archive" to archive).forEach { (name, call) ->
                val (body, tookMs) = try {
                    call.get(60, TimeUnit.SECONDS)
                } catch (e: ExecutionException) {
                    throw AssertionError("the $name download gave up before the zip was built: ${e.cause}", e.cause)
                }
                assertEquals("PK-zip-bytes", body)
                assertTrue("the $name answered in $tookMs ms, so the test did not outlast 10 s", tookMs >= 10_000)
            }
            try {
                ordinary.get(60, TimeUnit.SECONDS)
                fail("an ordinary read waited past the 10 s read timeout")
            } catch (e: ExecutionException) {
                assertTrue("expected a read timeout, got ${e.cause}", e.cause is SocketTimeoutException)
            }
        } finally {
            pool.shutdownNow()
        }
    }

    /** A create is answered after the AI provider is, which can take 15 s. Twin: iOS
     *  RecordExplanationTests testACreateAnsweredAfterFifteenSecondsSucceeds. */
    @Test fun anExplanationCreateAnsweredAfterFifteenSecondsSucceeds() {
        server.enqueue(MockResponse().setHeadersDelay(15, TimeUnit.SECONDS).setBody("created"))
        val created = Network.build(tokens).api.newCall(request("/api/families/f1/record-explanations", "POST"))
            .execute().use { it.body.string() }
        assertEquals("created", created)
    }

    /**
     * The long wait is for the server to START answering, not for every read after it. Once the
     * headers are in the zip streams, and a read that stalls there is a connection that died
     * silently (a NAT drop, no RST): it must fail at the ordinary read timeout, not hold the Data
     * export card for five minutes. The base read timeout is cut to 1 s here so the stall costs
     * seconds; the headers still arrive after 2 s, so the long first wait is pinned alongside it.
     */
    @Test fun aDownloadThatStallsMidBodyFailsAtTheOrdinaryReadTimeout() {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = MockResponse()
                .setHeadersDelay(2, TimeUnit.SECONDS)
                .setBody("PK" + "x".repeat(1_022))
                .throttleBody(512, 4, TimeUnit.SECONDS)
        }
        val client = Network.build(tokens).api.newBuilder().readTimeout(1, TimeUnit.SECONDS).build()
        client.newCall(request("/api/families/f1/archive")).execute().use { response ->
            assertEquals("the headers must still get the long wait", 200, response.code)
            val began = System.nanoTime()
            try {
                response.body.string()
                fail("a download stalled mid-body waited out the long first-byte timeout")
            } catch (e: SocketTimeoutException) {
                val tookMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - began)
                assertTrue("the stalled body read took $tookMs ms", tookMs < 3_500)
            }
        }
    }
}
