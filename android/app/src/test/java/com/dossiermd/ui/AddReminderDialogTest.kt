package com.dossiermd.ui

import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** "Add reminder" asks what it is for. TWIN: web AddReminderDialog.test.tsx ↔ iOS AddReminderDialogTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class AddReminderDialogTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val event = """{"id":"e1","member_id":"mem-2","event_type":"other","title":"Water filter","scheduled_for":"2026-06-22","status":"scheduled"}"""

    @Before fun setup() {
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true},{"id":"mem-2","display_name":"Tom"}]""")
            .on("$base/events", "[]").onMethod("$base/events", "POST", event)
            .on("$base/notifications", "[]").on("$base/treatment-cycles", "[]").on("$base/usage", "{}")
            .on("$base/supplements", """[{"id":"s1","member_id":"mem-2","kind":"medication","name":"Metformin","frequency":"daily","active":true}]""")
    }
    @After fun close() { api.stop() }

    private fun openForTom() {
        compose.renderScreen(heightDp = 1600) {
            RemindersScreen(api.repository(), testSession(), todayDate = LocalDate.of(2026, 6, 22))
        }
        compose.awaitText("Metformin")
        compose.onNodeWithText("Add").performClick()
        compose.awaitText("What is it for?")
        compose.awaitText("Tom")
        choose("Tom")
    }
    private fun inDialog(text: String) = hasText(text) and hasClickAction() and hasAnyAncestor(isDialog())
    private fun choose(text: String) = compose.onNode(inDialog(text)).performClick()
    private fun posted(): JsonObject {
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.first == "POST" && it.second == "$base/events" } }
        return JsonParser.parseString(api.requestBodies.last { it.first == "POST" && it.second == "$base/events" }.third).asJsonObject
    }

    @Test fun aCustomReminderKeepsThePersonAndRepeatsDaily() {
        openForTom()
        choose("Custom")
        compose.awaitText("Without a time, it shows all day.")
        assertEquals(0, compose.countOf("Remind days before"))
        compose.onNodeWithText("Save").assertIsNotEnabled()
        compose.onNodeWithText("Title").performScrollTo().performTextInput("Water filter")
        compose.onNodeWithText("Save").performClick()
        val body = posted()
        assertEquals("mem-2", body.get("member_id").asString)
        assertEquals("other", body.get("event_type").asString)
        assertTrue(body.get("is_reminder").asBoolean)
        assertEquals("2026-06-22", body.get("scheduled_for").asString)
        assertEquals(1, body.get("recurrence_interval").asInt)
        assertEquals("day", body.get("recurrence_unit").asString)
        assertEquals(0, body.get("reminder_days_before").asInt)
    }

    @Test fun anAppointmentIsNotAReminder() {
        openForTom()
        choose("Appointment")
        compose.awaitText("Add event")
        assertEquals(0, compose.countOf("Medication"))
        compose.onNodeWithText("Title").performScrollTo().performTextInput("Eye test")
        compose.onNodeWithText("Save").performClick()
        val body = posted()
        assertEquals("mem-2", body.get("member_id").asString)
        assertEquals("appointment", body.get("event_type").asString)
        assertFalse(body.has("is_reminder"))
        assertFalse(body.has("recurrence_interval"))
    }

    @Test fun aMedicationOpensItsOwnScheduleAndMakesNoEvent() {
        openForTom()
        choose("Medication")
        compose.awaitText("Which medication?")
        compose.waitUntilShowing(10_000) { compose.onAllNodes(inDialog("Metformin")).fetchSemanticsNodes().isNotEmpty() }
        choose("Metformin")
        compose.awaitText("Edit medication")
        assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    @Test fun aSupplementOpensItsOwnScheduleAndMakesNoEvent() {
        openForTom()
        api.on("$base/supplements", """[{"id":"s2","member_id":"mem-2","kind":"supplement","name":"Vitamin D","frequency":"daily","active":true}]""")
        choose("Supplement")
        compose.awaitText("Which supplement?")
        compose.waitUntilShowing(10_000) { compose.onAllNodes(inDialog("Vitamin D")).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(inDialog("Add supplement")).assertExists()
        choose("Vitamin D")
        compose.awaitText("Edit supplement")
        assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    @Test fun aSleepReminderIsReadyToSave() {
        openForTom()
        choose("Sleep")
        compose.awaitText("Log your sleep")
        assertEquals(0, compose.countOf("Remind days before"))
        assertEquals(0, compose.countOf("Appointment"))
        compose.onNodeWithText("Save").performClick()
        val body = posted()
        assertEquals("mem-2", body.get("member_id").asString)
        assertEquals("sleep", body.get("event_type").asString)
        assertEquals("Log your sleep", body.get("title").asString)
        assertEquals("22:00", body.get("scheduled_time").asString)
        assertEquals("day", body.get("recurrence_unit").asString)
        assertEquals(0, body.get("reminder_days_before").asInt)
    }

    @Test fun aFailedMedicationReadIsNotAnEmptyList() {
        openForTom()
        api.on("$base/supplements", "{}", 503)
        choose("Medication")
        compose.awaitText("Couldn’t load medications.")
        assertEquals(0, compose.countOf("No medications yet."))
        compose.onNodeWithText("Try again").assertExists()
    }
}
