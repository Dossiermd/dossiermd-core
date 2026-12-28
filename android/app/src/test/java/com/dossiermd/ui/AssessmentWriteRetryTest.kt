package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class AssessmentWriteRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private lateinit var def: QuestionnaireDefOut
    private val receipt = """{"id":"assessment-1","member_id":"mem-1","questionnaire_key":"phq9","taken_on":"2026-09-08","answers":{"q9":3},"score":3,"max_score":3,"flags":[],"created_at":"2026-09-08T12:00:00Z"}"""
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","user_id":"user-1"}]""")
        api.on("$base/assessments", "[]")
        def = QuestionnaireDefOut("phq9", "Test questionnaire", "PHQ-9", "mental_health", "Symptoms", "Choose one answer.",
            disclaimer="Screening aid", citation="PHQ-9", max_score=3,
            bands=listOf(QuestionnaireBandOut(0,3,"Example band","none")),
            questions=listOf(QuestionnaireQuestionOut("q9", "One question", listOf(QuestionnaireOptionOut("Selected answer",3)))))
        api.on("$base/questionnaire-catalog", gson.toJson(QuestionnaireCatalogOut(listOf(def), CrisisResourcesOut("GB", emptyList(), "https://findahelpline.com", "Call emergency services in an emergency."))))
        api.onMethod("$base/assessments", "POST", "{}", 503)
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    /** The retained form's send runs on its ViewModel scope, which resumes on Robolectric's paused
     *  main looper; compose's waitUntil does not run that looper, so a wait on its outcome must. */
    private fun idleMain() = org.robolectric.shadows.ShadowLooper.idleMainLooper()

    // TWIN: iOS AssessmentLauncherTests / web TakeAssessmentDialog.test.tsx.
    @Test fun retainedLauncherUsesTheCurrentQuestionnaireOnEveryFreshOpening() = launcherSelection(false)
    @Test fun retainedLauncherCannotReplaceAnUnresolvedQuestionnaire() = launcherSelection(true)
    private fun launcherSelection(unresolved: Boolean) {
        val repo = api.repository()
        val other = def.copy(key = "fixture_b", name = "Second questionnaire", short_name = "Second",
            questions = listOf(QuestionnaireQuestionOut("b", "Second question", listOf(QuestionnaireOptionOut("Second answer", 1)))))
        compose.renderScreen {
            val visible = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
            val selected = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf<String?>(null) }
            // renderScreen hosts content in a Box: stacked, the second button covered the first,
            // so a click on "Take first" landed on "Take second".
            androidx.compose.foundation.layout.Column {
                androidx.compose.material3.Button(onClick = { selected.value = def.key; visible.value = true }) {
                    androidx.compose.material3.Text("Take first")
                }
                androidx.compose.material3.Button(onClick = { selected.value = other.key; visible.value = true }) {
                    androidx.compose.material3.Text("Take second")
                }
            }
            PersistedAssessmentDialog(repo, FAMILY_ID, "mem-1", listOf(def, other), selected.value,
                visible = visible.value, onDismiss = { visible.value = false }, onSaved = { visible.value = false })
        }
        compose.onNodeWithText("Take first").performClick()
        compose.awaitText("Selected answer")
        compose.onNodeWithText("Selected answer").performClick()
        if (unresolved) {
            compose.onNodeWithText("Save", substring = false).performClick()
            compose.awaitText(KEYED_WRITE_UNKNOWN)
        }
        compose.onNodeWithText("Cancel", substring = false).performClick()
        if (unresolved) compose.onNodeWithText("Leave form").performClick()
        compose.onNodeWithText("Take second").performClick()
        if (unresolved) {
            compose.awaitText(KEYED_WRITE_UNKNOWN)
            compose.onNodeWithText("Selected answer").assertIsSelected().assertIsNotEnabled()
            compose.onNodeWithText("Second answer").assertDoesNotExist()
            api.onMethod("$base/assessments", "POST", receipt, 201)
            compose.onNodeWithText("Retry", substring = false).performClick()
            compose.waitUntil(10_000) { api.createKeys("$base/assessments").size == 2 }
            api.assertOneCreateKey("$base/assessments")
            val bodies = api.requestBodies.filter { it.first == "POST" && it.second == "$base/assessments" }
            Assert.assertEquals(bodies[0].third, bodies[1].third)
        } else {
            compose.awaitText("Second answer")
            compose.onNodeWithText("Selected answer").assertDoesNotExist()
            compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
            compose.onNodeWithText("Second answer").performClick()
            api.onMethod("$base/assessments", "POST", receipt.replace("phq9", "fixture_b"), 201)
            compose.onNodeWithText("Save", substring = false).performClick()
            compose.waitUntil(10_000) { api.createKeys("$base/assessments").size == 1 }
            val body = gson.fromJson(api.requestBodies.last { it.first == "POST" && it.second == "$base/assessments" }.third, AssessmentCreate::class.java)
            Assert.assertEquals("fixture_b", body.questionnaire_key)
            Assert.assertEquals(mapOf("b" to 1), body.answers)
        }
    }

    // TWIN: Swift testClinicalAssessmentHelpRemainsEnabledDuringSaveAndRecovery / web locked-help test.
    @Test fun crisisHelpRemainsActionableWhileTheDraftIsLocked() {
        val release = java.util.concurrent.CountDownLatch(1)
        api.onMethodResponse("$base/assessments", "POST") {
            release.await(10, java.util.concurrent.TimeUnit.SECONDS)
            MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json").setBody("{}")
        }
        val flagged = def.copy(item_flags = listOf(QuestionnaireItemFlagOut("q9", 1, "severe", "Reach out", "Talk to someone", true)))
        val crisis = CrisisResourcesOut("GB", listOf(CrisisLineOut("Fixture line", "116 123", "Always")), "https://example.test/help", "Emergency guidance")
        val repo = api.repository()
        compose.renderScreen {
            PersistedAssessmentDialog(repo, FAMILY_ID, "mem-1", listOf(flagged), "phq9", crisis = crisis,
                onDismiss = {}, onSaved = {})
        }
        compose.awaitText("Selected answer")
        compose.onNodeWithText("Selected answer").performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        try {
            compose.onNodeWithText("Selected answer").assertIsNotEnabled()
            compose.onNodeWithText("116 123 · Fixture line").assertHasClickAction().assertIsEnabled()
            compose.onNodeWithText("Find a helpline near you").assertHasClickAction().assertIsEnabled()
        } finally { release.countDown() }
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("116 123 · Fixture line").assertIsEnabled().performScrollTo().performClick()
        val dial = org.robolectric.Shadows.shadowOf(org.robolectric.RuntimeEnvironment.getApplication()).nextStartedActivity
        Assert.assertEquals(android.content.Intent.ACTION_DIAL, dial.action)
        Assert.assertEquals("tel:116123", dial.dataString)
        compose.onNodeWithText("Find a helpline near you").performScrollTo().performClick()
        val intent = org.robolectric.Shadows.shadowOf(org.robolectric.RuntimeEnvironment.getApplication()).nextStartedActivity
        Assert.assertEquals("https://example.test/help", intent.dataString)
    }

    @Test fun trackFailureRetainsAnswersAndRetryUsesSameBody() = failedThenRetry(false)
    @Test fun personFailureRetainsAnswersAndRetryUsesSameBody() = failedThenRetry(true)
    @Test fun aLostResponseCannotBeReplacedByAnotherQuestionnaire() {
        val repo = api.repository()
        var saved = false
        compose.renderScreen {
            PersistedAssessmentDialog(repo, FAMILY_ID, "mem-1", listOf(def), "phq9",
                onDismiss = {}, onSaved = { saved = true })
        }
        compose.awaitText("Selected answer")
        compose.onNodeWithText("Selected answer").performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Selected answer").assertIsSelected().assertIsNotEnabled()
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
        api.onMethod("$base/assessments", "POST", receipt, 201)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.waitUntil(10_000) { idleMain(); saved }
        api.assertOneCreateKey("$base/assessments")
    }

    @Test fun missingReplayDropsTheKeyButKeepsAnswers() = definitiveDrop(404)
    @Test fun conflictingReplayDropsTheKeyButKeepsAnswers() = definitiveDrop(409)
    private fun definitiveDrop(status: Int) {
        api.onMethod("$base/assessments", "POST", "{}", status)
        val repo = api.repository()
        var saved = false
        compose.renderScreen {
            PersistedAssessmentDialog(repo, FAMILY_ID, "mem-1", listOf(def), "phq9",
                onDismiss = {}, onSaved = { saved = true })
        }
        compose.awaitText("Selected answer")
        compose.onNodeWithText("Selected answer").performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_SPENT)
        compose.onNodeWithText("Selected answer").assertIsSelected()
        api.onMethod("$base/assessments", "POST", receipt, 200)
        compose.onNodeWithText("Start a new entry").performClick()
        compose.onNodeWithText("Start new entry").performClick()
        Assert.assertEquals(1, api.createKeys("$base/assessments").size)
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.waitUntil(10_000) { idleMain(); saved }
        val keys = api.createKeys("$base/assessments")
        Assert.assertEquals(2, keys.size)
        Assert.assertNotEquals(keys[0], keys[1])
        val bodies = api.requestBodies.filter { it.first == "POST" && it.second == "$base/assessments" }
        Assert.assertEquals(bodies[0].third, bodies[1].third)
    }
    @Test fun aNewTakeGetsANewCreateKey() {
        api.onMethod("$base/assessments", "POST", receipt, 200)
        val repo = api.repository()
        compose.renderScreen {
            val visible = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(true) }
            androidx.compose.material3.Button(onClick = { visible.value = true }) {
                androidx.compose.material3.Text("New take")
            }
            if (visible.value) PersistedAssessmentDialog(repo, FAMILY_ID, "mem-1", listOf(def), "phq9",
                onDismiss = { visible.value = false }, onSaved = { visible.value = false })
        }
        repeat(2) { attempt ->
            if (attempt > 0) compose.onNodeWithText("New take").performClick()
            compose.awaitText("Selected answer")
            compose.onNodeWithText("Selected answer").performClick()
            compose.onNodeWithText("Save", substring = false).performClick()
            compose.waitUntil(10_000) { compose.onAllNodesWithText("Selected answer").fetchSemanticsNodes().isEmpty() }
        }
        val keys = api.createKeys("$base/assessments")
        Assert.assertEquals(2, keys.size)
        Assert.assertNotEquals(keys[0], keys[1])
    }
    private fun failedThenRetry(person: Boolean) {
        val repo = api.repository()
        compose.renderScreen {
            if (person) ScreenColumn("Person") { AssessmentsPersonSection(repo, FAMILY_ID, "mem-1", true) }
            else AssessmentsScreen(repo, testSession(), initialTakeKey = "phq9", todayDate=LocalDate.of(2026,9,8))
        }
        if (person) {
            compose.awaitText("Take questionnaire")
            compose.waitUntil(10_000) { compose.onAllNodes(hasText("Take questionnaire") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("Take questionnaire").performClick()
            compose.awaitText("Test questionnaire")
            compose.onNodeWithText("Test questionnaire").performClick()
        }
        compose.awaitText("Selected answer")
        compose.onNodeWithText("Selected answer").performClick()
        compose.onNodeWithText("Save", substring=false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Selected answer").assertIsSelected()
        Assert.assertEquals(1, api.requests.count { it == "POST $base/assessments" })
        api.onMethod("$base/assessments", "POST", receipt, 200, 1200)
        compose.onNodeWithText("Retry", substring=false).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled()
        compose.onNodeWithText(if(person) "Back" else "Cancel", substring=false).assertIsNotEnabled()
        compose.onNodeWithText("Selected answer").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Selected answer").fetchSemanticsNodes().isEmpty() }
        val bodies=api.requestBodies.filter { it.first == "POST" && it.second == "$base/assessments" }.map { it.third }
        Assert.assertEquals(2,bodies.size)
        Assert.assertEquals(bodies[0],bodies[1])
        val body=gson.fromJson(bodies.last(),AssessmentCreate::class.java)
        Assert.assertEquals("mem-1",body.member_id)
        Assert.assertEquals(mapOf("q9" to 3),body.answers)
        api.assertOneCreateKey("$base/assessments")
    }
    @Test fun trackRetakeFailureRetainsCadenceAndRetriesSameEvent() = retakeFailure(false)
    @Test fun personRetakeFailureRetainsCadenceAndRetriesSameEvent() = retakeFailure(true)
    private fun retakeFailure(person: Boolean) {
        api.onMethod("$base/assessments", "POST", receipt, 200)
        api.onMethod("$base/events", "POST", "{}", 503)
        val repo = api.repository()
        compose.renderScreen {
            if (person) ScreenColumn("Person") { AssessmentsPersonSection(repo, FAMILY_ID, "mem-1", true) }
            else AssessmentsScreen(repo, testSession(), initialTakeKey = "phq9", todayDate = LocalDate.of(2026,9,8))
        }
        if (person) {
            compose.awaitText("Take questionnaire")
            compose.waitUntil(10_000) { compose.onAllNodes(hasText("Take questionnaire") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("Take questionnaire").performClick()
            compose.awaitText("Test questionnaire")
            compose.onNodeWithText("Test questionnaire").performClick()
        }
        compose.awaitText("Selected answer")
        compose.onNodeWithText("Selected answer").performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Track PHQ-9 over time?")
        compose.onNodeWithText("Every 3 months").performClick()
        // The prompt's create is a keyed attempt: a 5xx is an unknown outcome.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        // The unknown create locks the cadence choices; Retry resends the frozen attempt.
        compose.onNodeWithText("Retry every 3 months").assertIsNotEnabled()
        compose.onNodeWithText("Retry", substring = false).assertIsEnabled()
        Assert.assertEquals(1, api.requests.count { it == "POST $base/events" })
        // A keyed create acknowledges only a real receipt (validateFormReceipt), not "{}".
        api.onMethod("$base/events", "POST", gson.toJson(EventOut("event-1", "mem-1", event_type = "assessment",
            scheduled_for = "2026-12-08", status = "scheduled", title = "Re-take PHQ-9", questionnaire_key = "phq9")), 200, 1200)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Scheduling…")
        compose.onNodeWithText("Scheduling…").assertIsNotEnabled()
        compose.onNodeWithText("Every month").assertIsNotEnabled()
        compose.onNodeWithText("No thanks").assertIsNotEnabled()
        compose.waitUntil(10_000) { idleMain(); compose.onAllNodesWithText("Track PHQ-9 over time?").fetchSemanticsNodes().isEmpty() }
        val bodies = api.requestBodies.filter { it.first == "POST" && it.second == "$base/events" }.map { it.third }
        Assert.assertEquals(2, bodies.size)
        Assert.assertEquals(bodies[0], bodies[1])
        val event = gson.fromJson(bodies.last(), EventCreate::class.java)
        Assert.assertEquals("mem-1", event.member_id)
        Assert.assertEquals("assessment", event.event_type)
        Assert.assertEquals("phq9", event.questionnaire_key)
        Assert.assertEquals(3, event.recurrence_interval)
        Assert.assertEquals("month", event.recurrence_unit)
        // Retrying the reminder must never submit the questionnaire again.
        Assert.assertEquals(1, api.requests.count { it == "POST $base/assessments" })
        // ...and it re-sends the prompt's Idempotency-Key, so a lost answer replays.
        api.assertOneCreateKey("$base/events")
    }

    @Test fun standaloneReminderCreateRetainsQuestionnaireAndExactCadence() = reminderRetry("POST")
    @Test fun standaloneReminderUpdateRetainsEventAndExactCadence() = reminderRetry("PATCH")
    @Test fun standaloneReminderRemoveRetainsEventAndDisablesPendingControls() = reminderRetry("DELETE")
    private fun reminderRetry(method: String) {
        val existing = EventOut("event-1", "mem-1", event_type = "assessment", scheduled_for = "2026-10-08",
            status = "scheduled", recurrence_interval = 1, recurrence_unit = "month", title = "Take PHQ-9", questionnaire_key = "phq9")
        api.on("$base/events", if (method == "POST") "[]" else gson.toJson(listOf(existing)))
        val path = "$base/events" + if (method == "POST") "" else "/event-1"
        api.onMethod(path, method, "{}", 503)
        val repo = api.repository()
        compose.renderScreen { AssessmentsScreen(repo, testSession()) }
        compose.awaitText("Reminders")
        compose.waitUntil(10_000) { compose.onAllNodes(hasText("Reminders") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Reminders").performClick()
        compose.awaitText("Test questionnaire")
        if (method != "POST") compose.waitUntil(10_000) { compose.onAllNodesWithText("Reminder set", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Test questionnaire").performClick()
        val action = if (method == "DELETE") "Remove reminder" else "Every 3 months"
        compose.onNodeWithText(action).performClick()
        // A create is a keyed attempt: a 5xx is an unknown outcome. Update and remove
        // keep their own copy.
        val error = when (method) {
            "DELETE" -> "Could not remove reminder. Try again."
            "POST" -> KEYED_WRITE_UNKNOWN
            else -> "Could not save reminder. Your schedule is still here. Try again."
        }
        compose.awaitText(error)
        if (method != "DELETE") compose.onNodeWithText("Selected schedule: Every 3 months").assertExists()
        api.onMethod(path, method, gson.toJson(existing), 200, 1200)
        // The unknown create locks its cadence choice; Retry resends the frozen attempt.
        compose.onNodeWithText(if (method == "POST") "Retry" else action, substring = false).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText(action).assertIsNotEnabled()
        compose.onNodeWithText("Cancel").assertIsNotEnabled()
        compose.onNodeWithText("← Choose a different questionnaire").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Assessment reminders").fetchSemanticsNodes().isEmpty() }
        val requests = api.requestBodies.filter { it.first == method && it.second == path }
        Assert.assertEquals(2, requests.size)
        Assert.assertEquals(requests[0].third, requests[1].third)
        if (method != "DELETE") {
            val event = gson.fromJson(requests.last().third, EventCreate::class.java)
            Assert.assertEquals("mem-1", event.member_id)
            Assert.assertEquals("phq9", event.questionnaire_key)
            Assert.assertEquals(3, event.recurrence_interval)
        }
        // A create retried after a failure re-sends the dialog's Idempotency-Key.
        if (method == "POST") api.assertOneCreateKey(path)
    }

    @Test fun assessmentDeleteRetainsConfirmationOnFailureAndDisablesPendingRepeat() {
        val assessment = AssessmentOut("assessment-1", "mem-1", "phq9", "2026-09-08", 3, 3,
            answers = mapOf("q9" to 3), created_at = "2026-09-08T12:00:00Z")
        api.on("$base/assessments", gson.toJson(listOf(assessment)))
        val path = "$base/assessments/assessment-1"
        api.onMethod(path, "DELETE", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { AssessmentsScreen(repo, testSession()) }
        compose.awaitText("History (1)")
        compose.onNodeWithText("History (1)").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Delete assessment of", substring = true).performScrollTo().performClick()
        compose.awaitText("Delete assessment?")
        compose.onNodeWithText("Delete", substring = false).performClick()
        compose.awaitText("Could not delete assessment. Try again.")
        api.onMethod(path, "DELETE", "{}", 200, 1200)
        compose.onNodeWithText("Delete", substring = false).performClick()
        // ConfirmDialog appends an ellipsis to the busy confirm label ("Delete…") rather
        // than the screen's own former gerund copy.
        compose.awaitText("Delete…")
        compose.onNodeWithText("Delete…").assertIsNotEnabled()
        compose.onNodeWithText("Cancel").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Delete assessment?").fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2, api.requests.count { it == "DELETE $path" })
    }

}
