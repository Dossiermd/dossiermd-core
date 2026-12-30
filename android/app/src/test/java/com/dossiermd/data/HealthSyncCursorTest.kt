package com.dossiermd.data

import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.HealthConnectFeatures
import androidx.health.connect.client.aggregate.AggregationResult
import androidx.health.connect.client.aggregate.AggregationResultGroupedByPeriod
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.BloodGlucoseRecord
import androidx.health.connect.client.records.DistanceRecord
import androidx.health.connect.client.changes.DeletionChange
import androidx.health.connect.client.changes.UpsertionChange
import androidx.health.connect.client.records.ExerciseRoute
import androidx.health.connect.client.records.ExerciseSessionRecord
import androidx.health.connect.client.records.HeartRateRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.SleepSessionRecord
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.records.TotalCaloriesBurnedRecord
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.records.metadata.DataOrigin
import androidx.health.connect.client.records.metadata.Metadata
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.request.AggregateGroupByPeriodRequest
import androidx.health.connect.client.response.ChangesResponse
import androidx.health.connect.client.response.ReadRecordsResponse
import androidx.health.connect.client.time.TimeRangeFilter
import androidx.health.connect.client.units.Mass
import androidx.health.connect.client.units.BloodGlucose
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.health.dayTotalStamp
import com.dossiermd.health.healthConnectAppLabel
import com.dossiermd.health.healthConnectOriginLabel
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.testSession
import java.io.IOException
import java.lang.reflect.InvocationHandler
import java.lang.reflect.Proxy
import java.net.SocketTimeoutException
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZoneId
import kotlinx.coroutines.async
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.CancellationException
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response

