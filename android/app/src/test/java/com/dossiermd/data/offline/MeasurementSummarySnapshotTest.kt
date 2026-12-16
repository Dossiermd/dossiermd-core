package com.dossiermd.data.offline

import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.ui.DateFormatPrefs
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.MeasurementWindow
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.SUMMARY_UNAVAILABLE_OFFLINE
import com.dossiermd.ui.SummaryScope
import com.dossiermd.ui.SummaryState
import com.dossiermd.ui.TimeRangeSel
import com.dossiermd.ui.measurementFetchBounds
import com.dossiermd.ui.onSummaryPolicies
import com.dossiermd.ui.summaryInstant
import com.dossiermd.ui.testDelivered
import com.dossiermd.ui.testSession
import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.File
import java.time.ZoneId
import javax.crypto.spec.SecretKeySpec

/**
 * Complete summaries in the encrypted vault, one envelope per exact scope.
 * TWIN: iOS DossierMDTests/MeasurementSummarySnapshotTests.swift (same fixtures and cases).
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementSummarySnapshotTest {
    @get:Rule val temp = TemporaryFolder()
    private val gson = Gson()
    private val key = SecretKeySpec(ByteArray(32) { 7 }, "AES")
    private lateinit var api: FakeApi
    private var previousZone: String? = null

    private fun fixture(name: String): JsonObject {
        val root = generateSequence(File(".").absoluteFile) { it.parentFile }
            .first { File(it, "tests/fixtures/$name").isFile }
        return JsonParser.parseString(File(root, "tests/fixtures/$name").readText()).asJsonObject
    }

    private fun complete(): SeriesSummaryOut = gson.fromJson(
        fixture("measurement_summary_contract_v1.json").getAsJsonObject("cases").getAsJsonObject("complete"),
        SeriesSummaryOut::class.java,
    )

    /** The complete case's own scope: its person and series, 3–16 October in London, 12 bins, 48 slots. */
    private fun scopeFor(s: SeriesSummaryOut) = SummaryScope(
        s.member_id!!, s.metric_type, s.custom_metric, s.unit,
        measurementFetchBounds(TimeRangeSel("custom", "2026-10-03", "2026-10-16"), ZoneId.of("Europe/London")), 12, 48,
    )

    private fun vault() = OfflineVault(File(temp.root, "vault")) { key }

    @Before fun setUp() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        OfflineState.markOnline()
        api = FakeApi()
    }

    @After fun tearDown() {
        api.stop()
        OfflineState.markOnline()
        DateFormatPrefs.timeZone = previousZone
    }

    /** A capture editor reads the epoch on the main thread while another thread seals an enqueue
     *  under the vault monitor; the read must not wait for it (it froze the editor for the whole seal). */
    @Test fun theSummaryEpochReadsWithoutWaitingForTheVaultMonitor() {
        val v = vault()
        val held = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val holder = Thread { synchronized(v) { held.countDown(); release.await(10, java.util.concurrent.TimeUnit.SECONDS) } }
        val reader = java.util.concurrent.Executors.newSingleThreadExecutor()
        holder.start()
        try {
            assertTrue(held.await(5, java.util.concurrent.TimeUnit.SECONDS))
            assertEquals(0L, reader.submit<Long> { v.summaryEpoch("user-1", FAMILY_ID) }.get(2, java.util.concurrent.TimeUnit.SECONDS))
        } finally {
            release.countDown(); holder.join(); reader.shutdownNow()
        }
    }

    @Test fun keyVectorsMatchTheSharedFixture() {
        for (raw in fixture("measurement_summary_snapshot_v1.json").getAsJsonArray("cases")) {
            val c = raw.asJsonObject
            fun str(k: String) = c.get(k).takeIf { !it.isJsonNull }?.asString
            val window = MeasurementWindow(
                start = str("window_start")!!, end = str("window_end_exclusive")!!, tz = str("tz")!!,
                startDate = "", endDate = "", calendarDays = null,
                startInstant = summaryInstant(str("window_start"))!!, endExclusiveInstant = summaryInstant(str("window_end_exclusive"))!!,
            )
            val scope = SummaryScope(str("member_id")!!, str("metric_type")!!, str("custom_metric"), str("unit"), window,
                c.get("hist_bins").asInt, c.get("agp_slots").asInt)
            assertEquals(str("name"), str("preimage"), summaryKeyPreimage(str("family_id")!!, scope))
            assertEquals(str("name"), str("dataset"), summaryDatasetName(str("family_id")!!, scope))
        }
    }

    @Test fun summarySnapshotsNeedAnExactWindowAndCurrentVersions() {
        val summary = complete()
        val scope = scopeFor(summary)
        val snapshot = summarySnapshotFor(FAMILY_ID, scope, listOf(summary))
        assertTrue(summarySnapshotMatches(snapshot, FAMILY_ID, scope))
        assertFalse(summarySnapshotMatches(snapshot.copy(snapshot_version = 99), FAMILY_ID, scope))
        assertFalse(summarySnapshotMatches(snapshot.copy(snapshot_version = null), FAMILY_ID, scope))
        assertFalse(summarySnapshotMatches(snapshot.copy(policy_version = 2), FAMILY_ID, scope))
        assertFalse(summarySnapshotMatches(snapshot, FAMILY_ID, scope.copy(window = scope.window.copy(tz = "Asia/Kathmandu"))))
        assertFalse(summarySnapshotMatches(snapshot, FAMILY_ID, scope.copy(agpSlots = 0)))
        assertFalse(summarySnapshotMatches(snapshot, FAMILY_ID, scope.copy(memberId = "other")))
        assertFalse(summarySnapshotMatches(snapshot, "other-family", scope))
        assertFalse(summarySnapshotMatches(snapshot.copy(summaries = listOf(summary.copy(complete = false))), FAMILY_ID, scope))
        assertEquals(75.0, snapshot.summaries!!.single().percentages!!.within, 1e-9)
    }

    @Test fun theWholeSummarySurvivesTheRealVaultAndOnlyThatScopeReadsIt() {
        val summary = complete()
        val scope = scopeFor(summary)
        val v = vault()
        MeasurementSummaryVault.save(v, "user-1", FAMILY_ID, listOf(scope to summarySnapshotFor(FAMILY_ID, scope, listOf(summary))))
        // A fresh vault object over the same files: a restart.
        val (saved, _) = MeasurementSummaryVault.read(vault(), "user-1", FAMILY_ID, scope)!!
        val back = saved.summaries!!.single()
        assertEquals(7.58, back.mean!!, 1e-12)
        assertEquals(5, back.n)
        assertEquals(75.0, back.percentages!!.within, 1e-9)
        assertEquals(summary.resolved_range, back.resolved_range)
        assertEquals("available", back.resolved_range!!.states.low)
        assertTrue(back.resolved_range!!.lo_inclusive && back.resolved_range!!.hi_inclusive)
        assertEquals(summary.latest, back.latest)
        assertEquals(summary.suppressed, back.suppressed)
        assertEquals(summary.generated_at, saved.generated_at)
        assertNull(MeasurementSummaryVault.read(vault(), "user-1", FAMILY_ID, scope.copy(histBins = 6)))
        assertNull(MeasurementSummaryVault.read(vault(), "user-2", FAMILY_ID, scope))
    }

    @Test fun corruptAbsentVersionAndIncompleteEnvelopesNeverAnswer() {
        val summary = complete()
        val scope = scopeFor(summary)
        val v = vault()
        val name = summaryDatasetName(FAMILY_ID, scope)
        v.write("user-1", FAMILY_ID, name, "{not json")
        assertNull(MeasurementSummaryVault.read(v, "user-1", FAMILY_ID, scope))
        val noVersion = gson.toJsonTree(summarySnapshotFor(FAMILY_ID, scope, listOf(summary))).asJsonObject.apply { remove("snapshot_version") }
        v.write("user-1", FAMILY_ID, name, noVersion.toString())
        assertNull(MeasurementSummaryVault.read(v, "user-1", FAMILY_ID, scope))
        v.write("user-1", FAMILY_ID, name, gson.toJson(summarySnapshotFor(FAMILY_ID, scope, listOf(summary.copy(complete = false)))))
        assertNull(MeasurementSummaryVault.read(v, "user-1", FAMILY_ID, scope))
        // An exact successful EMPTY answer is distinct from no saved answer, and carries no policy.
        v.write("user-1", FAMILY_ID, name, gson.toJson(summarySnapshotFor(FAMILY_ID, scope, emptyList())))
        assertEquals(emptyList<SeriesSummaryOut>(), MeasurementSummaryVault.read(v, "user-1", FAMILY_ID, scope)!!.first.summaries)
    }

    @Test fun theSeventeenthEntryEvictsTheOldestSummaryOnly() {
        val summary = complete()
        val v = vault()
        v.write("user-1", FAMILY_ID, VaultDatasets.MEASUREMENTS, "[]")
        val scopes = (0 until 17).map { i -> scopeFor(summary).copy(histBins = i + 1) }
        for (scope in scopes) {
            MeasurementSummaryVault.save(v, "user-1", FAMILY_ID, listOf(scope to summarySnapshotFor(FAMILY_ID, scope, emptyList())))
            Thread.sleep(2) // distinct synced_at stamps; ties fall back to the name order
        }
        assertEquals(SUMMARY_SNAPSHOT_CAP, v.datasetsWithPrefix("user-1", FAMILY_ID, SUMMARY_SNAPSHOT_PREFIX).size)
        assertNull(MeasurementSummaryVault.read(v, "user-1", FAMILY_ID, scopes.first()))
        assertNotNull(MeasurementSummaryVault.read(v, "user-1", FAMILY_ID, scopes.last()))
        assertNotNull(v.read("user-1", FAMILY_ID, VaultDatasets.MEASUREMENTS))
        // Invalidation retires the prefix and nothing else.
        MeasurementSummaryVault.invalidate(v, "user-1", FAMILY_ID)
        assertEquals(0, v.datasetsWithPrefix("user-1", FAMILY_ID, SUMMARY_SNAPSHOT_PREFIX).size)
        assertNotNull(v.read("user-1", FAMILY_ID, VaultDatasets.MEASUREMENTS))
    }

    private val window get() = measurementFetchBounds(TimeRangeSel("custom", "2026-10-03", "2026-10-16"), ZoneId.of("UTC"))
    private fun bpScope(tz: String = "UTC") = SummaryScope("mem-1", "blood_pressure", null, "mmHg",
        if (tz == "UTC") window else measurementFetchBounds(TimeRangeSel("custom", "2026-10-03", "2026-10-16"), ZoneId.of(tz)), 12, 0)

    @Test fun anUnreachableReadServesTheExactSavedScopeAndNeverHidesARefusal() = runBlocking {
        val v = vault()
        v.setActiveScope("user-1", FAMILY_ID)
        api.onSummaryPolicies(FAMILY_ID) { _, metric ->
            if (metric == "blood_pressure") testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0) else null
        }
        val repo = api.repository(v)
        // Online: the live answer, written through for exactly this scope.
        val live = repo.measurementSummaryState(FAMILY_ID, bpScope()) as SummaryState.Ready
        assertNotNull(MeasurementSummaryVault.read(v, "user-1", FAMILY_ID, bpScope()))
        // Offline: the saved envelope answers the same scope, policy intact.
        OfflineState.markOffline(null)
        val saved = repo.measurementSummaryState(FAMILY_ID, bpScope()) as SummaryState.Ready
        assertEquals(live.summary.resolved_range, saved.summary.resolved_range)
        // Another zone is another window: no hit, the exact offline copy.
        assertEquals(SummaryState.Unavailable(SUMMARY_UNAVAILABLE_OFFLINE), repo.measurementSummaryState(FAMILY_ID, bpScope("Asia/Kathmandu")))
        // Online again, DossierMD refuses (422): the refusal surfaces, the saved copy does not hide it.
        OfflineState.markOnline()
        api.onMethodResponse("families/$FAMILY_ID/measurements/summary", "GET") {
            MockResponse().setResponseCode(422).setHeader("Content-Type", "application/json").setBody("""{"detail":"bad"}""")
        }
        assertThrows(retrofit2.HttpException::class.java) { runBlocking { repo.measurementSummaryState(FAMILY_ID, bpScope()) } }
        Unit
    }

    @Test fun sweepThenColdOfflineReadServesUnvisitedCallerOptions() = runBlocking {
        val v = vault()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
        api.onSummaryPolicies(FAMILY_ID) { _, metric ->
            when (metric) {
                "blood_pressure" -> testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0)
                "blood_glucose" -> testDelivered("mmol/L", 3.9, 10.0, label = "Shared target")
                else -> null
            }
        }
        val raw = api.repository().rawApi
        VaultSync.refresh(raw, v, testSession())
        val requests = api.requestUrls.filter { it.substringBefore('?').endsWith("/measurements/summary") }.map { it.toHttpUrl() }
        // Each window: an all-series request at 12/0 and a glucose-only one at 12/48.
        assertEquals(4, requests.size)
        assertEquals(2, requests.count { it.queryParameter("metric_type") == null && it.queryParameter("hist_bins") == "12" && it.queryParameter("agp_slots") == "0" })
        assertEquals(2, requests.count { it.queryParameter("metric_type") == "blood_glucose" && it.queryParameter("agp_slots") == "48" })
        // A cold reopen of the same vault, no visit since: each saved option answers only itself.
        val cold = OfflineVault(File(temp.root, "vault")) { key }
        for (w in VaultSync.summarySweepWindows()) {
            val bp = SummaryScope("mem-1", "blood_pressure", null, "mmHg", w, 12, 0)
            val glucose48 = SummaryScope("mem-1", "blood_glucose", null, "mmol/L", w, 12, 48)
            assertNotNull(MeasurementSummaryVault.read(cold, "user-1", FAMILY_ID, bp))
            assertEquals(3.9, MeasurementSummaryVault.read(cold, "user-1", FAMILY_ID, glucose48)!!.first.summaries!!.single().resolved_range!!.low!!, 0.0)
            // Never re-keyed: a 48-slot glucose answer is no 0-slot hit, and BP at 48 was never asked.
            assertNull(MeasurementSummaryVault.read(cold, "user-1", FAMILY_ID, glucose48.copy(agpSlots = 0)))
            assertNull(MeasurementSummaryVault.read(cold, "user-1", FAMILY_ID, bp.copy(agpSlots = 48)))
        }
    }

    // --- The generation fence and the sweep's eviction priority -------------------

    /** Holds every summary answer until [release]; [arrived] opens when the first one is asked. */
    private fun holdSummaries(arrived: java.util.concurrent.CountDownLatch, release: java.util.concurrent.CountDownLatch) =
        api.onMethodResponse("families/$FAMILY_ID/measurements/summary", "GET") { request ->
            arrived.countDown()
            release.await(10, java.util.concurrent.TimeUnit.SECONDS)
            com.dossiermd.ui.summaryPolicyResponse(request) { _, metric ->
                if (metric == "blood_pressure") testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0) else null
            }
        }

    @Test fun aWriteThroughAnsweredBeforeAnInvalidationIsNeverSaved() = runBlocking {
        val v = vault()
        v.setActiveScope("user-1", FAMILY_ID)
        val repo = api.repository(v)
        val arrived = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        holdSummaries(arrived, release)
        val read = async(kotlinx.coroutines.Dispatchers.IO) { repo.measurementSummaryState(FAMILY_ID, bpScope()) }
        assertTrue(arrived.await(10, java.util.concurrent.TimeUnit.SECONDS))
        // A target write / acknowledgement lands while the request is on the wire.
        MeasurementSummaryVault.invalidate(v, "user-1", FAMILY_ID)
        release.countDown()
        // The live answer is still returned to its caller, but never saved for offline use.
        assertTrue(read.await() is SummaryState.Ready)
        assertNull(MeasurementSummaryVault.read(v, "user-1", FAMILY_ID, bpScope()))
        // A read that starts after the change saves normally.
        assertTrue(repo.measurementSummaryState(FAMILY_ID, bpScope()) is SummaryState.Ready)
        assertNotNull(MeasurementSummaryVault.read(v, "user-1", FAMILY_ID, bpScope()))
    }

    @Test fun aSweepAnsweredBeforeAnInvalidationSavesNothing() = runBlocking {
        val v = vault()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
        val arrived = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        holdSummaries(arrived, release)
        val raw = api.repository().rawApi
        val sweep = async(kotlinx.coroutines.Dispatchers.IO) { VaultSync.refresh(raw, v, testSession()) }
        assertTrue(arrived.await(30, java.util.concurrent.TimeUnit.SECONDS))
        MeasurementSummaryVault.invalidate(v, "user-1", FAMILY_ID)
        release.countDown()
        sweep.await()
        assertEquals(emptyList<Pair<String, Long>>(), v.datasetsWithPrefix("user-1", FAMILY_ID, SUMMARY_SNAPSHOT_PREFIX))
    }

    @Test fun aSweepBeyondTheCapKeepsEveryCurrentWindowEnvelope() = runBlocking {
        val v = vault()
        api.on("families/$FAMILY_ID/members", """[
            {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
            {"id":"mem-2","display_name":"Maya Ellison"},
            {"id":"mem-3","display_name":"Theo Ellison"}]""")
        val series = listOf("steps" to "steps", "blood_pressure" to "mmHg", "weight" to "kg")
        api.onMethodResponse("families/$FAMILY_ID/measurements/summary", "GET") { request ->
            val url = request.requestUrl!!
            val metric = url.queryParameter("metric_type")
            val rows = series.filter { metric == null || it.first == metric }.map { (m, unit) ->
                SeriesSummaryOut(metric_type = m, member_id = url.queryParameter("member_id"), unit = unit,
                    window_start = url.queryParameter("start"), window_end_exclusive = url.queryParameter("end"),
                    tz = url.queryParameter("tz") ?: "UTC", complete = true, policy_version = 1, canonical_version = 1)
            }
            MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(gson.toJson(rows))
        }
        VaultSync.refresh(api.repository().rawApi, v, testSession())
        // 3 people × 3 series × 2 windows = 18 envelopes for a cap of 16.
        assertEquals(SUMMARY_SNAPSHOT_CAP, v.datasetsWithPrefix("user-1", FAMILY_ID, SUMMARY_SNAPSHOT_PREFIX).size)
        val (current, previous) = VaultSync.summarySweepWindows()
        fun saved(member: String, window: com.dossiermd.ui.MeasurementWindow) = series.count { (m, unit) ->
            MeasurementSummaryVault.read(v, "user-1", FAMILY_ID, SummaryScope(member, m, null, unit, window, 12, 0)) != null
        }
        // Every person keeps every current-window envelope; only the lowest-priority previous
        // window (the last roster member's) gives up the two entries over the cap.
        for (member in listOf("mem-1", "mem-2", "mem-3")) assertEquals(member, 3, saved(member, current))
        assertEquals(3, saved("mem-1", previous))
        assertEquals(3, saved("mem-2", previous))
        assertEquals(1, saved("mem-3", previous))
    }

    @Test fun aSeriesSeenInOneWindowIsProvenAbsentInTheOtherOnlyByASuccessfulSameOptionBatch() {
        val w = VaultSync.summarySweepWindows()
        val row = complete().copy(member_id = "mem-1", window_start = w[0].start, window_end_exclusive = w[0].end, tz = w[0].tz)
        val id = row.seriesId()
        val current = summaryEnvelopes(FAMILY_ID, "mem-1", w[0], 12, 48, listOf(row), absent = setOf(id))
        assertEquals(1, current.single().second.summaries!!.size)
        val previous = summaryEnvelopes(FAMILY_ID, "mem-1", w[1], 12, 48, emptyList(), absent = setOf(id))
        assertEquals(emptyList<SeriesSummaryOut>(), previous.single().second.summaries)
        // A batch with any row outside its own request supplies nothing at all.
        assertEquals(emptyList<Any>(), summaryEnvelopes(FAMILY_ID, "mem-1", w[1], 12, 48, listOf(row), absent = setOf(id)))
    }
}
