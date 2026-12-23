package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.offline.OfflinePolicy
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Today's day figures under a slow read — what Home's metric card pinned before Today replaced it
 * (the old `HomeMetricsDeadlineTest`).
 *
 * Home read its tiles inside one loader, so one slow series could hold the whole card, and the fix
 * was a shared inner bound. Today reads every tile on its own (`load`, bounded by
 * [OfflinePolicy.READ_DEADLINE_MS]), so the rule to hold is the one a person sees: a slow read
 * holds back only its own tile, and when it runs out of time it is a failure — never "nothing".
 * The vault-vs-deadline ordering those reads lean on is pinned by `OfflineFallbackDeadlineTest`.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TodayReadDeadlineTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.of(2026, 9, 7)
    private var previousZone: String? = null

    @Before fun setUp() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            // An object, not the harness's default "[]": a failed goal read is a day-card failure,
            // which made the first test pass only when it asserted before that read landed.
            .on("$base/nutrition-goal", """{"member_id":"mem-1"}""")
            .onQuery(
                "$base/measurements", mapOf("metric_type" to "steps"),
                canonicalReadingsJson("""[{"id":"st-1","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"2026-09-07T09:00:00Z","value":3904}]"""),
            )
            // The steps tile's 3,904 is the summary's daily total, not the reading.
            .onSummaryPolicies(FAMILY_ID, totals = testStepsTotals(listOf(3904.0))) { _, _ -> null }
            // The slow read: far longer than the read deadline, so only the deadline can end it.
            .on(
                "$base/sleep-entries",
                """[{"id":"sl-1","member_id":"mem-1","night_of":"2026-09-07","duration_min":372}]""",
                bodyDelayMs = 120_000,
            )
        repo = api.repository()
    }

    @After fun tearDown() {
        compose.mainClock.autoAdvance = true
        api.stop()
        compose.clearSessionStore(repo.tokens)
        ActivePerson.memberId = null
        OfflineState.markOnline()
        DateFormatPrefs.timeZone = previousZone
    }

    private fun render() {
        val session = testSession()
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.renderScreen(heightDp = 1500) {
            TodayScreen(
                vm, session, today,
                onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {},
                nowMillis = { 1_788_000_000_000L },
                captureInstant = { "2026-09-07T12:00:00Z" },
            )
        }
    }

    @Test fun aSlowDayReadHoldsBackOnlyItsOwnTile() {
        render()
        compose.awaitText("3,904")
        // The sleep read is still running: its tile is simply not there yet, and the card makes no
        // claim either way — neither "nothing logged" nor a failure it has not had.
        assertEquals(0, compose.countOf("Sleep · last night"))
        compose.onNodeWithText("No figures logged in the last 14 days").assertDoesNotExist()
        compose.onNodeWithText("Some figures couldn't be loaded.").assertDoesNotExist()
    }

    @Test fun aDayReadThatRunsOutOfTimeIsAFailureNeverNothing() {
        render()
        compose.awaitText("3,904")
        compose.mainClock.advanceTimeBy(OfflinePolicy.READ_DEADLINE_MS + 1_000)
        compose.awaitText("Some figures couldn't be loaded.")
        assertEquals(0, compose.countOf("Sleep · last night"))
        compose.onNodeWithText("No figures logged in the last 14 days").assertDoesNotExist()
        // The figure that did answer stays: one late read does not take the card down.
        compose.shows("3,904")
    }
}
