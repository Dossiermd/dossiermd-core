package com.dossiermd.data

import com.dossiermd.ui.*
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.VaultSync
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.Rule
import org.junit.Assert.*
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.time.Instant
import java.time.ZoneId
import javax.crypto.spec.SecretKeySpec

@org.junit.runner.RunWith(org.robolectric.RobolectricTestRunner::class)
@org.robolectric.annotation.Config(sdk = [36], application = android.app.Application::class)
class MeasurementWindowRequestTest {
    @get:Rule val tmp = TemporaryFolder()

    @Test fun incompleteEditableMeasurementDatesHaveNoWindow() {
        val zone = ZoneId.of("Asia/Kathmandu")
        for (date in listOf(null, "", "2026-10-", "2026-02-30")) {
            assertNull(editableMeasurementWindow(TimeRangeSel("custom", date, "2026-10-16"), zone))
            assertNull(editableMeasurementWindow(TimeRangeSel("custom", "2026-10-16", date), zone))
        }
        val valid = editableMeasurementWindow(TimeRangeSel("custom", "2026-10-16", "2026-10-15"), zone)!!
        assertEquals("2026-10-14T18:15:00Z", valid.start)
        assertEquals("2026-10-16T18:15:00Z", valid.end)
    }

    @Test fun calendarReadAndProbeKeepTheirExactWindowAndZone() = runBlocking {
        val fake = FakeApi()
        try {
            fake.on("families/f/measurements", "[]")
            fake.on("families/f/measurements/summary", "[]")
            val api = object : ApiService by fake.service() {}
            val w = measurementFetchBounds(TimeRangeSel("7d"), ZoneId.of("Europe/London"), Instant.parse("2026-10-25T12:00:00Z"))
            api.measurements("f", start = w.start, end = w.end, tz = w.tz)
            api.measurementsSummary("f", start = w.start, end = w.end,
                bands = "3,3.9,10,13.9", threshold_unit = "mmol/L", tz = w.tz)
            api.measurements("f", limit = 1, tz = w.tz)
            val urls = fake.requestUrls.map { it.toHttpUrl() }
            for (url in urls.take(2)) {
                assertEquals("2026-10-18T23:00:00Z", url.queryParameter("start"))
                assertEquals("2026-10-26T00:00:00Z", url.queryParameter("end"))
                assertEquals("Europe/London", url.queryParameter("tz"))
            }
            assertEquals("3,3.9,10,13.9", urls[1].queryParameter("bands"))
            assertEquals("mmol/L", urls[1].queryParameter("threshold_unit"))
            // Label-only defaults, part of every request identity.
            assertEquals("12", urls[1].queryParameter("hist_bins"))
            assertEquals("0", urls[1].queryParameter("agp_slots"))
            assertNull(urls.last().queryParameter("start"))
            assertNull(urls.last().queryParameter("end"))
            assertEquals("Europe/London", urls.last().queryParameter("tz"))
        } finally { fake.stop() }
    }

