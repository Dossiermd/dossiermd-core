package com.dossiermd

import android.content.Context
import android.content.ContextWrapper
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.ui.RemindersScreen
import com.dossiermd.ui.SessionHarnessCleanupRule
import com.dossiermd.ui.awaitText
import com.dossiermd.ui.renderScreen
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.realApp
import com.dossiermd.ui.displayZone
import com.dossiermd.ui.testSession
import com.dossiermd.widget.DosesSnap
import com.dossiermd.widget.GLUCOSE_FRESH_MS
import com.dossiermd.widget.MedSnap
import com.dossiermd.widget.ReadinessSnap
import com.dossiermd.widget.VitalSnap
import com.dossiermd.widget.WEAR_LOG_TAG
import com.dossiermd.widget.WaterSnap
import com.dossiermd.widget.WidgetItem
import com.dossiermd.widget.WidgetSnapshot
import com.dossiermd.widget.applyGlucoseReading
import com.dossiermd.widget.nextWidgetDeadline
import com.dossiermd.widget.refreshMeasurements
import com.dossiermd.widget.refreshWidget
import com.dossiermd.widget.staleReadingNote
import com.dossiermd.widget.widgetFreshness
import java.time.Instant
import java.time.ZoneOffset
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLog
import org.robolectric.shadows.ShadowLooper

