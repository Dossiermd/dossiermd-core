package com.dossiermd.ui

import com.dossiermd.data.AppGson
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenStore
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.data.ApiService
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.JsonParseException
import com.google.gson.JsonSyntaxException
import com.google.gson.stream.MalformedJsonException
import java.io.EOFException
import java.io.IOException
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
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
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/** Twins: web readFailure.test.ts ↔ iOS ReadFailureTests.swift. No screen adoption here. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ReadFailureTest {
    @get:Rule val tmp = TemporaryFolder()
    private val id = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
    private val otherId = "e5cd389b-1ab0-475b-b2c9-7100b9a2fa88"
    private val server = MockWebServer()
    private val vault by lazy { OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32), "AES") } }
    private val raw by lazy {
        Retrofit.Builder().baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
    }
    @Before fun online() = OfflineState.markOnline()
    @After fun reset() { OfflineState.markOnline(); server.shutdown() }

    private fun repositoryApi(service: ApiService = raw): ApiService {
        val context = RuntimeEnvironment.getApplication()
        return DossierMDRepository(service, TokenStore(context), HealthConnectManager(context), vault = vault).api
    }

    private fun reply(code: Int, type: String = "application/json", reference: String? = id): MockResponse =
        MockResponse().setResponseCode(code).setHeader("Content-Type", type)
            .setBody(if (code == 200) "[]" else """{"detail":"PRIVATE NOTE"}""")
            .also { if (reference != null) it.setHeader("X-Request-ID", reference) }

    private suspend fun failure(code: Int, type: String = "application/json", reference: String? = id): Throwable {
        server.enqueue(reply(code, type, reference))
        return runCatching { raw.notifications("f") }.exceptionOrNull()!!
    }

    @Test fun `only a canonical UUID4 can be a reference`() {
        assertEquals(id, sanitizeRequestId(id))
        for (bad in listOf(null, "", "patient-name", id.uppercase(), "$id,$id", "$id\nAuthorization: secret", "$id\n", "a".repeat(4096), "c2959ed8-d071-15dd-970b-ad3570aeeae6", "c2959ed8-d071-45dd-770b-ad3570aeeae6")) {
            assertNull(sanitizeRequestId(bad))
        }
    }

    @Test fun `real Retrofit answers classify before fallback eligibility`() = runBlocking {
        for ((code, kind) in listOf(500 to ReadFailureKind.SERVER, 503 to ReadFailureKind.SERVER,
            401 to ReadFailureKind.DENIED, 403 to ReadFailureKind.DENIED,
            404 to ReadFailureKind.REMOVED, 410 to ReadFailureKind.REMOVED, 422 to ReadFailureKind.UNAVAILABLE)) {
            val error = failure(code)
            assertEquals(ReadFailure(kind, id), readFailure(error))
            assertEquals(ReadFailure(kind, id), readFailure(IOException("PRIVATE", error)))
        }
        for (code in listOf(403, 502)) {
            assertEquals(ReadFailure(ReadFailureKind.CONNECTION), readFailure(failure(code, "text/html")))
        }
        // Only the server's own key-epoch refusal says the keys changed, and reading it leaves the body.
        server.enqueue(reply(428).setBody("""{"detail":{"code":"vault_key_epoch_mismatch"}}"""))
        val keys = runCatching { raw.notifications("f") }.exceptionOrNull()
        repeat(2) { assertEquals(ReadFailure(ReadFailureKind.KEYS_CHANGED, id), readFailure(keys)) }
        assertEquals(com.dossiermd.data.VAULT_KEYS_CHANGED, readFailureMessage(readFailure(keys)))
        assertEquals(ReadFailure(ReadFailureKind.UNAVAILABLE, id), readFailure(failure(428)))
        for (reference in listOf(null, "malformed", "$id,$id")) {
            assertEquals(ReadFailure(ReadFailureKind.SERVER), readFailure(failure(503, reference = reference)))
        }
        server.enqueue(reply(503).addHeader("X-Request-ID", id))
        val duplicate = runCatching { raw.notifications("f") }.exceptionOrNull()
        assertEquals(ReadFailure(ReadFailureKind.SERVER), readFailure(duplicate))
        assertEquals(ReadFailure(ReadFailureKind.CONNECTION), readFailure(IOException("PRIVATE")))
        assertEquals(ReadFailure(ReadFailureKind.UNAVAILABLE), readFailure(IllegalArgumentException("PRIVATE")))
        assertEquals(ReadFailure(ReadFailureKind.UNAVAILABLE), readFailure(com.google.gson.JsonSyntaxException("PRIVATE")))
        val http = failure(500)
        var last: Throwable = http
        repeat(7) { last = IllegalStateException("wrapper", last) }
        assertEquals(ReadFailure(ReadFailureKind.SERVER, id), readFailure(last))
        assertEquals(ReadFailure(ReadFailureKind.UNAVAILABLE), readFailure(IllegalStateException("too deep", last)))
    }

    // Reuses data/RefreshAnswerWithoutTokensTest.kt's real Retrofit/Gson + MockWebServer pattern.
    @Test fun `a fully received malformed JSON body is unavailable even through an IOException wrapper`() = runBlocking {
        server.enqueue(reply(200).setBody("[}"))
        val error = runCatching { raw.notifications("f") }.exceptionOrNull()
        assertTrue("The real Gson converter must reject the canned body", error is MalformedJsonException)
        assertEquals(ReadFailure(ReadFailureKind.UNAVAILABLE), readFailure(error))
        assertEquals(ReadFailure(ReadFailureKind.UNAVAILABLE), readFailure(IOException("PRIVATE", error)))
    }

    @Test fun `parser failures take precedence over IOExceptions anywhere in the bounded cause chain`() {
        for (error in listOf(MalformedJsonException("PRIVATE"), JsonSyntaxException("PRIVATE"),
            JsonParseException("PRIVATE"), JsonSyntaxException(IOException("PRIVATE")),
            JsonParseException(IOException("PRIVATE")))) {
            assertEquals(ReadFailure(ReadFailureKind.UNAVAILABLE), readFailure(error))
            assertEquals(ReadFailure(ReadFailureKind.UNAVAILABLE), readFailure(IOException("PRIVATE", error)))
            assertEquals(ReadFailure(ReadFailureKind.UNAVAILABLE), readFailure(IllegalStateException("PRIVATE", IOException("PRIVATE", error))))
        }
        // An EOF alone does not establish a JSON parser failure.
        assertEquals(ReadFailure(ReadFailureKind.CONNECTION), readFailure(EOFException("PRIVATE")))
        assertEquals(ReadFailure(ReadFailureKind.CONNECTION), readFailure(IOException("PRIVATE", EOFException("PRIVATE"))))
    }

    @Test fun `nested and interleaved observations keep attempt local metadata`() = runBlocking {
        assertNull(currentCoroutineContext()[ReadObservation])
        val ready = CompletableDeferred<Unit>()
        val outer = withReadObservation {
            currentCoroutineContext()[ReadObservation]!!.record(ReadFailure(ReadFailureKind.SERVER, id), 123)
            val child = async {
                withReadObservation {
                    ready.await()
                    currentCoroutineContext()[ReadObservation]!!.record(ReadFailure(ReadFailureKind.SERVER, otherId), 456)
                    "child"
                }
            }
            ready.complete(Unit)
            child.await()
        }
        assertEquals(id, outer.observation.failure?.requestId)
        assertEquals(123L, outer.observation.syncedAt)
        assertEquals(otherId, outer.value.observation.failure?.requestId)
        assertEquals(456L, outer.value.observation.syncedAt)
        assertNull(withReadObservation { "fresh" }.observation.failure)
        assertNull(currentCoroutineContext()[ReadObservation])
    }

    @Test fun `fallback preserves failed JSON attempt and saved stamp then live success clears only itself`() = runBlocking {
        vault.setActiveScope("u", "f")
        vault.write("u", "f", VaultDatasets.NOTIFICATIONS, """[{"id":"saved-notification","kind":"reminder","read":false,"shared":false}]""")
        val api = repositoryApi()
        server.enqueue(reply(500))
        val saved = withReadObservation { api.notifications("f") }
        assertEquals(listOf("saved-notification"), saved.value.map { it.id })
        assertEquals(ReadFailure(ReadFailureKind.SERVER, id), saved.observation.failure)
        assertEquals(vault.read("u", "f", VaultDatasets.NOTIFICATIONS)!!.second, saved.observation.syncedAt)
        val offline = withReadObservation { api.notifications("f") }
        assertEquals(ReadFailure(ReadFailureKind.CONNECTION), offline.observation.failure)
        OfflineState.markOnline()
        server.enqueue(reply(200))
        val live = withReadObservation { api.notifications("f") }
        assertNull(live.observation.failure)
        assertNull(live.observation.syncedAt)
        assertEquals(id, saved.observation.failure?.requestId)
        OfflineState.markOnline()
        // Without a saved dataset the original HttpException must propagate.
        server.enqueue(reply(500))
        val missing = runCatching { withReadObservation { api.measurements("f") } }.exceptionOrNull()
        assertTrue(missing is HttpException)
        assertEquals(id, readFailure(missing).requestId)
        OfflineState.markOnline()
        server.enqueue(reply(500))
        assertEquals(listOf("saved-notification"), api.notifications("f").map { it.id }) // no observer: fallback unchanged
    }

    /** #1013: a saved copy that does not open is said to be unreadable, never "nothing saved" and
     *  never an empty list, after a failed attempt and while known offline alike. */
    @Test fun `a saved copy that cannot be opened is reported as unreadable`() = runBlocking {
        vault.setActiveScope("u", "f")
        val api = repositoryApi()
        val unreadable = ReadFailure(ReadFailureKind.SAVED_COPY)
        assertEquals("Couldn't reach DossierMD, and the copy saved on this device can't be opened. Try again when you're online.",
            readFailureMessage(unreadable))
        for (damage in listOf("bytes", "json")) {
            if (damage == "json") vault.write("u", "f", VaultDatasets.NOTIFICATIONS, "not json")
            else {
                vault.write("u", "f", VaultDatasets.NOTIFICATIONS, "[]")
                val file = tmp.root.walk().single { it.name == "${VaultDatasets.NOTIFICATIONS}.bin" }
                file.writeBytes(file.readBytes().also { it[it.lastIndex] = (it.last().toInt() xor 1).toByte() })
            }
            OfflineState.markOnline()
            // DossierMD's own answer is the cause, and keeps its request ID; anything else was not reached.
            server.enqueue(reply(500))
            assertEquals(damage, ReadFailure(ReadFailureKind.SERVER, id), readFailure(runCatching { api.notifications("f") }.exceptionOrNull()))
            OfflineState.markOnline()
            server.enqueue(MockResponse().setResponseCode(502).setHeader("Content-Type", "text/html").setBody("proxy"))
            assertEquals(damage, unreadable, readFailure(runCatching { api.notifications("f") }.exceptionOrNull()))
            OfflineState.markOffline(null)
            assertEquals(damage, unreadable, readFailure(runCatching { api.notifications("f") }.exceptionOrNull()))
        }
        // Measurements have their own reader. No file at all stays "no saved copy".
        val repo = DossierMDRepository(raw, TokenStore(RuntimeEnvironment.getApplication()),
            HealthConnectManager(RuntimeEnvironment.getApplication()), vault = vault)
        assertNull(repo.cachedMeasurements("u", "f", "m1"))
        vault.write("u", "f", VaultDatasets.MEASUREMENTS, "[]")
        val file = tmp.root.walk().single { it.name == "${VaultDatasets.MEASUREMENTS}.bin" }
        file.writeBytes(byteArrayOf(2, 0))
        assertEquals(unreadable, readFailure(runCatching { repo.cachedMeasurements("u", "f", "m1") }.exceptionOrNull()))
    }

    @Test fun `overlapping notifications and measurements fallback never exchange references`() = runBlocking {
        vault.setActiveScope("u", "f")
        vault.write("u", "f", VaultDatasets.NOTIFICATIONS, "[]")
        vault.write("u", "f", VaultDatasets.MEASUREMENTS, "[]")
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = reply(500, reference =
                if (request.path!!.contains("notifications")) id else otherId)
        }
        val notificationsStarted = CompletableDeferred<Unit>()
        val measurementsStarted = CompletableDeferred<Unit>()
        val joined = object : ApiService by raw {
            override suspend fun notifications(familyId: String): List<NotificationOut> {
                notificationsStarted.complete(Unit); measurementsStarted.await()
                return raw.notifications(familyId)
            }
            override suspend fun measurements(familyId: String, memberId: String?, metricType: String?, start: String?, end: String?, limit: Int?, offset: Int?, maxPoints: Int?, customMetric: String?, tz: String): List<MeasurementOut> {
                measurementsStarted.complete(Unit); notificationsStarted.await()
                return raw.measurements(familyId, memberId, metricType, start, end, limit, offset, maxPoints, customMetric, tz)
            }
        }
        val api = repositoryApi(joined)
        val notifications = async { withReadObservation { api.notifications("f") } }
        val measurements = async { withReadObservation { api.measurements("f") } }
        assertEquals(id, notifications.await().observation.failure?.requestId)
        assertEquals(otherId, measurements.await().observation.failure?.requestId)
    }
}
