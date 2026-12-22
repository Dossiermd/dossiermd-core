package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.SemanticsActions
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

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ExerciseGoalRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    @Before fun setup() {
        OfflineState.markOnline()
        ActivePerson.memberId = "mem-1"
        // Actual editor tests persist drafts; establish this fixture's empty state explicitly.
        runBlocking {
            val context = RuntimeEnvironment.getApplication()
            WorkoutDraftStore.clear(context)
            Assert.assertNull(WorkoutDraftStore.load(context))
        }
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya"}]""")
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
        api.onMethod("$base/workout-goal", "PUT", "{}", 503)
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }
    @Test fun goalFailureRetainsTargetsAndHeartRateOverrides() = retry(false)
    @Test fun darkLargeGoalFailureKeepsEveryFieldAndActionsReachable() = retry(true)
    private fun retry(large: Boolean) {
        val repo = api.repository()
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            // Pinned: the header renders "Week of <date>" behind the dialog, so an unpinned
            // today re-records this golden every Monday (test recipe gotcha 15).
            ExerciseScreen(repo, testSession(), todayDate = java.time.LocalDate.of(2026, 9, 8))
        }
        compose.awaitText("Workouts, goals & details")
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.settleFakeApi()
        compose.onNodeWithText("Manage routines, plans & goal", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Weekly goal").performScrollTo().performClick()
        compose.awaitText("Weekly training goal")
        val changes = mapOf("Workouts per week" to "5", "Active minutes per week" to "210",
            "Max heart rate (optional)" to "182", "Resting heart rate (optional)" to "58")
        changes.forEach { (label, value) -> compose.onNodeWithText(label).performScrollTo().performTextReplacement(value) }
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Could not save your goal. Your changes are still here. Try again.")
        changes.forEach { (label, value) ->
            compose.onNodeWithText(label).performScrollTo().assertTextContains(value)
        }
        // Error is now pinned beside Save and visible without scrolling.
        compose.onNodeWithText("Could not save your goal. Your changes are still here. Try again.").assertIsDisplayed()
        compose.onAllNodesWithText("Resume", substring = false).assertCountEquals(0)
        compose.captureDialog(if (large) "exercise-goal-retry-dark-large" else "exercise-goal-retry-light")
        api.onMethod("$base/workout-goal", "PUT", gson.toJson(WorkoutGoalOut("mem-1")), 200, 1200)
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled()
        compose.onNodeWithText("Cancel").assertIsNotEnabled()
        changes.keys.forEach { compose.onNodeWithText(it).assertIsNotEnabled() }
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Weekly training goal").fetchSemanticsNodes().isEmpty() }
        val bodies = api.requestBodies.filter { it.first == "PUT" && it.second == "$base/workout-goal" }.map { it.third }
        Assert.assertEquals(2, bodies.size)
        Assert.assertEquals(bodies[0], bodies[1])
        val goal = gson.fromJson(bodies.last(), WorkoutGoalUpdate::class.java)
        Assert.assertEquals(5, goal.weekly_sessions_target)
        Assert.assertEquals(210, goal.weekly_active_minutes_target)
        Assert.assertEquals(182, goal.max_hr_override)
        Assert.assertEquals(58, goal.resting_hr)
        Assert.assertTrue(api.requestUrls.filter { it.contains("workout-goal") }.all { it.contains("member_id=mem-1") })
    }

    @Test fun alreadyOpenGoalEditorGatesSaveOnLiveConnectivityAndKeepsFieldsUntilAcknowledgement() {
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = java.time.LocalDate.of(2026, 9, 8)) }
        compose.awaitText("Workouts, goals & details")
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.settleFakeApi()
        compose.onNodeWithText("Manage routines, plans & goal", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Weekly goal").performScrollTo().performClick()
        compose.awaitText("Weekly training goal")
        compose.onNodeWithText("Active minutes per week").performScrollTo().performTextReplacement("210")
        compose.runOnIdle { OfflineState.markOffline(1L) }
        val save = compose.onNodeWithText("Save", substring = false)
        save.assertIsNotEnabled()
        val reason = compose.onNodeWithText("Saving needs a connection. Your draft stays here.")
        reason.assertIsDisplayed().assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
        Assert.assertTrue(reason.fetchSemanticsNode().boundsInRoot.bottom <= save.fetchSemanticsNode().boundsInRoot.top)
        save.performSemanticsAction(SemanticsActions.OnClick) { it() }
        Assert.assertTrue(api.requestBodies.none { it.first == "PUT" })
        compose.onNodeWithText("Active minutes per week").assertTextContains("210")
        api.onMethod("$base/workout-goal", "PUT", gson.toJson(WorkoutGoalOut("mem-1")), 200, 1200)
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText("Save", substring = false).assertIsEnabled().performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Weekly training goal").assertExists()
        compose.onNodeWithText("Active minutes per week").assertTextContains("210")
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Weekly training goal").fetchSemanticsNodes().isEmpty() }
        val body = gson.fromJson(api.requestBodies.single { it.first == "PUT" }.third, WorkoutGoalUpdate::class.java)
        Assert.assertEquals(210, body.weekly_active_minutes_target)
    }

}
