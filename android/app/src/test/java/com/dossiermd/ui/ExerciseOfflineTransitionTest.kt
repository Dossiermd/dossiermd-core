package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.notify.RouteRecorder
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

/**
 * Keep mounted history and drafts through connectivity changes. An offline-first hub
 * promotes to history only by an explicit action after reconnecting, outside an active editor.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ExerciseOfflineTransitionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 6)
    private val gson = Gson()
    private val context get() = RuntimeEnvironment.getApplication()

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(context); PendingTrackStore.clear(context) }
        RouteRecorder.discard()
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison"}]""")
        api.on("$base/workout-sessions", gson.toJson(listOf(
            WorkoutSessionOut("strength", "mem-1", "2026-09-01", duration_min = 58.0))))
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
        api.on("$base/exercise-catalog", "[]")
        api.on("$base/events", "[]")
        api.on("$base/measurements", "[]")
    }

    @After fun cleanup() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(context); PendingTrackStore.clear(context) }
        RouteRecorder.discard()
    }

    @Test fun losingSignalAfterMountRetainsTheLoadedHubAcrossTwoConnectivityCycles() {
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        // The full hub is up first: history, analytics and the disclosure.
        compose.awaitText("Workouts, goals & details")
        compose.waitUntil(20_000) { compose.countOf("Loading training history…") == 0 }
        compose.shows("Start workout")

        repeat(2) {
            compose.runOnIdle { OfflineState.markOffline(1_788_851_100_000L) }
            compose.onNodeWithText("Workouts, goals & details", substring = true).assertExists()
            compose.onNodeWithText("Workout history and analytics need a connection.").assertDoesNotExist()
            compose.runOnIdle { OfflineState.markOnline() }
            compose.shows("Start workout")
        }
    }

    @Test fun offlineFirstHubOffersHistoryAfterReconnect() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Workout history and analytics need a connection.")
        // History is not cached, so promotion is available only once connected.
        compose.onNodeWithText("Show history", substring = false).assertDoesNotExist()
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText("Show history", substring = false).assertExists().performClick()
        compose.awaitText("Workouts, goals & details")
    }

    @Test fun mountedWorkoutDraftSurvivesTwoConnectivityCycles() {
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Start workout")
        compose.onNodeWithText("Log", substring = false).performClick()
        compose.awaitText("Log a workout")
        compose.onNodeWithText("Workout name").performTextInput("Unsent walking draft")
        repeat(2) {
            compose.runOnIdle { OfflineState.markOffline(1_788_851_100_000L) }
            compose.onNodeWithText("Unsent walking draft").assertExists()
            compose.runOnIdle { OfflineState.markOnline() }
            compose.onNodeWithText("Unsent walking draft").assertExists()
        }
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }

    @Test fun offlineFirstDraftSurvivesReconnectUntilExplicitDiscardThenHistoryOpens() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Log workout")
        compose.onNodeWithText("Log workout", substring = false).performClick()
        compose.awaitText("Log a workout")
        compose.onNodeWithText("Workout name").performTextInput("Offline-first draft")
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText("Offline-first draft").assertExists()
        compose.onNodeWithContentDescription("Close the workout editor").performClick()
        compose.onNodeWithText("Discard workout", substring = false).performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Log a workout", substring = false).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Show history", substring = false).performClick()
        compose.awaitText("Workouts, goals & details")
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }

    /**
     * A quick-add intent taken while the profile gate is still up must not survive it. The
     * consumption moved above the gates, so PendingAdd is cleared exactly once, by this screen.
     */
    @Test fun aQuickAddWorkoutIntentIsConsumedOnceAndOpensTheLogger() {
        PendingAdd.target = "workout"
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.waitUntil(10_000) { PendingAdd.target == null }
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasText("Log a workout") and hasAnyAncestor(isDialog())).assertExists()
        Assert.assertNull(PendingAdd.target)
    }

    @Test fun activeGpsRecorderKeepsLocalControlsAcrossConnectivityDropAndStashesBeforeClosing() {
        RouteRecorder.begin()
        val points = listOf(RoutePoint(51.0, -0.1, t = 1000.0), RoutePoint(51.001, -0.1, t = 1060.0))
        RouteRecorder.points.addAll(points)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "cardio", todayDate = day) }
        compose.awaitText("Pause")
        compose.runOnIdle { OfflineState.markOffline(1L) }
        compose.onNodeWithText("Pause", substring = false).assertIsEnabled().performScrollTo().performClick()
        Assert.assertTrue(RouteRecorder.paused)
        compose.onNodeWithText("Resume", substring = false).assertIsEnabled().performClick()
        Assert.assertFalse(RouteRecorder.paused)
        compose.onNodeWithText("Discard recording", substring = false).assertIsEnabled()
        compose.onNodeWithText("Finish & keep on device", substring = false).assertIsEnabled().performClick()
        compose.awaitText("Discard track")
        Assert.assertFalse(RouteRecorder.recording)
        Assert.assertEquals(points, runBlocking { PendingTrackStore.load(context) }?.points)
        compose.onNodeWithText("Retry save", substring = false).assertIsNotEnabled()
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
        compose.onNodeWithText("Discard track", substring = false).performClick()
        compose.awaitText("Start recording")
        compose.onNodeWithText("Start recording", substring = false).assertIsNotEnabled()
        Assert.assertNull(runBlocking { PendingTrackStore.load(context) })
    }

}
