package com.dossiermd.ui

import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.isToggleable
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.offline.KnownOfflineApi
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.Session
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.ThemeMode
import java.time.LocalDate
import java.util.concurrent.CopyOnWriteArrayList
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper

/**
 * Today: the day for the selected person, each card its own read. The cardinal rule is
 * the read-state one — a card says "nothing" only from a read that succeeded — so every failure
 * test asserts the absence of the negative, not merely the presence of a retry.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TodayScreenTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private val tokens get() = repo.tokens
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.of(2026, 9, 7)
    private var previousZone: String? = null

    private val members = """[
      {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
      {"id":"mem-2","display_name":"Maya Ellison"}]"""
    private val soloMembers = """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]"""
    /** Maya's own regimen: while Maya is shown, no Lisinopril ring can be on screen. */
    private val mayaIron =
        """[{"id":"iron","member_id":"mem-2","kind":"supplement","active":true,"name":"Iron","dose":14,"dose_unit":"mg","frequency":"daily","target_per_day":1}]"""
    private val stepReadings = """[
      {"id":"st-1","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"2026-09-05T18:00:00Z","value":6200,"canonical_value":6200,"canonical_unit":"steps","canonical_status":"ready","canonical_version":1},
      {"id":"st-2","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"2026-09-06T18:00:00Z","value":6100,"canonical_value":6100,"canonical_unit":"steps","canonical_status":"ready","canonical_version":1},
      {"id":"st-3","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"2026-09-07T09:00:00Z","value":3904,"canonical_value":3904,"canonical_unit":"steps","canonical_status":"ready","canonical_version":1}]"""
    private fun stepTotals(metric: String, spanHours: Long): com.dossiermd.data.DailyTotalsSummaryOut? =
        when {
            metric != "steps" -> null
            spanHours <= 25 -> com.dossiermd.data.DailyTotalsSummaryOut(days_logged = 1, total = 3904.0, mean = 3904.0,
                min = 3904.0, max = 3904.0, first = 3904.0, last = 3904.0)
            else -> com.dossiermd.data.DailyTotalsSummaryOut(days_logged = 3, total = 16204.0, mean = 16204.0 / 3,
                min = 3904.0, max = 6200.0, first = 6200.0, last = 3904.0)
        }
    // Pinned verbatim: Home's wording for a saved copy that has not opened yet.
    private val stillOpening = "Your saved readings are still opening. Try again in a moment."
    private val opened = java.util.concurrent.CopyOnWriteArrayList<String>()
    /** "key route memberId" for every quick-log hand-off (the shell's pickCapture). */
    private val quickLogs = java.util.concurrent.CopyOnWriteArrayList<String>()

    @Before
    fun setUp() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = null
        PendingAdd.target = null
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", members)
            .on(
                "$base/supplements",
                """[
                  {"id":"met","member_id":"mem-1","kind":"medication","active":true,"name":"Metformin","dose":500,"dose_unit":"mg","frequency":"twice_daily","target_per_day":2,"started_on":"2026-08-01","timing":"with meals"},
                  {"id":"lis","member_id":"mem-1","kind":"medication","active":true,"name":"Lisinopril","dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning"}]""",
            )
            .on(
                "$base/supplement-intakes",
                """[{"id":"in-1","supplement_id":"met","member_id":"mem-1","taken_on":"2026-09-07","taken_at":"2026-09-07T08:12:00Z"}]""",
            )
            .on("$base/sleep-entries", """[{"id":"sl-1","member_id":"mem-1","night_of":"2026-09-07","duration_min":372}]""")
            .onQuery("$base/measurements", mapOf("metric_type" to "steps"), stepReadings)
            .onQuery(
                "$base/measurements", mapOf("metric_type" to "other"),
                """[
                  {"id":"w-1","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","measured_at":"2026-09-07T07:30:00Z","value":250,"canonical_status":"custom","canonical_version":1},
                  {"id":"w-2","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","measured_at":"2026-09-07T10:30:00Z","value":550,"canonical_status":"custom","canonical_version":1}]""",
            )
            .onQuery(
                "$base/measurements", mapOf("metric_type" to "blood_glucose"),
                """[{"id":"g-1","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L","measured_at":"2026-09-07T12:30:00Z","value":7.4,"canonical_value":7.4,"canonical_unit":"mmol/L","canonical_status":"ready","canonical_version":1}]""",
            )
            .onQuery(
                "$base/measurements", mapOf("metric_type" to "blood_pressure", "member_id" to "mem-1"),
                """[
                  {"id":"bp-1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-05T07:00:00Z","value":138,"value2":86,"canonical_value":138,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1,"canonical_value2":86},
                  {"id":"bp-2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-06T07:00:00Z","value":140,"value2":87,"canonical_value":140,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1,"canonical_value2":87},
                  {"id":"bp-3","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-07T07:00:00Z","value":142,"value2":88,"canonical_value":142,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1,"canonical_value2":88}]""",
            )
            .on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"water_target_ml":2000}""")
            .on("$base/cycle-preference", """{"member_id":"mem-1"}""")
            .on("$base/metric-ranges", """[{"id":"r-1","member_id":"mem-1","metric_type":"weight","favorite":true}]""")
            // The steps tile's figures are complete summaries — today's exact scope (3,904)
            // and the 14 account days (6,200 + 6,100 + 3,904 over three logged days) — and every other
            // scope carries the general reference the server would deliver (the BP card's "target 90–120").
            .onSummaryPolicies(
                FAMILY_ID,
                totals = ::stepTotals,
            ) { _, metric -> testGeneralRange(metric) }
            .on(
                "$base/events",
                """[
                  {"id":"e-1","member_id":"mem-1","event_type":"appointment","scheduled_for":"2026-09-08","scheduled_time":"10:00","status":"scheduled","title":"Nurse call · BP review"},
                  {"id":"e-2","member_id":"mem-1","event_type":"appointment","scheduled_for":"2026-09-12","scheduled_time":"10:30","status":"scheduled","title":"Cardiology follow-up"},
                  {"id":"e-3","member_id":"mem-2","event_type":"appointment","scheduled_for":"2026-09-09","status":"scheduled","title":"Maya's dentist"}]""",
            )
            .onMethod(
                "$base/supplements/lis/log", "POST",
                """{"id":"srv-lis","supplement_id":"lis","member_id":"mem-1","taken_on":"2026-09-07"}""",
            )
        repo = api.repository()
    }

    @After
    fun tearDown() {
        compose.mainClock.autoAdvance = true
        api.stop()
        compose.clearSessionStore(tokens)
        ActivePerson.memberId = null
        PendingAdd.target = null
        OfflineState.markOnline()
        DateFormatPrefs.timeZone = previousZone
    }

    /** A one-seat unit holding one person — the solo declutter (Capabilities.kt `soloMembers`). */
    private fun soloUsage() = UsageOut(members_used = 1, member_seats = 1)

    private fun render(
        session: Session = testSession(),
        theme: ThemeMode = ThemeMode.LIGHT,
        fontScale: Float = 1f,
        heightDp: Int = 1500,
        // Runs once the view model has settled: its restore signs out first, which wipes the
        // session store (Today's prefs among it) and marks the app online.
        prepare: () -> Unit = {},
    ) {
        val vm = compose.loggedInTestViewModel(repo, session)
        prepare()
        compose.renderScreen(theme = theme, fontScale = fontScale, heightDp = heightDp) {
            TodayScreen(
                vm, session, today,
                onOpen = { opened += it }, onQuickLog = { t, m -> quickLogs += "${t.key} ${t.route} $m" }, onLogReading = {},
                nowMillis = { 1_788_000_000_000L },
                captureInstant = { "2026-09-07T12:00:00Z" },
            )
        }
    }

    private fun ring(name: String) = compose.onNodeWithContentDescription("Log dose · $name")

    private fun awaitUndoBar() {
        compose.mainClock.advanceTimeUntil(timeoutMillis = 2_000) {
            compose.onAllNodesWithText("Undo", substring = false).fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun top(text: String) = compose.onNodeWithText(text).fetchSemanticsNode().boundsInRoot.top

    /** Every card of a populated day, settled — what the goldens capture. */
    private fun awaitTheDay() {
        // "target 90–120" is the BP card's band, delivered by the summary read of its own.
        listOf("Lisinopril", "3 of 3 outside your range", "Quick log", "3,904", "Nurse call", "Edit Today", "target 90–120").forEach(compose::awaitText)
        compose.awaitNoLoader()
    }

    @Test fun theDayRendersInOrderForTheSelectedPerson() {
        render()
        listOf("Due now", "Quick log", "The day so far", "Coming up", "Edit Today").forEach(compose::awaitText)
        val order = listOf("Due now", "Quick log", "The day so far", "Coming up", "Edit Today").map(::top)
        assertEquals("cards must follow the Today order", order.sorted(), order)
        compose.onNodeWithText("Lisinopril", substring = true).assertExists()
        // Coming up is the SELECTED person's: Maya's appointment is not Robert's day.
        assertEquals(0, compose.countOf("Maya's dentist"))
        // Needs the regimens AND the intakes read; the cards above can land first.
        compose.awaitText("1 of 3 taken")
    }

    /** The family-wide summary read answers with [urgent] (member to trigger); every other scope as before. */
    private fun answerUrgent(vararg urgent: Pair<String, com.dossiermd.data.MeasurementUrgencyOut>) =
        api.onMethodResponse("$base/measurements/summary", "GET") { request ->
            if (request.requestUrl!!.queryParameter("member_id") != null) summaryPolicyResponse(request, totals = ::stepTotals) { _, metric -> testGeneralRange(metric) }
            else okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(
                com.google.gson.Gson().toJson(urgent.filter { (_, u) -> urgentReadingMetric(u.trigger) == request.requestUrl!!.queryParameter("metric_type") }.map { (member, u) ->
                    com.dossiermd.data.SeriesSummaryOut(member_id = member, complete = true, urgency = u)
                }),
            )
        }
    private val veryHigh = com.dossiermd.data.MeasurementUrgencyOut(
        trigger = "bp_very_high", observed_at = "2026-08-29T08:00:00Z", value = 185.0, value2 = 115.0)
    private val veryLow = com.dossiermd.data.MeasurementUrgencyOut(
        trigger = "glucose_very_low", observed_at = "2026-08-29T09:00:00Z", value = 2.6)

    @Test fun anUrgentReadingOfAnyoneHereIsTheFirstThingOnTodayAndOpensTheirChart() {
        answerUrgent("mem-1" to veryHigh, "mem-2" to veryLow)
        render(theme = ThemeMode.LIGHT)
        val low = "Very low reading (below 3.0 mmol/L). If you feel unwell, get medical help."
        val high = "Very high reading (180/120 or above). If you feel unwell, get medical help."
        listOf(low, high, "latest 185/115 mmHg", "latest 2.6 mmol/L").forEach(compose::awaitText)
        awaitTheDay()
        assertTrue(top(low) < top(high))
        assertTrue(top(high) < top("Due now"))
        compose.capture("screen-today-urgent-readings")
        compose.onNodeWithContentDescription("See the chart for Maya Ellison").performClick()
        compose.onNodeWithContentDescription("See the chart for Robert Ellison").performClick()
        assertEquals(listOf("measurements/mem-2?metric=blood_glucose", "measurements/mem-1?metric=blood_pressure"), opened.toList())
    }

    @Test fun aReadingSavedWhileTodayIsOpenPromptsAtOnceAndANormalOneClearsIt() {
        answerUrgent()
        render()
        awaitTheDay()
        assertEquals(0, compose.countOf("Very high reading"))
        answerUrgent("mem-1" to veryHigh)
        compose.runOnIdle { MeasurementsRefresh.bump() }
        compose.awaitText("Very high reading")
        answerUrgent()
        compose.runOnIdle { MeasurementsRefresh.bump() }
        compose.waitUntil(10_000) { compose.countOf("Very high reading") == 0 }
    }

    @Test fun aFailedRecheckKeepsThePromptItCouldNotReplace() {
        answerUrgent("mem-1" to veryHigh)
        render()
        compose.awaitText("Very high reading")
        api.onSummaryUnavailable(FAMILY_ID)
        compose.runOnIdle { MeasurementsRefresh.bump() }
        compose.awaitText(URGENT_CHECK_FAILED)
        assertEquals(1, compose.countOf("Very high reading"))
    }

    @Test fun aFailedUrgentCheckSaysSoAndTriesAgain() {
        api.onSummaryUnavailable(FAMILY_ID)
        render()
        compose.awaitText(URGENT_CHECK_FAILED)
        answerUrgent("mem-1" to veryHigh)
        compose.onNodeWithContentDescription("Retry. $URGENT_CHECK_FAILED").performClick()
        compose.awaitText("Very high reading")
        assertEquals(0, compose.countOf(URGENT_CHECK_FAILED))
    }

    @Test fun tickingADoseWritesOnceAfterTheUndoWindow() {
        render()
        compose.awaitText("Lisinopril")
        val intakeReads = api.requests.count { it == "GET $base/supplement-intakes" }
        compose.mainClock.autoAdvance = false
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()
        compose.onNodeWithText("Lisinopril marked taken", substring = true).assertExists()
        assertEquals("a tick must not write inside the undo window", 0, api.requests.count { it.startsWith("POST ") })
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        compose.waitUntil(10_000) { api.requests.count { it.startsWith("POST ") && it.endsWith("/log") } == 1 }
        // The settle re-reads today's intakes once — the read is keyed on it. The write resumes on
        // the ViewModel's Main dispatcher, which only runs when the looper is pumped; the settle is a
        // state write, and only a composition pass (waitForIdle) runs the re-read it keys.
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            compose.waitForIdle()
            api.requests.count { it == "GET $base/supplement-intakes" } == intakeReads + 1
        }
        compose.waitForIdle()
        assertEquals(1, api.requests.count { it == "POST $base/supplements/lis/log" })
        assertEquals(intakeReads + 1, api.requests.count { it == "GET $base/supplement-intakes" })
    }

    @Test fun undoWritesNothing() {
        render()
        compose.awaitText("Lisinopril")
        compose.mainClock.autoAdvance = false
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()
        compose.onNodeWithText("Undo", substring = false).performClick()
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        compose.waitForIdle()
        assertTrue("an undone dose leaves no write: ${api.requests}", api.requests.none { it.startsWith("POST ") })
    }

    @Test fun aFailedDoseReadNeverSaysNothingIsDue() {
        api.on("$base/supplements", "boom", statusCode = 500)
        render()
        compose.awaitText("Today's doses couldn't be loaded.")
        compose.onNodeWithText("Nothing due today").assertDoesNotExist()
        // The card stays, carrying its failure line with a retry, rather than hiding itself.
        compose.onNodeWithText("Due now").assertExists()
        compose.onNodeWithText("Try again").assertExists()
    }

    @Test fun aHiddenCardIsGoneAndAPinnedEmptyOneShowsItsEmptyCopy() {
        api.on("$base/supplements", "[]")
        render(prepare = {
            runBlocking {
                tokens.setTodayPrefsRaw("user-1", TodayPrefs(hidden = setOf("coming_up"), pinned = setOf("due_now")).encode())
            }
        })
        compose.awaitText("Nothing due today")
        compose.awaitText("The day so far")
        compose.onNodeWithText("Coming up").assertDoesNotExist()
        assertEquals(0, compose.countOf("Nurse call"))
    }

    @Test fun aViewerGetsNoQuickLogAndCannotTickDoses() {
        render(session = testSession(role = "viewer"))
        compose.awaitText("Due now")
        compose.awaitText("Lisinopril")
        compose.awaitText("The day so far")
        compose.onNodeWithText("Quick log").assertDoesNotExist()
        ring("Lisinopril").assertIsNotEnabled()
    }

    private val todaysFood =
        """[{"id":"f-1","member_id":"mem-1","logged_on":"2026-09-07","meal":"breakfast","name":"Porridge","nutrients":{"calories":420}}]"""
    // As the server sends it: `WorkoutSessionOut.exercises` is a default_factory list, always
    // serialised (openapi.json has no exclusion). Gson skips Kotlin defaults, so a fixture without
    // it hands `sessionMinutes` a null list the real API never sends.
    private val todaysWorkout =
        """[{"id":"wo-1","member_id":"mem-1","performed_on":"2026-09-07","activity_type":"strength_training","status":"completed","duration_min":30,"exercises":[]}]"""

    /**
     * The app's own offline rule for the three network-only day reads: in the app `repo.api` is
     * `KnownOfflineApi`-wrapped and fails them at once while known-offline, and the vault answers
     * the vaulted ones (measurements, sleep) — which the fake server stands in for here. Online the
     * wrapper passes everything through, so the same wiring renders the tiles.
     */
    private fun routeNetworkOnlyDayReadsThroughKnownOffline() {
        val raw = repo.api
        val known = KnownOfflineApi.wrap(raw)
        repo.rebindApi(object : ApiService by raw {
            override suspend fun foodEntries(familyId: String, memberId: String?, start: String?, end: String?, limit: Int, cursor: String?) =
                known.foodEntries(familyId, memberId, start, end, limit, cursor)
            override suspend fun nutritionGoal(familyId: String, memberId: String) = known.nutritionGoal(familyId, memberId)
            override suspend fun workoutSessions(familyId: String, memberId: String, start: String?, end: String?, limit: Int, cursor: String?) =
                known.workoutSessions(familyId, memberId, start, end, limit, cursor)
        })
    }

    /** Positive control for the offline test below: the same data and wiring, online, draws both tiles. */
    @Test fun foodAndExerciseTilesRenderOnline() {
        api.on("$base/food-entries", todaysFood).on("$base/workout-sessions", todaysWorkout)
        routeNetworkOnlyDayReadsThroughKnownOffline()
        render()
        compose.awaitText("Food")
        compose.awaitText("30 min")
    }

    @Test fun offlineOmitsNetworkOnlyFiguresWithoutClaimingZero() {
        api.on("$base/food-entries", todaysFood).on("$base/workout-sessions", todaysWorkout)
        routeNetworkOnlyDayReadsThroughKnownOffline()
        render(prepare = { OfflineState.markOffline(null) })
        compose.awaitText("Some figures need a connection")
        compose.awaitText("3,904")
        // There IS food and a workout today (the online control draws them); offline neither tile
        // is drawn — not as its figure, not as a zero.
        assertEquals(0, compose.countOf("Food"))
        assertEquals(0, compose.countOf("30 min"))
        assertEquals(0, compose.countOf("0 min"))
        compose.onNodeWithText("Some figures couldn't be loaded.").assertDoesNotExist()
        // A read only the server can answer is never said to be "still opening" on the device.
        assertEquals(0, compose.countOf(stillOpening))
        compose.onNodeWithText("Log a reading anyway").assertExists()
    }

    /** Only saved-copy day reads (sleep, steps, glucose): Nutrition and Exercise are hidden, so nothing
     *  on the day card is a read only the server can answer. */
    private fun savedCopyOnlySession() =
        testSession().let { it.copy(me = it.me.copy(hidden_features = listOf("nutrition", "exercise"))) }

    /** Offline, a saved copy that has not opened by the read's deadline (a vault decrypt still running)
     *  is "still opening" — it needs no connection, so saying it does would be false. */
    @Test fun offlineASavedCopyStillOpeningIsNotCalledANeedForAConnection() {
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun sleepEntries(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
            ): List<SleepEntryOut> = awaitCancellation()
        })
        render(session = savedCopyOnlySession(), prepare = { OfflineState.markOffline(null) })
        compose.awaitText("3,904")
        // The read's own deadline (load → boundedRead) runs on the composition's test clock.
        compose.mainClock.advanceTimeBy(OfflinePolicy.READ_DEADLINE_MS + 1_000)
        compose.awaitText(stillOpening)
        assertEquals(0, compose.countOf("Some figures need a connection"))
        assertEquals(0, compose.countOf("Some figures couldn't be loaded."))
    }

    /** A read that BEGAN on the network and timed out there needed the connection, even if the app has
     *  gone offline since: the same timeout is not the saved copy still opening. */
    @Test fun aReadThatTimedOutOnTheNetworkNeedsAConnectionNotStillOpening() {
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun sleepEntries(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
            ): List<SleepEntryOut> = awaitCancellation()
        })
        render(session = savedCopyOnlySession())
        compose.awaitText("3,904")
        OfflineState.markOffline(null)
        compose.mainClock.advanceTimeBy(OfflinePolicy.READ_DEADLINE_MS + 1_000)
        compose.awaitText("Some figures need a connection")
        assertEquals(0, compose.countOf(stillOpening))
    }

    /** Offline, a saved copy that ANSWERED with nothing for a tile is not still opening: that figure
     *  can only come from the server. The app's own wiring — a real vault behind the offline API —
     *  holding steps but no nights. */
    @Test fun offlineASavedCopyWithNothingSavedNeedsAConnection() {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        repo = api.repository(vault)
        render(session = savedCopyOnlySession(), prepare = {
            // After the view model's restore, which wipes the vault with the rest of the session.
            vault.setActiveScope("user-1", FAMILY_ID)
            vault.write("user-1", FAMILY_ID, VaultDatasets.MEASUREMENTS, stepReadings)
            OfflineState.markOffline(null)
        })
        // The steps tile is drawn from the saved copy, but its figures are complete
        // summaries, which this vault does not hold yet — so it says the summary is
        // unavailable and never shows a figure summed from the saved readings.
        compose.awaitText(SUMMARY_UNAVAILABLE)
        assertEquals(0, compose.countOf("3,904"))
        compose.awaitText("Some figures need a connection")
        assertEquals(0, compose.countOf(stillOpening))
        assertEquals(0, compose.countOf("Some figures couldn't be loaded."))
    }

    @Test fun offlineQueuedDoseNeverNamesAnotherPersonsPrivateRegimen() {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        repo = api.repository(vault)
        render(prepare = {
            vault.setActiveScope("user-1", FAMILY_ID)
            vault.write("user-1", FAMILY_ID, VaultDatasets.SUPPLEMENTS, """[
                {"id":"private","member_id":"mem-2","kind":"medication","active":true,"frequency":"daily","name":"Other private sentinel","exclude_from_processing":true},
                {"id":"public","member_id":"mem-2","kind":"medication","active":true,"frequency":"daily","name":"Public control"}]""")
            runBlocking {
                for (id in listOf("private", "public")) vault.queue("user-1").enqueue(
                    com.dossiermd.data.offline.OfflineQueue.PendingWrite(id, "supplement_intake", FAMILY_ID,
                        "supplements/$id/log", """{"taken_on":"2026-09-07","dose":"7.5 mg"}""", 1_788_000_000_000L))
            }
            OfflineState.markOffline(null)
        })
        compose.awaitText("Public control 7.5 mg taken")
        compose.onNodeWithText("Dose taken").assertExists()
        compose.onNodeWithText("Other private sentinel", substring = true).assertDoesNotExist()
        assertEquals(2, runBlocking { vault.queue("user-1").snapshot().size })
    }

    private fun rings(name: String) = compose.onAllNodesWithContentDescription("Log dose · $name").fetchSemanticsNodes().size

    /** Holds every dose write until [release] completes, so a dose stays on the wire exactly as long
     *  as the test needs — no timed server delay to race. */
    private fun holdDoseWrites(release: CompletableDeferred<Unit>, started: MutableList<String>) {
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt {
                started += supplementId
                release.await()
                return raw.logSupplement(familyId, supplementId, idempotencyKey, body)
            }
        })
    }

    @Test fun aDoseTickedThenSwitchedAwayAndBackIsNotLoggedTwice() {
        // Maya answers with her own regimen, so a Lisinopril ring on screen can only be Robert's.
        // (Answered with Robert's list, the check below once passed on MAYA's disabled ring.)
        api.onQuery("$base/supplements", mapOf("member_id" to "mem-2"), mayaIron)
        // Held until the ring has been checked: whichever phase the dose is in when Robert's rows come
        // back — still in its window, or committed and on the wire — the guard must hold.
        val release = CompletableDeferred<Unit>()
        val started = CopyOnWriteArrayList<String>()
        holdDoseWrites(release, started)
        render()
        compose.awaitText("Lisinopril")
        compose.settleFakeApi() // every read, the roster included
        compose.mainClock.autoAdvance = false
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()
        compose.onNodeWithText("Maya").performClick()
        // Pump frames — never the whole undo window — until Maya's own row has replaced Robert's.
        compose.waitUntil(5_000) { compose.mainClock.advanceTimeByFrame(); rings("Iron") == 1 }
        assertEquals(0, rings("Lisinopril"))
        compose.onNodeWithText("Robert").performClick()
        // A provisional completion opens the regimen instead of offering another log action.
        compose.waitUntil(5_000) {
            compose.mainClock.advanceTimeByFrame()
            compose.onAllNodesWithContentDescription("Open Lisinopril").fetchSemanticsNodes().isNotEmpty()
        }
        ring("Lisinopril").assertDoesNotExist()

        val intakeReads = api.requests.count { it == "GET $base/supplement-intakes" }
        api.on(
            "$base/supplement-intakes",
            """[{"id":"in-1","supplement_id":"met","member_id":"mem-1","taken_on":"2026-09-07","taken_at":"2026-09-07T08:12:00Z"},
                {"id":"in-2","supplement_id":"lis","member_id":"mem-1","taken_on":"2026-09-07","taken_at":"2026-09-07T12:00:00Z"}]""",
        )
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); "lis" in started }
        release.complete(Unit)
        // The settle reaches the remounted cards: today's intakes are read again and show it taken.
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            compose.waitForIdle()
            api.requests.count { it == "GET $base/supplement-intakes" } > intakeReads
        }
        compose.waitUntil(10_000) { rings("Lisinopril") == 0 }
        compose.waitForIdle()
        assertEquals(listOf("lis"), started.toList())
        assertEquals(1, api.requests.count { it == "POST $base/supplements/lis/log" })
    }

    @Test fun aPinnedChosenQuickLogWithNothingOnOfferSaysHowToChoose() {
        render(prepare = {
            runBlocking {
                tokens.setTodayPrefsRaw(
                    "user-1",
                    TodayPrefs(pinned = setOf("quick_log"), quickMode = QUICK_MODE_CHOSEN, quickChosen = listOf("reading:blood_glucose")).encode(),
                )
            }
        })
        compose.awaitText("Choose up to four in Edit Today")
        compose.onNodeWithText("Choose up to four in Edit Today").performScrollTo().performClick()
        compose.awaitText("Quick-log buttons")
    }

    /** Chosen readings that could not be read are not "nothing chosen": a failed favourites read says
     *  so, with a retry, rather than telling the person to choose. */
    @Test fun aPinnedChosenQuickLogWhoseFavouritesFailedSaysSoRatherThanHowToChoose() {
        api.on("$base/metric-ranges", "boom", statusCode = 500)
        render(prepare = {
            runBlocking {
                tokens.setTodayPrefsRaw(
                    "user-1",
                    TodayPrefs(pinned = setOf("quick_log"), quickMode = QUICK_MODE_CHOSEN, quickChosen = listOf("reading:weight")).encode(),
                )
            }
        })
        compose.awaitText("Your pinned metrics couldn't be loaded.")
        assertEquals(0, compose.countOf("Choose up to four in Edit Today"))
        // Its retry asks again: answered, Robert's pinned Weight is his one chosen tile.
        api.on("$base/metric-ranges", """[{"id":"r-1","member_id":"mem-1","metric_type":"weight","favorite":true}]""")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithContentDescription("Log Weight").fetchSemanticsNodes().isNotEmpty() }
        assertEquals(0, compose.countOf("Your pinned metrics couldn't be loaded."))
    }

    /**
     * The dose state spans people, so a dose's sentence carries whose dose it was. Robert's write fails
     * while Maya is shown: her card says nothing of it, her own settle does not clear it, and it is on
     * Robert's card when he is shown again.
     */
    @Test fun aDoseOutcomeStaysWithItsOwnPerson() {
        val failure = "0 doses saved; 1 couldn't be saved. Check the history before retrying."
        api.onQuery("$base/supplements", mapOf("member_id" to "mem-2"), mayaIron)
            // A definite refusal: a 5xx is a lost answer, HELD with Retry
            // (DoseLogState.RetainedDoses), not counted into the outcome sentence.
            .onMethod("$base/supplements/lis/log", "POST", """{"detail":"Rejected"}""", statusCode = 422)
            .onMethod(
                "$base/supplements/iron/log", "POST",
                """{"id":"srv-iron","supplement_id":"iron","member_id":"mem-2","taken_on":"2026-09-07"}""",
            )
        val intakeReads = { api.requests.count { it == "GET $base/supplement-intakes" } }
        /**
         * Pump the looper and frames only (the clock moves 16 ms at a time) until [done].
         *
         * Each turn also applies pending snapshot changes, as compose's own idle check does. The dose
         * settles on the ViewModel scope, outside the composition, so its state reaches the screen
         * only once something sends the apply notifications. In the app that is compose's global
         * snapshot pump, which runs on `AndroidUiDispatcher.Main` — a process-wide dispatcher that
         * an earlier test can leave wedged (it ends with a dispatch scheduled, Robolectric drops the
         * looper message between tests, and the dispatcher never schedules again). Relying on it made
         * this test fail only after certain classes had run in the same JVM.
         */
        fun pumpUntil(done: () -> Boolean) = compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            Snapshot.sendApplyNotifications()
            compose.mainClock.advanceTimeByFrame()
            done()
        }
        render()
        compose.awaitText("Lisinopril")
        compose.mainClock.autoAdvance = false
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()
        compose.onNodeWithText("Maya").performClick()
        // Maya's day is read (her header counts only once both her dose reads have answered).
        pumpUntil { rings("Iron") == 1 && compose.countOf("0 of 1 taken") == 1 }

        // Robert's window closes while Maya is shown, and his write fails.
        var reads = intakeReads()
        compose.mainClock.advanceTimeBy(6_000)
        pumpUntil { api.requests.count { it == "POST $base/supplements/lis/log" } == 1 && intakeReads() > reads }
        repeat(3) { compose.mainClock.advanceTimeByFrame() }
        assertEquals("Robert's failure is not Maya's", 0, compose.countOf(failure))

        // Maya's own dose settles, and synced: that must not clear Robert's sentence.
        reads = intakeReads()
        ring("Iron").performScrollTo().performClick()
        awaitUndoBar()
        compose.mainClock.advanceTimeBy(6_000)
        pumpUntil { api.requests.count { it == "POST $base/supplements/iron/log" } == 1 && intakeReads() > reads }
        repeat(3) { compose.mainClock.advanceTimeByFrame() }
        assertEquals(0, compose.countOf(failure))

        compose.mainClock.autoAdvance = true
        compose.onNodeWithText("Robert").performClick()
        compose.awaitText(failure)
    }

    @Test fun aFailedFavouritesReadNeverReleasesThisPersonsPinnedChoice() {
        api.on("$base/metric-ranges", "boom", statusCode = 500)
        render(prepare = {
            runBlocking {
                tokens.setTodayPrefsRaw(
                    "user-1",
                    TodayPrefs(quickMode = QUICK_MODE_CHOSEN, quickChosen = listOf("reading:weight", "food", "workout", "sleep")).encode(),
                )
            }
        })
        compose.awaitText("Your choice")
        compose.onNodeWithText("Edit Today").performScrollTo().performClick()
        // Weight is not offered only because the favourites read failed: it may well be Robert's
        // own pin, so it still holds one of his four places and "Reading" cannot take it.
        compose.onNode(hasText("Reading") and isToggleable()).performScrollTo().assertIsNotEnabled()
    }

    @Test fun anOnlineDayFailureShowsTheReadErrorWithRetry() {
        api.on("$base/food-entries", "boom", statusCode = 500)
        render()
        compose.awaitText("Some figures couldn't be loaded.")
        compose.awaitText("3,904")
        compose.onNodeWithText("Some figures need a connection").assertDoesNotExist()
        val retries = compose.onAllNodesWithText("Try again").fetchSemanticsNodes().size
        assertEquals("the day card's own retry", 1, retries)
    }

    @Test fun soloHasNoRail() {
        // Two people in the roster, so only the seat-derived solo rule keeps Maya off the rail.
        render(session = testSession(usage = soloUsage()))
        compose.awaitText("Lisinopril")
        compose.awaitText("3 of 3 outside your range") // the household read has the roster, so a rail could draw
        compose.onAllNodesWithContentDescription("Maya Ellison", substring = true).assertCountEquals(0)
        compose.onNodeWithText("Maya").assertDoesNotExist()
        compose.awaitText("What you log most")
    }

    @Test fun theRailDrawsTheHouseholdWhenNotSolo() {
        render()
        compose.awaitText("3 of 3 outside your range")
        compose.onAllNodesWithContentDescription("Maya Ellison", substring = true).assertCountEquals(1)
    }

    @Test fun switchingPersonDropsThePreviousPersonsDosesAtOnce() {
        render()
        compose.awaitText("Lisinopril")
        // Maya's regimen answers slowly: until it lands, nothing of Robert's may stand in for it.
        api.on("$base/supplements", mayaIron, bodyDelayMs = 8_000)
        compose.onNodeWithText("Maya").performClick()
        compose.waitUntil(5_000) { compose.countOf("Lisinopril") == 0 && compose.countOf("Metformin") == 0 }
        compose.onAllNodes(hasContentDescription("Log dose", substring = true) and isEnabled()).assertCountEquals(0)
        assertEquals("Maya's read has not landed yet", 0, compose.countOf("Iron"))
        compose.awaitText("Iron 14 mg")
        ring("Iron").assertIsEnabled()
    }

    @Test fun aDoseInItsUndoWindowStillCommitsAfterSwitchingPerson() {
        render()
        compose.awaitText("Lisinopril")
        compose.mainClock.autoAdvance = false
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()
        compose.onNodeWithText("Maya").performClick()
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        compose.waitUntil(10_000) { api.requests.count { it == "POST $base/supplements/lis/log" } == 1 }
        compose.waitForIdle()
        assertEquals(1, api.requests.count { it.startsWith("POST ") })
    }

    @Test fun aLinkedPersonsDosesCannotBeTicked() {
        api.on(
            "$base/members",
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},
                {"id":"mem-3","display_name":"Nadia Ellison","linked_unit_name":"Nadia's records"}]""",
        )
        render(prepare = { ActivePerson.memberId = "mem-3" })
        // The household read needs the roster, so by now it has confirmed Nadia (the selection stands
        // while it is pending, rings off) and her own rows are what load.
        compose.awaitText("3 of 3 outside your range")
        compose.awaitText("Lisinopril")
        compose.awaitText("The day so far")
        ring("Lisinopril").assertIsNotEnabled()
        compose.onNodeWithText("Quick log").assertDoesNotExist()
    }

    @Test fun aTreatmentDayRowAppearsAndOpensTreatments() {
        api.on(
            "$base/treatment-cycles",
            """[{"id":"tc-1","member_id":"mem-1","started_on":"2026-08-17","cycle_length_days":21,"status":"active","regimen":"FOLFOX"}]""",
        )
        render()
        compose.awaitText("Treatment day · C2D1")
        compose.onNodeWithText("Treatment day · C2D1").performScrollTo().performClick()
        compose.waitUntil(3_000) { "treatments" in opened }
    }

    /** Medication supply (web TodayDoses): Due now lists the shown regimens
     *  running low or out, out first, each ONE tap that opens its item; the line is never dated. */
    @Test fun runningLowItemsAreListedInDueNowAndOpenTheirItem() {
        api.on(
            "$base/supplements",
            """[
              {"id":"met","member_id":"mem-1","kind":"medication","active":true,"name":"Metformin","dose":500,"dose_unit":"mg","frequency":"twice_daily","target_per_day":2,"started_on":"2026-08-01",
               "supply":{"unit":"tablet","per_dose":1,"warn_days":7,"warn_left":5,"on_hand":4,"status":"low","as_needed":false,"days_left":2,"enough_until":"2026-09-08","as_of":"2026-09-07"}},
              {"id":"lis","member_id":"mem-1","kind":"medication","active":true,"name":"Lisinopril","dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01",
               "supply":{"unit":"tablet","per_dose":1,"warn_days":7,"warn_left":5,"on_hand":0,"status":"out","as_needed":false,"days_left":0,"as_of":"2026-09-07"}}]""",
        )
        render()
        compose.awaitText(SUPPLY_COPY.running_low_heading)
        compose.awaitText("Lisinopril · Out of supply · refill or update the count")
        compose.awaitText("Metformin · Running low · about 2 days left")
        assertTrue("out first", top("Lisinopril · Out of supply · refill or update the count") < top("Metformin · Running low · about 2 days left"))
        compose.onNodeWithText("Metformin · Running low · about 2 days left").performScrollTo().performClick()
        compose.waitUntil(3_000) { "medications/mem-1?item=met" in opened }
    }

    @Test fun aFailedTreatmentReadNeverSaysNothingIsDue() {
        api.on("$base/supplements", "[]").on("$base/treatment-cycles", "boom", statusCode = 500)
        render(prepare = {
            runBlocking { tokens.setTodayPrefsRaw("user-1", TodayPrefs(pinned = setOf("due_now")).encode()) }
        })
        compose.awaitText("Treatment days couldn't be checked.")
        compose.onNodeWithText("Nothing due today").assertDoesNotExist()
    }

    @Test fun aLifeStageCardRendersAndOpensItsTracker() {
        api.on(
            "$base/pregnancies",
            """[{"id":"p1","member_id":"mem-1","started_on":"2026-03-23","last_period_date":"2026-03-23","active":true}]""",
        )
        render()
        compose.awaitText("Week 24 · trimester 2")
        compose.shows("Estimated due date in 112 days")
        compose.onNodeWithText("Due in 112 days", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Week 24 · trimester 2", substring = true).performScrollTo().performClick()
        compose.waitUntil(3_000) { "pregnancy/mem-1" in opened }
    }

    private val cycleLogs = """[{"id":"c1","member_id":"mem-1","logged_on":"2026-08-20","flow":"medium"}]"""

    /** Pregnancy switched off by the OPERATOR: `/pregnancies` refuses and there is no pregnancy to know,
     *  so the cycle card draws — not a retry that could never succeed. */
    @Test fun anOperatorDisabledPregnancyStillDrawsTheCycleCard() {
        api.on("$base/cycle-logs", cycleLogs).on("$base/pregnancies", """{"detail":"Not Found"}""", statusCode = 404)
        render(session = testSession(featureFlags = TEST_FEATURE_FLAGS + ("pregnancy" to false)))
        compose.awaitText("Next period estimated in")
        assertEquals(0, compose.countOf("Life-stage cards couldn't be loaded."))
        assertTrue(api.requests.none { it == "GET $base/pregnancies" })
    }

    /** Hidden only by the PERSON (their menu features), a pregnancy still exists and still pauses the
     *  cycle's predictions, so it is read. */
    @Test fun aPregnancyHiddenByThePersonIsStillReadForTheCycleCard() {
        api.on("$base/cycle-logs", cycleLogs).on(
            "$base/pregnancies",
            """[{"id":"p1","member_id":"mem-1","started_on":"2026-03-23","last_period_date":"2026-03-23","active":true}]""",
        )
        render(session = testSession().let { it.copy(me = it.me.copy(hidden_features = listOf("pregnancy"))) })
        compose.awaitText("predictions paused")
        assertTrue(api.requests.any { it == "GET $base/pregnancies" })
        assertEquals(0, compose.countOf("next period in"))
        // Hidden, the pregnancy card itself stays off Today.
        assertEquals(0, compose.countOf("Week 24"))
    }

    /**
     * Cycle on, nothing logged yet: Today offers a way in. Trends → Life stages → Cycle used to be
     * the only path, so a person who had never logged a day never saw Cycle anywhere they looked.
     * It hands off the add sheet's own Cycle day target, so the day editor opens for THIS person.
     */
    @Test fun cycleWithNothingLoggedOffersADayThatOpensTheEditorForThisPerson() {
        render()
        compose.awaitText("Log a cycle day")
        compose.onNodeWithText("No cycle, pregnancy or newborn being tracked").assertDoesNotExist()
        compose.onNodeWithText("Log a cycle day").performScrollTo().performClick()
        compose.waitUntil(3_000) { quickLogs.isNotEmpty() }
        assertEquals(listOf("cycle cycle/mem-1 mem-1"), quickLogs.toList())
    }

    /** A viewer cannot log, so the same card only opens the tracker. */
    @Test fun aViewerGetsACycleWayInThatOnlyOpensTheTracker() {
        render(session = testSession(role = "viewer"))
        compose.awaitText("Open Cycle")
        compose.onNodeWithText("Log a cycle day").assertDoesNotExist()
        compose.onNodeWithText("Open Cycle").performScrollTo().performClick()
        compose.waitUntil(3_000) { "cycle/mem-1" in opened }
        assertTrue(quickLogs.isEmpty())
    }

    /** Off is off. */
    @Test fun theCycleWayInGoesWithTheFlag() {
        render(session = testSession(featureFlags = TEST_FEATURE_FLAGS + ("cycle" to false)))
        compose.awaitText("Edit Today")
        compose.awaitNoLoader()
        assertEquals(0, compose.countOf("Log a cycle day"))
    }

    /** Once a day is logged the real cycle card takes over. */
    @Test fun theCycleWayInGivesWayToTheCycleCardOnceADayIsLogged() {
        api.on("$base/cycle-logs", cycleLogs)
        render()
        compose.awaitText("Next period estimated in")
        assertEquals(0, compose.countOf("Log a cycle day"))
    }

    @Test fun aFailedLifeStageReadSaysSoRatherThanHidingTheStage() {
        api.on("$base/newborn-logs", "boom", statusCode = 500)
        render()
        compose.awaitText("Life-stage cards couldn't be loaded.")
        compose.onNodeWithText("No cycle, pregnancy or newborn being tracked").assertDoesNotExist()
    }

    @Test fun aChosenKeyThePersonDoesNotOfferDoesNotTakeOneOfTheirFourSlots() {
        render(prepare = {
            runBlocking {
                tokens.setTodayPrefsRaw(
                    "user-1",
                    TodayPrefs(quickMode = QUICK_MODE_CHOSEN, quickChosen = listOf("reading:blood_glucose", "food", "workout", "sleep")).encode(),
                )
            }
        })
        compose.awaitText("Your choice")
        compose.onNodeWithText("Edit Today").performScrollTo().performClick()
        val reading = compose.onNode(hasText("Reading") and isToggleable())
        reading.performScrollTo().assertIsEnabled().performClick()
        compose.waitUntil(5_000) {
            val chosen = TodayPrefs.decode(runBlocking { tokens.todayPrefsRaw("user-1") }).quickChosen
            chosen.toSet() == setOf("food", "workout", "sleep", "measurement")
        }
    }

    @Test fun editTodayHidesACardAndPersistsIt() {
        render()
        compose.awaitText("Coming up")
        compose.awaitText("Edit Today")
        compose.onNodeWithText("Edit Today").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Show Coming up").performScrollTo().performClick()
        compose.onNodeWithText("Done").performScrollTo().performClick()
        compose.waitUntil(3_000) { compose.countOf("Coming up") == 0 }
        compose.waitUntil(5_000) {
            "coming_up" in TodayPrefs.decode(runBlocking { tokens.todayPrefsRaw("user-1") }).hidden
        }
    }

    /** Worth a look is the household card's FLAGGED form: a person needing a look, or the status
     *  line saying the check is incomplete — never the all-clear note or the selected person's card. */
    @Test fun worthALookNeverStatesAnAllClear() {
        val calm = HomeHouseholdSignals(
            listOf(HomePersonSignal("mem-1", "Robert Ellison", HomeBloodPressureSignal("Steady", "", "118/76", listOf(118.0, 117.0, 118.0), false), 1L, null, 0)),
            emptySet(),
        )
        compose.renderScreen {
            androidx.compose.foundation.layout.Column {
                HomeHouseholdCard(Result.success(calm), false, null, "Robert", {}, {}, {}, flaggedOnly = true)
                androidx.compose.material3.Text("flagged-end")
            }
        }
        compose.awaitText("flagged-end")
        assertEquals(0, compose.countOf("within the saved range"))
        assertEquals("nothing flagged, nothing pending: no card at all", 0, compose.countOf("Worth a look"))
    }

    /** A household read still running says so — Home's own line, in a card of its own. */
    @Test fun worthALookSaysTheCheckIsStillRunningInACard() {
        compose.renderScreen {
            HomeHouseholdCard(null, false, null, "Robert", {}, {}, {}, flaggedOnly = true)
        }
        compose.awaitText("Checking household blood pressure…")
        compose.onNodeWithText("Worth a look").assertExists()
    }

    @Test fun worthALookUsesHomesOfflineCopy() {
        val home = householdStatusLine(null, rosterFailed = false, offline = true, flaggedOnly = false)
        val today = householdStatusLine(null, rosterFailed = false, offline = true, flaggedOnly = true)
        assertEquals(home, today)
    }

    /**
     * A settled dose stays blocked until a read that BEGAN after the settle has answered.
     * `load` keeps the previous answer while it re-reads, so without that guard the old "Due" row
     * came back with a live ring for the re-read's whole round trip — with the undo bar already gone.
     */
    @Test fun aSettledDoseStaysBlockedUntilTheReReadAnswers() {
        val holding = java.util.concurrent.atomic.AtomicBoolean(false)
        val rereadStarted = CompletableDeferred<Unit>()
        val reread = CompletableDeferred<Unit>()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun supplementIntakes(
                familyId: String,
                supplementId: String?,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
                dayTimezone: String?,
            ): List<SupplementIntakeOut> {
                if (holding.get()) {
                    rereadStarted.complete(Unit)
                    reread.await()
                }
                return raw.supplementIntakes(familyId, supplementId, memberId, start, end, limit, dayTimezone)
            }
        })
        render()
        compose.awaitText("Lisinopril")
        compose.settleFakeApi() // a first read still on its way would be held as the re-read
        api.on(
            "$base/supplement-intakes",
            """[{"id":"in-1","supplement_id":"met","member_id":"mem-1","taken_on":"2026-09-07","taken_at":"2026-09-07T08:12:00Z"},
                {"id":"in-2","supplement_id":"lis","member_id":"mem-1","taken_on":"2026-09-07","taken_at":"2026-09-07T12:00:00Z"}]""",
        )
        holding.set(true)
        compose.mainClock.autoAdvance = false
        ring("Lisinopril").performScrollTo().performClick()
        awaitUndoBar()
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        // The settle is what starts the held re-read, so once it has started the dose has settled.
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            Snapshot.sendApplyNotifications()
            rereadStarted.isCompleted
        }
        repeat(5) {
            ShadowLooper.idleMainLooper()
            Snapshot.sendApplyNotifications()
            compose.mainClock.advanceTimeByFrame()
        }
        assertEquals(1, api.requests.count { it == "POST $base/supplements/lis/log" })
        compose.onNodeWithText("Lisinopril marked taken").assertDoesNotExist()
        // This fixture has no vault/receipt handoff. Its direct server acknowledgement retires
        // the provisional row; the duplicate guard still disables the old row until the read lands.
        ring("Lisinopril").assertIsNotEnabled()

        reread.complete(Unit)
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            Snapshot.sendApplyNotifications()
            rings("Lisinopril") == 0
        }
        assertEquals(1, api.requests.count { it == "POST $base/supplements/lis/log" })
    }

    /** Twelve days after a period began, 7 September: the fertile window without suppression. */
    private val midCycleLogs = """[{"id":"c1","member_id":"mem-1","logged_on":"2026-08-27","flow":"medium"}]"""

    /** The cycle card derives its options as the Cycle screen and Trends do (`cycleOptionsFor`), so
     *  ovulation-suppressing contraception is never shown a fertile window on the landing tab. */
    @Test fun theCycleCardNeverShowsAFertileWindowUnderOvulationSuppression() {
        api.on("$base/cycle-logs", midCycleLogs)
            .on("$base/cycle-preference", """{"member_id":"mem-1","suppresses_ovulation":true}""")
        render()
        compose.awaitText("Day 12")
        compose.shows("Follicular")
        assertEquals(0, compose.countOf("Fertile window"))
    }

    /** A pregnancy that ended with no period since is postpartum — no period predicted from before it. */
    @Test fun theCycleCardIsPostpartumAfterAnEndedPregnancy() {
        api.on("$base/cycle-logs", """[{"id":"c1","member_id":"mem-1","logged_on":"2025-11-20","flow":"medium"}]""")
            .on(
                "$base/pregnancies",
                """[{"id":"p1","member_id":"mem-1","started_on":"2025-12-01","active":false,"ended_on":"2026-08-20"}]""",
            )
        render()
        compose.awaitText("Postpartum")
        assertEquals(0, compose.countOf("next period in"))
    }

    /** A preference read that failed is not "no suppression". The card is not drawn and the
     *  life-stage line says so, as Trends fails its Cycle row. */
    @Test fun aFailedCyclePreferenceReadFailsTheCycleCard() {
        api.on("$base/cycle-logs", midCycleLogs).on("$base/cycle-preference", "boom", statusCode = 500)
        render()
        compose.awaitText("Life-stage cards couldn't be loaded.")
        assertEquals(0, compose.countOf("Day 12"))
        assertEquals(0, compose.countOf("Fertile window"))
    }

    /**
     * Maya is selected and Today's own roster is slow. Her day (or loading) is shown — never the
     * signed-in person's, whose rows used to stand in with live rings until the roster answered — and
     * no ring is live until the roster confirms she is a local person.
     */
    @Test fun aPendingRosterNeverShowsTheSignedInPersonsDayForSomeoneElse() {
        api.onQuery("$base/supplements", mapOf("member_id" to "mem-2"), mayaIron)
        val roster = CompletableDeferred<Unit>()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun members(familyId: String): List<com.dossiermd.data.MemberDto> {
                roster.await()
                return raw.members(familyId)
            }
        })
        render(prepare = { ActivePerson.memberId = "mem-2" })
        compose.waitUntil(10_000) {
            assertEquals("Robert's regimen stood in for Maya's", 0, compose.countOf("Lisinopril"))
            assertEquals("Robert's regimen stood in for Maya's", 0, compose.countOf("Metformin"))
            compose.countOf("Iron 14 mg") > 0
        }
        compose.onAllNodes(hasContentDescription("Log dose", substring = true) and isEnabled()).assertCountEquals(0)

        roster.complete(Unit)
        // Due now names whose doses these are when they are not the signed-in person's.
        compose.awaitText("Due now · Maya")
        ring("Iron").assertIsEnabled()
        assertEquals(0, compose.countOf("Lisinopril"))
    }

    /** "Retry household checks" re-reads the household signal, not the roster. Re-keying the roster
     *  used to drop it for the retry's round trip, and the whole day fell back to the signed-in person. */
    @Test fun retryingTheHouseholdCheckNeverFlipsTheDayToTheSignedInPerson() {
        api.onQuery("$base/supplements", mapOf("member_id" to "mem-2"), mayaIron)
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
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
            ): List<com.dossiermd.data.MeasurementOut> {
                // Maya's blood pressure cannot be read, so Worth a look offers its retry.
                if (metricType == "blood_pressure" && memberId == "mem-2") throw IllegalStateException("boom")
                return raw.measurements(familyId, memberId, metricType, start, end, limit, offset, maxPoints, customMetric, tz)
            }
        })
        render(prepare = { ActivePerson.memberId = "mem-2" })
        compose.awaitText("Iron 14 mg")
        compose.awaitText("Retry household checks")
        // Were the roster read again, it would answer slowly: long enough to show what the day falls back to.
        api.on("$base/members", members, bodyDelayMs = 3_000)
        compose.onNodeWithText("Retry household checks").performScrollTo().performClick()
        repeat(60) {
            ShadowLooper.idleMainLooper()
            compose.mainClock.advanceTimeByFrame()
            assertEquals("the day fell back to the signed-in person", 0, compose.countOf("Lisinopril"))
            Thread.sleep(20)
        }
        compose.waitForIdle()
        assertEquals(0, compose.countOf("Lisinopril"))
        compose.shows("Iron 14 mg")
    }

    @Test fun mountedHeadingUsesAccountCountryWithTheOppositeRuntimeLocale() {
        try {
            render(prepare = {
                DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "UTC"), DisplayRuntime("en-US", "America/New_York"))
            })
            compose.shows("Monday, 7 September")
            compose.runOnIdle {
                DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "UTC"), DisplayRuntime("en-GB", "Europe/London"))
            }
            compose.shows("Monday, September 7")
        } finally { DateFormatPrefs.clear() }
    }

    @Test fun goldenToday() {
        render()
        awaitTheDay()
        compose.capture("screen-today")
        compose.shows(fmtDayHeading(today.toString()))
        compose.shows("Maya")
    }

    @Test fun goldenTodaySolo() {
        api.on("$base/members", soloMembers)
        render(session = testSession(usage = soloUsage()))
        awaitTheDay()
        compose.capture("screen-today-solo")
        compose.shows("What you log most")
    }

    @Test fun goldenTodayDark() {
        render(theme = ThemeMode.DARK)
        awaitTheDay()
        compose.capture("screen-today-dark")
        compose.shows("Lisinopril")
    }

    @Test fun goldenTodayLarge() {
        render(fontScale = 2f, heightDp = 2300)
        awaitTheDay()
        compose.capture("screen-today-large")
        compose.shows("Lisinopril")
    }

    @Test fun goldenEditToday() {
        render()
        awaitTheDay()
        compose.onNodeWithText("Edit Today").performScrollTo().performClick()
        compose.awaitText("Quick-log buttons")
        compose.waitForIdle()
        compose.captureDialog("screen-edit-today")
        compose.shows("Learned for you")
    }
}
