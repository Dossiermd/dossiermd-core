package com.dossiermd.ui

import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ShellMotionTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private lateinit var back: OnBackPressedDispatcher
    private val base = "families/$FAMILY_ID"
    // These fixtures deliberately disable the primary More destinations, so the completeness
    // contract uses the standard title with no intro. The Settings status is the unique, stable
    // readiness/disposal marker for that reduced More screen.
    private val moreReadyText = "Owner · appearance and security"
    /** The Records tab's profile row, and the Trends library's intro. */
    private val recordsReadyText = "Profile & emergency info"
    private val trendsReadyText = "Everything tracked for"

    @Before fun setup() {
        api = FakeApi().strict()
            .on(
                "$base/members",
                """[
                    {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
                    {"id":"mem-2","display_name":"Maya Ellison"}
                ]""",
            )
            .on("$base/notifications", "[]")
            .on("$base/measurements", "[]")
            .on(
                "$base/measurements/daily",
                """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""",
            )
            .on("$base/metric-ranges", "[]")
            // The person page and Today read the measurement summary; no range is delivered here.
            .onSummaryPolicies(FAMILY_ID) { _, _ -> null }
            .on("$base/measurement-annotations", "[]")
            .on("$base/workout-sessions", "[]")
            .on("$base/records", "[]")
            .on("$base/sleep-entries", "[]")
            .on("$base/events", "[]")
            .on("$base/supplements", "[]")
            .on(
                "$base/usage",
                """{"members_used":2,"users_used":1,"storage_used_bytes":0}""",
            )
            .on("$base/shares/overview", """{"items":[]}""")
            .on("$base/health-sources", "[]")
            .on("$base/integrations", "[]")
            .on("auth/account-policy", """{"signup_enabled":false}""")
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
    }

    @After fun cleanup() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
    }

    @Test fun topLevelTabsHardCutAndRestoreTheirPriorDestination() {
        val disabled = HIDEABLE_FEATURES.associate { it.key to false } + ("support" to false)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MainShell(
                vm,
                AuthState.LoggedIn(testSession().copy(featureFlags = disabled)),
                foregroundServices = false,
                initialDestination = MORE_ROUTE,
            )
        }
        compose.awaitText(moreReadyText)
        assertNoMovedUtilitySummaryReads()

        compose.mainClock.autoAdvance = false
        tab("Records").performClick()
        compose.waitForIdle()
        advanceThroughTabCut(::recordsScreenVisible)

        // Navigation's default 700 ms fade still retains More well beyond the 96 ms hard cap.
        // A hard cut has disposed it once the incoming route has had two settlement frames.
        compose.onNodeWithText(moreReadyText).assertDoesNotExist()

        compose.mainClock.autoAdvance = true
        compose.awaitText(recordsReadyText)
        tab("More").performClick()
        compose.awaitText(moreReadyText)
        assertNoMovedUtilitySummaryReads()
        val usageReadsBefore = getCount("$base/usage")
        compose.onNodeWithText("Settings", substring = false).performScrollTo().performClick()
        compose.awaitText("Dates, times & units")
        awaitGet("$base/usage", atLeast = usageReadsBefore + 1)

        compose.mainClock.autoAdvance = false
        tab("Records").performClick()
        compose.waitForIdle()
        advanceThroughTabCut(::recordsScreenVisible)
        compose.onNodeWithText("Dates, times & units").assertDoesNotExist()

        compose.mainClock.autoAdvance = true
        compose.awaitText(recordsReadyText)
        val restoredUsageReadsBefore = getCount("$base/usage")

        compose.mainClock.autoAdvance = false
        tab("More").performClick()
        compose.waitForIdle()
        advanceThroughTabCut {
            compose.onAllNodesWithText("Dates, times & units").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Dates, times & units").assertExists()
        compose.onNodeWithText(recordsReadyText).assertDoesNotExist()

        compose.mainClock.autoAdvance = true
        awaitGet("$base/usage", atLeast = restoredUsageReadsBefore + 1)
        assertReadAudit()
    }

    @Test fun trendsHardCutsAndRestoresItsNestedSleepDestination() {
        api.withAdaptiveMeasurementFixture()
        val flags = HIDEABLE_FEATURES.associate { it.key to false } +
            mapOf("sleep" to true, "support" to false)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            MainShell(
                vm,
                AuthState.LoggedIn(testSession().copy(featureFlags = flags)),
                foregroundServices = false,
                initialDestination = MORE_ROUTE,
            )
        }
        compose.awaitText(moreReadyText)
        assertNoMovedUtilitySummaryReads()

        compose.mainClock.autoAdvance = false
        tab("Track").performClick()
        compose.waitForIdle()
        advanceThroughTabCut {
            compose.onAllNodesWithText(trendsReadyText, substring = true)
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(moreReadyText).assertDoesNotExist()

        compose.mainClock.autoAdvance = true
        compose.awaitText(trendsReadyText)
        compose.onNode(
            hasText("Sleep", substring = false) and hasClickAction(),
        ).performScrollTo().performClick()
        compose.awaitText("No sleep logged yet")

        tab("More").performClick()
        compose.awaitText(moreReadyText)
        assertNoMovedUtilitySummaryReads()

        compose.mainClock.autoAdvance = false
        tab("Track").performClick()
        compose.waitForIdle()
        // The restored screen's own header — its title, drawn before any read.
        advanceThroughTabCut {
            compose.onAllNodes(
                hasText("Sleep", substring = false) and SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading),
            ).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(moreReadyText).assertDoesNotExist()

        compose.mainClock.autoAdvance = true
        compose.awaitText("No sleep logged yet")
        awaitGet("$base/events")

        // Re-tapping the tab you are in returns to its root: the library, not the restored tracker.
        tab("Track").performClick()
        compose.awaitText(trendsReadyText)
        compose.onNodeWithText("No sleep logged yet").assertDoesNotExist()

        compose.onNode(
            hasText("Sleep", substring = false) and hasClickAction(),
        ).performScrollTo().performClick()
        compose.awaitText("No sleep logged yet")
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText(trendsReadyText)
        compose.onNodeWithText("No sleep logged yet").assertDoesNotExist()
        compose.onNodeWithText(moreReadyText).assertDoesNotExist()

        tab("More").performClick()
        compose.awaitText(moreReadyText)
        assertNoMovedUtilitySummaryReads()

        assertReadAudit()
    }

    @Test fun personScopedMeasurementBackReturnsLiteralMeasurementsRoot() {
        api.withAdaptiveMeasurementFixture().on(
            "$base/members",
            """[
                {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
                {"id":"mem-2","display_name":"Maya Ellison"}
            ]""",
        )
        val flags = HIDEABLE_FEATURES.associate { it.key to false } + ("support" to false)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            MainShell(
                vm,
                AuthState.LoggedIn(testSession().copy(featureFlags = flags)),
                foregroundServices = false,
                initialDestination = Dest.Measurements.route,
            )
        }

        fun memberReads(path: String, memberId: String): Int = api.requestUrls.count { url ->
            url.substringBefore('?').endsWith("/$path") &&
                url.substringAfter('?', "").split('&').any { it == "member_id=$memberId" }
        }
        val annotationsPath = "$base/measurement-annotations"
        val workoutsPath = "$base/workout-sessions"
        compose.waitUntil(10_000) {
            memberReads(annotationsPath, "mem-1") >= 1 &&
                memberReads(workoutsPath, "mem-1") >= 1
        }

        compose.runOnIdle { DebugRouteEntry.receive("measurements/mem-2") }
        compose.waitUntil(10_000) {
            memberReads(annotationsPath, "mem-2") >= 1 &&
                memberReads(workoutsPath, "mem-2") >= 1
        }
        val annotationsBeforeBack = getCount(annotationsPath)
        val workoutsBeforeBack = getCount(workoutsPath)
        compose.runOnIdle { back.onBackPressed() }

        awaitGet(annotationsPath, atLeast = annotationsBeforeBack + 1)
        awaitGet(workoutsPath, atLeast = workoutsBeforeBack + 1)
        compose.waitForIdle()
        tab("Track").assertIsSelected()
        compose.onNodeWithText(moreReadyText).assertDoesNotExist()
        assertReadAudit()
    }

    @Test fun soloRecordsReachesTheProfileAndResetsToItsRoot() {
        val person = """{"id":"mem-1","display_name":"Robert Ellison","is_self":true}"""
        api.on("$base/members", "[$person]")
            .on("$base/members/mem-1", person)
            .on("$base/relationships", "[]")
            .on("$base/lab-panels", "[]")
            .on("$base/documents", "[]")
            .on("$base/supplement-intakes", "[]")
            .on("support/tickets", "[]")
            .on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
            .on("$base/members/mem-1/hereditary-risk", "[]")
            .on("$base/collections", "[]")
            .on("$base/cycle-logs", "[]")
            .on("$base/pregnancies", "[]")
            .on("$base/food-entries", "[]")
            .on(
                "$base/cycle-preference",
                """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""",
            )
            .on(
                "$base/nutrition-goal",
                """{"member_id":"mem-1","calorie_target":2000,"protein_g":100,"carbs_g":250,"fat_g":67,"water_target_ml":2000,"dri_preset":"","nutrient_targets":{}}""",
            )
            .on(
                "$base/workout-goal",
                """{"member_id":"mem-1","weekly_sessions_target":3,"weekly_active_minutes_target":150}""",
            )
            .on(
                "$base/tree",
                """{"root_member_id":"mem-1","nodes":[],"edges":[]}""",
            )
            .on(
                "$base/tree/connected",
                """{"root_logical_id":"mem-1","units":[],"nodes":[],"edges":[]}""",
            )
            .on(
                "$base/usage",
                """{"members_used":1,"member_seats":1,"users_used":1,"storage_used_bytes":0}""",
            )
        val disabled = HIDEABLE_FEATURES.associate { it.key to false } + ("support" to false)
        val session = testSession(
            usage = com.dossiermd.data.UsageOut(members_used = 1, member_seats = 1),
        ).copy(featureFlags = disabled)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            MainShell(
                vm,
                AuthState.LoggedIn(session),
                foregroundServices = false,
                initialDestination = MORE_ROUTE,
            )
        }
        compose.awaitText(moreReadyText)
        assertNoMovedUtilitySummaryReads()

        // "My profile" left the bar: a one-person unit reaches its profile through the
        // Records tab's profile row, and the bar keeps showing on that page because it is the
        // unit's only person.
        compose.mainClock.autoAdvance = false
        tab("Records").performClick()
        compose.waitForIdle()
        advanceThroughTabCut(::recordsScreenVisible)
        compose.onNodeWithText(moreReadyText).assertDoesNotExist()

        compose.mainClock.autoAdvance = true
        compose.awaitText(recordsReadyText)
        compose.onNodeWithText(recordsReadyText, substring = false).performScrollTo().performClick()
        compose.awaitText("Timeline")
        awaitGet("$base/members/mem-1")

        // Re-tapping Records from the profile returns to the tab's root, not to the profile.
        tab("Records").performClick()
        compose.awaitText(recordsReadyText)
        compose.onNodeWithText("Timeline").assertDoesNotExist()

        val homeReadsBefore = readCounts(soloHomeReadIncrements.keys)
        compose.runOnIdle { back.onBackPressed() }
        compose.waitUntil(10_000) {
            compose.onAllNodes(
                (hasText("Today") or hasContentDescription("Today")) and
                    isSelectable() and isSelected(),
            ).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(moreReadyText).assertDoesNotExist()

        awaitAdditionalSoloHomeReads(homeReadsBefore)
        assertReadAudit()
    }

    /**
     * A click is observed before NavHost's animateTo coroutine starts. Wait up to six 16 ms
     * frames for incoming content, then allow at most two further settlement frames. The 96 ms
     * cap remains well below Navigation's 700 ms default fade.
     */
    private fun advanceThroughTabCut(incomingVisible: () -> Boolean) {
        var incomingFrame: Int? = null
        repeat(6) { frame ->
            compose.mainClock.advanceTimeBy(16L)
            compose.waitForIdle()
            if (incomingFrame == null && incomingVisible()) incomingFrame = frame
            val firstFrame = incomingFrame
            if (firstFrame != null && frame - firstFrame >= 2) return
        }
        assertTrue("Incoming tab content did not appear within 96 ms", incomingFrame != null)
    }

    /** Records' own profile row: chrome that draws before any of the tab's reads land. */
    private fun recordsScreenVisible(): Boolean =
        compose.onAllNodesWithText(recordsReadyText, substring = false).fetchSemanticsNodes().isNotEmpty()

    private fun getCount(path: String) = api.requests.count { it == "GET $path" }

    private fun awaitGet(path: String, atLeast: Int = 1) {
        compose.waitUntil(10_000) { getCount(path) >= atLeast }
    }

    private fun assertNoMovedUtilitySummaryReads() {
        listOf(
            "$base/shares/overview",
            "$base/health-sources",
            "$base/integrations",
        ).forEach { path ->
            org.junit.Assert.assertEquals("Moved utilities must not load from More: $path", 0, getCount(path))
        }
    }

    /** What Today reads on arrival with every optional feature off: the roster, the household's
     *  blood pressure (one person), the day's steps and glucose, Quick log's pinned metrics, the
     *  calendar and today's doses. */
    private val soloHomeReadIncrements get() = mapOf(
        "$base/members" to 1,
        "$base/measurements" to 3,
        "$base/metric-ranges" to 1,
        "$base/events" to 1,
        "$base/supplement-intakes" to 1,
    )

    private fun readCounts(paths: Set<String>) = paths.associateWith(::getCount)

    private fun awaitAdditionalSoloHomeReads(before: Map<String, Int>) {
        soloHomeReadIncrements.forEach { (path, increment) ->
            awaitGet(path, atLeast = before.getValue(path) + increment)
        }
    }

    private fun assertReadAudit() {
        api.assertNoUnmatchedRequests()
        assertTrue(
            "Expected only GET requests, got ${api.requests.joinToString()}",
            api.requests.all { it.startsWith("GET ") },
        )
    }

    private fun tab(label: String) = compose.onAllNodes(
        (hasText(label) or hasContentDescription(label)) and isSelectable(),
    )[0]
}