/**
 * The Health Connect cursor may only move past a completely read window whose uploads settled —
 * stored or permanently refused, sleep and workouts included.
 *
 * The sleep and workout phases used to swallow every failure in `runCatching`, and the cursor
 * then advanced on the measurements alone. The next sync re-reads only `BACKFILL_LOOKBACK_DAYS`
 * behind the cursor, so a night that failed to upload a week earlier was out of reach for good,
 * while the receipt said "Synced N readings".
 *
 * Runs the real [DossierMDRepository.syncHealth] over a real [TokenStore]: Health Connect is a
 * [HealthConnectClient] proxy placed behind the real [HealthConnectManager] (its `client` is a
 * private lazy with no seam of its own), and the API is FakeApi's Retrofit client with the five
 * Health Connect endpoints overridden in-process.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class HealthSyncCursorTest {
    private val api = FakeApi()
    private lateinit var repo: DossierMDRepository
    private val session = testSession()

    // One reading, one night and one run, all inside the first sync's one-year window.
    private val weighedAt = Instant.now().minus(Duration.ofDays(2))
    private val glucoseMinute = Instant.now().minus(Duration.ofDays(1)).truncatedTo(java.time.temporal.ChronoUnit.MINUTES)
    private val glucoseAt = glucoseMinute.plusMillis(37_123)
    private val nightStart = Instant.now().minus(Duration.ofDays(3)).minus(Duration.ofHours(8))
    private val nightEnd = nightStart.plus(Duration.ofHours(8))
    private val runStart = Instant.now().minus(Duration.ofDays(4))
    private val runEnd = runStart.plus(Duration.ofMinutes(35))

    /** What the sleep / workout POST does; null answers with a created row. */
    @Volatile private var sleepFailure: Throwable? = null
    @Volatile private var workoutFailure: Throwable? = null
    /** What the workout duplicate check (`GET /workout-sessions`) does; null answers "none yet". */
    @Volatile private var workoutLookupFailure: Throwable? = null
    @Volatile private var workoutPosts = 0
    /** What the sleep duplicate check (`GET /sleep-entries`) does; null answers "none yet". */
    @Volatile private var sleepLookupFailure: Throwable? = null
    @Volatile private var sleepPosts = 0
    /** The health sources the server lists, and what that lookup does; null answers [serverSources]. */
    @Volatile private var serverSources: List<HealthSourceOut> = emptyList()
    @Volatile private var sourceLookupFailure: Throwable? = null
    @Volatile private var sourceRegistrations = 0
    private val batches = java.util.concurrent.CopyOnWriteArrayList<MeasurementBatch>()
    /** The background-write marker each of [batches] was sent with (null = an ordinary keyed write). */
    private val batchMarkers = java.util.concurrent.CopyOnWriteArrayList<String>()
    /** What the server answers a batch sent WITHOUT the marker (the keyed write); null accepts it. */
    private var keyedBatchFailure: Throwable? = null
    private val filedMeasurements = mutableListOf<MeasurementCreate>()
    private var heartRatePages: List<List<Record>> = emptyList()
    private var glucoseRecords: List<Record> = emptyList()
    private var repeatingHeartRatePage = false
    private var heartRateReadFailure: Throwable? = null
    private var heartRateSecondPageFailure: Throwable? = null
    private var recordReadFailures: Map<kotlin.reflect.KClass<out Record>, Throwable> = emptyMap()
    private val recordReads = mutableListOf<ReadRecordsRequest<*>>()
    private val dailyAggregates = mutableListOf<AggregateGroupByPeriodRequest>()
    private var dailyAggregateFailure: Throwable? = null
    private var workoutAggregateFailure: Throwable? = null
    private var workoutTotals: AggregationResult? = null
    private var workoutAggregateReads = 0
    private var permissionReads = 0
    private var batchFailure: Throwable? = null
    private var grantedPermissions = emptySet<String>()
    private var backgroundAvailable = true
    /** Runs as the server receives a request, named "batch", "sleep", "workout" or "sources". */
    @Volatile private var onRequest: (String) -> Unit = {}

    /** Like Retrofit, which never sends a request its coroutine was cancelled before. */
    private suspend fun received(step: String, record: () -> Unit = {}) {
        currentCoroutineContext().ensureActive()
        record()
        onRequest(step)
    }

    private val sleepBodies = mutableListOf<SleepEntryCreate>()
    private val workoutBodies = mutableListOf<WorkoutSessionCreate>()
    private var skipAllPlatform = false
    private var skipPlatformOrigin: String? = null
    private var sleepCloudOrigin: String? = null
    private var workoutCloudOrigin: String? = null
    private var listedWorkouts = emptyList<WorkoutSessionOut>()
    private var exerciseRecords: List<Record>? = null
    private var exercisePages: List<List<Record>>? = null
    private var sleepRecords: List<Record>? = null
    private val lookedUpWorkoutsFrom = mutableListOf<String?>()
    private var stepRecords: List<Record> = emptyList()
    private var exerciseOrigin = "com.strava"
    private var changedRecords: List<Record> = emptyList()
    private var deletedRecords: List<String> = emptyList()
    private var changesExpired = false
    private var changesFailure: Throwable? = null
    private var changeTokens = 0
    private val changesAsked = mutableListOf<String>()

    private fun originMetadata(pkg: String): Metadata =
        Metadata.manualEntry().also {
            Metadata::class.java.getDeclaredField("dataOrigin").apply { isAccessible = true }
                .set(it, DataOrigin(pkg))
        }

    private fun cloudConflict() = HttpException(
        Response.error<Any>(
            409,
            """{"detail":{"code":"cloud_precedence","message":"A connected cloud account supplies this data for this period."}}"""
                .toResponseBody("application/json".toMediaType()),
        ),
    )

    /** The app and its background worker can both start on a phone that has just been connected. */
    @Test fun twoFirstSyncsAtOnceSendTheYearOnce() = runBlocking {
        onRequest = { if (it == "batch") Thread.sleep(200) }
        val both = List(2) { async(kotlinx.coroutines.Dispatchers.IO) { repo.syncHealth(session) } }.map { it.await() }
        assertEquals(listOf(false, true), both.map { it.incremental }.sorted())
        assertEquals(1, batches.flatMap { it.measurements }.count { it.metric_type == "weight" && !it.overwrite })
    }

    /** A sync that ends after the wipe would set the cursor again, and the re-import would then read only the last days. */
    @Test fun aReimportDuringASyncStillReadsTheWholeYear() = runBlocking {
        repo.tokens.setLastSync(Instant.now().minus(Duration.ofDays(1)).toString())
        val reached = java.util.concurrent.CountDownLatch(1)
        val goOn = java.util.concurrent.CountDownLatch(1)
        onRequest = { if (it == "batch" && reached.count > 0) { reached.countDown(); goOn.await(20, java.util.concurrent.TimeUnit.SECONDS) } }
        val running = async(kotlinx.coroutines.Dispatchers.IO) { repo.syncHealth(session) }
        reached.await(20, java.util.concurrent.TimeUnit.SECONDS)
        val again = async(kotlinx.coroutines.Dispatchers.IO) { repo.resyncHealthFromScratch(session) }
        kotlinx.coroutines.delay(300)
        goOn.countDown()
        running.await()
        assertFalse(again.await().incremental)
    }

    /** "Re-import" deletes nothing: every reading of the year goes up to replace the one already stored, with
     *  the family's keys, or the server could not find those that came from an archive. */
    @Test fun aReimportReplacesTheYearWithTheKeys() = runBlocking {
        heartRatePages = listOf(listOf(writerHeartRate("com.ouraring.oura")))
        repo.syncHealth(session)
        val before = batches.size
        assertFalse(repo.resyncHealthFromScratch(session).incremental)
        val sent = batches.drop(before).flatMap { it.measurements }
        assertTrue(sent.any { it.metric_type == "heart_rate" })
        assertTrue(sent.all { it.overwrite })
        assertTrue(batchMarkers.drop(before).all { it.isEmpty() })
        assertEquals(1, filedMeasurements.count { it.metric_type == "heart_rate" })
        assertNotNull(repo.tokens.lastSync())
    }

    /** A re-import that missed something says so and ends there: a later sync that finished it would undo a
     *  correction made since. The cursor stays, so no reading in between is lost. */
    @Test fun aReimportThatMissedSomethingIsNotFinishedByLaterSyncs() = runBlocking {
        val cursor = Instant.now().minus(Duration.ofDays(1)).toString()
        for (step in listOf("keys", "sleep", "read", "upload")) {
            repo.tokens.setLastSync(cursor)
            keyedBatchFailure = httpError(428).takeIf { step == "keys" }
            sleepFailure = httpError(503).takeIf { step == "sleep" }
            heartRateReadFailure = IllegalStateException("busy").takeIf { step == "read" }
            batchFailure = httpError(502).takeIf { step == "upload" }
            val outcome = runCatching { repo.resyncHealthFromScratch(session) }
            assertEquals(step, step != "upload", outcome.isSuccess)
            outcome.onSuccess { assertFalse(step, it.complete); assertFalse(step, it.incremental) }
            assertEquals(step, cursor, repo.tokens.lastSync())
            keyedBatchFailure = null; sleepFailure = null; heartRateReadFailure = null; batchFailure = null
            val next = repo.syncHealth(session)
            assertTrue(step, next.incremental && next.complete)
        }
    }

    @Test fun sleepUploadUsesIndependentAsleepStages() = runBlocking {
        sleepRecords = listOf(SleepSessionRecord(nightStart, null, nightEnd, null, originMetadata("com.sec.android.app.shealth"),
            stages = listOf(
                SleepSessionRecord.Stage(nightStart,nightStart.plus(Duration.ofHours(7)),SleepSessionRecord.STAGE_TYPE_LIGHT),
                SleepSessionRecord.Stage(nightStart.plus(Duration.ofHours(7)),nightEnd,SleepSessionRecord.STAGE_TYPE_AWAKE),
            )))
        repo.syncHealth(session)
        val body = sleepBodies.single()
        assertEquals(420.0, body.duration_min!!, 1e-9)
        assertEquals("device", body.duration_basis)
        assertEquals(nightStart, Instant.parse(body.sleep_start)); assertEquals(nightEnd,Instant.parse(body.sleep_end))
        assertEquals(listOf("light","awake"),body.stages!!.map { it.stage })
    }

    @Test fun sleepUploadWithoutStagesIsUnknown() = runBlocking {
        sleepRecords = listOf(SleepSessionRecord(nightStart,null,nightEnd,null,originMetadata("com.sec.android.app.shealth")))
        repo.syncHealth(session)
        assertNull(sleepBodies.single().duration_min)
        assertEquals("unknown",sleepBodies.single().duration_basis)
    }

    @Test fun originLabelsComeOnlyFromKnownWritersAndTheDexcomPrefix() {
        assertEquals("Polar", healthConnectOriginLabel("fi.polar.polarflow"))
        assertEquals("Strava", healthConnectOriginLabel("com.strava"))
        assertEquals("Withings", healthConnectOriginLabel("com.withings.wiscale2"))
        // The documented Dexcom exception: every DexCom, Inc. app shares the prefix.
        listOf("com.dexcom.G7", "com.dexcom.g6.region1.mmol", "com.dexcom.dexcomone").forEach {
            assertEquals("Dexcom", healthConnectOriginLabel(it))
        }
    }

    @Test fun lookalikePackagesNeverUploadAsACloudProvider() {
        listOf("com.example.oura", "com.example.fitbit", "com.example.polar",
               "com.example.strava", "com.example.withings").forEach { pkg ->
            assertEquals(pkg, healthConnectOriginLabel(pkg))
        }
        // A non-cloud fallback is unchanged, so ordinary provenance stays readable.
        assertEquals("Notes", healthConnectOriginLabel("com.example.notes"))
    }

    @Test fun displayLabelsAreUnchangedForUsers() {
        // Settings / Health screen / chart rows keep the friendly label.
        assertEquals("Oura", healthConnectAppLabel("com.example.oura"))
        assertEquals("Samsung Health", healthConnectAppLabel("com.sec.android.app.shealth"))
        assertEquals("Polar", healthConnectAppLabel("fi.polar.polarflow"))
    }

    @Test fun lookalikeOuraPackageReachesUploadWithItsRawId() = runBlocking {
        val record = HeartRateRecord(
            weighedAt, null, weighedAt.plusSeconds(1), null,
            listOf(HeartRateRecord.Sample(weighedAt, 75)),
            originMetadata("com.example.oura"),
        )
        heartRatePages = listOf(listOf(record))
        repo.syncHealth(session)
        assertEquals(
            listOf("com.example.oura"),
            batches.flatMap { it.measurements }.filter { it.metric_type == "heart_rate" }.map { it.source_app },
        )
    }

    @Test fun sleepAndWorkoutUploadTheirWriterLabels() = runBlocking {
        repo.syncHealth(session)
        assertEquals("Polar", sleepBodies.single().source_app)
        assertEquals("Strava", workoutBodies.single().source_app)
        assertEquals("Strava workout", workoutBodies.single().title)
        assertEquals("health_app", sleepBodies.single().source)
        assertEquals("health_app", workoutBodies.single().source)
    }

    @Test fun workoutTitleKeepsTheDisplayLabelWhileSourceAppIsTheIdentity() = runBlocking {
        // A look-alike package never uploads as Strava, but the title the user reads is unchanged.
        exerciseOrigin = "com.example.strava"
        repo.syncHealth(session)
        assertEquals("com.example.strava", workoutBodies.single().source_app)
        assertEquals("Strava workout", workoutBodies.single().title)
    }

    @Test fun allCloudSkipsSettleWithoutHoldingCursorOrReportingFailure() = runBlocking {
        skipAllPlatform = true
        sleepFailure = cloudConflict()
        workoutFailure = cloudConflict()
        val result = repo.syncHealth(session)
        assertEquals(0, result.count)
        // Skipped readings are not "offered but lost" — no "0 of N readings".
        assertEquals(0, result.submitted)
        assertTrue(result.skippedCloud > 0)
        assertEquals(4, result.skippedCloud)
        assertEquals(batches.sumOf { it.measurements.size } + 2, result.skippedCloud)
        assertEquals(0, result.sleepFailed)
        assertEquals(0, result.workoutsFailed)
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun distinctOriginsReachTheServerEvenWhenValuesAreIdentical() = runBlocking {
        fun hr(pkg: String) = HeartRateRecord(
            weighedAt, null, weighedAt.plusSeconds(1), null,
            listOf(HeartRateRecord.Sample(weighedAt, 75)), originMetadata(pkg),
        )
        heartRatePages = listOf(listOf(hr("com.ouraring.oura"), hr("com.sec.android.app.shealth")))
        repo.syncHealth(session)
        assertEquals(
            setOf("Oura", "Samsung Health"),
            batches.flatMap { it.measurements }.filter { it.metric_type == "heart_rate" }
                .map { it.source_app }.toSet(),
        )
        val rows = batches.flatMap { it.measurements }.filter { it.metric_type == "heart_rate" }
        assertEquals(2, rows.size)
        assertTrue("a different writer is not a correction", rows.none { it.overwrite })
        assertEquals(2, filedMeasurements.count { it.metric_type == "heart_rate" })
    }

    @Test fun cloudSkippedNightDoesNotSuppressAnotherOriginOnThatNight() = runBlocking {
        sleepRecords = listOf(
            SleepSessionRecord(nightStart, null, nightEnd, null, originMetadata("fi.polar.polarflow")),
            SleepSessionRecord(nightStart, null, nightEnd, null, originMetadata("com.sec.android.app.shealth")),
        )
        sleepFailure = cloudConflict()
        repo.syncHealth(session)
        assertEquals(listOf("Polar", "Samsung Health"), sleepBodies.map { it.source_app })
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun cgmMinuteRetriesKeepDifferentWritersAndSameWriterCorrections() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(BloodGlucoseRecord::class))
        val at = glucoseAt
        glucoseRecords = listOf(
            glucose(at, "com.dexcom.G7"),
            glucose(at.plusMillis(1), "com.dexcom.G7", level = 5.8),
            glucose(at, "tk.glucodata", level = 5.8),
        )
        val result = repo.syncHealth(session)
        val rows = batches.flatMap { it.measurements }
        assertEquals(listOf("Dexcom", "Dexcom", "Juggluco"), rows.map { it.source_app })
        assertEquals(1, rows.map { it.measured_at }.distinct().size)
        assertTrue(rows.all { it.source == "health_app" })
        assertEquals(2, result.count)
        assertEquals(3, result.submitted)
        assertEquals(listOf("Dexcom", "Juggluco"), filedMeasurements.map { it.source_app })
        assertEquals(listOf(5.8, 5.8), filedMeasurements.map { it.value })
    }

    private fun writerHeartRate(pkg: String, bpm: Long = 75) = HeartRateRecord(
        weighedAt, null, weighedAt.plusSeconds(1), null,
        listOf(HeartRateRecord.Sample(weighedAt, bpm)), originMetadata(pkg),
    )

    @Test fun differentWriterValuesAreNotCorrectionsOnACleanFirstSync() = runBlocking {
        heartRatePages = listOf(listOf(
            writerHeartRate("com.ouraring.oura", 75),
            writerHeartRate("com.sec.android.app.shealth", 80),
        ))
        repo.syncHealth(session)
        val rows = batches.flatMap { it.measurements }.filter { it.metric_type == "heart_rate" }
        assertEquals(listOf("Oura", "Samsung Health"), rows.map { it.source_app })
        assertEquals(listOf(75.0, 80.0), rows.map { it.value })
        assertTrue("a different writer cannot request a correction", rows.none { it.overwrite })
        assertEquals(2, filedMeasurements.count { it.metric_type == "heart_rate" })
    }

    @Test fun sameWriterCorrectionsMergeOnAFirstSync() = runBlocking {
        heartRatePages = listOf(listOf(
            writerHeartRate("com.ouraring.oura", 75), writerHeartRate("com.ouraring.oura", 80),
        ))
        val result = repo.syncHealth(session)
        val rows = batches.flatMap { it.measurements }.filter { it.metric_type == "heart_rate" }
        assertEquals(2, rows.size)
        assertTrue(rows.all { it.source == "health_app" && it.source_app == "Oura" })
        assertEquals(listOf(80.0), filedMeasurements.filter { it.metric_type == "heart_rate" }.map { it.value })
        assertEquals(1, result.submitted - result.count)
    }

    @Test fun aCorrectionLeavesAnotherWritersReading() = runBlocking {
        heartRatePages = listOf(listOf(
            writerHeartRate("com.ouraring.oura", 75), writerHeartRate("com.ouraring.oura", 80),
            writerHeartRate("com.sec.android.app.shealth", 75),
        ))
        repo.syncHealth(session)
        assertEquals(listOf(80.0, 75.0), filedMeasurements.filter { it.metric_type == "heart_rate" }.map { it.value })
    }

    @Test fun incrementalRetriesAndCorrectionsKeepBothWriters() = runBlocking {
        repo.tokens.setLastSync(Instant.now().minus(Duration.ofDays(1)).toString())
        heartRatePages = listOf(listOf(
            writerHeartRate("com.ouraring.oura"), writerHeartRate("com.sec.android.app.shealth"),
        ))
        repo.syncHealth(session)
        heartRatePages = listOf(listOf(
            writerHeartRate("com.ouraring.oura", 80), writerHeartRate("com.sec.android.app.shealth"),
        ))
        repo.syncHealth(session)
        val rows = batches.flatMap { it.measurements }.filter { it.metric_type == "heart_rate" }
        assertEquals(listOf("Oura", "Samsung Health", "Oura", "Samsung Health"), rows.map { it.source_app })
        assertTrue(rows.all { it.source == "health_app" && it.overwrite })
        val filed = filedMeasurements.filter { it.metric_type == "heart_rate" }
        assertEquals(listOf("Oura", "Samsung Health"), filed.map { it.source_app })
        assertEquals(listOf(80.0, 75.0), filed.map { it.value })
    }

    /** Nothing says how far the first try came, or what an archive brought, so the server leaves out
     *  what it has. Nobody asked for a re-import: a stored reading stays as the person corrected it. */
    @Test fun aFirstSyncAddsOnlyWhatTheServerDoesNotHave() = runBlocking {
        heartRatePages = listOf(listOf(
            writerHeartRate("com.ouraring.oura"), writerHeartRate("com.sec.android.app.shealth"),
        ))
        // A new sign-in has no cursor.
        repo.syncHealth(session)
        repo.tokens.clearLastSync()
        filedMeasurements.replaceAll { if (it.source_app == "Oura") it.copy(value = 61.0) else it }
        val before = filedMeasurements.toList()
        val result = repo.syncHealth(session)
        assertEquals(before, filedMeasurements.toList())
        assertEquals(0, result.count)
        assertTrue(batches.all { it.keep_stored && it.measurements.none { row -> row.overwrite } })
        assertTrue("sent without the family's keys", batchMarkers.all { it.isEmpty() })
        assertNotNull(repo.tokens.lastSync())
        repo.syncHealth(session)
        assertTrue("later syncs replace", batches.last().run { !keep_stored && measurements.all { it.overwrite } })
    }

    @Test fun aFirstSyncWithoutTheKeysWaitsForThem() = runBlocking {
        keyedBatchFailure = httpError(428)
        val held = repo.syncHealth(session)
        assertTrue(held.heldForKeys > 0 && !held.complete)
        assertTrue(filedMeasurements.isEmpty())
        assertNull(repo.tokens.lastSync())
        keyedBatchFailure = null
        assertEquals(held.heldForKeys, repo.syncHealth(session).count)
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun cgmMinuteRetriesKeepBothWriters() = runBlocking {
        val at = glucoseAt
        glucoseRecords = listOf(glucose(at, "com.dexcom.G7"), glucose(at, "tk.glucodata"))
        repo.syncHealth(session)
        repo.tokens.clearLastSync()
        repo.syncHealth(session)
        val rows = batches.flatMap { it.measurements }.filter { it.metric_type == "blood_glucose" }
        assertEquals(listOf("Dexcom", "Juggluco", "Dexcom", "Juggluco"), rows.map { it.source_app })
        assertTrue(rows.all { it.source == "health_app" })
        assertTrue(rows.all { it.measured_at == "${glucoseMinute.plusSeconds(0 * 60L)}" })
        assertEquals(2, filedMeasurements.count { it.metric_type == "blood_glucose" })
    }

    @Test fun countedSkipsExcludeOnlyCloudReadingsFromSubmitted() = runBlocking {
        skipPlatformOrigin = "Oura"
        heartRatePages = listOf(listOf(
            writerHeartRate("com.ouraring.oura"), writerHeartRate("com.sec.android.app.shealth"),
            writerHeartRate("com.sec.android.app.shealth", 5),
        ))
        val result = repo.syncHealth(session)
        assertEquals(3, result.count) // one valid HR + weight + exercise minutes
        assertEquals(4, result.submitted) // the unreadable HR stays offered; Oura is cloud-skipped
        assertEquals(1, result.skippedCloud)
        assertEquals(listOf("Samsung Health"), filedMeasurements.filter { it.metric_type == "heart_rate" }.map { it.source_app })
        assertNotNull(repo.tokens.lastSync())
    }

    // --- the family's keys: custom-series replacements (server: 428 when sent keyless) -----------

    private fun replacesACustomSeries(row: MeasurementCreate) = row.metric_type == "other" && row.overwrite

    /** The server refuses a WHOLE keyless batch that holds one custom-series replacement, so an
     *  incremental sync (every row `overwrite`) sends those rows apart, as an ordinary keyed write,
     *  and everything else keyless with the marker the server needs to take it. */
    @Test fun customSeriesReplacementsLeaveTheKeylessBatchAndTravelAsAKeyedWrite() = runBlocking {
        exerciseRecords = listOf(run(weighedAt, "recent"))
        repo.tokens.setLastSync(Instant.now().minus(Duration.ofDays(1)).toString())
        val result = repo.syncHealth(session)
        val sent = batches.zip(batchMarkers)
        val keyless = sent.filter { it.second == Network.BACKGROUND_WRITE_VALUE }.flatMap { it.first.measurements }
        val keyed = sent.filter { it.second.isEmpty() }.flatMap { it.first.measurements }
        assertEquals("every batch is either marked keyless or an ordinary write", batches.size, sent.count {
            it.second == Network.BACKGROUND_WRITE_VALUE || it.second.isEmpty()
        })
        assertTrue("a keyless batch carried a custom-series replacement: $keyless", keyless.none(::replacesACustomSeries))
        assertEquals(listOf("weight"), keyless.map { it.metric_type })
        assertEquals(setOf("exercise"), keyed.map { it.custom_metric }.toSet())
        assertTrue(keyed.all(::replacesACustomSeries))
        assertEquals(0, result.heldForKeys)
        assertEquals(2, result.count)
        assertEquals(2, result.submitted)
    }

    /** With no keys on the device (an app-locked phone's worker) the keyed write is refused 428.
     *  The sync still files everything else; the refused rows stay on the phone, are not counted
     *  as offered, and hold the cursor so the next sync that has the keys sends them. */
    @Test fun aLockedVaultHoldsCustomSeriesReplacementsAndTheCursorButFilesTheRest() = runBlocking {
        exerciseRecords = listOf(run(weighedAt, "recent"))
        val cursor = Instant.now().minus(Duration.ofDays(1)).toString()
        repo.tokens.setLastSync(cursor)
        keyedBatchFailure = httpError(428)
        val held = repo.syncHealth(session)
        assertEquals(1, held.heldForKeys)
        assertEquals(1, held.count)
        assertEquals(1, held.submitted)
        assertEquals(listOf("weight"), filedMeasurements.map { it.metric_type })
        assertEquals("held readings must keep the window open", cursor, repo.tokens.lastSync())

        keyedBatchFailure = null
        val sent = repo.syncHealth(session)
        assertEquals(0, sent.heldForKeys)
        assertEquals(setOf("exercise"), filedMeasurements.mapNotNull { it.custom_metric }.toSet())
        assertTrue("the cursor moves once nothing is held", repo.tokens.lastSync() != cursor)
    }

    /** A keyless upload leaves out what the server already holds: not offered, and no shortfall. */
    @Test fun readingsAlreadyStoredAreCountedApartFromTheOffered() = runBlocking {
        exerciseRecords = listOf(run(weighedAt, "recent"))
        repo.tokens.setLastSync(Instant.now().minus(Duration.ofDays(1)).toString())
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun batchDevice(familyId: String, body: MeasurementBatch, backgroundWrite: String?) =
                if (backgroundWrite == null) raw.batchDevice(familyId, body, backgroundWrite)
                else MeasurementBatchOut(emptyList(), skipped_stored = body.measurements.size)
        })
        val result = repo.syncHealth(session)
        assertEquals(1, result.skippedStored)
        assertEquals(1, result.count)
        assertEquals("a stored reading must not read as a partial import", 1, result.submitted)
        assertTrue(Instant.parse(repo.tokens.lastSync()).isAfter(Instant.now().minus(Duration.ofHours(1))))
    }

    /** Only a 428 means "no keys right now". Any other refusal of the keyed write fails the sync. */
    @Test fun anyOtherFailureOfTheKeyedWriteStillFailsTheSync() = runBlocking {
        exerciseRecords = listOf(run(weighedAt, "recent"))
        val cursor = Instant.now().minus(Duration.ofDays(1)).toString()
        repo.tokens.setLastSync(cursor)
        keyedBatchFailure = httpError(503)
        val result = runCatching { repo.syncHealth(session) }
        assertEquals(503, (result.exceptionOrNull() as? HttpException)?.code())
        assertEquals(cursor, repo.tokens.lastSync())
    }

    @Test fun countedSkipsAccumulateAcrossEveryUploadChunk() = runBlocking {
        skipAllPlatform = true
        // More than 2,000 measurements: the last chunk cannot replace the earlier receipt.
        heartRatePages = (0 until 2001).map { heartRate(weighedAt.plusSeconds(it.toLong())) }.chunked(1000)
        val result = repo.syncHealth(session)
        assertEquals(listOf(2000, 3), batches.map { it.measurements.size })
        assertEquals(0, result.count)
        assertEquals(0, result.submitted)
        assertEquals(2003, result.skippedCloud)
        assertEquals(0, result.sleepFailed)
        assertEquals(0, result.workoutsFailed)
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun aCloudSkippedNightLetsAnotherWriterFileForThatNight() = runBlocking {
        sleepRecords = listOf(
            SleepSessionRecord(nightStart, null, nightEnd, null, originMetadata("fi.polar.polarflow")),
            SleepSessionRecord(nightStart, null, nightEnd, null, originMetadata("com.sec.android.app.shealth")),
        )
        sleepCloudOrigin = "Polar"
        val result = repo.syncHealth(session)
        assertEquals(listOf("Polar", "Samsung Health"), sleepBodies.map { it.source_app })
        assertEquals(1, result.skippedCloud)
        assertEquals(0, result.sleepFailed)
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun aCloudSkippedWorkoutLetsAnotherWriterFileTheSameWorkoutKey() = runBlocking {
        exerciseRecords = listOf("com.strava", "com.sec.android.app.shealth").map { pkg ->
            ExerciseSessionRecord(
                runStart, null, runEnd, null, originMetadata(pkg),
                ExerciseSessionRecord.EXERCISE_TYPE_RUNNING,
            )
        }
        workoutCloudOrigin = "Strava"
        val result = repo.syncHealth(session)
        assertEquals(listOf("Strava", "Samsung Health"), workoutBodies.map { it.source_app })
        assertEquals(1, result.skippedCloud)
        assertEquals(0, result.workoutsFailed)
        assertNotNull(repo.tokens.lastSync())
    }

    private fun run(
        start: Instant, id: String, type: Int = ExerciseSessionRecord.EXERCISE_TYPE_RUNNING, route: ExerciseRoute? = null,
    ) = ExerciseSessionRecord(
        start, null, start.plusSeconds(1_800), null,
        originMetadata("com.strava").also {
            Metadata::class.java.getDeclaredField("id").apply { isAccessible = true }.set(it, id)
        },
        type,
        exerciseRoute = route,
    )

    @Test fun twoWorkoutsOfOneLengthOnOneDayAreBothSentWithTheirIds() = runBlocking {
        exerciseRecords = listOf(run(runStart, "a"), run(runStart.plusSeconds(7_200), "b"))
        repo.syncHealth(session)
        assertEquals(listOf("a", "b"), workoutBodies.map { it.external_id })
    }

    @Test fun oneWorkoutWrittenByTwoAppsOrTypedInByHandIsNotSentAgain() = runBlocking {
        val later = runStart.plusSeconds(7_200)
        exerciseRecords = listOf(run(runStart, "watch"), run(runStart.plusSeconds(200), "strava"))
        repo.syncHealth(session)
        assertEquals(listOf("watch"), workoutBodies.map { it.external_id })

        workoutBodies.clear()
        repo.tokens.clearLastSync()
        exerciseRecords = listOf(run(later, "watch"), run(later.plusSeconds(3_600), "second"))
        val day = workoutDay(later)
        listedWorkouts = listOf(WorkoutSessionOut("1", "mem-1", day, "running", duration_min = 30.0))
        repo.syncHealth(session)
        assertEquals(listOf("second"), workoutBodies.map { it.external_id })
    }

    @Test fun ofTwoCopiesTheOneWithTheTrackIsStoredAndPausesCountAsTheWorkout() = runBlocking {
        val track = ExerciseRoute(listOf(ExerciseRoute.Location(runStart.plusSeconds(300), 51.5, -0.1)))
        exerciseRecords = listOf(run(runStart, "watch"), run(runStart.plusSeconds(20), "strava", route = track))
        repo.syncHealth(session)
        assertEquals(listOf("strava"), workoutBodies.map { it.external_id })

        workoutBodies.clear()
        repo.tokens.clearLastSync()
        exerciseRecords = listOf(run(runStart, "watch"))
        listedWorkouts = listOf(
            WorkoutSessionOut("1", "mem-1", workoutDay(runStart), "running", duration_min = 8.0,
                started_at = "$runStart", ended_at = "${runStart.plusSeconds(1_800)}"),
        )
        repo.syncHealth(session)
        assertTrue(workoutBodies.isEmpty())
    }

    private fun workoutDay(at: Instant) = at.atZone(java.time.ZoneId.systemDefault()).toLocalDate().toString()

    @Test fun aStoredWorkoutIsFoundByItsIdOrItsMinute() = runBlocking {
        val later = runStart.plusSeconds(7_200)
        exerciseRecords = listOf(run(runStart, "a"), run(later, "b"))
        listedWorkouts = listOf(
            // The source app moved the start after this one was stored.
            WorkoutSessionOut("1", "mem-1", "2024-01-01", "running", started_at = "2024-01-01T08:00:00Z", external_id = "a"),
            WorkoutSessionOut("2", "mem-1", "2024-01-01", "running", started_at = later.toString(), duration_min = 30.0),
        )
        repo.syncHealth(session)
        assertTrue(workoutBodies.isEmpty())
    }

    @Test fun aWorkoutKeepsItsDistanceAndCalories() = runBlocking {
        grantedPermissions = repo.health.permissions
        exerciseRecords = listOf(
            run(runStart, "a"),
            run(runStart.plusSeconds(7_200), "gym", ExerciseSessionRecord.EXERCISE_TYPE_STRENGTH_TRAINING),
        )
        workoutTotals = AggregationResult::class.java.getConstructor(Map::class.java, Map::class.java, Set::class.java)
            .newInstance(
                emptyMap<String, Long>(),
                mapOf(
                    DistanceRecord.DISTANCE_TOTAL.metricKey to 1_500.0,
                    TotalCaloriesBurnedRecord.ENERGY_TOTAL.metricKey to 420.0,
                ),
                emptySet<DataOrigin>(),
            )
        repo.syncHealth(session)
        assertEquals(listOf(1_500.0, null), workoutBodies.map { it.distance_m })
        assertEquals(420.0, workoutBodies.first().calories!!, 1e-9)
    }

    @Before fun setUp() {
        repo = api.repository()
        grantedPermissions = repo.health.permissions
        // TokenStore's DataStore outlives a test in this JVM: start from "never synced".
        runBlocking {
            repo.tokens.clearLastSync()
            repo.tokens.setHealthSourceId("src-1")
        }
        useHealthConnect()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            // Like the server: validate, merge rows with identical keys, then replace what is stored
            // (`overwrite`) or leave it as it is (`keep_stored`).
            override suspend fun batch(familyId: String, body: MeasurementBatch, backgroundWrite: String?): List<MeasurementOut> {
                received("batch") { batches += body }
                batchMarkers += backgroundWrite.orEmpty()
                batchFailure?.let { throw it }
                if (backgroundWrite == null) keyedBatchFailure?.let { throw it }
                val stored = mutableListOf<MeasurementCreate>()
                fun same(a: MeasurementCreate, b: MeasurementCreate) =
                    a.member_id == b.member_id && a.metric_type == b.metric_type && a.custom_metric == b.custom_metric &&
                        a.measured_at == b.measured_at && a.source == b.source && a.source_app == b.source_app
                body.measurements.filterNot {
                    skipAllPlatform || (skipPlatformOrigin != null && it.source_app == skipPlatformOrigin) ||
                        (it.metric_type == "heart_rate" && it.value !in 10.0..300.0)
                }.forEach { row ->
                    val index = if (row.overwrite || body.keep_stored) stored.indexOfFirst { same(it, row) } else -1
                    if (index >= 0) stored[index] = row else stored += row
                }
                if (body.keep_stored) stored.removeAll { row -> !row.overwrite && filedMeasurements.any { same(it, row) } }
                stored.forEach { row ->
                    if (row.overwrite) filedMeasurements.removeAll { same(it, row) }
                    filedMeasurements += row
                }
                return stored.mapIndexed { i, m ->
                    MeasurementOut("m$i", m.member_id, m.metric_type, m.unit, m.measured_at.orEmpty(), m.value,
                        source = m.source, source_app = m.source_app)
                }
            }
            override suspend fun batchDevice(familyId: String, body: MeasurementBatch, backgroundWrite: String?): MeasurementBatchOut {
                val saved = batch(familyId, body, backgroundWrite)
                return if (skipAllPlatform) MeasurementBatchOut(emptyList(), body.measurements.size)
                else MeasurementBatchOut(saved, body.measurements.count {
                    skipPlatformOrigin != null && it.source_app == skipPlatformOrigin
                })
            }
            override suspend fun healthSources(familyId: String, memberId: String?): List<HealthSourceOut> {
                received("sources")
                sourceLookupFailure?.let { throw it }
                return serverSources
            }
            override suspend fun registerHealthSource(familyId: String, body: HealthSourceCreate): HealthSourceOut {
                received("register") { sourceRegistrations++ }
                return HealthSourceOut("src-new", body.member_id, body.kind, body.label)
            }
            override suspend fun sleepEntries(
                familyId: String, memberId: String?, start: String?, end: String?, limit: Int?,
            ): List<SleepEntryOut> {
                sleepLookupFailure?.let { throw it }
                return emptyList()
            }
            override suspend fun createSleep(familyId: String, idempotencyKey: String?, body: SleepEntryCreate): CreateReceipt {
                received("sleep") { sleepBodies += body; sleepPosts++ }
                if (body.source_app == sleepCloudOrigin && sleepCloudOrigin != null) throw cloudConflict()
                sleepFailure?.let { throw it }
                return CreateReceipt("s1")
            }
            override suspend fun workoutSessions(
                familyId: String, memberId: String, start: String?, end: String?, limit: Int, cursor: String?,
            ): retrofit2.Response<List<WorkoutSessionOut>> {
                workoutLookupFailure?.let { throw it }
                lookedUpWorkoutsFrom += start
                return retrofit2.Response.success(listedWorkouts)
            }
            override suspend fun logWorkout(familyId: String, body: WorkoutSessionCreate, idempotencyKey: String?): CreateReceipt {
                received("workout") { workoutBodies += body; workoutPosts++ }
                if (body.source_app == workoutCloudOrigin && workoutCloudOrigin != null) throw cloudConflict()
                workoutFailure?.let { throw it }
                return CreateReceipt("w1")
            }
        })
    }

    @After fun tearDown() {
        runBlocking { repo.tokens.clear() }
        api.stop()
    }

    private class SampleRead(val samples: List<com.dossiermd.health.HcSample>, val complete: Boolean)

    private suspend fun readSamples(since: Instant, until: Instant): SampleRead {
        val samples = mutableListOf<com.dossiermd.health.HcSample>()
        val complete = repo.health.readSamples(since, until) { samples += it }
        return SampleRead(samples, complete)
    }

    private suspend fun readExerciseSessions(since: Instant, until: Instant): List<com.dossiermd.health.HcWorkout> {
        val workouts = mutableListOf<com.dossiermd.health.HcWorkout>()
        repo.health.readExerciseSessions(since, until) { workouts += it }
        return workouts
    }

    private var stepsPerHour: Long = 0

    /** Like the platform: one bucket per 24 hours counted from where the filter STARTS (not from
     *  midnight), the last one cut off at its end. A steady [stepsPerHour] makes a whole day 24 times it. */
    private fun dailyBuckets(request: AggregateGroupByPeriodRequest): List<AggregationResultGroupedByPeriod> {
        fun read(name: String) = request.javaClass.getDeclaredField(name).apply { isAccessible = true }.get(request)
        if (stepsPerHour == 0L || StepsRecord.COUNT_TOTAL !in (read("metrics") as Set<*>)) return emptyList()
        val filter = read("timeRangeFilter") as TimeRangeFilter
        val end = filter.localEndTime!!
        return generateSequence(filter.localStartTime!!) { it.plusDays(1) }.takeWhile { it < end }.map { start ->
            val stop = minOf(start.plusDays(1), end)
            val result = AggregationResult::class.java.getConstructor(Map::class.java, Map::class.java, Set::class.java)
                .newInstance(
                    mapOf(StepsRecord.COUNT_TOTAL.metricKey to Duration.between(start, stop).toHours() * stepsPerHour),
                    emptyMap<String, Double>(), setOf(DataOrigin("com.watch.totals")),
                )
            AggregationResultGroupedByPeriod::class.java.declaredConstructors.first { it.parameterCount == 4 }
                .newInstance(result, start, stop, false) as AggregationResultGroupedByPeriod
        }.toList()
    }

    private suspend fun stepTotals(sinceHour: Int, untilDay: Int, untilHour: Int): List<Pair<Instant, Double>> {
        grantedPermissions = setOf(HealthPermission.getReadPermission(StepsRecord::class))
        stepsPerHour = 100
        val samples = mutableListOf<com.dossiermd.health.HcSample>()
        repo.health.readSamples(localTime(1, sinceHour), localTime(untilDay, untilHour), grantedPermissions) { samples += it }
        return samples.filter { it.metricType == "steps" }.map { it.measuredAt to it.value }
    }

    private fun localTime(day: Int, hour: Int): Instant =
        LocalDateTime.of(2026, 6, day, hour, 0).atZone(ZoneId.systemDefault()).toInstant()

    /** A sync's window opens at the time of day it runs. The oldest day is still sent whole, or the
     *  last sync that reads a day leaves it with only its evening. */
    @Test fun everyDayTotalCoversTheWholeDayWhateverTimeTheSyncRuns() = runBlocking {
        assertEquals(
            listOf(1, 2, 3).map { localTime(it, 12) to 2400.0 } + (localTime(4, 12) to 1500.0),
            stepTotals(sinceHour = 15, untilDay = 4, untilHour = 15),
        )
    }

    /** Today's total goes up all day. The stamp moves until noon, and the day it names does not, so
     *  the server keeps one row where each morning sync used to leave one more. */
    @Test fun todaysTotalGoesUpFromMidnightUnderItsOwnDay() = runBlocking {
        assertEquals(localTime(4, 8) to 800.0, stepTotals(8, 4, 8).last())
        assertEquals(localTime(4, 12) to 1300.0, stepTotals(13, 4, 13).last())
        assertEquals(localTime(4, 12) to 2000.0, stepTotals(20, 4, 20).last())
        val samples = mutableListOf<com.dossiermd.health.HcSample>()
        repo.health.readSamples(localTime(3, 9), localTime(4, 9), grantedPermissions) { samples += it }
        assertEquals(listOf(3, 4).map { LocalDate.of(2026, 6, it) }, samples.filter { it.metricType == "steps" }.map { it.totalDay })
    }

    @Test fun aDaysTotalIsStampedAtLocalNoonOrAtAnEarlierSync() {
        val kyiv = ZoneId.of("Europe/Kyiv")
        val day = LocalDate.of(2026, 6, 4)
        val noon = Instant.parse("2026-06-04T09:00:00Z")
        assertEquals(noon.minusSeconds(1), dayTotalStamp(day, kyiv, noon.minusSeconds(1)))
        assertEquals(noon, dayTotalStamp(day, kyiv, noon))
        // The day the clocks change (01:00 UTC) still counts to 12:00 on the wall.
        assertEquals(Instant.parse("2026-03-29T09:00:00Z"), dayTotalStamp(LocalDate.of(2026, 3, 29), kyiv, noon))
    }

    /** Without the family's keys the server keeps the partial total it has. The fuller one waits on
     *  the phone and holds the cursor until a sync that has them. */
    @Test fun aFullerStepTotalWaitsForTheKeysAndThenReplaces() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(StepsRecord::class))
        stepsPerHour = 100
        val cursor = Instant.now().minus(Duration.ofDays(1)).toString()
        repo.tokens.setLastSync(cursor)
        keyedBatchFailure = httpError(428)
        val locked = repo.syncHealth(session)
        assertTrue(locked.heldForKeys >= 3)
        assertTrue("a step total went up without keys", filedMeasurements.none { it.metric_type == "steps" })
        assertEquals(cursor, repo.tokens.lastSync())

        keyedBatchFailure = null
        repo.syncHealth(session)
        val steps = batches.zip(batchMarkers).filter { (batch, _) -> batch.measurements.any { it.metric_type == "steps" } }
        assertTrue(steps.all { (batch, marker) -> marker.isEmpty() && batch.measurements.all { it.overwrite } })
        assertTrue(filedMeasurements.count { it.metric_type == "steps" } >= 3)
        assertTrue(filedMeasurements.filter { it.metric_type == "steps" }.all { it.total_day != null })
        assertTrue(repo.tokens.lastSync() != cursor)
    }

    // --- screen time ------------------------------------------------------------------------------

    private val screenDays = listOf(LocalDate.of(2026, 6, 2) to 200, LocalDate.of(2026, 6, 3) to 180, LocalDate.of(2026, 6, 4) to 30)
    private val screenBatches = mutableListOf<Pair<String?, List<Double>>>()

    private suspend fun uploadScreenTime(keyed: Throwable?): ScreenTimeSyncResult {
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun batch(familyId: String, body: MeasurementBatch, backgroundWrite: String?): List<MeasurementOut> {
                screenBatches += backgroundWrite to body.measurements.map { it.value }
                if (backgroundWrite == null) keyed?.let { throw it }
                return emptyList()
            }
        })
        return repo.uploadScreenTime("fam-1", screenDays, "mem-1", ZoneId.of("Europe/Berlin"), Instant.parse("2026-06-04T07:00:00Z"))
    }

    @Test fun screenTimeGoesUpWithTheKeysSoAFullerDayReplaces() = runBlocking {
        assertEquals(ScreenTimeSyncResult(3, null), uploadScreenTime(keyed = null))
        assertEquals(listOf(null to listOf(200.0, 180.0, 30.0)), screenBatches.toList())
    }

    /** Without keys nothing sent can be corrected later, so today's unfinished figure stays behind. */
    @Test fun screenTimeWithoutKeysSendsOnlyFinishedDays() = runBlocking {
        assertEquals(ScreenTimeSyncResult(2, null), uploadScreenTime(keyed = httpError(428)))
        assertEquals(
            listOf(null to listOf(200.0, 180.0, 30.0), Network.BACKGROUND_WRITE_VALUE to listOf(200.0, 180.0)),
            screenBatches.toList(),
        )
    }

    /** The keyed write can be refused whatever this phone does (409, keys not recorded). The phone
     *  keeps about a week of history, so finished days still go up, or they would be lost. */
    @Test fun aRefusedReplacementStillSendsFinishedDays() = runBlocking {
        assertEquals(ScreenTimeSyncResult(2, null), uploadScreenTime(keyed = httpError(409)))
        assertEquals(listOf(200.0, 180.0), screenBatches.last().second)
    }

    @Test fun anyOtherScreenTimeFailureIsReported() = runBlocking {
        assertEquals("Sync failed", uploadScreenTime(keyed = httpError(503)).error)
        assertEquals(1, screenBatches.size)
    }

    private fun useHealthConnect() {
        val handler = InvocationHandler { _, method, args ->
            when (method.name) {
                "getPermissionController" -> Proxy.newProxyInstance(
                    method.returnType.classLoader, arrayOf(method.returnType),
                ) { _, _, _ ->
                    permissionReads++
                    grantedPermissions
                }
                "getFeatures" -> Proxy.newProxyInstance(
                    method.returnType.classLoader, arrayOf(method.returnType),
                ) { _, _, _ ->
                    if (backgroundAvailable) HealthConnectFeatures.FEATURE_STATUS_AVAILABLE
                    else HealthConnectFeatures.FEATURE_STATUS_UNAVAILABLE
                }
                "readRecords" -> {
                    val request = args!![0] as ReadRecordsRequest<*>
                    recordReads += request
                    recordReadFailures[request.recordType]?.let { throw it }
                    var next: String? = null
                    val records: List<Record> = when (request.recordType) {
                        HeartRateRecord::class -> {
                            heartRateReadFailure?.let { throw it }
                            val page = request.pageToken?.toInt() ?: 0
                            if (page > 0) heartRateSecondPageFailure?.let { throw it }
                            next = if (repeatingHeartRatePage || page + 1 < heartRatePages.size) "${page + 1}" else null
                            heartRatePages.getOrNull(if (repeatingHeartRatePage) 0 else page).orEmpty()
                        }
                        BloodGlucoseRecord::class -> glucoseRecords
                        StepsRecord::class -> stepRecords
                        WeightRecord::class ->
                            listOf(WeightRecord(weighedAt, null, Mass.kilograms(70.0), Metadata.manualEntry()))
                        SleepSessionRecord::class -> sleepRecords ?: listOf(
                            SleepSessionRecord(nightStart, null, nightEnd, null, originMetadata("fi.polar.polarflow")),
                        )
                        ExerciseSessionRecord::class -> exercisePages?.let { pages ->
                            val page = request.pageToken?.toInt() ?: 0
                            next = if (page + 1 < pages.size) "${page + 1}" else null
                            pages[page]
                        } ?: exerciseRecords ?: listOf(
                            ExerciseSessionRecord(
                                runStart, null, runEnd, null, originMetadata(exerciseOrigin),
                                ExerciseSessionRecord.EXERCISE_TYPE_RUNNING,
                            ),
                        )
                        else -> emptyList()
                    }
                    // Kotlin-internal constructor; public in the bytecode.
                    ReadRecordsResponse::class.java.getConstructor(List::class.java, String::class.java)
                        .newInstance(recordsInRange(request, records), next)
                }
                "getChangesToken" -> {
                    changesFailure?.let { throw it }
                    "token-${++changeTokens}"
                }
                "getChanges" -> {
                    changesFailure?.let { throw it }
                    changesAsked += args!![0] as String
                    val sent = changedRecords.map { UpsertionChange(it) } + deletedRecords.map { DeletionChange(it) }
                    changedRecords = emptyList()
                    ChangesResponse::class.java.getConstructor(List::class.java, String::class.java, Boolean::class.java, Boolean::class.java)
                        .newInstance(if (changesExpired) emptyList<Any>() else sent, "next-${++changeTokens}", false, changesExpired)
                }
                "aggregateGroupByPeriod" -> {
                    dailyAggregates += args!![0] as AggregateGroupByPeriodRequest
                    dailyAggregateFailure?.let { throw it }
                    dailyBuckets(args[0] as AggregateGroupByPeriodRequest)
                }
                "aggregate" -> {
                    workoutAggregateReads++
                    workoutTotals ?: throw (workoutAggregateFailure ?: UnsupportedOperationException(method.name))
                }
                "toString" -> "FakeHealthConnect"
                "hashCode" -> 0
                "equals" -> false
                else -> throw UnsupportedOperationException(method.name)
            }
        }
        val client = Proxy.newProxyInstance(
            HealthConnectClient::class.java.classLoader, arrayOf(HealthConnectClient::class.java), handler,
        ) as HealthConnectClient
        HealthConnectManager::class.java.getDeclaredField("client\$delegate")
            .apply { isAccessible = true }
            .set(repo.health, lazyOf(client))
    }

    private fun httpError(code: Int, contentType: String = "application/json") = HttpException(
        Response.error<Any>(code, """{"detail":"no"}""".toResponseBody(contentType.toMediaType())),
    )

    private fun heartRate(at: Instant, bpm: Long = 75) = HeartRateRecord(
        at, null, at.plusSeconds(1), null, listOf(HeartRateRecord.Sample(at, bpm)), Metadata.manualEntry(),
    )

    @Test fun heartRateReadsEveryPageBeforeAdvancingTheCursor() = runBlocking {
        heartRatePages = listOf(
            (0 until 1000).map { heartRate(weighedAt.plusSeconds(it.toLong())) },
            listOf(heartRate(weighedAt.plusSeconds(1000))),
        )
        repo.syncHealth(session)
        assertEquals(1001, batches.flatMap { it.measurements }.count { it.metric_type == "heart_rate" })
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun aLongHistoryIsSentWhileItIsReadInsteadOfHeldInMemory() = runBlocking {
        heartRatePages = (0 until 20_000).map { heartRate(weighedAt.plusSeconds(it.toLong())) }.chunked(1000)
        val pagesReadAtEachBatch = mutableListOf<Int>()
        onRequest = { if (it == "batch") pagesReadAtEachBatch += recordReads.count { r -> r.recordType == HeartRateRecord::class && r.pageSize > 1 } }
        val result = repo.syncHealth(session)
        assertEquals("a batch leaves once the next moment is known", (4..20 step 2).toList(), pagesReadAtEachBatch.take(9))
        assertEquals(result.submitted, result.count)
        val rows = batches.flatMap { it.measurements }.filter { it.metric_type == "heart_rate" }
        assertEquals(20_000, rows.map { it.measured_at }.distinct().size)
        assertTrue("a clean first sync replaces nothing", rows.none { it.overwrite })
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun aCorrectionOnALaterPageReplacesTheReadingBeforeIt() = runBlocking {
        val sent = (0 until 2000).map { heartRate(weighedAt.plusSeconds(it.toLong())) }.chunked(1000)
        heartRatePages = sent + listOf(listOf(heartRate(weighedAt.plusSeconds(1999), 90), heartRate(weighedAt.plusSeconds(2000))))
        repo.syncHealth(session)
        val filed = filedMeasurements.filter { it.metric_type == "heart_rate" }
        assertEquals(2001, filed.size)
        assertEquals(1, filed.count { it.value == 90.0 })
    }

    /** An app wrote 10:00 to 10:30, then a corrected 10:05 to 10:35, and an upload ends between the two. */
    @Test fun ofTwoOverlappingRecordsTheLaterOneIsKeptWhereverAnUploadEnds() = runBlocking {
        fun record(firstSecond: Long, bpm: Long) = HeartRateRecord(
            weighedAt.plusSeconds(firstSecond), null, weighedAt.plusSeconds(firstSecond + 1800), null,
            (0 until 1800L).map { HeartRateRecord.Sample(weighedAt.plusSeconds(firstSecond + it), bpm) }, Metadata.manualEntry(),
        )
        heartRatePages = listOf(listOf(record(0, 60), record(300, 90)), listOf(record(2400, 70)))
        repo.syncHealth(session)
        assertTrue("one upload shows nothing", batches.count { b -> b.measurements.any { it.metric_type == "heart_rate" } } > 1)
        val filed = filedMeasurements.filter { it.metric_type == "heart_rate" }
        assertEquals(mapOf(60.0 to 300, 90.0 to 1800, 70.0 to 1800), filed.groupingBy { it.value }.eachCount())
    }

    /** CGM times are cut to the minute, so another app's fingerstick can come between two of one minute. */
    @Test fun twoSensorValuesOfOneMinuteGoUpTogether() = runBlocking {
        for (filler in 1996..2000) {
            batches.clear(); filedMeasurements.clear(); repo.tokens.clearLastSync()
            grantedPermissions = setOf(HealthPermission.getReadPermission(BloodGlucoseRecord::class))
            glucoseRecords = (filler downTo 1).map { glucose(glucoseMinute.minusSeconds(it.toLong())) } + listOf(
                glucose(glucoseMinute.plusSeconds(10), "com.dexcom.G7", level = 5.0),
                glucose(glucoseMinute.plusSeconds(20)),
                glucose(glucoseMinute.plusSeconds(40), "com.dexcom.G7", level = 5.8),
            )
            repo.syncHealth(session)
            assertEquals("$filler", listOf(5.8), filedMeasurements.filter { it.source_app == "Dexcom" }.map { it.value })
        }
    }

    /** Workouts are read by their start and stamped with their end. */
    @Test fun twoWorkoutsWithOneEndGoUpTogether() = runBlocking {
        fun run(start: Long, end: Long) = ExerciseSessionRecord(
            runStart.plusSeconds(start * 60), null, runStart.plusSeconds(end * 60), null,
            originMetadata(exerciseOrigin), ExerciseSessionRecord.EXERCISE_TYPE_RUNNING)
        grantedPermissions = setOf(
            HealthPermission.getReadPermission(HeartRateRecord::class), HealthPermission.getReadPermission(ExerciseSessionRecord::class))
        for (filler in 1996..2000) {
            batches.clear(); filedMeasurements.clear(); repo.tokens.clearLastSync()
            // In the week of the workouts, so that one window reads both.
            heartRatePages = listOf((0 until filler).map { heartRate(runStart.plusSeconds(it.toLong())) })
            exercisePages = listOf(listOf(run(0, 60), run(15, 45), run(30, 60)))
            repo.syncHealth(session)
            val ends = filedMeasurements.filter { it.custom_metric == "exercise" }.associate { it.measured_at to it.value }
            assertEquals("$filler", listOf(30.0, 30.0), ends.toSortedMap(compareBy { it }).values.toList())
        }
    }

    @Test fun anUploadNeverSplitsTheReadingsOfOneMoment() {
        fun rows(vararg seconds: Int) = seconds.map {
            MeasurementCreate(member_id = "m", metric_type = "heart_rate", value = 60.0, measured_at = "T$it")
        }
        assertEquals(3, healthUploadCut(rows(1, 2, 3), 3))
        assertEquals(3, healthUploadCut(rows(1, 2, 3, 4), 3))
        assertEquals(1, healthUploadCut(rows(1, 2, 2, 2), 3))
        assertEquals("one moment alone is more than an upload", 3, healthUploadCut(rows(1, 1, 1, 1), 3))
    }

    @Test fun workoutsAreReadAFewAtATimeAndOverlappingOnesReplaceNothing() = runBlocking {
        fun run(start: Long, minutes: Long) = ExerciseSessionRecord(
            runStart.plusSeconds(start), null, runStart.plusSeconds(start + minutes * 60), null,
            originMetadata(exerciseOrigin), ExerciseSessionRecord.EXERCISE_TYPE_RUNNING)
        exercisePages = listOf(listOf(run(0, 90)), listOf(run(600, 10)))
        val result = repo.syncHealth(session)
        assertEquals(2, workoutBodies.size)
        assertTrue(batches.flatMap { it.measurements }.none { it.overwrite })
        assertEquals(0, result.heldForKeys)
        assertTrue(recordReads.filter { it.recordType == ExerciseSessionRecord::class }.all { it.pageSize == 20 })
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun aFailedUploadEndsTheReadInsteadOfCountingAsAReadFailure() = runBlocking {
        heartRatePages = (0 until 5000).map { heartRate(weighedAt.plusSeconds(it.toLong())) }.chunked(1000)
        batchFailure = httpError(503)
        assertTrue(runCatching { repo.syncHealth(session) }.isFailure)
        assertEquals("nothing more is read once an upload failed", 4, recordReads.count { it.recordType == HeartRateRecord::class && it.pageSize > 1 })
        assertNull(repo.tokens.lastSync())
    }

    @Test fun permanentlyRejectedReadingDoesNotHoldTheCursor() = runBlocking {
        heartRatePages = listOf(listOf(heartRate(weighedAt, 5)))
        val result = repo.syncHealth(session)
        assertEquals(1, result.submitted - result.count)
        assertNotNull("a permanent validation skip must not be retried forever", repo.tokens.lastSync())
    }

    @Test fun identicalTimestampReadingsAreDeduplicatedBeforeUpload() = runBlocking {
        heartRatePages = listOf(listOf(heartRate(weighedAt), heartRate(weighedAt)))
        val result = repo.syncHealth(session)
        assertEquals(1, batches.flatMap { it.measurements }.count { it.metric_type == "heart_rate" })
        assertEquals(result.submitted, result.count)
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun invalidDuplicateNeverDiscardsAValidHeartRateReading() = runBlocking {
        heartRatePages = listOf(listOf(heartRate(weighedAt, 75), heartRate(weighedAt, 5)))
        val result = repo.syncHealth(session)
        assertEquals("valid HR, weight and exercise readings must all be stored", 3, result.count)
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun pageSafetyCapNeverAdvancesPastUnreadHeartRate() = runBlocking {
        heartRatePages = listOf(listOf(heartRate(weighedAt)))
        repeatingHeartRatePage = true
        repo.syncHealth(session)
        assertStillToSend("a capped read still has unread records")
    }

    @Test fun transientHeartRateReadFailureHoldsTheCursor() = runBlocking {
        heartRateReadFailure = SocketTimeoutException("Health Connect timeout")
        repo.syncHealth(session)
        assertStillToSend("the heart rate window was not read")
    }

    @Test fun permissionRevokedBetweenPagesLeavesTheWindowIncompleteAndHoldsTheCursor() = runBlocking {
        heartRatePages = listOf(listOf(heartRate(weighedAt)), listOf(heartRate(weighedAt.plusSeconds(60))))
        heartRateSecondPageFailure = SecurityException("read permission revoked after page one")
        val read = readSamples(weighedAt.minusSeconds(1), Instant.now())
        assertTrue("a discarded first page must not make the window complete", !read.complete)
        repo.syncHealth(session)
        assertStillToSend("the cursor moved past unread heart rate")
    }

    @Test fun ungrantedTypesAreSkippedAndTheGrantedWindowCanComplete() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(WeightRecord::class))
        recordReadFailures = mapOf(HeartRateRecord::class to SecurityException("not granted"))
        val read = readSamples(weighedAt.minusSeconds(1), Instant.now())
        assertTrue(read.complete)
        assertEquals(listOf("weight"), read.samples.map { it.metricType })
        assertEquals(listOf(WeightRecord::class), recordReads.map { it.recordType })
        recordReads.clear()
        permissionReads = 0
        repo.syncHealth(session)
        assertNotNull("denying an optional type must not hold the cursor", repo.tokens.lastSync())
        assertEquals(listOf(WeightRecord::class), recordReads.map { it.recordType }.distinct())
        assertEquals("reuse one permission snapshot for all sync phases", 1, permissionReads)
    }

    @Test fun ungrantedDailyTotalsAreSkippedWithoutMakingTheWindowIncomplete() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(WeightRecord::class))
        dailyAggregateFailure = IOException("an ungranted aggregate must never be attempted")
        val read = readSamples(weighedAt.minusSeconds(1), Instant.now())
        assertTrue(read.complete)
        assertTrue(dailyAggregates.isEmpty())
    }

    @Test fun onlyGrantedDailyTotalsAreRequested() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(StepsRecord::class))
        assertTrue(readSamples(weighedAt.minusSeconds(1), Instant.now()).complete)
        val metrics = AggregateGroupByPeriodRequest::class.java.getDeclaredField("metrics")
            .apply { isAccessible = true }
        assertEquals(listOf(setOf(StepsRecord.COUNT_TOTAL)), dailyAggregates.map { metrics.get(it) })
    }

    @Test fun revokedAggregatePermissionLeavesTheWindowIncompleteAndHoldsTheCursor() = runBlocking {
        dailyAggregateFailure = SecurityException("steps permission revoked during sync")
        assertTrue(!readSamples(weighedAt.minusSeconds(1), Instant.now()).complete)
        repo.syncHealth(session)
        assertStillToSend()
    }

    @Test fun attemptedSleepPermissionFailureReachesTheCallerAndHoldsTheCursor() = runBlocking {
        recordReadFailures = mapOf(SleepSessionRecord::class to SecurityException("sleep permission revoked"))
        val failure = runCatching { repo.health.readSleepSessions(nightStart, Instant.now()) }.exceptionOrNull()
        assertTrue(failure is SecurityException)
        assertTrue(runCatching { repo.syncHealth(session) }.isFailure)
        assertEquals(setOf("Sleep Session"), repo.health.lastUnread)
        assertStillToSend()
    }

    @Test fun attemptedExercisePermissionFailureReachesTheCallerAndHoldsTheCursor() = runBlocking {
        recordReadFailures = mapOf(ExerciseSessionRecord::class to SecurityException("exercise permission revoked"))
        val failure = runCatching { readExerciseSessions(runStart, Instant.now()) }.exceptionOrNull()
        assertTrue(failure is SecurityException)
        assertTrue(runCatching { repo.syncHealth(session) }.isFailure)
        assertEquals(setOf("Exercise Session"), repo.health.lastUnread)
        assertStillToSend()
    }

    @Test fun attemptedWorkoutAggregateFailureReachesTheCallerAndHoldsTheCursor() = runBlocking {
        workoutAggregateFailure = SecurityException("distance permission revoked")
        val failure = runCatching { readExerciseSessions(runStart, Instant.now()) }.exceptionOrNull()
        assertTrue(failure is SecurityException)
        assertTrue(runCatching { repo.syncHealth(session) }.isFailure)
        assertStillToSend()
    }

    @Test fun ungrantedWorkoutAggregatesAreSkipped() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(ExerciseSessionRecord::class))
        val workouts = readExerciseSessions(runStart, Instant.now())
        assertEquals(1, workouts.size)
        assertNull(workouts.single().distanceM)
        assertNull(workouts.single().calories)
        assertEquals(0, workoutAggregateReads)
    }

    @Test fun cancelledWorkoutAggregateIsRethrown() = runBlocking {
        workoutAggregateFailure = CancellationException("sync cancelled")
        val failure = runCatching { readExerciseSessions(runStart, Instant.now()) }.exceptionOrNull()
        assertTrue(failure is CancellationException)
    }

    @Test fun cancelledRecordReadIsRethrown() = runBlocking {
        heartRateReadFailure = CancellationException("sync cancelled")
        val failure = runCatching { readSamples(weighedAt, Instant.now()) }.exceptionOrNull()
        assertTrue(failure is CancellationException)
    }

    @Test fun unsupportedGrantedTypeCanStillCompleteTheWindow() = runBlocking {
        heartRateReadFailure = UnsupportedOperationException("not supported by this device")
        assertTrue(readSamples(weighedAt, Instant.now()).complete)
        repo.syncHealth(session)
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun transientBatchFailureHoldsTheCursor() = runBlocking {
        batchFailure = httpError(503)
        assertTrue(runCatching { repo.syncHealth(session) }.isFailure)
        assertNull(repo.tokens.lastSync())
    }

    @Test fun allDexcomPackagesHaveTheSameLabel() {
        assertEquals("Dexcom", healthConnectAppLabel("com.dexcom.G7"))
        assertEquals("Dexcom", healthConnectAppLabel("com.dexcom.g6.region1.mmol"))
        assertEquals("Dexcom", healthConnectAppLabel("com.dexcom.dexcomone"))
    }

    @Test fun partialReadGrantAllowsForegroundAutomaticSync() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(HeartRateRecord::class))
        assertTrue(repo.health.hasReadablePermissions())
        assertTrue(!repo.health.hasAllPermissions())
    }

    @Test fun auxiliaryPermissionsAloneAreNotReadableAccess() = runBlocking {
        grantedPermissions = setOf(
            HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY,
            HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND,
            "android.permission.health.READ_EXERCISE_ROUTES",
        )
        assertTrue(!repo.health.hasReadablePermissions())
    }

    @Test fun backgroundSyncNeedsBothFeatureAndBackgroundGrant() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(HeartRateRecord::class))
        assertTrue(!repo.health.canReadInBackground())
        grantedPermissions += HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND
        assertTrue(repo.health.canReadInBackground())
        backgroundAvailable = false
        assertTrue(!repo.health.canReadInBackground())
        assertTrue("foreground sync still works without background support", repo.health.hasReadablePermissions())
    }

    @Test fun healthConnectGlucoseUsesTheCgmMinute() = runBlocking {
        val at = glucoseAt
        glucoseRecords = listOf(glucose(at, "com.dexcom.G7"))
        repo.syncHealth(session)
        val row = batches.flatMap { it.measurements }.single { it.metric_type == "blood_glucose" }
        assertEquals("${glucoseMinute.plusSeconds(0 * 60L)}", row.measured_at)
        assertEquals("mmol/L", row.unit)
        assertEquals(5.55, row.value, 0.0)
        val device = buildGlucoseDrafts(listOf(GlucoseReading(at, 100.0)), "mem-1", watermark = null).single()
        assertEquals("the on-device CGM path must use the same minute", device.measured_at, row.measured_at)
    }

    private fun glucose(
        at: Instant,
        origin: String = "com.omronhealthcare.omronconnect",
        specimen: Int = BloodGlucoseRecord.SPECIMEN_SOURCE_CAPILLARY_BLOOD,
        level: Double = 5.55,
    ): BloodGlucoseRecord {
        val metadata = Metadata.manualEntry()
        // Health Connect supplies dataOrigin on read; the SDK's entry factories cannot set it.
        Metadata::class.java.getDeclaredField("dataOrigin").apply { isAccessible = true }
            .set(metadata, DataOrigin(origin))
        return BloodGlucoseRecord(at, null, metadata = metadata,
            level = BloodGlucose.millimolesPerLiter(level), specimenSource = specimen)
    }

    @Test fun nonCgmGlucoseKeepsItsFullPrecisionTimestamp() = runBlocking {
        glucoseRecords = listOf(glucose(glucoseAt))
        repo.syncHealth(session)
        val row = batches.flatMap { it.measurements }.single { it.metric_type == "blood_glucose" }
        assertEquals("$glucoseAt", row.measured_at)
    }

    @Test fun nonCgmGlucoseStillOverwritesOnIncrementalSync() = runBlocking {
        repo.tokens.setLastSync(Instant.now().minus(Duration.ofDays(1)).toString())
        glucoseRecords = listOf(glucose(glucoseAt))
        repo.syncHealth(session)
        val row = batches.flatMap { it.measurements }.single { it.metric_type == "blood_glucose" }
        assertEquals("$glucoseAt", row.measured_at)
        assertTrue(row.overwrite)
    }

    @Test fun interstitialAndKnownCgmOriginsUseTheMinute() = runBlocking {
        val at = glucoseAt
        glucoseRecords = listOf(
            glucose(at, specimen = BloodGlucoseRecord.SPECIMEN_SOURCE_INTERSTITIAL_FLUID),
            glucose(at.plusSeconds(60), "tk.glucodata"),
            glucose(at.plusSeconds(120), "de.michelinside.glucodatahandler"),
            glucose(at.plusSeconds(180), "com.eveningoutpost.dexdrip"),
        )
        repo.syncHealth(session)
        val rows = batches.flatMap { it.measurements }.filter { it.metric_type == "blood_glucose" }
        assertEquals(listOf("${glucoseMinute.plusSeconds(0 * 60L)}", "${glucoseMinute.plusSeconds(1 * 60L)}",
            "${glucoseMinute.plusSeconds(2 * 60L)}", "${glucoseMinute.plusSeconds(3 * 60L)}"), rows.map { it.measured_at })
    }

    @Test fun unknownSpecimenAndAMatchingFriendlyLabelDoNotImplyCgm() = runBlocking {
        glucoseRecords = listOf(glucose(glucoseAt, "com.example.Dexcom",
            BloodGlucoseRecord.SPECIMEN_SOURCE_UNKNOWN))
        repo.syncHealth(session)
        val row = batches.flatMap { it.measurements }.single { it.metric_type == "blood_glucose" }
        assertEquals("$glucoseAt", row.measured_at)
    }

    @Test fun aFailedSleepImportDoesNotAdvanceTheCursor() = runBlocking {
        // A proxy's 503 while the server restarts: the night never reached DossierMD.
        sleepFailure = httpError(503, "text/html")
        val result = repo.syncHealth(session)
        assertStillToSend("the cursor moved past a night that never uploaded")
        assertEquals(1, result.sleepFailed)
        assertEquals(0, result.workoutsFailed)
        // Every reading was accepted — only the night is missing.
        assertEquals(result.submitted, result.count)
    }

    @Test fun aFailedWorkoutImportDoesNotAdvanceTheCursor() = runBlocking {
        workoutFailure = SocketTimeoutException("timeout")
        val result = repo.syncHealth(session)
        assertStillToSend("the cursor moved past a workout that never uploaded")
        assertEquals(0, result.sleepFailed)
        assertEquals(1, result.workoutsFailed)
    }

    @Test fun anyOtherFailureToSendANightHoldsTheCursorToo() = runBlocking {
        // Not every transient failure is one of isTransportFailure's classes — an OkHttp
        // "unexpected end of stream" is a bare IOException. Only DossierMD's own verdict on the
        // item lets the window close.
        sleepFailure = IOException("unexpected end of stream")
        val result = repo.syncHealth(session)
        assertStillToSend()
        assertEquals(1, result.sleepFailed)
    }

    @Test fun aNightAlreadyLoggedByHandIsNotAFailure() = runBlocking {
        // `POST /sleep-entries` answers 409 for a night already on the record — the documented case
        // is "a connector re-syncing a night the user typed in" (app/api/sleep.py). The night IS
        // stored; counting it as a failure would hold the window open on every sync, for ever.
        sleepFailure = httpError(409)
        val result = repo.syncHealth(session)
        assertNotNull(repo.tokens.lastSync())
        assertEquals(0, result.sleepFailed)
        assertEquals("nothing new was stored", 0, result.sleepImported)
    }

    @Test fun aSyncedNightIsOneSleepEntryAndNeverAReading() = runBlocking {
        val result = repo.syncHealth(session)
        assertEquals(1, sleepBodies.size)
        assertEquals(1, result.sleepImported)
        assertTrue("the night was stored a second time, as a reading",
            batches.flatMap { it.measurements }.none { it.custom_metric == "sleep" })
        assertTrue("the sleep writer still counts as a source", "fi.polar.polarflow" in repo.health.lastSources)
    }

    @Test fun aPhoneThatSharesOnlySleepStillSettlesTheCursor() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(SleepSessionRecord::class))
        val result = repo.syncHealth(session)
        assertEquals(0, result.count)
        assertEquals(1, result.sleepImported)
        assertNotNull(repo.tokens.lastSync())
        assertEquals("the sync is still recorded on the source", listOf("src-1" to 0),
            batches.map { it.source_id to it.measurements.size })
        assertEquals(listOf(Network.BACKGROUND_WRITE_VALUE), batchMarkers.toList())
    }

    @Test fun aNightRefusedForWantOfKeysHoldsTheCursor() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(SleepSessionRecord::class))
        sleepFailure = httpError(428)
        val result = repo.syncHealth(session)
        assertEquals(1, result.sleepFailed)
        assertStillToSend("the cursor moved past a night the next unlocked sync could send")

        sleepFailure = null
        val next = repo.syncHealth(session)
        assertTrue("the next sync with the keys files it", next.sleepImported > 0 && next.complete)
    }

    @Test fun theLongestSessionOfABrokenNightIsTheOneKept() = runBlocking {
        val split = nightStart.plus(Duration.ofHours(1))
        sleepRecords = listOf(
            SleepSessionRecord(nightStart, null, split, null, originMetadata("fi.polar.polarflow")),
            SleepSessionRecord(split.plus(Duration.ofMinutes(90)), null, nightEnd, null, originMetadata("fi.polar.polarflow")),
        )
        repo.syncHealth(session)
        assertEquals(nightEnd, Instant.parse(sleepBodies.first().sleep_end))
    }

    @Test fun aNightWithStagesWinsOverALongerOneWithout() = runBlocking {
        sleepRecords = listOf(
            SleepSessionRecord(nightStart.minus(Duration.ofHours(1)), null, nightEnd, null, originMetadata("fi.polar.polarflow")),
            SleepSessionRecord(nightStart, null, nightEnd, null, originMetadata("com.sec.android.app.shealth"),
                stages = listOf(SleepSessionRecord.Stage(nightStart, nightEnd, SleepSessionRecord.STAGE_TYPE_LIGHT))),
        )
        repo.syncHealth(session)
        assertEquals(480.0, sleepBodies.single().duration_min)
    }

    @Test fun aNapWithStagesDoesNotReplaceANightWithout() = runBlocking {
        val end = java.time.LocalDate.now().minusDays(3).atTime(7, 0).atZone(java.time.ZoneId.systemDefault()).toInstant()
        val napEnd = end.plus(Duration.ofHours(7))
        val napStart = napEnd.minus(Duration.ofMinutes(25))
        sleepRecords = listOf(
            SleepSessionRecord(napStart, null, napEnd, null, originMetadata("com.sec.android.app.shealth"),
                stages = listOf(SleepSessionRecord.Stage(napStart, napEnd, SleepSessionRecord.STAGE_TYPE_LIGHT))),
            SleepSessionRecord(end.minus(Duration.ofHours(8)), null, end, null, originMetadata("fi.polar.polarflow")),
        )
        sleepFailure = httpError(503)
        val failed = repo.syncHealth(session)
        assertEquals("the nap was tried in place of the night", 1, failed.sleepFailed)
        sleepFailure = null
        repo.syncHealth(session)
        assertEquals(end, Instant.parse(sleepBodies.last().sleep_end))
    }

    @Test fun aFailedSourceBumpDoesNotFailASleepOnlySync() = runBlocking {
        grantedPermissions = setOf(HealthPermission.getReadPermission(SleepSessionRecord::class))
        batchFailure = httpError(503)
        val result = repo.syncHealth(session)
        assertEquals(1, result.sleepImported)
        assertNotNull(repo.tokens.lastSync())
    }

    @Test fun anItemDossierMDRefusesIsReportedButDoesNotHoldTheWindowOpen() = runBlocking {
        // A 422 is DossierMD's verdict on that item's content (a night over 24 h, a GPS fix with an
        // impossible elevation): the same body gets the same answer on every retry. It is reported,
        // but it cannot keep the window open — that would re-read a growing window on every sync
        // for ever.
        sleepFailure = httpError(422)
        workoutFailure = httpError(422)
        val result = repo.syncHealth(session)
        assertNotNull(repo.tokens.lastSync())
        assertEquals(1, result.sleepFailed)
        assertEquals(1, result.workoutsFailed)
    }

    @Test fun aFailedDuplicateCheckUploadsNoWorkoutsAndHoldsTheCursor() = runBlocking {
        // A workout create carries no Idempotency-Key and the server has no uniqueness rule, so the
        // day|type|minutes lookup is the ONLY thing standing between a re-read window and a second
        // copy of every run in it. A failed lookup used to read as "none on the server yet", and a
        // held cursor re-reads the whole year on a resumed first sync: one slow list request then
        // re-POSTed every workout, and the duplicates inflated weekly volume and training load.
        workoutLookupFailure = SocketTimeoutException("timeout")
        val result = repo.syncHealth(session)
        assertEquals("no workout may be sent without the duplicate check", 0, workoutPosts)
        assertEquals(1, result.workoutsFailed)
        assertStillToSend("the run never uploaded, so the window stays open")
    }

    @Test fun a_failed_sleep_dedup_read_sends_no_night_and_holds_the_cursor() = runBlocking {
        // `POST /sleep-entries` 409s a night already on the record, so a failed lookup does not
        // store a second copy — but read as "none on the server yet" it re-POSTed every night in the
        // window (a whole year on a first sync), a burst of 409s over the link that just failed.
        // Send none, count them, and keep the window open for the next sync (the iOS twin does).
        sleepLookupFailure = SocketTimeoutException("timeout")
        val result = repo.syncHealth(session)
        assertEquals("no night may be sent without the duplicate check", 0, sleepPosts)
        assertEquals(1, result.sleepFailed)
        assertStillToSend("the night never uploaded, so the window stays open")
    }

    @Test fun aFirstSyncAdoptsTheSourceTheServerHas() = runBlocking {
        // A logout wipes the device's source id, but the server still holds its google_health source.
        repo.tokens.clearHealthSourceId()
        serverSources = listOf(HealthSourceOut("src-old", "mem-1", "google_health", "Android · Health Connect"))
        repo.syncHealth(session)
        assertEquals("the existing source is adopted, not duplicated", 0, sourceRegistrations)
        assertEquals("src-old", batches.first().source_id)
    }

    @Test fun aFirstSyncRegistersASourceWhenThereIsNone() = runBlocking {
        repo.tokens.clearHealthSourceId()
        repo.syncHealth(session)
        assertEquals(1, sourceRegistrations)
        assertEquals("src-new", batches.first().source_id)
    }

    @Test fun aFailedSourceLookupRegistersNothing() = runBlocking {
        // A lookup that failed is not "no source yet": registering one then gave the device a second
        // source, and the first sync into it posted a year of readings with no dedup.
        repo.tokens.clearHealthSourceId()
        sourceLookupFailure = httpError(503, "text/html")
        val outcome = runCatching { repo.syncHealth(session) }
        assertTrue("the sync carried on past a failed source lookup", outcome.isFailure)
        assertEquals(0, sourceRegistrations)
        assertTrue("readings went up with no source resolved", batches.isEmpty())
    }

    // --- Sign-out during a sync. TWIN: iOS HealthSyncCursorTests.swift ---

    /** Signs out and lets the next person in, as another thread would while [step] is answered. */
    private fun signOutDuring(step: String) {
        onRequest = { if (it == step) { onRequest = {}; nextPersonSignsIn(repo.tokens) } }
    }

    /** The sync stopped, and the next person holds nothing of it. */
    private fun assertStoppedAndLeftNothing(outcome: Result<*>) = runBlocking {
        assertTrue("the sync outlived its login: $outcome", outcome.exceptionOrNull() is LoginEndedException)
        assertNull("the next person got a cursor, so their own history would be skipped", repo.tokens.lastSync())
        assertNull("the next person got someone else's source", repo.tokens.healthSourceId())
    }

    @Test fun aSignOutWhileReadingsUploadStopsTheSync() = runBlocking {
        signOutDuring("batch")
        assertStoppedAndLeftNothing(runCatching { repo.syncHealth(session) })
        assertEquals("another request went out after the sign-out", 1, batches.size)
        assertEquals(0, sleepPosts)
        assertEquals(0, workoutPosts)
    }

    @Test fun aSignOutWhileSleepUploadsStopsTheSync() = runBlocking {
        signOutDuring("sleep")
        assertStoppedAndLeftNothing(runCatching { repo.syncHealth(session) })
        assertEquals(1, sleepPosts)
        assertEquals("a workout went out after the sign-out", 0, workoutPosts)
    }

    @Test fun aSignOutDuringTheLastUploadStoresNoCursor() = runBlocking {
        signOutDuring("workout")
        assertStoppedAndLeftNothing(runCatching { repo.syncHealth(session) })
    }

    @Test fun aSignOutWhileTheSourceIsLookedUpRegistersNothing() = runBlocking {
        repo.tokens.clearHealthSourceId()
        signOutDuring("sources")
        assertStoppedAndLeftNothing(runCatching { repo.syncHealth(session) })
        assertEquals(0, sourceRegistrations)
        assertTrue(batches.isEmpty())
    }

    @Test fun aSignOutWhileReimportingStopsIt() = runBlocking {
        repo.tokens.setLastSync(Instant.now().minus(Duration.ofDays(1)).toString())
        signOutDuring("batch")
        assertStoppedAndLeftNothing(runCatching { repo.resyncHealthFromScratch(session) })
        assertEquals("another request went out after the sign-out", 1, batches.size)
    }

    @Test fun aSignInThatReplacesTheLoginStopsASync() = runBlocking {
        repo.tokens.save(TokenPair("access", "refresh"))
        onRequest = { if (it == "sleep") kotlin.concurrent.thread { runBlocking { repo.tokens.save(TokenPair("other", "other")) } }.join() }
        val outcome = runCatching { repo.syncHealth(session) }
        assertTrue("the sync outlived its login: $outcome", outcome.exceptionOrNull() is LoginEndedException)
        assertEquals(0, workoutPosts)
        assertNull(repo.tokens.lastSync())
    }

    @Test fun anAppLockOrNewTokensForTheSameLoginDoNotStopASync() = runBlocking {
        repo.tokens.save(TokenPair("access", "refresh"))
        onRequest = {
            if (it == "sleep") {
                kotlin.concurrent.thread {
                    val owner = requireNotNull(repo.tokens.refreshOwner())
                    assertTrue(runBlocking { repo.tokens.saveRefreshed(owner, TokenPair("access-2", "refresh-2")) })
                    repo.tokens.clearMemory()
                }.join()
            }
        }
        repo.syncHealth(session)
        assertEquals(1, workoutPosts)
        assertNotNull("a finished sync was thrown away", repo.tokens.lastSync())
    }

    @Test fun workThatIgnoresCancellationStillCannotStoreForTheNextPerson() = runBlocking {
        val outcome = runCatching {
            repo.tokens.duringLogin {
                kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) {
                    nextPersonSignsIn(repo.tokens)
                    val late = runCatching { repo.tokens.setLastSync("2026-01-01T00:00:00Z") }
                    assertTrue("a late write was kept: $late", late.exceptionOrNull() is LoginEndedException)
                }
            }
        }
        assertStoppedAndLeftNothing(outcome)
    }

    /** The newest slice is not done: the next sync sends it again. */
    private suspend fun assertStillToSend(message: String = "nothing is left to send") = assertTrue(
        message, repo.tokens.lastSync() == null || repo.tokens.healthPending().any { it.split("|")[1] == "${java.time.LocalDate.now()}" },
    )

    private fun heartRateAt(daysAgo: Long) = heartRate(Instant.now().minus(Duration.ofDays(daysAgo)))
    private fun sentHeartRates() = batches.flatMap { it.measurements }.filter { it.metric_type == "heart_rate" }

    /** The first import goes back a slice at a time, and each finished slice is kept. */
    @Test fun aFirstImportCutShortGoesOnWhereItStopped() = runBlocking {
        heartRatePages = listOf(listOf(1L, 20L, 40L, 200L).map { heartRateAt(it) })
        onRequest = { if (it == "batch" && sentHeartRates().size == 3) batchFailure = IOException("link lost") }
        val first = repo.syncHealth(session)
        assertTrue(first.moreToSend)
        assertTrue("the worker tries again soon", first.blockedBy is IOException)
        assertEquals(" Older data is still to come with the next sync.", com.dossiermd.ui.healthMoreNote(first))
        assertNotNull("the newest days are in", repo.tokens.lastSync())
        assertTrue(repo.tokens.healthPending().isNotEmpty())
        assertEquals("newest first", sentHeartRates().map { it.measured_at }.sortedByDescending { it }, sentHeartRates().map { it.measured_at })

        onRequest = {}; batchFailure = null; batches.clear()
        val next = repo.syncHealth(session)
        assertTrue(next.complete)
        assertEquals("only what was missing, and nothing replaced", listOf(false, false), sentHeartRates().filter { row ->
            Instant.parse(row.measured_at) < Instant.now().minus(Duration.ofDays(10))
        }.map { it.overwrite })
        assertEquals(4, filedMeasurements.count { it.metric_type == "heart_rate" })
        assertTrue(repo.tokens.healthPending().isEmpty())

        batches.clear()
        repo.syncHealth(session)
        assertTrue("the year is not read again", sentHeartRates().all { Instant.parse(it.measured_at) > Instant.now().minus(Duration.ofDays(4)) })
    }

    @Test fun aFirstImportThatWaitsForTheKeysStopsThere() = runBlocking {
        heartRatePages = listOf(listOf(heartRateAt(1), heartRateAt(40)))
        repo.syncHealth(session)
        val left = pendingDays(365, 30)
        repo.tokens.setLastSync(repo.tokens.lastSync()!!, setOf(left))
        batches.clear(); filedMeasurements.clear()
        keyedBatchFailure = httpError(428)
        val held = repo.syncHealth(session)
        assertFalse(held.complete)
        assertEquals(setOf(left), repo.tokens.healthPending())
    }

    private fun pendingDays(from: Long, to: Long, zone: String = java.time.ZoneId.systemDefault().id, family: String = session.activeFamilyId): String {
        val today = java.time.LocalDate.now()
        return "${today.minusDays(from)}|${today.minusDays(to)}||false|$zone|$family|"
    }

    /** The person switched to another family before the first import was done. */
    @Test fun whatOneFamilyWaitsForIsNotSentToAnother() = runBlocking {
        repo.syncHealth(session)
        val theirs = pendingDays(365, 30, family = "another-family")
        repo.tokens.setLastSync(repo.tokens.lastSync()!!, setOf(theirs))
        heartRatePages = listOf(listOf(heartRateAt(1), heartRateAt(40)))
        batches.clear()
        assertTrue(repo.syncHealth(session).complete)
        assertEquals(1, sentHeartRates().size)
        assertEquals(setOf(theirs), repo.tokens.healthPending())
    }

    @Test fun aReimportKeepsWhatAnotherFamilyWaitsFor() = runBlocking {
        repo.syncHealth(session)
        val theirs = pendingDays(365, 30, family = "another-family")
        repo.tokens.setLastSync(repo.tokens.lastSync()!!, setOf(theirs, pendingDays(365, 30)))
        assertTrue(repo.resyncHealthFromScratch(session).complete)
        assertEquals(setOf(theirs), repo.tokens.healthPending())
    }

    /** Health Connect limits reads, and a person may open the app often before any app has written to it. */
    @Test fun anEmptyHealthConnectIsAskedOncePerType() = runBlocking {
        grantedPermissions = setOf(
            HealthPermission.getReadPermission(HeartRateRecord::class), HealthPermission.getReadPermission(BloodGlucoseRecord::class),
        )
        repo.syncHealth(session)
        assertEquals(2, recordReads.size)
        assertNull(repo.tokens.lastSync())
    }

    /** An app can change an old workout: the minutes of the first version stand already. */
    @Test fun aLateWorkoutSendsItsMinutesOnlyWhenItIsNew() = runBlocking {
        repo.syncHealth(session)
        val at = Instant.now().minus(Duration.ofDays(10))
        fun minutes() = batches.flatMap { it.measurements }.filter { it.custom_metric == "exercise" && it.measured_at.orEmpty() < "${at.plusSeconds(90_000)}" }
        val late = run(at, "late").writtenNow()
        exerciseRecords = listOf(late)
        changedRecords = listOf(late)
        batches.clear(); workoutBodies.clear()
        repo.syncHealth(session)
        assertEquals(1, workoutBodies.size)
        assertEquals("Strava" to 30.0, minutes().single().let { it.source_app to it.value })

        listedWorkouts = listOf(WorkoutSessionOut("1", "mem-1", workoutDay(at), "running", started_at = "$at", external_id = "late"))
        changedRecords = listOf(late.writtenNow())
        batches.clear(); workoutBodies.clear()
        repo.syncHealth(session)
        assertTrue(workoutBodies.isEmpty() && minutes().isEmpty())
    }

    /** What is left moves out of the year when no sync runs for some days. */
    @Test fun aRestOlderThanAYearIsDone() = runBlocking {
        repo.syncHealth(session)
        repo.tokens.setLastSync(repo.tokens.lastSync()!!, setOf(pendingDays(370, 366), pendingDays(368, 365)))
        assertTrue(repo.syncHealth(session).complete)
        assertTrue(repo.tokens.healthPending().isEmpty())
    }

    /** A day begins at another moment after a journey: nothing between the two midnights is left out. */
    @Test fun aRestFromAnotherTimeZoneTakesOneMoreDay() = runBlocking {
        repo.syncHealth(session)
        heartRatePages = listOf(listOf(heartRateAt(29), heartRateAt(31)))
        val away = if (java.time.ZoneId.systemDefault().id == "Asia/Tokyo") "America/New_York" else "Asia/Tokyo"
        repo.tokens.setLastSync(repo.tokens.lastSync()!!, setOf(pendingDays(365, 30, away)))
        batches.clear()
        assertTrue(repo.syncHealth(session).complete)
        assertEquals(2, sentHeartRates().size)
    }

    /** One night the server always fails on keeps neither the older days nor their workouts away. */
    @Test fun aNightThatAlwaysFailsDoesNotHoldBackTheRestOfTheYear() = runBlocking {
        heartRatePages = listOf(listOf(heartRateAt(1), heartRateAt(200)))
        sleepFailure = httpError(500)
        assertFalse(repo.syncHealth(session).complete)
        assertEquals(2, sentHeartRates().size)
        assertEquals("only that slice is left", 1, repo.tokens.healthPending().size)
        batches.clear()
        assertFalse(repo.syncHealth(session).complete)
        assertTrue(sentHeartRates().all { Instant.parse(it.measured_at) > Instant.now().minus(Duration.ofDays(16)) })
        sleepFailure = null
        assertTrue(repo.syncHealth(session).complete)
        assertTrue(repo.tokens.healthPending().isEmpty())
    }

    /** The same for readings, which go up in batches. */
    @Test fun aBatchThatAlwaysFailsDoesNotHoldBackTheRestOfTheYear() = runBlocking {
        heartRatePages = listOf(listOf(heartRateAt(1), heartRateAt(20), heartRateAt(200)))
        onRequest = { if (it == "batch") batchFailure = httpError(500).takeIf { sentHeartRates().size == 2 } }
        val result = repo.syncHealth(session)
        assertTrue(result.moreToSend)
        assertNull(result.blockedBy)
        assertEquals(3, sentHeartRates().size)
        assertEquals(1, repo.tokens.healthPending().size)
    }

    /** The feed names a record once, so it is kept until the last days are in. */
    @Test fun aLateRecordOfTheLastDaysOutlivesAFailedSync() = runBlocking {
        repo.syncHealth(session)
        val late = heartRateAt(2).writtenNow()
        heartRatePages = listOf(listOf(late))
        changedRecords = listOf(late)
        batchFailure = IOException("link lost")
        assertTrue(runCatching { repo.syncHealth(session) }.isFailure)
        assertEquals(1, repo.tokens.healthPending().size)
        batchFailure = null
        assertTrue(repo.syncHealth(session).complete)
        assertTrue(repo.tokens.healthPending().isEmpty())
    }

    /** One old workout Health Connect can't read must not turn each later sync into a failed one. */
    @Test fun anOldSliceThatCannotBeReadDoesNotFailTheSync() = runBlocking {
        repo.syncHealth(session)
        repo.tokens.setLastSync(repo.tokens.lastSync()!!, setOf(pendingDays(40, 30)))
        exerciseRecords = listOf(run(Instant.now().minus(Duration.ofDays(35)), "old"))
        workoutAggregateFailure = IllegalStateException("broken")
        val result = repo.syncHealth(session)
        assertTrue(result.moreToSend)
        assertEquals(1, repo.tokens.healthPending().size)
    }

    /** The last days begin at a clock time, so a nap could be read without the night before it. */
    @Test fun aNapOnTheFirstOfTheLastDaysDoesNotReplaceTheNight() = runBlocking {
        val zone = java.time.ZoneId.systemDefault()
        val since = Instant.now().minus(Duration.ofDays(3))
        val midnight = since.atZone(zone).toLocalDate().atStartOfDay(zone).toInstant()
        val night = SleepSessionRecord(midnight.minusSeconds(25_000), null, midnight.plusSeconds(1), null, originMetadata("fi.polar.polarflow"))
        val nap = SleepSessionRecord(since.plusSeconds(1), null, since.plusSeconds(2), null, originMetadata("fi.polar.polarflow"))
        sleepRecords = listOf(nap, night)
        repo.tokens.setLastSync(Instant.now().minus(Duration.ofDays(1)).toString())
        repo.syncHealth(session)
        assertEquals(listOf("${midnight.plusSeconds(1)}"), sleepBodies.filter { it.night_of == workoutDay(since) }.map { it.sleep_end })
    }

    /** What failed before goes last, or it would keep the rest away for good. */
    @Test fun aSliceThatNeverGetsThroughGoesLast() = runBlocking {
        heartRatePages = listOf(listOf(heartRateAt(200)))
        sleepFailure = IOException("too slow")
        assertFalse(repo.syncHealth(session).complete)
        assertTrue("the link is not tried 26 times", sentHeartRates().isEmpty())
        repo.syncHealth(session)
        assertEquals(1, sentHeartRates().size)
    }

    @Test fun aNightAcrossTwoSlicesIsSentOnce() = runBlocking {
        // Local midnight, 14 days before the newest slice's last day, is where the second slice ends.
        val zone = java.time.ZoneId.systemDefault()
        val border = java.time.LocalDate.now().minusDays(13).atStartOfDay(zone).toInstant()
        sleepRecords = listOf(SleepSessionRecord(border.minusSeconds(7_200), null, border.plusSeconds(18_000), null, originMetadata("fi.polar.polarflow")))
        exerciseRecords = listOf(run(border.minusSeconds(600), "across"))
        repo.syncHealth(session)
        assertEquals(listOf(workoutDay(border)), sleepBodies.map { it.night_of })
        assertEquals(1, workoutBodies.size)
    }

    /** As Health Connect stamps a record when an app writes it. */
    private fun <T : Record> T.writtenNow(): T = also {
        Metadata::class.java.getDeclaredField("lastModifiedTime").apply { isAccessible = true }.set(it.metadata, Instant.now())
    }

    /** Health Connect names records by when they were written, not by the time they carry. */
    @Test fun aReadingWrittenLateIsImportedHoweverOldItIs() = runBlocking {
        repo.syncHealth(session)
        val late = heartRateAt(10).writtenNow()
        heartRatePages = listOf(listOf(late, heartRateAt(20)))
        changedRecords = listOf(late)
        batches.clear()
        repo.syncHealth(session)
        assertEquals(listOf("${late.startTime}"), sentHeartRates().map { it.measured_at })
        batches.clear()
        repo.syncHealth(session)
        assertTrue("and once", sentHeartRates().isEmpty())
    }

    @Test fun aChangedDaySendsItsWholeTotalOnce() = runBlocking {
        stepsPerHour = 100
        repo.syncHealth(session)
        batches.clear()
        val at = Instant.now().minus(Duration.ofDays(10))
        val walk = StepsRecord(at, null, at.plusSeconds(60), null, 50, originMetadata("com.fitbit.FitbitMobile")).writtenNow()
        stepRecords = listOf(walk)
        changedRecords = listOf(walk, walk)
        repo.syncHealth(session)
        assertTrue("a record can begin on the evening before", recordReads.any {
            it.recordType == StepsRecord::class && rangeOf(it).startTime == java.time.LocalDate.parse(workoutDay(at)).minusDays(1)
                .atStartOfDay(java.time.ZoneId.systemDefault()).toInstant()
        })
        val totals = batches.flatMap { it.measurements }.filter { it.metric_type == "steps" && it.total_day == workoutDay(at) }
        assertEquals(1, totals.size)
        assertTrue(totals.single().overwrite)
    }

    /** The rest of a day was sent before: the person may have corrected or deleted it since. */
    @Test fun aLateRecordSendsNothingElseOfItsDay() = runBlocking {
        stepsPerHour = 100
        repo.syncHealth(session)
        val at = Instant.now().minus(Duration.ofDays(60))
        val late = heartRate(at).writtenNow()
        heartRatePages = listOf(listOf(heartRate(at.minusSeconds(60)), late))
        exerciseRecords = listOf(run(at.minusSeconds(3_600), "deleted here"))
        sleepRecords = listOf(SleepSessionRecord(at.minusSeconds(9_000), null, at.minusSeconds(4_000), null, originMetadata("fi.polar.polarflow")))
        changedRecords = listOf(late)
        batches.clear(); workoutBodies.clear(); sleepBodies.clear()
        repo.syncHealth(session)
        assertEquals(listOf("$at"), sentHeartRates().map { it.measured_at })
        assertFalse("a correction stays", sentHeartRates().single().overwrite)
        assertTrue(batches.first { b -> b.measurements.any { it.metric_type == "heart_rate" } }.keep_stored)
        assertTrue(workoutBodies.isEmpty())
        assertTrue(sleepBodies.isEmpty())
        assertTrue(batches.flatMap { it.measurements }.none { it.total_day == workoutDay(at) })
    }

    /** Two apps recorded one run, and one of them has it begin before midnight. */
    @Test fun aLateCopyOfARunFromBeforeMidnightIsKnown() = runBlocking {
        repo.syncHealth(session)
        lookedUpWorkoutsFrom.clear()
        val midnight = java.time.LocalDate.now().minusDays(20).atStartOfDay(java.time.ZoneId.systemDefault()).toInstant()
        val late = run(midnight.plusSeconds(120), "late").writtenNow()
        exerciseRecords = listOf(late)
        changedRecords = listOf(late)
        repo.syncHealth(session)
        assertTrue("$lookedUpWorkoutsFrom", workoutDay(midnight.minusSeconds(60)) in lookedUpWorkoutsFrom)
    }

    @Test fun aChangedDayThatFailedIsSentByTheNextSync() = runBlocking {
        repo.syncHealth(session)
        val late = heartRateAt(10).writtenNow()
        heartRatePages = listOf(listOf(late))
        changedRecords = listOf(late)
        onRequest = { if (it == "batch" && sentHeartRates().isNotEmpty()) batchFailure = IOException("link lost") }
        batches.clear()
        assertTrue(repo.syncHealth(session).moreToSend)
        onRequest = {}; batchFailure = null; batches.clear()
        repo.syncHealth(session)
        assertEquals(1, sentHeartRates().size)
        assertTrue(repo.tokens.healthPending().isEmpty())
    }

    @Test fun anExpiredTokenIsReplacedAndTheLastDaysAreStillRead() = runBlocking {
        repo.syncHealth(session)
        heartRatePages = listOf(listOf(heartRateAt(1), heartRateAt(10)))
        changesExpired = true
        batches.clear()
        assertTrue(repo.syncHealth(session).complete)
        assertEquals(1, sentHeartRates().size)
        changesExpired = false
        val token = repo.tokens.healthChangesToken()
        repo.syncHealth(session)
        assertEquals("the new token is used", token, changesAsked.last())
    }

    @Test fun aFeedThatDoesNotAnswerKeepsItsTokenAndTheSyncGoesOn() = runBlocking {
        repo.syncHealth(session)
        val token = repo.tokens.healthChangesToken()
        for (failure in listOf(IOException("busy"), IllegalStateException("rate limited"), SecurityException("in the background"))) {
            changesFailure = failure
            assertTrue(repo.syncHealth(session).complete)
            assertEquals(token, repo.tokens.healthChangesToken())
        }
    }

    /** Only the feed of the types it was made for: a type allowed later needs a new token. */
    @Test fun aTypeAllowedLaterGetsANewToken() = runBlocking {
        val hr = HealthPermission.getReadPermission(HeartRateRecord::class)
        grantedPermissions = setOf(hr)
        heartRatePages = listOf(listOf(heartRateAt(1)))
        repo.syncHealth(session)
        assertEquals(setOf("HeartRateRecord"), repo.tokens.healthChangesTypes())
        val before = changeTokens
        grantedPermissions = setOf(hr, HealthPermission.getReadPermission(WeightRecord::class))
        repo.syncHealth(session)
        assertEquals(setOf("HeartRateRecord", "WeightRecord"), repo.tokens.healthChangesTypes())
        assertEquals("token-${before + 1}", repo.tokens.healthChangesToken())
    }

    private fun readOf(type: kotlin.reflect.KClass<out Record>) = HealthPermission.getReadPermission(type)

    @Test fun aTypeAllowedLaterGetsItsWholeYear() = runBlocking {
        grantedPermissions = setOf(readOf(WeightRecord::class), HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY)
        heartRatePages = listOf(listOf(heartRateAt(1), heartRateAt(100), heartRateAt(300)))
        assertTrue(repo.syncHealth(session).complete)
        assertTrue(sentHeartRates().isEmpty())
        batches.clear()
        grantedPermissions += readOf(HeartRateRecord::class)
        assertTrue(repo.syncHealth(session).complete)
        assertEquals(3, sentHeartRates().map { it.measured_at }.distinct().size)
        assertTrue("the weights were sent before", batches.flatMap { it.measurements }
            .none { it.metric_type == "weight" && Instant.parse(it.measured_at!!) < Instant.now().minus(Duration.ofDays(5)) })
        batches.clear()
        repo.syncHealth(session)
        assertEquals("and once", 1, sentHeartRates().size)
    }

    /** What was there before it was taken back was sent, and may have been corrected or deleted since. */
    @Test fun aTypeAllowedAgainSendsOnlyWhatWasWrittenSince() = runBlocking {
        val hr = readOf(HeartRateRecord::class)
        val sentBefore = heartRateAt(40)
        heartRatePages = listOf(listOf(sentBefore))
        grantedPermissions = setOf(readOf(WeightRecord::class), hr)
        repo.syncHealth(session)
        grantedPermissions -= hr
        repo.syncHealth(session)
        assertEquals(setOf("HeartRateRecord"), repo.tokens.healthTypesGone().keys)
        val missed = heartRateAt(20).writtenNow()
        heartRatePages = listOf(listOf(sentBefore, missed))
        grantedPermissions += hr
        batches.clear()
        repo.syncHealth(session)
        assertEquals(listOf("${missed.startTime}"), sentHeartRates().map { it.measured_at })
        assertTrue(repo.tokens.healthTypesGone().isEmpty())
    }

    /** Another type's year that is still to send says nothing about this one. */
    @Test fun aTypeTakenBackIsRememberedWhileAnotherIsStillToSend() = runBlocking {
        grantedPermissions = setOf(readOf(WeightRecord::class), readOf(HeartRateRecord::class))
        repo.syncHealth(session)
        val theirs = pendingDays(365, 30, family = "another-family")
        repo.tokens.setLastSync(repo.tokens.lastSync()!!, setOf(theirs + "WeightRecord"))
        grantedPermissions -= readOf(HeartRateRecord::class)
        repo.syncHealth(session)
        assertEquals(setOf("HeartRateRecord"), repo.tokens.healthTypesGone().keys)
        // This family still waits for days of every type, so that one starts again from nothing.
        repo.tokens.setLastSync(repo.tokens.lastSync()!!, setOf(theirs))
        grantedPermissions = setOf(readOf(HeartRateRecord::class))
        repo.syncHealth(session)
        assertTrue(repo.tokens.healthTypesGone().isEmpty())
    }

    @Test fun olderDataAllowedLaterIsFetchedOnce() = runBlocking {
        grantedPermissions = setOf(readOf(HeartRateRecord::class))
        heartRatePages = listOf(listOf(heartRateAt(1)))
        repo.syncHealth(session)
        // Without the permission Health Connect hands over nothing older than 30 days, and says nothing of it.
        heartRatePages = listOf(listOf(heartRateAt(1), heartRateAt(20), heartRateAt(200)))
        grantedPermissions += HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY
        batches.clear()
        assertTrue(repo.syncHealth(session).complete)
        assertEquals("day 20 was within reach before", 2, sentHeartRates().map { it.measured_at }.distinct().size)
        batches.clear()
        repo.syncHealth(session)
        assertEquals(1, sentHeartRates().size)
    }

    @Test fun aTypeThatCouldNotBeReadIsNamed() = runBlocking {
        heartRateReadFailure = SocketTimeoutException("Health Connect timeout")
        val result = repo.syncHealth(session)
        assertEquals(setOf("Heart Rate"), result.unread)
        assertEquals(" Health Connect couldn't hand over heart rate this time. The next sync tries again.",
            com.dossiermd.ui.healthUnreadNote(result))
        heartRateReadFailure = null
        assertTrue(repo.syncHealth(session).unread.isEmpty())
    }

    /** An app that shares nothing but day totals is one of the sources too. */
    @Test fun theAppsBehindDayTotalsAreKeptAsSources() = runBlocking {
        grantedPermissions = setOf(readOf(StepsRecord::class))
        stepsPerHour = 100
        stepRecords = listOf(StepsRecord(weighedAt, null, weighedAt.plusSeconds(60), null, 50, originMetadata("com.watch.totals")))
        repo.syncHealth(session)
        assertEquals(setOf("com.watch.totals"), repo.tokens.healthSources())
    }

    /** Health Connect ignores a request for workout routes, so they can't stand between a person and "Connected". */
    @Test fun allThatCanBeAskedForIsAllThatIsNeeded() = runBlocking {
        grantedPermissions = repo.health.permissions - "android.permission.health.READ_EXERCISE_ROUTES"
        assertTrue(repo.health.hasAllPermissions())
        grantedPermissions -= HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY
        assertFalse(repo.health.hasAllPermissions())
    }

    @Test fun thePhonesOwnStepCounterHasAName() {
        assertEquals("This phone", com.dossiermd.health.healthConnectAppLabel("android"))
        assertEquals("This phone", com.dossiermd.health.healthConnectAppLabel("com.android.healthconnect.phone.a1b2"))
    }

    /** A record deleted in Health Connect stays on the DossierMD record. */
    @Test fun aDeletionInHealthConnectDeletesNothing() = runBlocking {
        repo.syncHealth(session)
        val stored = filedMeasurements.toList()
        deletedRecords = listOf("gone")
        assertTrue(repo.syncHealth(session).complete)
        assertEquals(stored.map { it.measured_at }.toSet(), filedMeasurements.map { it.measured_at }.toSet())
        assertTrue(repo.tokens.healthPending().isEmpty())
    }

    @Test fun aRefusedNightIsNamedWithTheReason() = runBlocking {
        sleepFailure = HttpException(Response.error<Any>(422,
            """{"detail":"A night can't be longer than 24 hours."}""".toResponseBody("application/json".toMediaType())))
        val result = repo.syncHealth(session)
        val refused = result.refused.single()
        assertEquals("Sleep", refused.what)
        assertEquals(workoutDay(nightEnd), refused.day)
        assertEquals("A night can't be longer than 24 hours.", refused.reason)
        assertNotNull(repo.tokens.lastSync())
        val note = com.dossiermd.ui.healthRefusedNote(result)
        assertTrue(note, note.startsWith(" Not accepted: Sleep on ") && note.endsWith(": A night can't be longer than 24 hours."))
    }

    /** A worker's process can stay marked offline for as long as it lives. */
    @Test fun sleepAndWorkoutsGoUpFromAProcessMarkedOffline() = runBlocking {
        com.dossiermd.ui.OfflineState.markOffline(null)
        val result = try { repo.syncHealth(session) } finally { com.dossiermd.ui.OfflineState.markOnline() }
        assertEquals(1, sleepPosts)
        assertEquals(1, workoutPosts)
        assertEquals(0, result.sleepFailed + result.workoutsFailed)
    }

    @Test fun aCompleteSyncStillAdvancesTheCursor() = runBlocking {
        val result = repo.syncHealth(session)
        assertNotNull(repo.tokens.lastSync())
        assertEquals(0, result.sleepFailed)
        assertEquals(0, result.workoutsFailed)
        assertEquals(result.submitted, result.count)
    }
}

private fun rangeOf(request: ReadRecordsRequest<*>) = ReadRecordsRequest::class.java.getDeclaredField("timeRangeFilter")
    .apply { isAccessible = true }.get(request) as TimeRangeFilter

/** What Health Connect answers [request] with: only the records that begin in the asked range. */
internal fun recordsInRange(request: ReadRecordsRequest<*>, records: List<Record>): List<Record> {
    val range = rangeOf(request)
    val beginsAt = records.map { it.javaClass }.distinct().associateWith { type ->
        type.methods.first { it.name == "getStartTime" || it.name == "getTime" }
    }
    return records.filter {
        val at = beginsAt.getValue(it.javaClass).invoke(it) as Instant
        at >= range.startTime && at < range.endTime
    }
}

/** Ends the login and starts another one, from a thread of its own as the app does. */
internal fun nextPersonSignsIn(tokens: TokenStore) = kotlin.concurrent.thread {
    runBlocking {
        tokens.clear()
        tokens.save(TokenPair("next-access", "next-refresh"))
    }
}.join()
