package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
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
 * Two hub-level regressions that a failed read used to cause.
 *
 * 1. A 500 on `workout-goal` blanked the whole Overview — hero AND consistency — and offered
 *    "Open details to retry", where the only retry was for the session history.
 * Both cards take a nullable goal; only the
 *    targets need one.
 * 2. Classes drew "Upcoming classes" twice, and only the copy inside the collapsed disclosure
 *    could mark a class attended; neither could cancel one.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ExerciseHubReadFailureTest {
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
        runBlocking { WorkoutDraftStore.clear(context) }
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison"}]""")
        api.on("$base/workout-sessions", gson.toJson(listOf(
            WorkoutSessionOut("strength", "mem-1", "2026-09-01", duration_min = 58.0),
            WorkoutSessionOut("class", "mem-1", "2026-09-03", activity_type = "pilates",
                class_name = "Reformer pilates", studio = "Studio Nine", duration_min = 50.0),
        )))
        api.on("$base/exercise-catalog", "[]")
        api.on("$base/measurements", "[]")
        api.on("$base/events", """[{"id":"booked","member_id":"mem-1","event_type":"class","title":"Vinyasa flow","scheduled_for":"2026-09-09T07:00:00Z","status":"scheduled","location":"Studio Nine"}]""")
    }

    @After fun cleanup() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(context) }
    }

    @Test fun aFailedWeeklyGoalReadKeepsTheHeroAndConsistencyAndOffersARealRetry() {
        api.on("$base/workout-goal", """{"detail":"boom"}""", 500)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Training consistency")
        // The hero band is present, drawn against the default targets.
        compose.onNodeWithContentDescription("This week's training summary").assertExists()
        compose.shows("Start workout")
        compose.shows("Your weekly goal could not be read, so the targets below are the defaults.")

        // "Retry goal" re-reads the goal — and this time it answers.
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1", weekly_sessions_target = 4)))
        compose.onNodeWithText("Retry goal").performScrollTo().performClick()
        compose.awaitText("A week counts when it hits your 4-workout goal.")
        compose.onNodeWithText("Your weekly goal could not be read, so the targets below are the defaults.")
            .assertDoesNotExist()
    }

    @Test fun theWeeklyGoalDialogOpensOnDefaultsWhenTheGoalReadFailed() {
        api.on("$base/workout-goal", """{"detail":"boom"}""", 500)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Training consistency")
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Manage routines, plans & goal", substring = true).performScrollTo().performClick()
        // The button used to be enabled and open nothing at all.
        compose.onNodeWithText("Weekly goal").performScrollTo().performClick()
        compose.awaitText("Weekly training goal")
        compose.onNode(hasText("Workouts per week") and hasAnyAncestor(isDialog())).assertTextContains("3")
    }

    @Test fun classesRendersOneUpcomingCardCarryingAttendedAndCancel() {
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "classes", todayDate = day) }
        compose.awaitText("Vinyasa flow")
        // Exactly one card, one row for the booking, and both resolutions on it.
        Assert.assertEquals(1, compose.countOf("Upcoming classes"))
        Assert.assertEquals(1, compose.onAllNodesWithText("Vinyasa flow", substring = false).fetchSemanticsNodes().size)
        compose.onNodeWithText("Attended", substring = false).assertExists().assertHasClickAction()
        compose.onNodeWithText("Cancel", substring = false).assertExists().assertHasClickAction()
        // Opening the disclosure must not produce a second copy of either.
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.waitForIdle()
        Assert.assertEquals(1, compose.countOf("Upcoming classes"))
        compose.onAllNodesWithText("Attended", substring = false).assertCountEquals(1)
    }

    @Test fun cancellingAClassAsksFirstAndSendsTheCancelledResolution() {
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
        api.onMethod("$base/events/booked/resolve", "POST",
            """{"id":"booked","member_id":"mem-1","event_type":"class","title":"Vinyasa flow","scheduled_for":"2026-09-09T07:00:00Z","status":"cancelled"}""")
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "classes", todayDate = day) }
        compose.awaitText("Vinyasa flow")
        compose.onNodeWithText("Cancel", substring = false).performScrollTo().performClick()
        compose.awaitText("Cancel this class?")
        // The confirmation is the gate: nothing has been sent yet.
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
        compose.onNode(hasText("Cancel class") and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(10_000) {
            api.requestBodies.any { it.first == "POST" && it.second == "$base/events/booked/resolve" }
        }
        val sent = api.requestBodies.last { it.first == "POST" }.third
        Assert.assertEquals("cancelled", gson.fromJson(sent, EventResolve::class.java).status)
    }
}
