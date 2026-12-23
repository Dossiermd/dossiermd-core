package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ExerciseCreationRetryTest {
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
        api.on("$base/workout-routines", gson.toJson(listOf(RoutineOut("routine-1", "Strength A", member_id = "mem-1"))))
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    private fun render() {
        val repo = api.repository()
        // A fixed day: the header's "Week of …" is in the plan dialog's golden, which otherwise
        // changed every Monday.
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = java.time.LocalDate.of(2026, 9, 21)) }
        compose.awaitText("Workouts, goals & details")
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.settleFakeApi()
    }
    @Test fun planFailureRetainsNameNotesAndRoutineDayMapping() {
        val path = "$base/workout-plans"
        api.onMethod(path, "POST", "{}", 503)
        // PlansCard is absent until the independent routines request supplies a routine.
        // Keep that request asynchronous even on a warm full-suite worker.
        api.on("$base/workout-routines", gson.toJson(listOf(RoutineOut("routine-1", "Strength A", member_id = "mem-1"))), bodyDelayMs = 500)
        render()
        compose.onNodeWithText("Manage routines, plans & goal", substring = true).performScrollTo().performClick()
        val newPlan = hasClickAction() and isEnabled() and
            (hasText("New plan", substring = false) or hasAnyDescendant(hasText("New plan", substring = false)))
        compose.waitUntil(10_000) {
            compose.onAllNodes(newPlan, useUnmergedTree = true).fetchSemanticsNodes().size == 1
        }
        compose.onNode(newPlan, useUnmergedTree = true).performScrollTo().performClick()
        compose.awaitText("New training plan")
        compose.onNodeWithText("Plan name (e.g. PPL)").performTextInput("Three day rotation")
        compose.onNodeWithText("Notes (optional)").performTextInput("Alternate with rest")
        compose.onNodeWithText("Day 1 label").performTextReplacement("Strength day")
        compose.onNode(hasText("Strength A") and hasAnyAncestor(isDialog())).performScrollTo().performClick()
        compose.onNodeWithText("Add day").performScrollTo().performClick()
        compose.onNodeWithText("Create", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Plan name (e.g. PPL)").performScrollTo().assertTextContains("Three day rotation")
        compose.onNodeWithText("Day 1 label").performScrollTo().assertTextContains("Strength day")
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN).performScrollTo()
        compose.captureDialog("exercise-plan-create-retry-error")
        api.onMethod(path, "POST", gson.toJson(WorkoutPlanOut("plan-1", "Three day rotation")), 200, 1200)
        compose.retryUnknownWrite()
        compose.awaitText("Creating…")
        compose.onNodeWithText("Creating…").assertIsNotEnabled()
        compose.onNodeWithText("Cancel").assertIsNotEnabled()
        compose.onNodeWithText("Add day").assertIsNotEnabled()
        compose.onNodeWithText("Plan name (e.g. PPL)").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("New training plan").fetchSemanticsNodes().isEmpty() }
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == path }
        Assert.assertEquals(2, writes.size)
        Assert.assertEquals(writes[0].third, writes[1].third)
        val body = gson.fromJson(writes.last().third, WorkoutPlanCreate::class.java)
        Assert.assertEquals("Alternate with rest", body.notes)
        Assert.assertEquals(listOf(WorkoutPlanDayDto("Strength day", "routine-1"), WorkoutPlanDayDto("Day 2")), body.days)
    }
    @Test fun embeddedReadinessFailureRetainsAnswersWithoutSavingWorkout() {
        val def = QuestionnaireDefOut("readiness_checkin", "Readiness check-in", "Readiness", "fitness", "Readiness", "Choose one answer.",
            disclaimer = "Check-in", citation = "Test", max_score = 3,
            bands = listOf(QuestionnaireBandOut(0,3,"Example band","none")),
            questions = listOf(QuestionnaireQuestionOut("q1", "How do you feel?", listOf(QuestionnaireOptionOut("Ready",3)))))
        api.on("$base/questionnaire-catalog", gson.toJson(QuestionnaireCatalogOut(listOf(def), CrisisResourcesOut("GB", emptyList(), "https://findahelpline.com", "Call emergency services in an emergency."))))
        val path = "$base/assessments"
        api.onMethod(path, "POST", "{}", 503)
        render()
        compose.onNodeWithText("Start workout", substring = false).performScrollTo().performClick()
        compose.awaitText("How ready are you today?")
        compose.onNodeWithText("How ready are you today?").performClick()
        compose.awaitText("Ready")
        compose.onNodeWithText("Ready", substring = false).performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Ready", substring = false).assertIsSelected()
        api.onMethod(path, "POST", "{}", 200, 1200)
        compose.retryUnknownWrite()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Ready", substring = false).assertIsNotEnabled()
        compose.waitUntil(20_000) {
            api.requestBodies.count { it.first == "POST" && it.second == path } == 2 &&
                compose.onAllNodesWithText("How do you feel?").fetchSemanticsNodes().isEmpty()
        }
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == path }
        Assert.assertEquals(2, writes.size)
        Assert.assertEquals(writes[0].third, writes[1].third)
        Assert.assertEquals("mem-1", gson.fromJson(writes.last().third, AssessmentCreate::class.java).member_id)
        api.assertOneCreateKey(path)
        Assert.assertFalse(api.requests.any { it == "POST $base/workout-sessions" })
    }
}
