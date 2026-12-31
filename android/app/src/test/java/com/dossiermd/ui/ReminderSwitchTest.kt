package com.dossiermd.ui

import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.isToggleable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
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

/** Each reminder is turned on and off in the Reminders list, and the page says "none" only when
 *  that is true. TWIN: web ReminderSchedules.test.tsx ↔ iOS ReminderSwitchTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ReminderSwitchTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private fun sleep(remind: Boolean) =
        """{"id":"e1","member_id":"mem-1","event_type":"sleep","is_reminder":true,"remind":$remind,"title":"Log your sleep","scheduled_for":"2026-06-22","scheduled_time":"22:00","status":"scheduled","recurrence_interval":1,"recurrence_unit":"day"}"""
    private fun dose(remind: Boolean) =
        """{"id":"s1","member_id":"mem-1","kind":"medication","name":"Verapamil","frequency":"daily","active":true,"started_on":"2026-06-01","reminder_times":${if (remind) "[\"08:00\"]" else "[]"},"schedule":{"pattern":"daily","slots":[{"label":"morning","time":null}],"remind":$remind}}"""
    private fun course(armed: Boolean, status: String = "active") =
        """{"id":"t1","member_id":"mem-1","started_on":"2026-06-01","cycle_length_days":21,"status":"$status","regimen":"Infusion course","reminders_event_id":${if (armed) "\"e9\"" else "null"}}"""

    @Before fun setup() {
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/events", "[]").on("$base/supplements", "[]").on("$base/treatment-cycles", "[]")
            .on("$base/notifications", "[]").on("$base/usage", "{}")
    }
    @After fun close() { api.stop() }

    private fun open(role: String = "owner") = compose.renderScreen(heightDp = 1600) {
        RemindersScreen(api.repository(), testSession(role = role), todayDate = LocalDate.of(2026, 6, 22))
    }
    private fun switchFor(name: String) = compose.onNodeWithContentDescription("Remind about $name")
    private fun patched(path: String): JsonObject {
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.first == "PATCH" && it.second == path } }
        return JsonParser.parseString(api.requestBodies.last { it.first == "PATCH" && it.second == path }.third).asJsonObject
    }

    @Test fun anEventReminderTurnsOffAndOnInTheList() {
        api.on("$base/events", "[${sleep(true)}]").onMethod("$base/events/e1", "PATCH", sleep(false))
        open()
        compose.awaitText("Log your sleep")
        assertTrue(api.requestUrls.any { "/events?" in it && "include_off=true" in it })
        switchFor("Log your sleep").assertIsOn()
        api.on("$base/events", "[${sleep(false)}]")
        switchFor("Log your sleep").performClick()
        assertEquals("""{"remind":false}""", patched("$base/events/e1").toString())
        compose.waitForIdle()
        switchFor("Log your sleep").assertIsOff()
        // An off reminder is listed, but it is not upcoming.
        compose.onNodeWithText("Upcoming and past reminders").performClick()
        compose.awaitText("No upcoming or past reminders.")
    }

    @Test fun aDoseReminderTurnsOnAtItsOwnTime() {
        api.on("$base/supplements", "[${dose(false)}]").onMethod("$base/supplements/s1", "PATCH", dose(true))
        open()
        compose.awaitText("Verapamil")
        switchFor("Verapamil").assertIsOff()
        api.on("$base/supplements", "[${dose(true)}]")
        switchFor("Verapamil").performClick()
        val schedule = patched("$base/supplements/s1").getAsJsonObject("schedule")
        assertTrue(schedule.get("remind").asBoolean)
        assertEquals("08:00", schedule.getAsJsonArray("slots")[0].asJsonObject.get("time").asString)
        compose.waitForIdle()
        switchFor("Verapamil").assertIsOn()
    }

    @Test fun aTreatmentReminderTurnsOn() {
        api.on("$base/treatment-cycles", "[${course(false)}]").onMethod("$base/treatment-cycles/t1/reminders", "POST", course(true))
        open()
        compose.awaitText("Infusion course")
        api.on("$base/treatment-cycles", "[${course(true)}]")
        switchFor("Infusion course").performClick()
        compose.waitUntilShowing(10_000) { "POST $base/treatment-cycles/t1/reminders" in api.requests }
        compose.waitForIdle()
        switchFor("Infusion course").assertIsOn()
    }

    @Test fun aRefusedSwitchGoesBackAndSaysWhy() {
        api.on("$base/events", "[${sleep(false)}]")
            .onMethod("$base/events/e1", "PATCH", """{"detail":"This questionnaire is no longer offered."}""", 422)
        open()
        compose.awaitText("Log your sleep")
        switchFor("Log your sleep").performClick()
        compose.awaitText("Log your sleep: This questionnaire is no longer offered.")
        switchFor("Log your sleep").assertIsOff()
    }

    @Test fun aCourseTheServerCantRemindAboutHasNoSwitch() {
        val past = """{"id":"t2","member_id":"mem-1","started_on":"2020-01-01","cycle_length_days":21,"cycles_planned":2,"status":"active","regimen":"Past course"}"""
        api.on("$base/treatment-cycles", "[${course(false, "paused")},$past]")
        open()
        compose.awaitText("Paused")
        compose.awaitText("No upcoming day")
        assertFalse(compose.onAllNodes(isToggleable()).fetchSemanticsNodes().isNotEmpty())
    }

    @Test fun theCalendarOpensAnOffReminderByIdButDoesNotListIt() {
        api.on("$base/events", "[${sleep(false)}]")
        var resolved: String? = null
        compose.renderScreen(heightDp = 1600) {
            CalendarScreen(api.repository(), testSession(), onOpenReminders = {}, initialEventId = "e1",
                onInitialEventResolved = { resolved = it.id }, today = LocalDate.of(2026, 6, 22))
        }
        compose.waitUntilShowing(10_000) { resolved == "e1" }
        compose.awaitText("Reminder: Off")
        compose.awaitText("0 events · 0 overdue")
    }

    @Test fun noSwitchWhereAReminderCantBeChanged() {
        api.on("$base/supplements", """[{"id":"s1","member_id":"mem-1","kind":"medication","name":"Ibuprofen","frequency":"as_needed","active":true}]""")
            .on("$base/treatment-cycles", "[${course(false, "completed")}]")
        open()
        compose.awaitText("Ibuprofen")
        compose.awaitText("As needed")
        compose.awaitText("Finished")
        compose.onNode(isToggleable()).assertDoesNotExist()
    }

    @Test fun aViewerSeesTheStateWithoutASwitch() {
        api.on("$base/events", "[${sleep(false)}]")
        open(role = "viewer")
        compose.awaitText("Log your sleep")
        compose.onNodeWithText("Off").assertExists()
        compose.onNode(isToggleable()).assertDoesNotExist()
    }

    @Test fun saysNoRemindersOnlyWhenEveryListWasRead() {
        api.on("$base/treatment-cycles", "{}", 503)
        open()
        compose.awaitText("Treatment reminders couldn't be loaded.")
        assertEquals(0, compose.countOf("No reminders set up."))
        api.on("$base/treatment-cycles", "[]")
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("No reminders set up.")
        assertFalse(compose.countOf("Treatment reminders couldn't be loaded.") > 0)
    }

    @Test fun aListedReminderIsNeverFollowedByNone() {
        api.on("$base/supplements", "[${dose(false)}]")
        open()
        compose.awaitText("Verapamil")
        compose.waitForIdle()
        assertEquals(0, compose.countOf("No reminders set up."))
        assertEquals(0, compose.countOf("No upcoming or past reminders."))
    }

    @Test fun offlineTheSwitchesWaitForAConnection() {
        api.on("$base/events", "[${sleep(true)}]")
        open()
        compose.awaitText("Log your sleep")
        try {
            compose.runOnIdle { OfflineState.markOffline(123L) }
            compose.awaitText("Connect to turn reminders on or off.")
            switchFor("Log your sleep").assertIsNotEnabled()
        } finally {
            compose.runOnIdle { OfflineState.markOnline() }
        }
    }
}
