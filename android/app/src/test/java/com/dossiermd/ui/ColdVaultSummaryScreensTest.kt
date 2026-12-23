package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DailyTotalsSummaryOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultSync
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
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
import java.time.LocalDate
import java.time.ZoneOffset
import javax.crypto.spec.SecretKeySpec

/**
 * Real cold-vault SCREENS. The vault is filled only by the actual `VaultSync`
 * sweep against the raw API (current + previous 14 account days, all series at 12/0, glucose at
 * 12/48) — no screen visited a window first. The app then goes offline and the real screens read:
 * a saved summary answers exactly its own scope, and anything else is honestly unavailable while
 * the dated readings stay and capture stays usable. Never a band resolved on the device.
 *
 * TWIN: iOS DossierMDTests/ColdVaultSummaryScreensTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ColdVaultSummaryScreensTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"
    private val today: LocalDate = LocalDate.now(ZoneOffset.UTC)
    private val session = testSession(onboarding = mapOf("welcome" to "done", "measurements" to "done"))
    private var previousZone: String? = null

    /** Three BP readings and three step days inside the current 14 account days. */
    private fun readings(): String {
        fun day(n: Long) = today.minusDays(n).toString()
        return """[
          {"id":"bp-1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"${day(2)}T00:30:00Z","value":138,"value2":86,"canonical_value":138,"canonical_value2":86,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1,"source":"manual"},
          {"id":"bp-2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"${day(1)}T00:30:00Z","value":140,"value2":87,"canonical_value":140,"canonical_value2":87,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1,"source":"manual"},
          {"id":"bp-3","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"${day(0)}T00:30:00Z","value":142,"value2":88,"canonical_value":142,"canonical_value2":88,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1,"source":"manual"},
          {"id":"st-1","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"${day(3)}T00:30:00Z","value":6200,"canonical_value":6200,"canonical_unit":"steps","canonical_status":"ready","canonical_version":1,"source":"manual"},
          {"id":"st-2","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"${day(2)}T00:30:00Z","value":6100,"canonical_value":6100,"canonical_unit":"steps","canonical_status":"ready","canonical_version":1,"source":"manual"},
          {"id":"st-3","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"${day(1)}T00:30:00Z","value":3904,"canonical_value":3904,"canonical_unit":"steps","canonical_status":"ready","canonical_version":1,"source":"manual"}]"""
    }

    /**
     * The server's complete summaries for EXACTLY the requested window: steps (daily totals over
     * three logged days) and blood pressure (a 90–120/60–80 delivered target). The glucose-only
     * profile request proves glucose absent. Any other window answers the same exact-scope rows.
     */
    private fun answerSummaries() = api.onMethodResponse("$base/measurements/summary", "GET") { request ->
        val url = request.requestUrl!!
        val metric = url.queryParameter("metric_type")
        fun row(m: String, extra: (SeriesSummaryOut) -> SeriesSummaryOut) = extra(SeriesSummaryOut(
            metric_type = m, member_id = url.queryParameter("member_id"), unit = summaryUnitFor(m, null),
            window_start = url.queryParameter("start"), window_end_exclusive = url.queryParameter("end"),
            tz = url.queryParameter("tz") ?: "UTC", complete = true, policy_version = 1, canonical_version = 1,
        ))
        val rows = buildList {
            if (metric == null || metric == "steps") add(row("steps") {
                it.copy(n = 3, daily_totals = DailyTotalsSummaryOut(days_logged = 3, total = 16204.0, mean = 16204.0 / 3,
                    min = 3904.0, max = 6200.0, first = 6200.0, last = 3904.0))
            })
            if (metric == null || metric == "blood_pressure") add(row("blood_pressure") {
                it.copy(n = 3, mean = 140.0, resolved_range = testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0, label = "Shared target"))
            })
        }
        MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(gson.toJson(rows))
    }

    @Before fun setUp() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/measurements", readings())
        answerSummaries()
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        repo = api.repository(vault)
    }

    @After fun tearDown() {
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
        DateFormatPrefs.timeZone = previousZone
    }

    /** The real sweep, then offline: every later read is answered from this vault or not at all. */
    private fun sweepThenGoOffline() {
        runBlocking { VaultSync.refresh(repo.rawApi, vault, session) }
        val swept = api.requestUrls.count { it.substringBefore('?').endsWith("/measurements/summary") }
        assertTrue("two windows × two option sets at least", swept >= 4)
        serverStopsAnswering()
        OfflineState.markOffline(null)
    }

    /** From here the server cannot supply a summary, so any figure shown came from the vault. */
    private fun serverStopsAnswering() = api.onMethodResponse("$base/measurements/summary", "GET") {
        MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json").setBody("{}")
    }

    @Test fun coldHomeStepsReadTheSweptFourteenDaySummary() {
        val vm = compose.loggedInTestViewModel(repo, session)
        // After the view model's restore, which wipes the vault with the rest of the session.
        sweepThenGoOffline()
        compose.renderScreen(heightDp = 1500) {
            TodayScreen(vm, session, today, onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {},
                nowMillis = { System.currentTimeMillis() }, captureInstant = { "${today}T12:00:00Z" })
        }
        // The usual figure is the saved 14-day summary's per-logged-day mean (16,204 / 3).
        compose.awaitText("Usually 5,401 a day · per logged day")
        // Today's own scope was never swept: no figure, never one summed from saved readings.
        assertEquals(0, compose.countOf("3,904"))
    }

    @Test fun coldMetricScreenLabelsOnlyTheSweptWindow() {
        val vm = compose.loggedInTestViewModel(repo, session)
        sweepThenGoOffline()
        compose.renderScreen(heightDp = 1500) {
            MeasurementsScreen(vm, session, preselectMemberId = "mem-1", preselectMetric = "blood_pressure",
                currentDay = today, currentTimeMillis = System.currentTimeMillis(),
                onLogReading = { _, _, _ -> }, readClock = { System.currentTimeMillis() })
        }
        compose.awaitText("Offline copy")
        compose.awaitText("142/88")
        // The default 90-day window was never saved: dated readings, no verdict.
        // (The hero's BP verdict is `measurementHeroStatus`: High → "Above your range".)
        assertEquals(0, compose.countOf("Above your range"))
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performClick()
        compose.onNodeWithText("14 days", substring = false).performClick()
        // The current 14 account days were swept: the saved server policy labels the latest pair.
        compose.awaitText("Above your range")
        // Recent rows ask for their own visible span, which was never saved: unlabelled, not guessed —
        // so the hero's chip is the ONE "Above your range" on screen.
        assertEquals(1, compose.countOf("Above your range"))
        assertEquals(0, compose.countOf("Within your range"))
    }

    @Test fun coldTableKeepsTheReadingsAndLabelsNothingWithoutASavedSpan() {
        val vm = compose.loggedInTestViewModel(repo, session)
        sweepThenGoOffline()
        ActivePerson.memberId = "mem-1"
        compose.renderScreen(heightDp = 1500) { MeasurementDataScreen(vm, session) }
        compose.awaitText("142")
        assertEquals(0, compose.countOf("Above your range"))
        assertEquals(0, compose.countOf("Within your range"))
        assertEquals(0, compose.countOf("Below your range"))
    }

    /** The capture day's own scope, saved by a real online read of that draft's day (write-through).
     *  Midnight, because the dialog refuses a reading from later today. */
    private fun draftOn(day: LocalDate) =
        CaptureDraft("mem-1", "blood_pressure", null, "mmHg", "${day}T00:00:00Z", 150.0, 95.0)

    private fun renderCapture(day: LocalDate) {
        compose.renderScreen {
            AddMeasurementDialog("mem-1", {}, {}, lockedMetric = "blood_pressure", memberName = "Robert Ellison",
                repo = repo, familyId = FAMILY_ID, initialCapturedAt = java.time.Instant.parse("${day}T00:00:00Z"))
        }
        compose.onNodeWithContentDescription("Systolic value").performScrollTo().performTextInput("150")
        compose.onNodeWithContentDescription("Diastolic value").performScrollTo().performTextInput("95")
    }

    @Test fun coldCaptureComparesWithASavedDayAndNeverBlocksSave() {
        vault.setActiveScope(session.me.id, FAMILY_ID)
        val scope = captureScope(draftOn(today), displayZone())!!
        // Online once for this exact day (the dialog's own read path), which writes it through.
        assertTrue(runBlocking { repo.measurementSummaryState(FAMILY_ID, scope) } is SummaryState.Ready)
        serverStopsAnswering()
        OfflineState.markOffline(null)
        assertEquals(
            CaptureComparison("high", "Shared target 90–120/60–80 mmHg"),
            captureComparison(draftOn(today), runBlocking { repo.measurementSummaryState(FAMILY_ID, scope) }),
        )
        renderCapture(today)
        compose.awaitText("Shared target · 90–120 / 60–80")
        compose.onNodeWithText("Above your range").assertExists()
        compose.onNodeWithText("Save reading").assertIsEnabled()
    }

    @Test fun coldCaptureWithoutASavedDayIsUnavailableButStillSaves() {
        sweepThenGoOffline()
        // A day-scoped capture comparison is never swept: unavailable, never the 14-day policy.
        val scope = captureScope(draftOn(today), displayZone())!!
        assertEquals(SummaryState.Unavailable(SUMMARY_UNAVAILABLE_OFFLINE), runBlocking { repo.measurementSummaryState(FAMILY_ID, scope) })
        renderCapture(today)
        compose.awaitText(CAPTURE_UNAVAILABLE)
        compose.onAllNodesWithText("Above your range", substring = true).assertCountEquals(0)
        compose.onNodeWithText("Save reading").assertIsEnabled()
    }
}
