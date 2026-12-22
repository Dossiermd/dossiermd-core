package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import org.robolectric.RuntimeEnvironment
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ExerciseDeleteRetryTest {
    // Queue Retrofit resumptions onto the test scheduler. The legacy unconfined rule can
    // dispose a Dialog composition directly on the OkHttp response thread.
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val day = LocalDate.of(2026,9,8)
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        // Other actual editor tests persist drafts in the shared DataStore. This fixture has
        // no in-progress workout; explicitly establish that state before the screen loads it.
        runBlocking {
            val context = RuntimeEnvironment.getApplication()
            WorkoutDraftStore.clear(context)
            Assert.assertNull(WorkoutDraftStore.load(context))
        }
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya"}]""")
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    @Test fun workoutDeleteFailureRetainsExactConfirmationAndRetry() = retry("workout")
    @Test fun routineDeleteFailureRetainsExactConfirmationAndRetry() = retry("routine")
    @Test fun planDeleteFailureIsReadableAndRecoverableInDarkLargeText() = retry("plan", true)
    private fun retry(kind: String, large: Boolean = false) {
        val collection = when (kind) { "workout" -> "workout-sessions"; "routine" -> "workout-routines"; else -> "workout-plans" }
        val path = "$base/$collection/target-1"
        val fixture = when (kind) {
            "workout" -> gson.toJson(listOf(WorkoutSessionOut("target-1", "mem-1", day.toString(), title = "Morning strength", duration_min = 35.0)))
            "routine" -> gson.toJson(listOf(RoutineOut("target-1", "Morning strength", member_id = "mem-1")))
            else -> gson.toJson(listOf(WorkoutPlanOut("target-1", "Morning strength", member_id = "mem-1")))
        }
        api.on("$base/$collection", fixture)
        api.onMethod(path, "DELETE", "{}", 503)
        val repo = api.repository()
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            ExerciseScreen(repo, testSession(), todayDate = day)
        }
        compose.awaitText("Workouts, goals & details")
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.settleFakeApi()
        if (kind != "workout") compose.onNodeWithText("Manage routines, plans & goal", substring = true).performScrollTo().performClick()
        // The shell/details header can finish before this kind's independent data request.
        val deleteAction = hasClickAction() and isEnabled() and
            (hasText("Delete", substring = false) or hasAnyDescendant(hasText("Delete", substring = false)))
        compose.waitUntil(10_000) {
            compose.onAllNodes(deleteAction, useUnmergedTree = true).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(deleteAction, useUnmergedTree = true).performScrollTo().performClick()
        compose.awaitText("Delete $kind")
        fun confirm() = compose.onNode(hasText("Delete", substring = false) and hasAnyAncestor(isDialog()))
        confirm().performClick()
        compose.awaitText("Could not delete $kind. Try again.")
        compose.onNode(hasText("Morning strength", substring = true) and hasAnyAncestor(isDialog())).assertExists()
        compose.onAllNodesWithText("Resume", substring = false).assertCountEquals(0)
        // The page behind the dialog draws its day navigator only once that section's own read lands,
        // and a section landing above the row moves the scroll the tap left, so re-anchor on the row.
        compose.awaitText("Prev")
        compose.onAllNodes(deleteAction and hasAnyAncestor(isDialog()).not(), useUnmergedTree = true)[0].performScrollTo()
        compose.captureDialog("exercise-delete-$kind-error" + if (large) "-dark-large" else "")
        Assert.assertEquals(1, api.requests.count { it == "DELETE $path" })
        api.onMethod(path, "DELETE", "{}", 200, 1200)
        api.on("$base/$collection", "[]")
        confirm().performClick()
        compose.awaitText("Deleting…")
        compose.onNodeWithText("Deleting…").assertIsNotEnabled()
        compose.onNodeWithText("Cancel").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Delete $kind").fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2, api.requests.count { it == "DELETE $path" })
        Assert.assertEquals(listOf("DELETE $path", "DELETE $path"), api.requests.filter { it.startsWith("DELETE ") })
    }
}