    @Test fun delegatedDefaultRepositoryAndVaultReadsSendTimezoneWithoutInventingBounds() = runBlocking {
        val fake = FakeApi()
        val savedZone = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "Asia/Kathmandu"
            fake.on("families/f/measurements", "[]")
            fake.on("families/f/measurements/summary", "[]")
            // Exercise the same Kotlin delegation used by the fault-injecting screen fixtures.
            val api = object : ApiService by fake.service() {}
            api.measurements("f", limit = 1)
            api.measurementsSummary("f")
            val repo = fake.repository()
            repo.rebindApi(api)
            repo.measurements("f", "m")
            val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            vault.setActiveScope("a", "f")
            VaultSync.refreshDataset(api, vault, "a", "f", VaultDatasets.MEASUREMENTS)
            assertNotNull(vault.read("a", "f", VaultDatasets.MEASUREMENTS))
            val urls = fake.requestUrls.map { it.toHttpUrl() }
            assertEquals(4, urls.size)
            for (url in urls) {
                assertEquals("Asia/Kathmandu", url.queryParameter("tz"))
                assertNull(url.queryParameter("start"))
                assertNull(url.queryParameter("end"))
            }
        } finally { DateFormatPrefs.timeZone = savedZone; fake.stop() }
    }

    @Test fun sparseAllPromotionUsesOnlyTheCountedBucketWindow() = runBlocking {
        val fake = FakeApi()
        try {
            fake.on("families/f/measurements", """[{"id":"recent","member_id":"m","metric_type":"weight","unit":"kg","value":72,"source":"manual","measured_at":"2026-10-16T12:00:00Z"}]""")
            fake.on("families/f/metric-ranges", "[]")
            fake.on("families/f/measurements/daily", """{"coverage":{"complete":true,"truncated":false},"days":[{"member_id":"m","metric_type":"weight","day":"2026-10-16","grain":"day","count":1,"mean":72,"total":72,"min":72,"max":72,"first":72,"last":72,"unit":"kg"}]}""")
            val q = MeasurementsQuery("a", "f", "m", "1900-01-01T00:00:00Z", "2026-10-17T00:00:00Z", "2025-10-17T00:00:00Z",
                java.time.LocalDate.of(2016, 10, 17), java.time.LocalDate.of(2026, 10, 16), Grain.DAY, "weight", tz = "UTC")
            readMeasurements(fake.repository(), q)
            val promoted = fake.requestUrls.map { it.toHttpUrl() }.single {
                it.encodedPath.endsWith("/measurements") && it.queryParameter("metric_type") == "weight" &&
                    it.queryParameter("max_points") == RAW_PROMOTE_MAX_READINGS.toString()
            }
            assertEquals("2016-10-17T00:00:00Z", promoted.queryParameter("start"))
            assertEquals(q.end, promoted.queryParameter("end"))
            assertEquals(q.tz, promoted.queryParameter("tz"))
            assertNull(promoted.queryParameter("limit"))
        } finally { fake.stop() }
    }

    // A Kathmandu 1Y window once sent the member read with no max_points (every
    // reading of every metric for 30–366 days). It now reads interior buckets plus exact edge
    // slices, and the member read stays decimated whatever the zone.
    @Test fun kathmanduBucketReadSummarisesEdgeSlicesAndKeepsTheMemberReadDecimated() = runBlocking {
        val fake = FakeApi()
        try {
            fake.on("families/f/measurements", "[]")
            fake.on("families/f/metric-ranges", "[]")
            fake.on("families/f/measurements/summary", """[{"member_id":"m","metric_type":"heart_rate","unit":"bpm","n":10,"n_total":10,"mean":60,"min":55,"max":65,"first":60,"last":60}]""")
            fake.on("families/f/measurements/daily", """{"coverage":{"complete":true,"truncated":false},"days":[
                {"member_id":"m","metric_type":"heart_rate","day":"2025-10-16","grain":"day","count":5000,"mean":200,"total":1000000,"min":190,"max":210,"first":200,"last":200,"unit":"bpm"},
                {"member_id":"m","metric_type":"heart_rate","day":"2026-01-10","grain":"day","count":2000,"mean":70,"total":140000,"min":60,"max":80,"first":70,"last":70,"unit":"bpm"},
                {"member_id":"m","metric_type":"heart_rate","day":"2026-10-16","grain":"day","count":5000,"mean":200,"total":1000000,"min":190,"max":210,"first":200,"last":200,"unit":"bpm"}]}""")
            val win = measurementFetchBounds(TimeRangeSel("1y"), ZoneId.of("Asia/Kathmandu"), Instant.parse("2026-10-16T12:00:00Z"))
            val plan = bucketPlan(win, Grain.DAY)
            val raw = clampMeasurementWindow(win, RAW_ESCAPE_DAYS.toInt())
            val q = MeasurementsQuery("a", "f", "m", win.start, win.end, raw.start,
                java.time.LocalDate.parse(plan.start), java.time.LocalDate.parse(plan.end), Grain.DAY, "heart_rate",
                tz = win.tz, bucketWindow = win, edges = plan.edges)
            val snapshot = readMeasurements(fake.repository(), q)
            val urls = fake.requestUrls.map { it.toHttpUrl() }
            val member = urls.single {
                it.encodedPath.endsWith("/measurements") && it.queryParameter("metric_type") == null && it.queryParameter("limit") == null
            }
            assertEquals("1000", member.queryParameter("max_points"))
            val daily = urls.single { it.encodedPath.endsWith("/daily") }
            assertEquals(listOf("2025-10-16", "2026-10-16"), listOf(daily.queryParameter("start"), daily.queryParameter("end")))
            // The two edge slices are read concurrently (one `async` each), so their arrival order is not
            // part of the contract: compare the set of slices, ordered by start.
            val slices = urls.filter { it.encodedPath.endsWith("/summary") }
                .map { Instant.parse(it.queryParameter("start")) to Instant.parse(it.queryParameter("end")) }
                .sortedBy { it.first }
            assertEquals(plan.edges.map { Instant.ofEpochMilli(it.startMs) to Instant.ofEpochMilli(it.endMs) }.sortedBy { it.first }, slices)
            assertTrue(urls.filter { it.encodedPath.endsWith("/summary") }.all { it.queryParameter("tz") == "Asia/Kathmandu" })
            // The partial cached days are replaced by their exact slices; the whole day stays.
            assertEquals(listOf("2025-10-16" to 10, "2026-01-10" to 2000, "2026-10-16" to 10),
                snapshot.rollup.getOrThrow()!!.days.map { it.day to it.count })
            assertNull(snapshot.promoted)
        } finally { fake.stop() }
    }

    @Test fun entryFeedRequestsTheNextMidnightAndRetainsFinalMicrosecond() = runBlocking {
        val fake = FakeApi()
        val savedZone = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "Asia/Kathmandu"
            fake.on("families/fam-1/measurements", "[]")
            val session = testSession().copy(activeFamilyId = "fam-1")
            loadEntryFeed(fake.repository(), session, "2026-10-16", "2026-10-16", 100, "mem-1")
            val sent = fake.requestUrls.map { it.toHttpUrl() }.single { it.encodedPath.endsWith("/measurements") }
            assertEquals("2026-10-15T18:15:00Z", sent.queryParameter("start"))
            assertEquals("2026-10-16T18:15:00Z", sent.queryParameter("end"))
            assertTrue(com.dossiermd.data.offline.inMeasurementWindow("2026-10-16T18:14:59.999999Z", sent.queryParameter("start"), sent.queryParameter("end")))
            assertFalse(com.dossiermd.data.offline.inMeasurementWindow("2026-10-16T18:15:00Z", sent.queryParameter("start"), sent.queryParameter("end")))
        } finally { DateFormatPrefs.timeZone = savedZone; fake.stop() }
    }

    @Test fun reportWindowMetadataIsOptionalForOldResponses() {
        val gson = com.google.gson.Gson()
        val old = gson.fromJson("""{"member_name":"Test","generated_at":"2026-10-16T10:00:00Z","expires_at":"2026-10-17T10:00:00Z"}""", ReportOut::class.java)
        assertNull(old.measurement_window)
        val w = gson.fromJson("""{"start":"2026-10-09T11:00:00Z","end_exclusive":"2026-10-16T10:00:00Z","tz":"Pacific/Auckland","assumed_utc":false}""", MeasurementWindowOut::class.java)
        assertEquals("Pacific/Auckland", w.tz)
        assertEquals("2026-10-16T10:00:00Z", w.end_exclusive)
        val combined = gson.fromJson("""{"member_name":"Test","generated_at":"2026-10-16T10:00:00Z","expires_at":"2026-10-17T10:00:00Z","measurement_excluded_unconvertible":2,"measurement_unavailable_reason":"no_convertible_values","measurement_window":{"start":"2026-10-15T18:15:00Z","end_exclusive":"2026-10-16T18:15:00Z","tz":"Asia/Kathmandu","assumed_utc":false}}""", ReportOut::class.java)
        assertEquals(2, combined.measurement_excluded_unconvertible)
        assertEquals("no_convertible_values", combined.measurement_unavailable_reason)
        assertEquals("Asia/Kathmandu", combined.measurement_window?.tz)
    }

    @Test fun denseChartFollowsItsReadingsInsideTheAccountWindowAndSparseLabelsStopBeforeExclusiveEnd() {
        val w = measurementFetchBounds(TimeRangeSel("14d"), ZoneId.of("Europe/London"), Instant.parse("2026-10-25T12:00:00Z"))
        val first = Instant.parse("2026-10-11T23:05:00Z").toEpochMilli()
        val last = Instant.parse("2026-10-25T23:30:00Z").toEpochMilli()
        val domain = ChartDomain(w.startInstant.toEpochMilli(), w.endExclusiveInstant.toEpochMilli())
        val dense = chartWindow(first, last, 5, TimeRangeSel("14d"), null, domain, measurementWindow = w)
        // Twin of web MeasurementChart: max(window start, first reading), never the empty floor.
        assertEquals(first, dense.min)
        assertEquals(last, dense.max)
        // A dense custom window follows its readings too (web "starts and ends a dense custom
        // account window at its readings").
        val kathmandu = measurementFetchBounds(TimeRangeSel("custom", "2026-10-02", "2026-10-16"), ZoneId.of("Asia/Kathmandu"))
        val kFirst = kathmandu.startInstant.toEpochMilli() + 3 * 86_400_000L
        val kLast = kathmandu.endExclusiveInstant.toEpochMilli() - 2 * 86_400_000L
        val custom = chartWindow(kFirst, kLast, 5, TimeRangeSel("custom", "2026-10-02", "2026-10-16"), null,
            ChartDomain(kathmandu.startInstant.toEpochMilli(), kathmandu.endExclusiveInstant.toEpochMilli()), measurementWindow = kathmandu)
        assertEquals(kFirst, custom.min)
        assertEquals(kLast, custom.max)
        assertEquals(kLast, custom.labelMax)
        val sparse = chartWindow(first, last, 2, TimeRangeSel("14d"), null, domain, measurementWindow = w)
        assertEquals(w.endExclusiveInstant.toEpochMilli() - 1, sparse.labelMax)
        val auckland = measurementFetchBounds(TimeRangeSel("custom", "2026-10-17", "2026-10-17"), ZoneId.of("Pacific/Auckland"), Instant.parse("2026-10-16T12:00:00Z"))
        assertTrue(auckland.contains(Instant.parse("2026-10-16T12:00:00Z")))
    }

    @Test fun offlineMeasurementPredicateUsesInstantsAcrossDstAndFractionalSeconds() {
        val w = measurementFetchBounds(TimeRangeSel("custom", "2026-10-25", "2026-10-25"), ZoneId.of("Europe/London"))
        for (at in listOf("2026-10-25T01:30:00+01:00", "2026-10-25T01:30:00Z", "2026-10-25T23:59:59.999999Z")) {
            assertTrue(com.dossiermd.data.offline.inMeasurementWindow(at, w.start, w.end))
        }
        assertFalse(com.dossiermd.data.offline.inMeasurementWindow(w.end, w.start, w.end))
    }
}
