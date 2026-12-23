package com.dossiermd.ui

import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.health.HealthConnectManager
import java.time.LocalDate
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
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

/**
 * Which HTTP answers let the Measurements screen fall back to its saved copy
 * (`OfflinePolicy.isUnreachable`).
 *
 * `readMeasurements` reads `rawApi`, not `OfflineFallbackApi`, so it carries a cache fallback of its
 * own — and that one was still gated on exception TYPE after the vault fallback stopped being. A
 * proxy's 503 while the server restarts, or a hotel portal's HTML 403, is a `retrofit2.HttpException`
 * (a RuntimeException), so it was rethrown: a failed read with the saved readings on disk, and the
 * app never entered offline mode.
 *
 * Over a real Retrofit client and MockWebServer, because what decides it is the answer's own
 * `Content-Type` — an appliance is told apart from our API by that alone.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementsReadUnreachableTest {
    @get:Rule val temp = TemporaryFolder()
    private val server = MockWebServer()
    private lateinit var repo: DossierMDRepository
    private val saved = """[{"id":"cached-weight","member_id":"mem-1","metric_type":"weight","unit":"kg","value":71.2,"source":"manual","measured_at":"2026-09-08T08:00:00Z"}]"""
    private val query = MeasurementsQuery(
        USER, FAMILY_ID, "mem-1", "2026-06-10T00:00:00Z", "2026-09-09T00:00:00Z", "2026-06-10T00:00:00Z",
        LocalDate.of(2026, 6, 10), LocalDate.of(2026, 9, 8), Grain.RAW, "weight",
    )

    @Before fun setup() {
        OfflineState.markOnline()
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope(USER, FAMILY_ID)
        vault.write(USER, FAMILY_ID, VaultDatasets.MEASUREMENTS, saved)
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        val ctx = RuntimeEnvironment.getApplication()
        repo = DossierMDRepository(service, TokenStore(ctx), HealthConnectManager(ctx), vault = vault)
    }

    @After fun teardown() {
        OfflineState.markOnline()
        server.shutdown()
    }

    /** Every request the read makes — readings, ranges, the recent feed — gets this one answer. */
    private fun answerEverything(code: Int, contentType: String, body: String) {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) =
                MockResponse().setResponseCode(code).setHeader("Content-Type", contentType).setBody(body)
        }
    }

    private fun assertAnsweredFromTheSavedCopy(snapshot: MeasurementsSnapshot) {
        assertNotNull("the saved copy must answer, not the HTTP error", snapshot.cachedAt)
        assertEquals(listOf("cached-weight"), snapshot.readings.map { it.id })
        assertTrue("could not reach DossierMD, so the app is offline", OfflineState.offline)
    }

    @Test fun aProxy503DuringARestartAnswersFromTheSavedCopy() = runBlocking {
        answerEverything(503, "text/html", "<html><body><h1>503 Service Temporarily Unavailable</h1></body></html>")

        assertAnsweredFromTheSavedCopy(readMeasurements(repo, query))
    }

    @Test fun aCaptivePortalsHtml403AnswersFromTheSavedCopy() = runBlocking {
        answerEverything(403, "text/html", "<html><body>Sign in to Hotel Guest Wi-Fi</body></html>")

        assertAnsweredFromTheSavedCopy(readMeasurements(repo, query))
    }

    @Test fun aServerErrorOverADamagedSavedCopyKeepsItsRequestId() = runBlocking {
        val id = "0f8fad5b-d9cb-469f-a165-70867728950e"
        temp.root.walk().single { it.name == "${VaultDatasets.MEASUREMENTS}.bin" }.writeBytes(byteArrayOf(2, 0))
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = MockResponse().setResponseCode(500)
                .setHeader("Content-Type", "application/json").setHeader("X-Request-ID", id).setBody("{}")
        }
        assertEquals(ReadFailure(ReadFailureKind.SERVER, id), readFailure(runCatching { readMeasurements(repo, query) }.exceptionOrNull()))

        answerEverything(502, "text/html", "proxy")
        assertEquals(ReadFailure(ReadFailureKind.SAVED_COPY), readFailure(runCatching { readMeasurements(repo, query) }.exceptionOrNull()))
    }

    @Test fun theApisOwnAnswersStillSurface() = runBlocking {
        // DossierMD saying no — a JSON 403 after a role change, a 404 — must never be masked by stale data.
        for (code in listOf(403, 404)) {
            answerEverything(code, "application/json", """{"detail":"no"}""")
            val error = runCatching { readMeasurements(repo, query) }.exceptionOrNull()
            assertEquals(code, (error as? HttpException)?.code())
            assertFalse(OfflineState.offline)
        }
    }

    @Test fun unreadableHistoryFailsRawDailyAndPromotionWithoutUsingTheVaultOrEndingTheSession() = runBlocking {
        for (path in listOf("raw", "daily", "promotion")) {
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val url = request.requestUrl!!
                    val daily = url.encodedPath.endsWith("/measurements/daily")
                    val raw = url.encodedPath.endsWith("/measurements")
                    val refused = when (path) {
                        "daily" -> daily
                        "promotion" -> raw && url.queryParameter("metric_type") == "weight" && url.queryParameter("max_points") != null
                        else -> raw
                    }
                    val body = if (daily) """{"coverage":{"complete":true},"days":[{"member_id":"mem-1","metric_type":"weight","day":"2026-09-08","grain":"hour","hour":8,"count":1,"mean":71.2,"min":71.2,"max":71.2,"first":71.2,"last":71.2,"total":71.2,"unit":"kg"}]}""" else if (raw) saved else "[]"
                    return MockResponse().setResponseCode(if (refused) 409 else 200)
                        .setHeader("Content-Type", "application/json")
                        .setBody(if (refused) """{"detail":{"code":"measurement_data_unreadable"}}""" else body)
                }
            }
            val error = runCatching { readMeasurements(repo, query.copy(grain = Grain.HOUR)) }.exceptionOrNull()
            assertEquals(path, 409, (error as? HttpException)?.code())
            assertFalse(OfflinePolicy.isSessionRejected(error))
            assertFalse(OfflineState.offline)
        }
    }

    private companion object {
        const val USER = "user-1"
    }
}
