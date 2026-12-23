package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.github.takahirom.roborazzi.captureRoboImage
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ExerciseRoutineCatalogRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    @Before fun setup() {
        // These fixtures start without a resumable workout; editor tests persist drafts.
        kotlinx.coroutines.runBlocking {
            val context = org.robolectric.RuntimeEnvironment.getApplication()
            WorkoutDraftStore.clear(context)
            Assert.assertNull(WorkoutDraftStore.load(context))
        }
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya"}]""")
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    private fun render() {
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession()) }
        compose.awaitText("Workouts, goals & details")
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.settleFakeApi()
    }
    @Test fun saveAsNewRoutineFailureKeepsWorkoutAndRetriesSameExerciseBody() {
        val routine = RoutineOut("routine-1", "Strength A", member_id = "mem-1",
            exercises = listOf(RoutineExerciseDto(name = "Squat", sets = listOf(RoutineSetDto(weight = 50.0, reps = 8)))))
        api.on("$base/workout-routines", gson.toJson(listOf(routine)))
        api.onMethod("$base/workout-routines", "POST", "{}", 503)
        render()
        compose.onNodeWithText("Manage routines, plans & goal", substring = true).performScrollTo().performClick()
        compose.awaitText("Strength A")
        compose.onNodeWithText("Start", substring = false).performScrollTo().performClick()
        compose.awaitText("Workout in progress")
        compose.onNodeWithText("Workout name").performTextReplacement("Strength B")
        compose.onNodeWithText("Save as new routine").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Workout name").performScrollTo().assertTextContains("Strength B")
        compose.captureDialog("exercise-save-routine-retry-error")
        api.onMethod("$base/workout-routines", "POST", gson.toJson(routine.copy(id = "routine-2", name = "Strength B")), 200, 1200)
        compose.retryUnknownWrite()
        compose.onNodeWithText("Save as new routine").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Close the workout editor").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodes(hasText("Save as new routine") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == "$base/workout-routines" }
        Assert.assertEquals(2, writes.size); Assert.assertEquals(writes[0].third, writes[1].third)
        val body = gson.fromJson(writes.last().third, RoutineCreate::class.java)
        Assert.assertEquals("Strength B", body.name); Assert.assertEquals(50.0, body.exercises.single().sets.single().weight)
        Assert.assertFalse(api.requests.any { it == "POST $base/workout-sessions" })
    }
    @Test fun customCatalogFailureRetainsChoicesWithoutAddingUnsavedExercise() {
        val path = "$base/exercise-catalog"
        api.onMethod(path, "POST", "{}", 503)
        render()
        compose.onNodeWithText("Start workout", substring = false).performScrollTo().performClick()
        compose.awaitText("Search exercises to add")
        compose.onNodeWithText("Search exercises to add").performScrollTo().performTextInput("Balance hold")
        compose.awaitText("Add \"Balance hold\" as custom")
        compose.onNodeWithText("Add \"Balance hold\" as custom").performScrollTo().performClick()
        compose.awaitText("Add “Balance hold”")
        compose.onNode(hasText("Duration", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.onNodeWithText("Add", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Duration", substring = false).assertIsSelected()
        // No silently-created workout exercise row while catalogue persistence failed.
        compose.onAllNodesWithText("Remove exercise").assertCountEquals(0)
        compose.onNode(isDialog() and hasAnyDescendant(hasText("Add “Balance hold”")))
            .captureRoboImage("src/test/snapshots/exercise-custom-catalog-retry-error.png", SCREENSHOT_OPTIONS)
        api.onMethod(path, "POST", gson.toJson(ExerciseCatalogItemOut("custom-1", "Balance hold", measurement_type = "duration", is_custom = true)), 200, 1200)
        compose.retryUnknownWrite()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled()
        compose.onNode(hasText("Cancel") and hasAnyAncestor(isDialog())).assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Add “Balance hold”").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Remove exercise").assertExists()
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == path }
        Assert.assertEquals(2, writes.size); Assert.assertEquals(writes[0].third, writes[1].third)
        Assert.assertEquals("duration", gson.fromJson(writes.last().third, ExerciseCatalogItemOut::class.java).measurement_type)
    }
}
