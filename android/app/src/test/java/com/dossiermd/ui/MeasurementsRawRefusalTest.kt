package com.dossiermd.ui

import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.health.HealthConnectManager
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset
import java.util.Collections
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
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
 * GET /measurements answers 422 `raw_window_too_large` above 100,000 candidate
 * readings (a fortnight of 5-second heart rate is ~240k). The read must come back with the window's
 * HOUR buckets so the chart opens on them — never the refusal over an empty chart, never another raw
 * request for the refused window. TWIN: web `useMeasurementSeries.test.tsx` "raw window refused"
 * ↔ iOS MeasurementsScreen.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementsRawRefusalTest {
    @get:Rule val temp = TemporaryFolder()
    private val server = MockWebServer()
    private lateinit var repo: DossierMDRepository
    private val requests: MutableList<okhttp3.HttpUrl> = Collections.synchronizedList(mutableListOf())
    private val window = MeasurementWindow(
        "2026-09-02T00:00:00Z", "2026-09-09T00:00:00Z", "UTC", "2026-09-02", "2026-09-08", 7,
        Instant.parse("2026-09-02T00:00:00Z"), Instant.parse("2026-09-09T00:00:00Z"),
    )
    private val query = MeasurementsQuery(
        USER, FAMILY_ID, "mem-1", window.start, window.end, window.start,
        LocalDate.of(2026, 9, 2), LocalDate.of(2026, 9, 8), Grain.RAW, "heart_rate",
        tz = "UTC", bucketWindow = window,
    )
    private val refusal = """{"detail":{"code":"raw_window_too_large","message":"Choose a shorter date range or use hourly or daily views to show this data.","max_readings":100000}}"""
    private val feed = """[{"id":"hr-1","member_id":"mem-1","metric_type":"heart_rate","unit":"bpm","value":70,"source":"device","measured_at":"2026-09-08T09:30:00Z"}]"""

    private fun daily(complete: Boolean) = """{"coverage":{"complete":$complete,"rebuilding":false,"truncated":false},"days":[""" +
        """{"member_id":"mem-1","metric_type":"heart_rate","day":"2026-09-07","grain":"hour","hour":10,"count":720,"mean":72,"min":62,"max":82,"first":72,"last":72,"total":51840,"unit":"bpm"},""" +
        """{"member_id":"mem-1","metric_type":"heart_rate","day":"2026-09-08","grain":"hour","hour":9,"count":720,"mean":70,"min":60,"max":80,"first":70,"last":70,"total":50400,"unit":"bpm"}]}"""

    @Before fun setup() {
        OfflineState.markOnline()
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope(USER, FAMILY_ID)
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

    // Weight: three readings, one bucket each — sparse, so a bucketed window promotes to raw.
    private val weightRows = """[{"id":"w-1","member_id":"mem-1","metric_type":"weight","unit":"kg","value":70,"source":"manual","measured_at":"2026-09-03T08:00:00Z"},""" +
        """{"id":"w-2","member_id":"mem-1","metric_type":"weight","unit":"kg","value":70.2,"source":"manual","measured_at":"2026-09-05T08:00:00Z"},""" +
        """{"id":"w-3","member_id":"mem-1","metric_type":"weight","unit":"kg","value":70.1,"source":"manual","measured_at":"2026-09-07T08:00:00Z"}]"""
    private val weightDaily = """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[""" +
        listOf("2026-09-03" to 70.0, "2026-09-05" to 70.2, "2026-09-07" to 70.1).joinToString(",") { (day, v) ->
            """{"member_id":"mem-1","metric_type":"weight","day":"$day","grain":"hour","hour":8,"count":1,"mean":$v,"min":$v,"max":$v,"first":$v,"last":$v,"total":$v,"unit":"kg"}"""
        } + "]}"
    private val indexFallback = """[{"id":"idx-hr-1","member_id":"mem-1","metric_type":"heart_rate","unit":"bpm","value":71,"source":"device","measured_at":"2026-09-08T09:31:00Z"}]"""

    /**
     * A 5-second heart-rate logger: every UNLIMITED read that includes heart rate — the all-metric
     * index and the heart-rate series itself — is refused. Weight, read on its own, is three readings.
     */
    private fun serve(complete: Boolean) {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val url = request.requestUrl!!
                requests += url
                val json = MockResponse().setHeader("Content-Type", "application/json")
                val metric = url.queryParameter("metric_type")
                return when {
                    url.encodedPath.endsWith("/measurements/daily") -> json.setBody(if (metric == "weight") weightDaily else daily(complete))
                    url.encodedPath.endsWith("/measurements/summary") -> json.setBody("[]")
                    // A limited read is newest-N and never refused.
                    url.encodedPath.endsWith("/measurements") && url.queryParameter("limit") != null ->
                        json.setBody(if (metric == null && url.queryParameter("start") == null) indexFallback else feed)
                    url.encodedPath.endsWith("/measurements") && metric == "weight" -> json.setBody(weightRows)
                    url.encodedPath.endsWith("/measurements") -> json.setResponseCode(422).setBody(refusal)
                    else -> json.setBody("[]")
                }
            }
        }
    }

    private fun rawWindowReads() = requests.filter { it.encodedPath.endsWith("/measurements") && it.queryParameter("limit") == null }

    @Test fun aRefusedRawWindowComesBackAsItsHourBuckets() = runBlocking {
        serve(complete = true)
        val snapshot = readMeasurements(repo, query)
        assertTrue(snapshot.rawRefused)
        assertEquals(Grain.HOUR, snapshot.rollupGrain)
        assertEquals("heart_rate", snapshot.metric)
        assertEquals(2, snapshot.rollup.getOrNull()?.days?.size)
        assertEquals(listOf("hour"), requests.filter { it.encodedPath.endsWith("/measurements/daily") }.map { it.queryParameter("grain") })
        assertNull("a refused window is never promoted back into raw", snapshot.promoted)
        // The refused index, then the series' OWN raw window — refused too — and nothing more.
        assertEquals(listOf(null, "heart_rate"), rawWindowReads().map { it.queryParameter("metric_type") })
        assertFalse(OfflineState.offline)
    }

    @Test fun aRefusedRawWindowWithoutUsableBucketsStillAnswersAndIsNotOffline() = runBlocking {
        serve(complete = false)
        val snapshot = readMeasurements(repo, query)
        assertTrue(snapshot.rawRefused)
        // Only the index fallback, which names the series for the picker.
        assertEquals(listOf("idx-hr-1"), snapshot.readings.map { it.id })
        assertNull(snapshot.seriesRaw)
        assertEquals(listOf(null, "heart_rate"), rawWindowReads().map { it.queryParameter("metric_type") })
        assertNull(snapshot.cachedAt)
        assertFalse(OfflineState.offline)
    }

    @Test fun theIndexFallbackIsTheNewestFiftyOfAllTime() = runBlocking {
        serve(complete = true)
        readMeasurements(repo, query)
        val fallback = requests.single { it.encodedPath.endsWith("/measurements") && it.queryParameter("limit") != null &&
            it.queryParameter("metric_type") == null && it.queryParameter("start") == null }
        assertEquals("50", fallback.queryParameter("limit"))
        assertNull(fallback.queryParameter("end"))
    }

    // Review MAJOR: a dense OTHER metric refused at the index must not mark a
    // sparse active series as refused — weight charts raw, with no note, and promotes as usual.
    @Test fun aSparseSeriesChartsRawWhenOnlyTheIndexIsRefused() = runBlocking {
        serve(complete = true)
        val snapshot = readMeasurements(repo, query.copy(requestedMetric = "weight"))
        assertEquals("weight", snapshot.metric)
        assertFalse(snapshot.rawRefused)
        assertEquals(Grain.RAW, snapshot.rollupGrain)
        assertEquals(listOf("w-1", "w-2", "w-3"), snapshot.seriesRaw?.map { it.id })
        assertTrue("a raw window reads no buckets", requests.none { it.encodedPath.endsWith("/measurements/daily") })
        assertEquals(listOf(null, "weight"), rawWindowReads().map { it.queryParameter("metric_type") })
    }

    @Test fun aSparseBucketedSeriesStillPromotesWhenOnlyTheIndexIsRefused() = runBlocking {
        serve(complete = true)
        val snapshot = readMeasurements(repo, query.copy(grain = Grain.HOUR, requestedMetric = "weight"))
        assertFalse(snapshot.rawRefused)
        assertEquals(Grain.HOUR, snapshot.rollupGrain)
        assertEquals(listOf("w-1", "w-2", "w-3"), snapshot.promoted?.map { it.id })
        // Usable buckets: the series' own fallback read is never needed.
        assertNull(snapshot.seriesRaw)
        val promotion = rawWindowReads().single { it.queryParameter("metric_type") == "weight" }
        assertEquals(RAW_PROMOTE_MAX_READINGS.toString(), promotion.queryParameter("max_points"))
    }

    // ── the index read, for a window inside its 90 days ────────────────────

    private fun recent(metric: String): MeasurementsQuery {
        val w = measurementFetchBounds(TimeRangeSel(preset = "14d"), ZoneOffset.UTC)
        return query.copy(start = w.start, end = w.end, pickerStart = w.start, bucketStart = LocalDate.parse(w.startDate),
            bucketEnd = LocalDate.parse(w.endDate), requestedMetric = metric, bucketWindow = w)
    }

    private fun serveIndex(complete: Boolean, refused: Boolean = false) {
        val now = Instant.now()
        fun row(id: String, metric: String, daysAgo: Long) =
            """{"id":"$id","member_id":"mem-1","metric_type":"$metric","unit":"${if (metric == "weight") "kg" else "bpm"}","value":70,"source":"manual","measured_at":"${now.minus(java.time.Duration.ofDays(daysAgo))}"}"""
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val url = request.requestUrl!!
                requests += url
                val json = MockResponse().setHeader("Content-Type", "application/json")
                return when {
                    url.encodedPath.endsWith("/measurements/index") && refused -> json.setResponseCode(422).setBody(refusal)
                    url.encodedPath.endsWith("/measurements/index") -> json.setBody(
                        """{"complete":$complete,"readings":[${row("old", "weight", 60)},${row("w", "weight", 2)},${row("hr", "heart_rate", 1)}]}""")
                    url.encodedPath.endsWith("/measurements/daily") -> json.setBody(daily(true))
                    url.encodedPath.endsWith("/measurements") -> json.setBody("[${row("own", url.queryParameter("metric_type") ?: "heart_rate", 1)}]")
                    else -> json.setBody("[]")
                }
            }
        }
    }

    @Test fun aSmallHistoryIsChartedFromTheIndexAlone() = runBlocking {
        serveIndex(complete = true)
        val snapshot = readMeasurements(repo, recent("weight"))
        assertEquals("only the window's readings", listOf("w", "hr"), snapshot.readings.map { it.id })
        assertFalse(snapshot.rawRefused)
        assertEquals(emptyList<okhttp3.HttpUrl>(), rawWindowReads())
    }

    @Test fun aDenseHistoryReadsOnlyTheShownSeriesInFull() = runBlocking {
        serveIndex(complete = false)
        val snapshot = readMeasurements(repo, recent("weight"))
        assertEquals("the picker still names every series", listOf("w", "hr"), snapshot.readings.map { it.id })
        assertEquals("weight", snapshot.metric)
        assertEquals(listOf("own"), snapshot.seriesRaw?.map { it.id })
        assertEquals(listOf("weight"), rawWindowReads().map { it.queryParameter("metric_type") })
    }

    @Test fun aWindowTooDenseForTheIndexIsStillReadRaw() = runBlocking {
        serveIndex(complete = false, refused = true)
        val snapshot = readMeasurements(repo, recent("heart_rate"))
        assertEquals(listOf("own"), snapshot.readings.map { it.id })
        assertFalse(snapshot.rawRefused)
        assertEquals(listOf<String?>(null), rawWindowReads().map { it.queryParameter("metric_type") })
    }

    @Test fun aWindowPastTheIndexKeepsTheRawRead() = runBlocking {
        serve(complete = true)
        readMeasurements(repo, query)
        assertTrue(requests.none { it.encodedPath.endsWith("/measurements/index") })
    }

    private companion object {
        const val USER = "user-1"
    }
}
