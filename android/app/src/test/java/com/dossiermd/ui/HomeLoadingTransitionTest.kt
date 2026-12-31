package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.EventOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.design.DossierShell
import com.dossiermd.ui.theme.Motion
import kotlinx.coroutines.CompletableDeferred
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.IOException
import kotlin.math.abs

/**
 * Contract tests for Today's real asynchronous loading frame (route `home`).
 *
 * Today kept Home's household rail and its foldable person slot, and with them their loading
 * transition ([HomeResultTransition]); Home's hero, metric-grid and calendar skeletons went with its
 * dashboard. Every Today card is its own read, and a card that has not heard back makes no claim.
 *
 * The roster, the calendar and each person's sleep read are released independently. A body delay is
 * not enough here: Compose's animation clock and MockWebServer's wall clock are unrelated, so each
 * delegated API method first parses the real Retrofit response and then waits immediately before
 * returning it to [TodayScreen].
 *
 * Test tags name decorative pixels, not accessibility labels. During a cross-fade the outgoing
 * tagged shape remains drawable through 119 ms, while its spoken loading description must be
 * removed as soon as loaded semantics become current.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HomeLoadingTransitionTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private val base = "families/$FAMILY_ID"
    private val today = java.time.LocalDate.of(2026, 9, 7)
    private lateinit var api: FakeApi
    private lateinit var repo: com.dossiermd.data.DossierMDRepository
    private lateinit var membersGate: Gate
    private lateinit var eventsGate: Gate
    private val sleepGates = java.util.concurrent.ConcurrentHashMap<String, Gate>()
    private var previousZone: String? = null

    @Before fun setup() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi().strict()
        membersGate = Gate()
        eventsGate = Gate()
        sleepGates.clear()
        sleepGates[SELF] = Gate()
        installFixtures()

        repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun members(familyId: String): List<MemberDto> {
                val result = raw.members(familyId)
                membersGate.hold()
                return result
            }

            override suspend fun events(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
                viewerTz: String?,
                includeOff: Boolean?,
            ): List<EventOut> {
                val result = raw.events(familyId, memberId, start, end, limit, viewerTz, includeOff)
                eventsGate.hold()
                return result
            }

            override suspend fun sleepEntries(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
            ): List<SleepEntryOut> {
                val result = raw.sleepEntries(familyId, memberId, start, end, limit)
                if (memberId != null) sleepGates[memberId]?.hold()
                return result
            }
        })
    }

    @After fun teardown() {
        openAll()
        compose.mainClock.autoAdvance = true
        api.stop()
        compose.clearSessionStore(repo.tokens)
        ActivePerson.memberId = null
        OfflineState.markOnline()
        DateFormatPrefs.timeZone = previousZone
    }

    @Test fun pendingPhoneDrawsTheRailSkeletonWithoutSpinnerOrFabricatedState() {
        render()
        awaitInitialGates()

        compose.onNodeWithText(fmtDayHeading("2026-09-07"), substring = false).assertExists()
        compose.onNode(hasText("Today", substring = false) and !isSelectable()).assertExists()
        compose.onNodeWithText("Settings", substring = false).assertDoesNotExist()
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)

        compose.onAllNodesWithTag(RAIL_ITEM_TAG, useUnmergedTree = true).assertCountEquals(5)
        compose.onNodeWithContentDescription(HOUSEHOLD_LOADING_DESCRIPTION).assertExists()

        // Nothing a read has not said: no figure, no empty-day line, no "nothing scheduled", and no
        // failure either — the reads are running, not failed.
        compose.onNodeWithText("Sleep · last night", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Cardiology follow-up", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Nothing scheduled", substring = true).assertDoesNotExist()
        compose.onNodeWithText("No figures logged", substring = true).assertDoesNotExist()
        compose.onNodeWithText("couldn't be loaded", substring = true).assertDoesNotExist()

        settleAll()
        assertExactRequests()
    }

    @Test fun theRailCrossfadesForExactly120msWithoutDuplicateSemantics() {
        assertEquals(120, Motion.SKELETON_MS)
        render()
        awaitInitialGates()

        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { membersGate.open() }
            settleReal { hasText("Robert") }

            // Loaded semantics become authoritative immediately; only the outgoing pixels remain.
            compose.onNodeWithText("Robert", substring = false).assertExists()
            compose.onNodeWithContentDescription(HOUSEHOLD_LOADING_DESCRIPTION).assertDoesNotExist()
            compose.onAllNodesWithTag(RAIL_ITEM_TAG, useUnmergedTree = true).assertCountEquals(5)

            compose.mainClock.advanceTimeBy(
                (Motion.SKELETON_MS - 1).toLong(),
                ignoreFrameDuration = true,
            )
            compose.waitForIdle()
            compose.onAllNodesWithTag(RAIL_ITEM_TAG, useUnmergedTree = true).assertCountEquals(5)

            compose.mainClock.advanceTimeBy(1, ignoreFrameDuration = true)
            compose.mainClock.advanceTimeByFrame()
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            compose.onAllNodesWithTag(RAIL_ITEM_TAG, useUnmergedTree = true).assertCountEquals(0)
            compose.onNodeWithText("Robert", substring = false).assertExists()
            compose.onNodeWithText("Cardiology follow-up", substring = true).assertDoesNotExist()

            finishTransition(eventsGate)
            compose.onNodeWithText("Cardiology follow-up", substring = true).assertExists()
        } finally {
            openAll()
            compose.mainClock.autoAdvance = true
        }
        compose.waitForIdle()
        assertExactRequests()
    }

    @Test fun pendingFoldableKeepsAStable48dpPersonSlot() {
        render(width = 720, height = 840)
        awaitInitialGates()

        val personPlaceholder = compose.onNodeWithTag(
            FOLDABLE_PERSON_TAG, useUnmergedTree = true,
        ).getUnclippedBoundsInRoot()
        val dateTop = compose.onNodeWithText(fmtDayHeading("2026-09-07"), substring = false)
            .getUnclippedBoundsInRoot().top

        assertTrue(abs((personPlaceholder.bottom - personPlaceholder.top).value - 48f) <= 1f)

        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { membersGate.open() }
            settleReal {
                compose.onAllNodesWithContentDescription("Showing Robert Ellison. Switch person")
                    .fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithContentDescription("Showing Robert Ellison. Switch person").assertExists()
            compose.onNodeWithContentDescription(HOUSEHOLD_LOADING_DESCRIPTION).assertDoesNotExist()
            compose.onNodeWithTag(FOLDABLE_PERSON_TAG, useUnmergedTree = true).assertExists()
            val loadedSlot = compose.onNodeWithTag(FOLDABLE_PERSON_SLOT_TAG, useUnmergedTree = true)
                .getUnclippedBoundsInRoot()
            val loadedSlotHeight = (loadedSlot.bottom - loadedSlot.top).value
            val placeholderHeight = (personPlaceholder.bottom - personPlaceholder.top).value
            assertTrue(abs(loadedSlotHeight - placeholderHeight) <= 1f)
            assertTrue(abs(loadedSlot.top.value - personPlaceholder.top.value) <= 1f)
            assertTopStable(dateTop)

            compose.mainClock.advanceTimeBy(
                (Motion.SKELETON_MS - 1).toLong(),
                ignoreFrameDuration = true,
            )
            compose.waitForIdle()
            assertTopStable(dateTop)

            compose.mainClock.advanceTimeBy(1, ignoreFrameDuration = true)
            compose.mainClock.advanceTimeByFrame()
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            compose.onNodeWithTag(FOLDABLE_PERSON_TAG, useUnmergedTree = true)
                .assertDoesNotExist()
            assertTopStable(dateTop)
        } finally {
            membersGate.open()
            compose.mainClock.autoAdvance = true
        }

        settleAll()
        assertExactRequests()
    }

    @Test fun pendingFoldableAtTwoTimesTextKeepsComingUpReachable() {
        render(width = 720, height = 840, fontScale = 2f)
        awaitInitialGates()
        compose.onNodeWithTag(FOLDABLE_PERSON_TAG, useUnmergedTree = true).assertExists()

        settleAll()
        compose.onNodeWithText("Cardiology follow-up", substring = true)
            .performScrollTo()
            .assertIsDisplayed()
        assertExactRequests()
    }

    @Test fun memberSwitchHardCutsOldPhiBeforeTheNewPersonsFiguresLand() {
        val otherGate = Gate()
        sleepGates[OTHER] = otherGate
        membersGate.open()
        eventsGate.open()
        sleepGates.getValue(SELF).open()

        render()
        compose.awaitText(SELF_SLEEP)
        // Every one of Robert's reads has landed before the switch, so the count below is exact.
        assertExactRequests()
        assertTrue("Maya's figures must not load before she is selected", !otherGate.entered.isCompleted)

        compose.runOnIdle { ActivePerson.memberId = OTHER }
        compose.waitForIdle()
        // Robert's night is gone at once: nothing of his stays on screen while Maya's reads run.
        compose.onAllNodesWithText(SELF_SLEEP, substring = true, useUnmergedTree = true).assertCountEquals(0)
        compose.onNodeWithText(OTHER_SLEEP, substring = true).assertDoesNotExist()

        compose.waitUntil(20_000) { otherGate.entered.isCompleted }
        compose.onAllNodesWithText(SELF_SLEEP, substring = true, useUnmergedTree = true).assertCountEquals(0)
        compose.runOnIdle { otherGate.open() }
        compose.awaitText(OTHER_SLEEP)
        compose.onAllNodesWithText(SELF_SLEEP, substring = true, useUnmergedTree = true).assertCountEquals(0)
        assertExactRequests(people = 2)
    }

    @Test fun aFailedCalendarReadSaysSoAndNeverSaysNothingIsScheduled() {
        membersGate.open()
        sleepGates.getValue(SELF).open()
        render()
        compose.waitUntil(5_000) { eventsGate.entered.isCompleted }
        compose.awaitText(SELF_SLEEP)
        compose.onNodeWithText("Coming up", substring = false).assertDoesNotExist()

        compose.runOnIdle { eventsGate.fail(IOException("calendar unavailable")) }
        compose.awaitText("Your calendar couldn't be loaded.")
        compose.onNodeWithText("Nothing scheduled", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Cardiology follow-up", substring = true).assertDoesNotExist()
        assertExactRequests()
    }

    private fun render(width: Int = 412, height: Int = 892, fontScale: Float = 1f) {
        val session = testSession(usage = UsageOut(members_used = 2, member_seats = 5))
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.renderScreen(widthDp = width, heightDp = height, fontScale = fontScale) {
            DossierShell(tabDestinations(), Dest.Home.route, {}, {}) { padding ->
                Box(Modifier.fillMaxSize().padding(padding)) {
                    TodayScreen(vm, session, today, onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {})
                }
            }
        }
    }

    private fun assertTopStable(expected: androidx.compose.ui.unit.Dp) {
        val actual = compose.onNodeWithText(fmtDayHeading("2026-09-07"), substring = false)
            .getUnclippedBoundsInRoot().top
        assertTrue("Foldable header moved while the person slot cross-faded", abs(actual.value - expected.value) <= 1f)
    }

    private fun awaitInitialGates() {
        compose.waitUntil(5_000) {
            membersGate.entered.isCompleted && eventsGate.entered.isCompleted &&
                sleepGates.getValue(SELF).entered.isCompleted
        }
    }

    private fun hasText(text: String): Boolean =
        compose.onAllNodesWithText(text, substring = false).fetchSemanticsNodes().isNotEmpty()

    /**
     * Real wall-clock settle for a background completion a just-opened gate released.
     *
     * Releasing a gate only unblocks the held call; what it feeds (the household check's own reads,
     * over a real socket to the loopback MockWebServer) still has real round trips to make, which
     * the frozen synthetic frame clock (`autoAdvance = false`, needed for the exact cross-fade
     * assertions around this call) cannot fast-forward through.
     */
    private fun settleReal(ready: () -> Boolean) {
        val deadline = System.currentTimeMillis() + 5_000
        while (!ready()) {
            assertTrue("timed out settling a real async completion", System.currentTimeMillis() < deadline)
            Thread.sleep(20)
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
        }
    }

    private fun finishTransition(gate: Gate) {
        compose.runOnIdle { gate.open() }
        settleReal { hasText("Cardiology follow-up") || compose.countOf("Cardiology follow-up") > 0 }
        compose.mainClock.advanceTimeBy(Motion.SKELETON_MS.toLong(), ignoreFrameDuration = true)
        compose.mainClock.advanceTimeByFrame()
        compose.mainClock.advanceTimeByFrame()
        compose.waitForIdle()
    }

    private fun openAll() {
        membersGate.open()
        eventsGate.open()
        sleepGates.values.forEach { it.open() }
    }

    private fun settleAll() {
        openAll()
        compose.awaitText("Robert · 3 of 3 outside your range")
        compose.awaitText("Cardiology follow-up")
        compose.awaitText(SELF_SLEEP)
        compose.waitForIdle()
    }

    /**
     * Every read Today makes, exactly once per person shown — so a transition that re-ran a read, or
     * a card that read twice, fails here. The household check (blood pressure for each person, and
     * their ranges once a signal exists) and the calendar read once for everyone; everything else is
     * the selected person's own and runs again for each person selected.
     */
    private fun assertExactRequests(people: Int = 1) {
        val expected = linkedMapOf(
            "GET $base/members" to 1,
            "GET $base/events" to 1,
            // Household blood pressure for both people, then the day's steps, water and glucose.
            "GET $base/measurements" to 2 + 3 * people,
            // Two of these are the urgent check, one per metric for the whole family.
            "GET $base/measurements/summary" to 4 + 2 * people,
            // Only this person's pinned metrics for Quick log: ranges come from the summary route.
            "GET $base/metric-ranges" to people,
            // The person's regimen, plus the one display read that titles reminders (RegimenDisplayOwner).
            "GET $base/supplements" to people + 1,
            "GET $base/supplement-intakes" to people,
            "GET $base/treatment-cycles" to people,
            "GET $base/sleep-entries" to people,
            "GET $base/nutrition-goal" to people,
            "GET $base/food-entries" to people,
            "GET $base/workout-sessions" to people,
            "GET $base/cycle-logs" to people,
            "GET $base/pregnancies" to people,
            "GET $base/cycle-preference" to people,
            "GET $base/newborn-logs" to people,
        )
        val total = expected.values.sum()
        // A shortfall is reported per request below, which names the read that is missing.
        runCatching { compose.waitUntil(5_000) { api.requests.size >= total } }
        compose.waitForIdle()
        api.assertNoUnmatchedRequests()
        val mismatches = expected.filter { (request, count) -> api.requests.count { it == request } != count }
            .map { (request, count) -> "$request expected $count, was ${api.requests.count { it == request }}" }
        assertEquals("Unexpected request counts", emptyList<String>(), mismatches)
        assertEquals("Unexpected extra Today requests: ${api.requests.joinToString()}", total, api.requests.size)
    }

    private fun installFixtures() {
        api.on(
            "$base/members",
            """[{"id":"$SELF","display_name":"Robert Ellison","is_self":true},{"id":"$OTHER","display_name":"Maya Ellison"}]""",
        )
        api.on("$base/measurements", "[]")
        installBpFixture(SELF, listOf(132 to 85, 138 to 86, 142 to 88))
        installBpFixture(OTHER, listOf(112 to 72, 116 to 74, 118 to 76))
        api.on("$base/metric-ranges", "[]")
        // Today ranks blood pressure and totals steps from the measurement summary route.
        api.onSummaryPolicies(FAMILY_ID) { _, metric -> if (metric == "blood_pressure") testGeneralBpRange() else null }
        api.on("$base/sleep-entries", "[]")
        api.onQuery(
            "$base/sleep-entries", mapOf("member_id" to SELF),
            """[{"id":"sleep-a","member_id":"$SELF","night_of":"2026-09-07","duration_basis":"reported","duration_min":408}]""",
        )
        api.onQuery(
            "$base/sleep-entries", mapOf("member_id" to OTHER),
            """[{"id":"sleep-b","member_id":"$OTHER","night_of":"2026-09-07","duration_basis":"reported","duration_min":450}]""",
        )
        api.on(
            "$base/events",
            """[{"id":"event-1","member_id":"$SELF","event_type":"appointment","scheduled_for":"2026-09-12","status":"scheduled","title":"Cardiology follow-up","location":"Dr Aline Vasquez, 10:30"}]""",
        )
        api.on(
            "$base/supplements",
            """[{"id":"med-1","member_id":"$SELF","name":"Example medication","kind":"medication","active":true,"frequency":"thrice_daily","target_per_day":3,"doses_today":1}]""",
        )
        api.on("$base/supplement-intakes", "[]")
        api.on("$base/treatment-cycles", "[]")
        api.on("$base/nutrition-goal", """{"member_id":"$SELF"}""")
        api.on("$base/food-entries", "[]")
        api.on("$base/workout-sessions", "[]")
        api.on("$base/cycle-logs", "[]")
        api.on("$base/pregnancies", "[]")
        api.on("$base/cycle-preference", """{"member_id":"$SELF"}""")
        api.on("$base/newborn-logs", "[]")
    }

    private fun installBpFixture(memberId: String, values: List<Pair<Int, Int>>) {
        val body = values.mapIndexed { index, (sys, dia) ->
            """{"id":"$memberId-bp-$index","member_id":"$memberId","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-0${index + 5}T08:00:00Z","value":$sys,"value2":$dia}"""
        }.joinToString(",", "[", "]")
        api.onQuery(
            "$base/measurements",
            mapOf("member_id" to memberId, "metric_type" to "blood_pressure"),
            canonicalReadingsJson(body),
        )
    }

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()
        suspend fun hold() {
            entered.complete(Unit)
            release.await()
        }
        fun open() { release.complete(Unit) }
        fun fail(error: Throwable) { release.completeExceptionally(error) }
    }

    private companion object {
        const val SELF = "mem-1"
        const val OTHER = "mem-2"
        /** Each person's last night, as the day-so-far tile draws it (`fmtDuration`). */
        val SELF_SLEEP = fmtDuration(408.0)
        val OTHER_SLEEP = fmtDuration(450.0)
        const val RAIL_ITEM_TAG = "home-loading-rail-item"
        const val FOLDABLE_PERSON_TAG = "home-loading-foldable-person"
        const val FOLDABLE_PERSON_SLOT_TAG = "home-foldable-person-slot"
        const val HOUSEHOLD_LOADING_DESCRIPTION = "Loading household profiles"
    }
}
