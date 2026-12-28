package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.EventOut
import com.google.gson.Gson
import java.time.LocalDate
import org.junit.After
import org.junit.Before
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class CalendarEventActionsUiTest {
    @get:Rule val compose = createComposeRule()
    private var api: FakeApi? = null

    @Before fun online() { OfflineState.markOnline(); compose.waitForIdle() }
    @After fun close() { api?.stop(); OfflineState.markOnline(); compose.waitForIdle() }

    @Test fun supplementDatesBelongToTheRegimenSchedule() {
        val event = EventOut(
            id = "supplement-reminder", member_id = "mem-1", event_type = "supplement",
            scheduled_for = "2026-12-01", status = "scheduled", title = "Take supplement",
        )
        compose.renderScreen {
            EventDetailBody(event, today = "2026-10-12", onResolve = {}, onEdit = {},
                onDelete = {}, onReschedule = {})
        }
        compose.onNodeWithText("Reschedule", substring = false).assertDoesNotExist()
        compose.onNodeWithText("New date").assertDoesNotExist()
        compose.onNodeWithText("Delete", substring = false).assertExists()
    }

    @Test fun onlyACustomReminderIsMarkedDoneOnItsDay() {
        var event by mutableStateOf(EventOut(
            id = "custom", member_id = "mem-1", event_type = "other", is_reminder = true,
            scheduled_for = "2026-10-12", status = "scheduled", title = "Water filter",
        ))
        val answers = mutableListOf<String>()
        compose.renderScreen {
            EventDetailBody(event, today = "2026-10-12", onResolve = { answers += it }, onEdit = {},
                onDelete = {}, onReschedule = {})
        }
        compose.onNodeWithText("Mark done", substring = false).performClick()
        compose.runOnIdle { assertEquals(listOf("completed"), answers); event = event.copy(is_reminder = false) }
        compose.onNodeWithText("Mark done", substring = false).assertDoesNotExist()
    }

    @Test fun aTypeEditedRegimenReminderHasNoRescheduleOpener() {
        val event = EventOut(
            id = "edited-reminder", member_id = "mem-1", event_type = "medication",
            scheduled_for = "2026-12-01", status = "scheduled", title = "Take medication",
            supplement_id = "regimen-1",
        )
        compose.renderScreen {
            EventDetailBody(event, today = "2026-10-12", onResolve = {}, onEdit = {},
                onDelete = {}, onReschedule = {})
        }
        compose.onNodeWithText("Reschedule", substring = false).assertDoesNotExist()
        compose.onNodeWithText("New date").assertDoesNotExist()
    }

    @Test fun aRegimenLinkHidesAnAlreadyOpenDatePanel() {
        var event by mutableStateOf(EventOut(
            id = "edited-reminder", member_id = "mem-1", event_type = "medication",
            scheduled_for = "2026-12-01", status = "scheduled", title = "Take medication",
        ))
        compose.renderScreen {
            EventDetailBody(event, today = "2026-10-12", onResolve = {}, onEdit = {},
                onDelete = {}, onReschedule = {})
        }
        compose.onNodeWithText("Reschedule", substring = false).performClick()
        compose.onNodeWithText("New date").assertExists()
        compose.runOnIdle { event = event.copy(supplement_id = "regimen-1") }
        compose.waitForIdle()
        compose.onNodeWithText("Reschedule", substring = false).assertDoesNotExist()
        compose.onNodeWithText("New date").assertDoesNotExist()
    }

    @Test fun aDocumentLinkHidesReschedule() = linkedReschedule("document_id")

    @Test fun aTreatmentLinkHidesReschedule() = linkedReschedule("treatment_cycle_id")

    @Test fun aPrivateMarkerHidesRescheduleAfterTheDocumentLinkIsCleared() =
        linkedReschedule("exclude_from_processing", "true")

    private fun linkedReschedule(link: String, value: String = "\"linked-1\"") {
        val linked = Gson().fromJson("""{"id":"linked-event","member_id":"mem-1","event_type":"medication","scheduled_for":"2026-12-01","status":"scheduled","title":"Visit","$link":$value}""", EventOut::class.java)
        var event by mutableStateOf(linked)
        compose.renderScreen {
            EventDetailBody(event, today = "2026-10-12", onResolve = {}, onEdit = {},
                onDelete = {}, onReschedule = {})
        }
        compose.onNodeWithText("Reschedule", substring = false).assertDoesNotExist()
        compose.onNodeWithText("New date").assertDoesNotExist()
        compose.runOnIdle {
            event = EventOut(id = "linked-event", member_id = "mem-1", event_type = "medication",
                scheduled_for = "2026-12-01", status = "scheduled", title = "Visit")
        }
        compose.waitForIdle()
        compose.onNodeWithText("Reschedule", substring = false).performClick()
        compose.onNodeWithText("New date").assertExists()
        compose.runOnIdle { event = linked }
        compose.waitForIdle()
        compose.onNodeWithText("Reschedule", substring = false).assertDoesNotExist()
        compose.onNodeWithText("New date").assertDoesNotExist()
    }

    @Test fun aDeleteFailureNamesTheDeleteAndKeepsTheDetailOpen() {
        val base = "families/$FAMILY_ID"
        val fake = FakeApi().on("$base/members", "[]")
            .on("$base/usage", "{\"hide_past_reminders\":true}")
            .on("$base/events", """[{"id":"event-1","member_id":"mem-1","title":"Appointment","event_type":"appointment","status":"scheduled","scheduled_for":"2026-12-01"}]""")
            .onMethod("$base/events/event-1", "DELETE", "<html>proxy failure</html>", statusCode = 500)
        api = fake
        val repo = fake.repository()
        compose.renderScreen(heightDp = 1200) {
            CalendarScreen(repo, testSession(), {}, today = LocalDate.parse("2026-10-12"))
        }
        compose.awaitText("Appointment")
        compose.onAllNodes(hasText("Appointment") and hasClickAction()).onFirst().performScrollTo().performClick()
        compose.awaitText("Delete")
        compose.onNodeWithText("Delete", substring = false).performClick()
        compose.onNodeWithText("Tap again to delete").performClick()
        val failure = "Could not delete this event. Try again."
        compose.awaitText(failure)
        compose.onNode(hasText(failure) and hasAnyAncestor(isDialog())).assertIsDisplayed()
        compose.onNodeWithText("Tap again to delete").assertExists()
        compose.onNodeWithText("Could not save this event. Try again.").assertDoesNotExist()
    }

    private val moved = com.google.gson.JsonParser.parseString(
        listOf("../tests/fixtures", "../../tests/fixtures").map { java.io.File(it, "event_moved_v1.json") }
            .first { it.exists() }.readText()).asJsonObject
    private val movedMessage = moved["detail"].asJsonObject["message"].asString

    /** Another device moved the visit while this list still shows its old date. The first answer is lost. */
    private fun answerAMovedVisit() {
        val base = "families/$FAMILY_ID"
        fun visit(day: String) = """[{"id":"event-1","member_id":"mem-1","title":"Appointment","event_type":"appointment","status":"scheduled","scheduled_for":"$day"}]"""
        var sent = 0
        val fake = FakeApi().on("$base/members", "[]")
            .on("$base/usage", "{\"hide_past_reminders\":true}")
            .on("$base/events", visit("2026-12-01"))
            .onMethodResponse("$base/events/event-1/resolve", "POST") {
                if (sent++ == 0) okhttp3.mockwebserver.MockResponse().setResponseCode(502).setBody("<html>bad gateway</html>")
                else okhttp3.mockwebserver.MockResponse().setResponseCode(moved["status"].asInt)
                    .setHeader("Content-Type", "application/json").setBody("""{"detail":${moved["detail"]}}""")
            }
        api = fake
        val repo = fake.repository()
        compose.renderScreen(heightDp = 1200) {
            CalendarScreen(repo, testSession(), {}, today = LocalDate.parse("2026-10-12"))
        }
        compose.awaitText("Appointment")
        compose.onAllNodes(hasText("Appointment") and hasClickAction()).onFirst().performScrollTo().performClick()
        compose.awaitText("Cancel event")
        compose.onNodeWithText("Cancel event", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText(movedMessage)
        compose.onNodeWithText("Start a new entry").assertDoesNotExist()
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
        fake.on("$base/events", visit("2026-12-08"))
    }

    @Test fun aMovedVisitSaysSoAndRefreshReadsItAgain() {
        answerAMovedVisit()
        compose.onNodeWithText(moved["action"].asString, substring = false).performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText(movedMessage).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Start a new entry?").assertDoesNotExist()
        compose.awaitText("When: ${fmtDate("2026-12-08")}")
    }

    @Test fun aMovedVisitClosesWithoutAskingToLeave() {
        answerAMovedVisit()
        compose.onNodeWithText("Close", substring = false).performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText(movedMessage).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Leave form").assertDoesNotExist()
    }

    @Test fun aClosedQuestionnaireShowsTheServerRefusalInTheOpenDetail() {
        val message = "This questionnaire isn't available for new assessments."
        rescheduleFailure(422, """{"detail":"$message"}""", message)
    }

    @Test fun aRescheduleThatFailsAtAGatewayKeepsTheDialogAndSaysTheSaveIsUnconfirmed() {
        // A keyed create whose outcome is unknown: the copy says so and Retry resends the same key.
        rescheduleFailure(500, "<html>proxy failure</html>", KEYED_WRITE_UNKNOWN)
    }

    private fun rescheduleFailure(status: Int, body: String, serverMessage: String) {
        val base = "families/$FAMILY_ID"
        val fake = FakeApi().on("$base/members", "[]")
            .on("$base/usage", "{\"hide_past_reminders\":true}")
            .on("$base/events", """[{"id":"mem8-reminder","member_id":"mem-1","title":"Take MEM8","questionnaire_key":"mem8","event_type":"assessment","status":"scheduled","scheduled_for":"2026-12-01"}]""")
            .onMethod("$base/events", "POST", body, statusCode = status)
        api = fake
        val repo = fake.repository()
        compose.renderScreen(heightDp = 1200) {
            CalendarScreen(repo, testSession(), {}, today = LocalDate.parse("2026-10-12"))
        }
        compose.awaitText("Take MEM8")
        compose.onAllNodes(hasText("Take MEM8") and hasClickAction()).onFirst().performScrollTo().performClick()
        compose.awaitText("Reschedule")
        compose.onNodeWithText("Reschedule", substring = false).performClick()
        compose.onNodeWithContentDescription("New date picker").performClick()
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction()).performTextInput("12012026")
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.onNodeWithText("Reschedule", substring = false).performClick()
        compose.awaitText(serverMessage)
        compose.onNode(hasText(serverMessage) and hasAnyAncestor(isDialog())).assertIsDisplayed()
        compose.onNodeWithText("New date").assertExists()
    }
}