/**
 * What the widget snapshot may claim about its own age.
 *
 * The watch hides a figure once it stops being true, but it can only do that if the phone says
 * WHEN each figure was true. These pin the stamps at the three places a snapshot is written — the
 * full rebuild, the fast readings path, and the local CGM broadcast — and the ways a stamp can lie
 * on a bad network: a read answered from the offline vault stamped as if the server had answered,
 * and a read that failed being written over the last good snapshot as if it had succeeded. The
 * refreshes read the server only, never the vault — most of them run headless, where the vault's
 * process-wide offline flag has no recovery loop to clear it.
 *
 * Driven for real, as `WidgetActionDeadlineTest` is: the real repository and Retrofit over a fake
 * server, with only the calls a case needs to fail or stall replaced.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class WidgetFreshnessTest {
    @Test fun widgetWaterUsesTheCapturedAccountDayRatherThanTheStoredDatePrefix() {
        val window = com.dossiermd.ui.measurementFetchBounds(com.dossiermd.ui.TimeRangeSel("custom", "2026-10-16", "2026-10-16"), java.time.ZoneId.of("Asia/Kathmandu"))
        val rows = listOf("2026-10-15T18:14:59.999999Z", "2026-10-15T20:00:00Z", "2026-10-16T18:14:59.999999Z", "2026-10-16T18:15:00Z").mapIndexed { i, at ->
            com.dossiermd.data.MeasurementOut("water-$i", "mem-1", "other", "ml", at, 250.0,
                custom_metric = "hydration", canonical_status = "custom", canonical_version = 1)
        }
        assertEquals(500.0, com.dossiermd.widget.widgetHydrationMl(rows, window), 0.0)
        val excluded = rows[1].copy(id = "excluded", unit = "cups", value = 999.0)
        val pending = rows[1].copy(id = "pending:water", canonical_status = null, canonical_version = null)
        assertEquals(500.0, com.dossiermd.widget.widgetHydrationMl(rows + excluded + pending, window), 0.0)
    }

    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private val appContext: android.app.Application
        get() = ApplicationProvider.getApplicationContext()

    @Before fun setup() {
        ShadowLog.reset()
        OfflineState.markOnline()
    }

    @After fun teardown() {
        if (this::api.isInitialized) api.stop()
        // The session store is per PROCESS: a snapshot left here would be the cache every later
        // class in the fork starts from.
        runBlocking {
            TokenStore(appContext).clear()
            TokenStore(appContext).clearWidgetSnapshot()
        }
        OfflineState.markOnline()
        com.dossiermd.ui.DateFormatPrefs.clear()
    }

    private fun signedIn(service: ApiService, vault: OfflineVault? = null): DossierMDRepository {
        val repo = DossierMDRepository(service, TokenStore(appContext), HealthConnectManager(appContext), vault = vault)
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        return repo
    }

    /**
     * The encrypted offline vault holding [datasets] as last synced — wired in, as production wires
     * it, so `repo.api` is the screens' read fallback: it answers an unreachable server from here and
     * marks the whole process offline.
     */
    private fun vaultWith(vararg datasets: Pair<String, String>): OfflineVault =
        OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }.apply {
            setActiveScope(testSession().me.id, FAMILY_ID)
            datasets.forEach { (name, json) -> write(testSession().me.id, FAMILY_ID, name, json) }
        }

    /** The refresh resolves the repository off `applicationContext` in places, so hand it one. */
    private fun contextWithApp(repo: DossierMDRepository): Context {
        val app = realApp(repo)
        return object : ContextWrapper(appContext) {
            override fun getApplicationContext(): Context = app
        }
    }

    private fun stored(repo: DossierMDRepository): String? = runBlocking { kotlinx.coroutines.withTimeout(10_000) { repo.tokens.widgetSnapshot() } }

    /**
     * Run [block] off the main thread, the way the workers and Glance do, draining the main looper
     * while it runs. Fails the test rather than hanging it if the block outlives [boundMs].
     */
    private fun offMain(boundMs: Long = 10_000, block: suspend () -> Unit) {
        val done = java.util.concurrent.CountDownLatch(1)
        val job = CoroutineScope(Dispatchers.Default).launch {
            try {
                block()
            } finally {
                done.countDown()
            }
        }
        val until = System.nanoTime() + boundMs * 1_000_000L
        while (done.count > 0L && System.nanoTime() < until) {
            ShadowLooper.idleMainLooper()
            Thread.sleep(10)
        }
        ShadowLooper.idleMainLooper()
        if (done.count > 0L) {
            job.cancel()
            throw AssertionError("the refresh was still running after $boundMs ms")
        }
    }

    /**
     * A cached snapshot with readings in it — what a fast refresh patches, and must not lose. Its day
     * figures are today's: a cache whose day has passed is rebuilt rather than patched.
     */
    private fun cachedWithReadings(): String = WidgetSnapshot(
        familyId = FAMILY_ID,
        memberId = "mem-1",
        syncedAt = System.currentTimeMillis(),
        measurements = listOf(WidgetItem("Blood glucose", "6.1 mmol/L · 23 Sep 2026")),
        measurementsTotal = 1,
        vitals = listOf(
            VitalSnap(
                key = "blood_glucose",
                label = "BLOOD GLUCOSE",
                value = "6.1",
                unit = "mmol/L",
                delta = "",
                deltaTone = "muted",
                status = "IN RANGE",
                tone = "steel",
                series = listOf(5.9, 6.1),
                bandLow = 3.9,
                bandHigh = 10.0,
                latest = 6.1,
            ),
        ),
        water = WaterSnap(
            loggedMl = 750,
            targetMl = 2000,
            display = "750 ml",
            unit = "2000 ml",
            quickAddMl = 250,
            quickAddLabel = "+250 ml",
        ),
    ).toJson()

    @Test
    fun aRebuildStampsWhenItSyncedAndWhenTheLatestReadingWasTaken() {
        api = FakeApi().on("families/$FAMILY_ID/measurements", READINGS_JSON)
        val repo = signedIn(api.service())
        val ctx = contextWithApp(repo)

        val before = System.currentTimeMillis()
        offMain { refreshWidget(ctx, repo, testSession()) }
        val after = System.currentTimeMillis()

        val out = JSONObject(stored(repo)!!)
        val syncedAt = out.optLong("syncedAt")
        assertTrue("the rebuild must stamp when it synced, got $syncedAt", syncedAt in before..after)
        assertEquals("the readings were fetched by the same rebuild", syncedAt, out.optLong("readingsSyncedAt"))
        // The reading's OWN time, not the sync's: a glucose synced a minute ago may have been
        // taken an hour ago, and it is the reading's age a wrist must not misstate.
        assertEquals(Instant.parse(GLUCOSE_AT).toEpochMilli(), out.optLong("latestReadingAt"))
        assertEquals("blood_glucose", out.optString("latestReadingMetric"))
    }

    /** TWIN: iOS WidgetFreshnessTests `testARebuildShortOfPrivateMedicationsPublishesNoTally`. */
    @Test
    fun aRebuildShortOfPrivateMedicationsPublishesNoTally() {
        val path = "families/$FAMILY_ID/supplements"
        val due = """[{"id":"s-1","member_id":"mem-1","name":"Metformin","frequency":"daily","doses_today":1,"target_per_day":1,"adherence_30d":1.0}]"""
        com.dossiermd.ui.PrivateOmitted.clear()
        try {
            api = FakeApi().onMethodResponse(path, "GET") {
                // What the network layer notes for an answer that carries the header.
                com.dossiermd.ui.PrivateOmitted.note("/$path?member_id=mem-1", omitted = true)
                okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(due)
            }
            val repo = signedIn(api.service())
            offMain { refreshWidget(contextWithApp(repo), repo, testSession()) }

            val out = WidgetSnapshot.parse(stored(repo))
            assertEquals("a tally short of the private ones would call the day done", null, out.doses)
            assertEquals(null, out.adherencePct)
            assertEquals(listOf("Metformin"), out.meds.map { it.name })
            assertTrue(out.medsLeftOut)
            assertFalse(out.eventsLeftOut)
        } finally {
            com.dossiermd.ui.PrivateOmitted.clear()
        }
    }

    @Test
    fun aRebuildWhileTheAppIsOfflineReadsTheServerNotTheVault() {
        // The screens being offline says nothing about this rebuild: a worker runs it after its own
        // session read has just answered. Read through `repo.api`, known-offline, every vaulted read
        // was answered from the vault without asking the server at all, and the rebuild could only
        // stamp it as old as the vault. It reads the server, and what the server said is as new as
        // the clock.
        api = FakeApi().on("families/$FAMILY_ID/measurements", READINGS_JSON)
        val repo = signedIn(
            api.service(),
            vaultWith(
                VaultDatasets.EVENTS to "[]",
                VaultDatasets.MEASUREMENTS to READINGS_JSON,
                VaultDatasets.SLEEP_ENTRIES to "[]",
                VaultDatasets.SUPPLEMENTS to "[]",
            ),
        )
        OfflineState.markOffline(VAULT_SYNCED_AT)

        val before = System.currentTimeMillis()
        offMain { refreshWidget(contextWithApp(repo), repo, testSession()) }
        val after = System.currentTimeMillis()

        // EVERY read, not only the first: one left on `repo.api` is answered from the vault and
        // latches a headless process offline — and the medications read is also what a widget tap
        // trusts to have counted its dose (`refreshAfterWrite`).
        val unasked = listOf(
            "supplements", "events", "measurements", "measurements/summary", "nutrition-goal", "sleep-entries", "assessments",
        ).filterNot { "GET families/$FAMILY_ID/$it" in api.requests }
        assertTrue("the rebuild must ask the server, not the vault; it never asked for $unasked", unasked.isEmpty())
        val out = JSONObject(stored(repo)!!)
        val syncedAt = out.optLong("syncedAt")
        assertTrue("the server answered just now, got $syncedAt", syncedAt in before..after)
        assertEquals("and so did the readings", syncedAt, out.optLong("readingsSyncedAt"))
    }

    @Test
    fun aFastRefreshWhoseReadFailedKeepsTheLastGoodReadings() {
        // The foreground refresh runs whatever the network is doing. A readings read that FAILED
        // has nothing to patch in: writing its empty placeholder over the cache blanked the
        // widgets' readings, set hydration to 0 ml, and — with a fresh stamp — would have
        // vouched for that 0 ml on the wrist.
        api = FakeApi().on("families/$FAMILY_ID/measurements", "<html>Bad Gateway</html>", statusCode = 502)
        val repo = signedIn(api.service())
        val cached = cachedWithReadings()
        runBlocking { repo.tokens.setWidgetSnapshot(cached) }

        offMain { refreshMeasurements(contextWithApp(repo), repo, testSession()) }

        assertEquals("a failed read must leave the last good snapshot alone", cached, stored(repo))
    }

    @Test
    fun aFastRefreshAbandonedMidFlightPublishesNothing() {
        // The fast path's fetches swallow their own failure — the cancellation included — so a
        // refresh cancelled mid-flight (the foreground job re-keyed, CgmLiveService stopping) ran
        // on with whatever it had and pushed it to the widgets and the watch.
        // A vital's status comes from the measurement summary route, the one fetch the
        // fast path makes after the readings; it is the one that stalls.
        api = FakeApi().on("families/$FAMILY_ID/measurements", READINGS_JSON)
        val stalls = object : ApiService by api.service() {
            override suspend fun measurementsSummary(
                familyId: String, memberId: String?, metricType: String?, customMetric: String?,
                start: String?, end: String?, bands: String?, threshold_unit: String?, tz: String,
                histBins: Int, agpSlots: Int,
            ): List<SeriesSummaryOut> = awaitCancellation()
        }
        val repo = signedIn(stalls)
        val cached = cachedWithReadings()
        runBlocking { repo.tokens.setWidgetSnapshot(cached) }
        val ctx = contextWithApp(repo)

        offMain { withTimeoutOrNull(300) { refreshMeasurements(ctx, repo, testSession()) } }

        assertTrue(
            "a cancelled fast refresh must not publish to the widgets or the watch",
            ShadowLog.getLogsForTag(WEAR_LOG_TAG).none { it.msg.startsWith("fast refresh") },
        )
        assertEquals("the last good snapshot stays in place", cached, stored(repo))
    }

    @Test
    fun aBroadcastGlucoseRestampsTheLatestReading() {
        // The broadcast path patches the head glucose row locally, with no network — so it is the
        // one place that knows the new reading's time, and the wrist's deadline must move with it.
        api = FakeApi()
        val repo = signedIn(api.service())
        runBlocking { repo.tokens.setWidgetSnapshot(cachedWithReadings()) }
        val at = Instant.parse("2026-09-23T12:05:00Z")

        offMain { applyGlucoseReading(contextWithApp(repo), repo, mgdl = 110.0, at = at) }

        val out = JSONObject(stored(repo)!!)
        assertEquals(at.toEpochMilli(), out.optLong("latestReadingAt"))
        assertEquals("blood_glucose", out.optString("latestReadingMetric"))
    }

    // --- review --------------------------------------------------------------

    @Test
    fun aRebuildReadsTheReadingsOnce() {
        // A widget tap's rebuild runs on the unlock's four-second budget, and it fetched the same
        // 400-point readings twice — once for the reading slices, once more for readiness.
        api = FakeApi().on("families/$FAMILY_ID/measurements", READINGS_JSON)
        val repo = signedIn(api.service())

        offMain { refreshWidget(contextWithApp(repo), repo, testSession()) }

        assertEquals(1, api.requests.count { it == "GET families/$FAMILY_ID/measurements" })
    }

    @Test
    fun aRebuildRecordsEachDosesProgress() {
        // What lets a tap the rebuild could not confirm be counted in locally without guessing:
        // one of two doses taken is not "taken".
        api = FakeApi()
            .on("families/$FAMILY_ID/measurements", READINGS_JSON)
            .on("families/$FAMILY_ID/supplements", SUPPLEMENTS_JSON)
        val repo = signedIn(api.service())

        offMain { refreshWidget(contextWithApp(repo), repo, testSession()) }

        val med = WidgetSnapshot.parse(stored(repo)).meds.single()
        assertEquals(1, med.dosesToday)
        assertEquals(2, med.perDay)
        assertFalse(med.taken)
    }

    @Test
    fun preparedStringsUseTheCapturedOwnerContextWithoutChangingTheVisibleAccount() {
        val frozen = Instant.parse("2026-06-22T12:00:00Z").toEpochMilli()
        api = FakeApi()
            .on("families/$FAMILY_ID/events", """[
                {"id":"e1","member_id":"mem-1","title":"Follow-up","event_type":"appointment","status":"scheduled","scheduled_for":"2026-06-23","scheduled_time":"08:05"},
                {"id":"e2","member_id":"mem-1","title":"No clock","event_type":"appointment","status":"scheduled","scheduled_for":"2026-06-24"},
                {"id":"e3","member_id":"mem-1","title":"Invalid clock","event_type":"appointment","status":"scheduled","scheduled_for":"2026-06-25","scheduled_time":"bad"}
            ]""")
            .on("families/$FAMILY_ID/measurements", """[{"id":"reading-1","member_id":"mem-1","metric_type":"weight","value":70,"unit":"kg","measured_at":"2026-06-22T23:30:00Z","source":"manual"}]""")
        val repo = signedIn(api.service())
        com.dossiermd.ui.DateFormatPrefs.apply(com.dossiermd.ui.AccountFormatPreferences(country = "GB", timezone = "UTC"))
        val visible = com.dossiermd.ui.DateFormatPrefs.context
        val session = testSession().let { it.copy(me = it.me.copy(country = "US", timezone = "Asia/Kathmandu")) }
        offMain { refreshWidget(contextWithApp(repo), repo, session, nowMs = frozen) }
        val snap = WidgetSnapshot.parse(stored(repo))
        assertEquals("8:05 AM", snap.events.first().time)
        assertTrue(snap.events.first().sub.contains("06/23/2026 · 8:05 AM"))
        assertEquals("", snap.events[1].time)
        assertEquals("Time unavailable", snap.events[2].time)
        assertTrue(snap.measurements.single().sub.endsWith("06/23/2026"))
        assertEquals("Asia/Kathmandu", snap.zone)
        assertEquals(visible, com.dossiermd.ui.DateFormatPrefs.context)
        assertTrue(widgetFreshness(snap, frozen, java.time.ZoneId.of(snap.zone)).day)
        assertEquals(com.dossiermd.widget.WidgetMode.LOCKED,
            com.dossiermd.widget.widgetMode(lockArmed = true, hasSession = false, onKeyguard = true, lockScreenDetail = true))
        com.dossiermd.ui.DateFormatPrefs.clear()
    }

    @Test
    fun aRebuildRecordsTheZoneItsDayWasBuiltIn() {
        // A later push may come from a process whose account zone was never primed; the snapshot
        // has to say which midnight ends the day it describes.
        api = FakeApi()
        val repo = signedIn(api.service())

        val visible = com.dossiermd.ui.DateFormatPrefs.context
        val session = testSession().let { it.copy(me = it.me.copy(country = "GB", timezone = "Asia/Kathmandu")) }
        offMain { refreshWidget(contextWithApp(repo), repo, session) }

        assertEquals("Asia/Kathmandu", WidgetSnapshot.parse(stored(repo)).zone)
        assertEquals(visible, com.dossiermd.ui.DateFormatPrefs.context)
    }

    @Test
    fun aFastRefreshOverAnExpiredDayRebuildsTheDaysFigures() {
        // A widget whose day has passed now says "Not synced today" rather than presenting
        // yesterday's doses as today's, and the next refresh — opening the app among them — has to
        // put that right. The fast path only patches readings in, so here it rebuilds instead.
        api = FakeApi().on("families/$FAMILY_ID/measurements", READINGS_JSON)
        val repo = signedIn(api.service())
        val twoDaysAgo = System.currentTimeMillis() - 2 * 86_400_000L
        runBlocking {
            repo.tokens.setWidgetSnapshot(
                WidgetSnapshot.parse(cachedWithReadings()).copy(syncedAt = twoDaysAgo).toJson(),
            )
        }

        val before = System.currentTimeMillis()
        offMain { refreshMeasurements(contextWithApp(repo), repo, testSession()) }

        val syncedAt = WidgetSnapshot.parse(stored(repo)).syncedAt
        assertTrue("the day's figures must be rebuilt, not re-dated, got $syncedAt", syncedAt >= before)
    }

    @Test
    fun anOfflineAppOpenKeepsTheFresherBroadcastGlucose() {
        // The app opened offline past midnight, so the cached day has expired and the foreground
        // refresh rebuilds rather than patches. Answered from the vault, that rebuild replaced the
        // glucose the CGM broadcast patched in a minute ago with the vault's older readings — on
        // every app open until the network returned, because a vault synced yesterday can never
        // re-stamp today. A rebuild that cannot reach the server has nothing to publish.
        api = FakeApi()
            .on("families/$FAMILY_ID/measurements", BAD_GATEWAY, statusCode = 502)
            .on("families/$FAMILY_ID/events", BAD_GATEWAY, statusCode = 502)
            .on("families/$FAMILY_ID/supplements", BAD_GATEWAY, statusCode = 502)
        val repo = signedIn(
            api.service(),
            vaultWith(
                VaultDatasets.MEASUREMENTS to READINGS_JSON,
                VaultDatasets.EVENTS to "[]",
                VaultDatasets.SUPPLEMENTS to "[]",
            ),
        )
        val now = System.currentTimeMillis()
        val cached = WidgetSnapshot.parse(cachedWithReadings()).copy(
            syncedAt = now - 2 * 86_400_000L,
            latestReadingAt = now - 60_000L,
            latestReadingMetric = "blood_glucose",
        ).toJson()
        runBlocking { repo.tokens.setWidgetSnapshot(cached) }
        OfflineState.markOffline(now - 5 * 3_600_000L)

        offMain { refreshMeasurements(contextWithApp(repo), repo, testSession()) }

        assertEquals("readings older than the cache's must not replace them", cached, stored(repo))
    }

    // --- headless reads -------------------------------------------

    @Test
    fun aHeadlessFastRefreshNeverMarksTheAppOffline() {
        // CgmSyncWorker, HealthSyncWorker and CgmLiveService run this with no screen. Through
        // `repo.api` a 502 on the readings was answered from the vault AND marked the process
        // offline, and nothing headless ever clears that: every later `repo.api` call in the
        // process — the CGM broadcast flush, the next widget tap — was short-circuited on a network
        // that was fine.
        api = FakeApi().on("families/$FAMILY_ID/measurements", BAD_GATEWAY, statusCode = 502)
        val repo = signedIn(api.service(), vaultWith(VaultDatasets.MEASUREMENTS to READINGS_JSON))
        val cached = cachedWithReadings()
        runBlocking { repo.tokens.setWidgetSnapshot(cached) }

        offMain { refreshMeasurements(contextWithApp(repo), repo, testSession()) }

        assertFalse("a widget refresh must never mark the app offline", OfflineState.offline)
        assertEquals("a failed read must leave the last good snapshot alone", cached, stored(repo))
    }

    @Test
    fun aHeadlessRebuildNeverMarksTheAppOffline() {
        // The same latch on the full path: ReminderWorker's rebuild, and a widget tap's.
        api = FakeApi().on("families/$FAMILY_ID/events", BAD_GATEWAY, statusCode = 502)
        val repo = signedIn(api.service(), vaultWith(VaultDatasets.EVENTS to "[]"))
        val cached = cachedWithReadings()
        runBlocking { repo.tokens.setWidgetSnapshot(cached) }

        offMain { refreshWidget(contextWithApp(repo), repo, testSession()) }

        assertFalse("a widget rebuild must never mark the app offline", OfflineState.offline)
        assertEquals("a rebuild that could not read the day keeps the last good snapshot", cached, stored(repo))
    }

    @Test
    fun aHeadlessRebuildWhoseMedicationsReadFailedNeverMarksTheAppOffline() {
        // The read a widget tap's answer rests on. Through `repo.api`, a 502 here was answered with the
        // vault's doses from before the tap, published under a fresh stamp the tap then trusted — the
        // dose it had just logged still due on the tile, bound to log it again — and the process was
        // latched offline for every later widget write.
        api = FakeApi().on("families/$FAMILY_ID/supplements", BAD_GATEWAY, statusCode = 502)
        val repo = signedIn(api.service(), vaultWith(VaultDatasets.SUPPLEMENTS to SUPPLEMENTS_JSON))
        val cached = cachedWithReadings()
        runBlocking { repo.tokens.setWidgetSnapshot(cached) }

        offMain { refreshWidget(contextWithApp(repo), repo, testSession()) }

        assertFalse("a widget rebuild must never mark the app offline", OfflineState.offline)
        assertEquals("a rebuild that could not read the medications keeps the last good snapshot", cached, stored(repo))
    }

    @Test
    fun aFastRefreshWhoseDayCouldNotBeRebuiltStillPatchesTheReadings() {
        // Past midnight the fast path hands off to the full rebuild, and a rebuild that cannot read the
        // day publishes nothing. Returning with it dropped every CGM sync's fresh glucose, so the
        // readings froze beside the day's figures until the events endpoint recovered. The readings
        // are still patched in under their own stamps; the day's figures keep theirs, and so go on
        // saying "Not synced today".
        api = FakeApi()
            .on("families/$FAMILY_ID/measurements", READINGS_JSON)
            .on("families/$FAMILY_ID/events", BAD_GATEWAY, statusCode = 502)
        val repo = signedIn(api.service())
        val twoDaysAgo = System.currentTimeMillis() - 2 * 86_400_000L
        runBlocking {
            repo.tokens.setWidgetSnapshot(
                WidgetSnapshot.parse(cachedWithReadings()).copy(syncedAt = twoDaysAgo).toJson(),
            )
        }

        val before = System.currentTimeMillis()
        offMain { refreshMeasurements(contextWithApp(repo), repo, testSession()) }

        val out = WidgetSnapshot.parse(stored(repo))
        assertEquals("the day could not be read, so its figures are not re-dated", twoDaysAgo, out.syncedAt)
        assertEquals("the readings could, so they are patched in", 2, out.measurementsTotal)
        assertTrue("under their own stamp, got ${out.readingsSyncedAt}", out.readingsSyncedAt >= before)
        assertEquals(Instant.parse(GLUCOSE_AT).toEpochMilli(), out.latestReadingAt)
    }

    @Test
    fun aRebuildThatCouldNotReadTheMedicationsKeepsTheLastGoodSnapshot() {
        // The day's figures carry one stamp, so they stand or fall together. A failed medication read
        // published an empty checklist under a fresh stamp — "nothing due today", vouched for.
        api = FakeApi().on("families/$FAMILY_ID/supplements", BAD_GATEWAY, statusCode = 502)
        val repo = signedIn(api.service())
        val cached = WidgetSnapshot.parse(cachedWithReadings()).copy(
            doses = DosesSnap(taken = 0, target = 1),
            meds = listOf(MedSnap("s-1", "08:00", "Metformin", taken = false, dosesToday = 0, perDay = 1)),
        ).toJson()
        runBlocking { repo.tokens.setWidgetSnapshot(cached) }

        offMain { refreshWidget(contextWithApp(repo), repo, testSession()) }

        assertEquals("the last good snapshot stands", cached, stored(repo))
    }

    /** With the family's keys not on hand the server answers every health read 428. */
    @Test
    fun aRebuildWithoutTheFamilyKeysKeepsTheLastGoodSnapshot() {
        val locked = """{"detail":{"code":"vault_locked","family_id":"$FAMILY_ID"}}"""
        api = FakeApi().on("families/$FAMILY_ID/supplements", locked, statusCode = 428)
            .on("families/$FAMILY_ID/measurements", locked, statusCode = 428)
            .on("families/$FAMILY_ID/measurements/summary", locked, statusCode = 428)
        val repo = signedIn(api.service())
        val cached = cachedWithReadings()
        runBlocking { repo.tokens.setWidgetSnapshot(cached) }
        val ctx = contextWithApp(repo)

        offMain { refreshWidget(ctx, repo, testSession()) }
        offMain { refreshMeasurements(ctx, repo, testSession()) }

        assertEquals("the last good snapshot stands", cached, stored(repo))
    }

    @Test
    fun aRebuildWhoseReadingsReadFailedKeepsTheCachedReadings() {
        // The rebuild's heaviest read is the one a slow link times out. Its placeholder — no readings,
        // 0 ml of water — was written over the cached readings, blanking the reading widgets until
        // the next refresh. The day's figures were read, so they are rebuilt; the readings stand.
        api = FakeApi().on("families/$FAMILY_ID/measurements", BAD_GATEWAY, statusCode = 502)
        val repo = signedIn(api.service())
        val readingsAt = System.currentTimeMillis() - 3_600_000L
        val cached = WidgetSnapshot.parse(
            WidgetSnapshot.parse(cachedWithReadings()).copy(
                readingsSyncedAt = readingsAt,
                latestReadingAt = readingsAt - 60_000L,
                latestReadingMetric = "blood_glucose",
            ).toJson(),
        )
        runBlocking { repo.tokens.setWidgetSnapshot(cached.toJson()) }

        val before = System.currentTimeMillis()
        offMain { refreshWidget(contextWithApp(repo), repo, testSession()) }

        val out = WidgetSnapshot.parse(stored(repo))
        assertTrue("the day's figures were read, so they are rebuilt", out.syncedAt >= before)
        assertEquals("the readings were not, so the cached ones stand", cached.measurements, out.measurements)
        assertEquals(cached.vitals, out.vitals)
        assertEquals(cached.water, out.water)
        assertEquals("and so do their stamps", readingsAt, out.readingsSyncedAt)
        assertEquals(cached.latestReadingAt, out.latestReadingAt)
    }

    @Test
    fun aRebuildWhoseReadingsReadFailedKeepsTodaysReadiness() {
        // Readiness is scored from the readings, so a rebuild whose readings read failed scored it
        // from nothing and published "Not enough signal yet." as today's answer under a fresh stamp.
        // Today's cached score stands, as the readings do; yesterday's is no answer for today. Twin:
        // iOS testARebuildWhoseReadingsReadFailedKeepsTodaysReadiness.
        api = FakeApi().on("families/$FAMILY_ID/measurements", BAD_GATEWAY, statusCode = 502)
        val repo = signedIn(api.service())
        val primed = ReadinessSnap(78, "good", "Primed")
        val today = WidgetSnapshot.parse(cachedWithReadings()).copy(readiness = primed)
        runBlocking { repo.tokens.setWidgetSnapshot(today.toJson()) }

        offMain { refreshWidget(contextWithApp(repo), repo, testSession()) }

        assertEquals("today's score stands", primed, WidgetSnapshot.parse(stored(repo)).readiness)

        val yesterday = today.copy(syncedAt = System.currentTimeMillis() - 2 * 86_400_000L)
        runBlocking { repo.tokens.setWidgetSnapshot(yesterday.toJson()) }

        offMain { refreshWidget(contextWithApp(repo), repo, testSession()) }

        assertNotEquals("an earlier day's score is recomputed", primed, WidgetSnapshot.parse(stored(repo)).readiness)
    }

    @Test
    fun aNewerSnapshotIsNeverOverwrittenByAnOlderRebuild() {
        // Two rebuilds overlap — the ReminderWorker's and a widget tap's, or the app coming to the
        // foreground. The one that began first read the day first, and publishing last it put that
        // older read over the newer one, a tap's dose included.
        api = FakeApi().on("families/$FAMILY_ID/measurements", READINGS_JSON)
        val readingTheDay = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val server = object : ApiService by api.service() {
            override suspend fun events(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
                viewerTz: String?,
                includeOff: Boolean?,
            ): List<EventOut> {
                readingTheDay.complete(Unit)
                release.await()
                return emptyList()
            }
        }
        val repo = signedIn(server)
        runBlocking { repo.tokens.setWidgetSnapshot(cachedWithReadings()) }
        val ctx = contextWithApp(repo)
        val older = CoroutineScope(Dispatchers.Default).async { refreshWidget(ctx, repo, testSession()) }
        var published: Boolean? = null
        var newer = ""
        try {
            offMain { readingTheDay.await() }
            Thread.sleep(5)
            newer = WidgetSnapshot.parse(cachedWithReadings()).copy(eventsTotal = 7).toJson()
            runBlocking { repo.tokens.setWidgetSnapshot(newer) }
            release.complete(Unit)
            offMain { published = older.await() }
        } finally {
            older.cancel()
        }

        assertEquals("the older rebuild says it published nothing", false, published)
        assertEquals("the newer snapshot stands", newer, stored(repo))
    }

    @Test
    fun aSnapshotStampedInTheFutureIsNotANewerOne() {
        // A stamp later than now can only come from a clock that ran ahead and was set back. Read as
        // "a newer publisher", it froze every rebuild and every fast refresh until real time passed it.
        api = FakeApi().on("families/$FAMILY_ID/measurements", READINGS_JSON)
        val repo = signedIn(api.service())
        val ahead = System.currentTimeMillis() + 3_600_000L
        runBlocking {
            repo.tokens.setWidgetSnapshot(WidgetSnapshot.parse(cachedWithReadings()).copy(syncedAt = ahead).toJson())
        }
        val ctx = contextWithApp(repo)
        var published: Boolean? = null
        offMain { published = refreshWidget(ctx, repo, testSession()) }
        assertEquals("a rebuild publishes over a stamp from the future", true, published)
        assertTrue("under its own stamp", WidgetSnapshot.parse(stored(repo)).syncedAt < ahead)

        runBlocking {
            repo.tokens.setWidgetSnapshot(
                WidgetSnapshot.parse(cachedWithReadings()).copy(readingsSyncedAt = ahead).toJson(),
            )
        }
        offMain { refreshMeasurements(ctx, repo, testSession()) }
        val out = WidgetSnapshot.parse(stored(repo))
        assertTrue("the fast refresh patches over it, got ${out.readingsSyncedAt}", out.readingsSyncedAt < ahead)
        assertEquals(2, out.measurementsTotal)
    }

    @Test
    fun aFastRefreshNeverRollsBackADayPublishedDuringItsRead() {
        // The fast path patches the readings into the snapshot it read on entry, and writes it after
        // the 400-point read — the slow one. A full rebuild that published meanwhile was rolled back:
        // yesterday's agenda and doses written back over today's.
        api = FakeApi().on("families/$FAMILY_ID/measurements", READINGS_JSON)
        val base = api.service()
        val reading = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val server = object : ApiService by base {
            override suspend fun measurements(
                familyId: String,
                memberId: String?,
                metricType: String?,
                start: String?,
                end: String?,
                limit: Int?,
                offset: Int?,
                maxPoints: Int?,
                customMetric: String?, tz: String,
            ): List<MeasurementOut> {
                reading.complete(Unit)
                release.await()
                return base.measurements(familyId, memberId, metricType, start, end, limit, offset, maxPoints, customMetric, tz)
            }
        }
        val repo = signedIn(server)
        runBlocking { repo.tokens.setWidgetSnapshot(cachedWithReadings()) }
        val ctx = contextWithApp(repo)
        val before = System.currentTimeMillis()
        val fast = CoroutineScope(Dispatchers.Default).launch { refreshMeasurements(ctx, repo, testSession()) }
        var day = WidgetSnapshot()
        try {
            offMain { reading.await() }
            Thread.sleep(5)
            day = WidgetSnapshot.parse(cachedWithReadings()).copy(
                eventsTotal = 7,
                agenda = listOf(WidgetItem("Dr. Rowe", "appointment", time = "09:00")),
            )
            runBlocking { repo.tokens.setWidgetSnapshot(day.toJson()) }
            release.complete(Unit)
            offMain { fast.join() }
        } finally {
            fast.cancel()
        }

        val out = WidgetSnapshot.parse(stored(repo))
        assertEquals("the day published during the read stands", day.syncedAt, out.syncedAt)
        assertEquals(7, out.eventsTotal)
        assertEquals(day.agenda, out.agenda)
        assertEquals("and the readings are patched into it", 2, out.measurementsTotal)
        assertTrue("under their own stamp, got ${out.readingsSyncedAt}", out.readingsSyncedAt >= before)
    }

    @Test
    fun aGlucoseOlderThanItsWindowIsNotHeadlineFresh() {
        // The Latest-readings widget draws its head figure with no time beside it, so a glucose from
        // hours ago stood there as the glucose now — through a whole outage with no local CGM feed.
        // The wrist's deadline decides it: a glucose stands 30 minutes, any other reading its day.
        val utc = ZoneOffset.UTC
        val now = Instant.parse("2026-09-23T12:00:00Z").toEpochMilli()
        val clock = { t: java.time.LocalTime -> "%02d:%02d".format(t.hour, t.minute) }
        val glucose = WidgetSnapshot(
            syncedAt = now - 60_000L,
            readingsSyncedAt = now - 60_000L,
            latestReadingAt = now - 31 * 60_000L,
            latestReadingMetric = "blood_glucose",
            zone = "UTC",
        )
        assertFalse("a glucose 31 minutes old is not the current glucose", widgetFreshness(glucose, now, utc).latestReading)
        assertTrue("the day's figures are still today's", widgetFreshness(glucose, now, utc).day)
        val weight = glucose.copy(
            latestReadingAt = Instant.parse("2026-09-23T07:00:00Z").toEpochMilli(),
            latestReadingMetric = "weight",
        )
        assertTrue("a weight from this morning is today's", widgetFreshness(weight, now, utc).latestReading)

        // The widgets must be asked to render again when the glucose goes stale, not at midnight.
        val recent = glucose.copy(latestReadingAt = now - 10 * 60_000L)
        assertEquals(recent.latestReadingAt + GLUCOSE_FRESH_MS, nextWidgetDeadline(recent, now, utc))

        // And again at the midnight that ends its day, when "at 11:29" would read as the new day's.
        val syncedDayGone = Instant.parse("2026-09-24T23:40:00Z").toEpochMilli()
        val late = recent.copy(latestReadingAt = syncedDayGone - 40 * 60_000L)
        assertEquals(Instant.parse("2026-09-25T00:00:00Z").toEpochMilli(), nextWidgetDeadline(late, syncedDayGone, utc))

        // The head figure then says when it was taken, and only the head figure that IS that reading.
        assertEquals("at 11:29", staleReadingNote(glucose, "blood_glucose", now, utc, clock))
        assertNull(staleReadingNote(recent, "blood_glucose", now, utc, clock))
        assertNull("another series is not the latest reading", staleReadingNote(glucose, "weight", now, utc, clock))
        val yesterdays = weight.copy(latestReadingAt = Instant.parse("2026-09-22T07:00:00Z").toEpochMilli())
        assertEquals("No recent reading", staleReadingNote(yesterdays, "weight", now, utc, clock))
    }

    private companion object {
        const val GLUCOSE_AT = "2026-09-23T11:50:00Z"

        /** A proxy's answer while the server restarts. */
        const val BAD_GATEWAY = "<html>Bad Gateway</html>"

        /** 22 Sep 2026 20:00 UTC — the last time the offline vault reached the server. */
        const val VAULT_SYNCED_AT = 1_790_107_200_000L

        /** Two series, glucose the more recent, so the head row is chosen by measured_at. */
        const val READINGS_JSON =
            """[{"id":"m-1","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L",""" +
                """"value":6.1,"canonical_value":6.1,"canonical_unit":"mmol/L","canonical_status":"ready","canonical_version":1,"measured_at":"$GLUCOSE_AT"},""" +
                """{"id":"m-2","member_id":"mem-1","metric_type":"weight","unit":"kg",""" +
                """"value":82.4,"canonical_value":82.4,"canonical_unit":"kg","canonical_status":"ready","canonical_version":1,"measured_at":"2026-09-22T07:00:00Z"}]"""

        /** One twice-daily regimen, one dose of it taken. */
        const val SUPPLEMENTS_JSON =
            """[{"id":"s-1","member_id":"mem-1","name":"Amoxicillin","active":true,"frequency":"twice_daily",""" +
                """"doses_today":1,"target_per_day":2,"reminder_times":["08:00","20:00"]}]"""
    }
}

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class WidgetNamedDisplayPrivacyTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val appContext: android.app.Application
        get() = ApplicationProvider.getApplicationContext()

    @Before
    fun setup() {
        ShadowLog.reset()
        OfflineState.markOnline()
    }

    @After
    fun teardown() {
        if (this::api.isInitialized) api.stop()
        runBlocking {
            TokenStore(appContext).clear()
            TokenStore(appContext).clearWidgetSnapshot()
        }
        OfflineState.markOnline()
        com.dossiermd.ui.DateFormatPrefs.clear()
    }

    private fun signedIn(service: ApiService): DossierMDRepository {
        val repo = DossierMDRepository(service, TokenStore(appContext), HealthConnectManager(appContext))
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        return repo
    }

    private fun contextWithApp(repo: DossierMDRepository): Context {
        val app = realApp(repo)
        return object : ContextWrapper(appContext) {
            override fun getApplicationContext(): Context = app
        }
    }

    private fun stored(repo: DossierMDRepository): String? = runBlocking {
        kotlinx.coroutines.withTimeout(10_000) { repo.tokens.widgetSnapshot() }
    }

    private fun offMain(boundMs: Long = 10_000, block: suspend () -> Unit) {
        val done = java.util.concurrent.CountDownLatch(1)
        val job = CoroutineScope(Dispatchers.Default).launch {
            try {
                block()
            } finally {
                done.countDown()
            }
        }
        val until = System.nanoTime() + boundMs * 1_000_000L
        while (done.count > 0L && System.nanoTime() < until) {
            ShadowLooper.idleMainLooper()
            Thread.sleep(10)
        }
        ShadowLooper.idleMainLooper()
        if (done.count > 0L) {
            job.cancel()
            throw AssertionError("the refresh was still running after $boundMs ms")
        }
    }

    /** An event that is "Keep private" — or linked to something that is — never puts its
     *  title on a widget row, the day plan or the watch's next-item complication.
     *  TWIN: iOS TwinLogicTests `testWidgetPrivateEventTitlesAreNeutral`. */
    @Test
    fun privateEventTitlesStayOffTheWidgetsAndTheWatch() {
        api = FakeApi()
        val base = "families/$FAMILY_ID"
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/usage", "{}")
            .on("$base/supplements", "[]")
            .on("$base/events", """[
                {"id":"e1","member_id":"mem-1","record_id":"r1","event_type":"appointment","title":"SECRET PrEP follow-up","scheduled_for":"2026-09-07","scheduled_time":"15:00","status":"scheduled","effective_private":true},
                {"id":"e2","member_id":"mem-1","event_type":"appointment","title":"SECRET own marker","scheduled_for":"2026-09-07","scheduled_time":"16:00","status":"scheduled","exclude_from_processing":true},
                {"id":"e3","member_id":"mem-1","event_type":"appointment","title":"Dentist","scheduled_for":"2026-09-08","scheduled_time":"09:00","status":"scheduled"}]
            """)
        val repo = signedIn(api.service())
        val owner = testSession(format = com.dossiermd.ui.AccountFormatPreferences(timezone = "UTC"))
        val frozen = Instant.parse("2026-09-07T12:00:00Z").toEpochMilli()
        var published = false
        offMain { published = refreshWidget(contextWithApp(repo), repo, owner, nowMs = frozen) }
        assertTrue(published)
        val serialized = requireNotNull(stored(repo))
        val snap = WidgetSnapshot.parse(serialized)
        assertEquals(listOf("Reminder", "Reminder"), snap.agenda.map { it.title })
        assertEquals(listOf("Reminder", "Reminder", "Dentist"), snap.events.map { it.title })
        assertEquals("Reminder", snap.nextTitle)
        val wear = com.dossiermd.widget.buildWearPayload(snap, snap.nextTime, null, nextTitle = snap.nextTitle,
            nowMs = frozen, zone = java.time.ZoneOffset.UTC)
        assertTrue(wear.contains("\"nextTitle\":\"Reminder\""))
        assertFalse((serialized + wear).contains("SECRET"))
    }

    @Test
    fun namedSelfViewDoesNotContaminateRealRefreshOrNotificationDelivery() {
        api = FakeApi()
        val base = "families/$FAMILY_ID"
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/usage", "{}")
            .on("$base/events", """[{"id":"e1","member_id":"mem-1","supplement_id":"m1","event_type":"supplement","title":"Medication reminder","scheduled_for":"2026-09-07","status":"scheduled"}]""")
            .on("$base/supplements", """[
                {"id":"m1","member_id":"mem-1","kind":"medication","name":"Zinnia private name","dose":7.5,"dose_unit":"mg","notes":"Zinnia private reason","frequency":"daily","active":true,"exclude_from_processing":true},
                {"id":"s1","member_id":"mem-1","kind":"supplement","name":"SECRET-SUPPLEMENT","dose":7.5,"dose_unit":"mg","notes":"Zinnia private reason","frequency":"daily","active":true,"exclude_from_processing":true},
                {"id":"p1","member_id":"mem-1","name":"Public control","frequency":"daily","active":true}]
            """)
        val repo = signedIn(api.service())
        val owner = testSession()
        compose.renderScreen { RemindersScreen(repo, owner, todayDate = java.time.LocalDate.of(2026, 9, 7)) }
        // The Reminders list names the regimen itself (the "Take ..." title belongs to event rows).
        compose.awaitText("Zinnia private name")
        val frozen = Instant.parse("2026-09-07T12:00:00Z").toEpochMilli()
        var published = false
        offMain { published = refreshWidget(contextWithApp(repo), repo, owner, nowMs = frozen) }
        assertTrue(published)
        val serialized = requireNotNull(stored(repo))
        val snap = WidgetSnapshot.parse(serialized)
        assertEquals(setOf("Medication reminder", "Supplement reminder", "Public control"), snap.meds.map { it.name }.toSet())
        assertEquals(com.dossiermd.widget.WidgetMode.LOCKED,
            com.dossiermd.widget.widgetMode(true, true, true, true, lockDueAtMs = frozen - 1, nowMs = frozen))
        assertEquals(com.dossiermd.widget.WidgetMode.REDACTED,
            com.dossiermd.widget.widgetMode(false, true, true, false))
        val note = com.dossiermd.data.NotificationOut(id = "n1", member_id = "mem-1", supplement_id = "m1",
            event_type = "supplement", title = "Medication reminder", scheduled_for = "2026-09-07")
        val delivered = com.dossiermd.notify.notificationDeliveryText(note)
        assertEquals("Medication reminder", delivered.first)
        val tap = com.dossiermd.notify.reminderTapIntent(appContext, note)
        assertEquals("person/mem-1", tap.getStringExtra(MainActivity.EXTRA_NAV_ROUTE))
        val outward = serialized + delivered.toString() + tap.toUri(0)
        for (sentinel in listOf("Zinnia private name", "SECRET-SUPPLEMENT", "7.5", "Zinnia private reason")) {
            assertFalse(outward.contains(sentinel))
        }
        assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    }
}
