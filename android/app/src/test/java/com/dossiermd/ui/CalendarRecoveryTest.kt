package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.EventOut
import okhttp3.RequestBody
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.theme.ThemeMode
import kotlinx.coroutines.awaitCancellation
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class CalendarRecoveryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        api = FakeApi().on("$base/events", "{}", statusCode = 503)
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert"}]""")
            .on("$base/usage", """{"hide_past_reminders":true}""")
    }
    @After fun stop() = api.stop()
    @Test fun visibleRetryRecoversEventsWithoutRereadingRosterOrUsage() = recover(false)
    @Test fun darkDoubleTextKeepsRecoveryAndCalendarActionsReachable() = recover(true)
    private fun recover(large: Boolean) {
        val repo = api.repository()
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            CalendarScreen(repo, testSession(), {}, today = java.time.LocalDate.parse("2026-09-09"))
        }
        compose.awaitText("Couldn't load the calendar. Try again.")
        compose.onNodeWithText("pull again later", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Retry calendar").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Add an event").assertIsDisplayed()
        compose.onNodeWithText("Month view").assertIsDisplayed()
        compose.capture(if (large) "calendar-recovery-dark-large" else "calendar-recovery-light")
        val retry = compose.onNodeWithText("Retry calendar").fetchSemanticsNode().config[androidx.compose.ui.semantics.SemanticsActions.OnClick].action!!
        api.on("$base/events", """[{"id":"event-1","member_id":"mem-1","title":"Cardiology follow-up","event_type":"appointment","status":"scheduled","scheduled_for":"2026-09-12","scheduled_time":"10:30"}]""", bodyDelayMs = 1500)
        compose.runOnIdle { retry(); retry() }
        compose.awaitText("Loading calendar…")
        compose.onNodeWithText("Retry calendar").assertDoesNotExist()
        compose.awaitText("Cardiology follow-up")
        compose.awaitText("Robert")
        compose.onNodeWithText("Couldn't load the calendar. Try again.").assertDoesNotExist()
        assertEquals(2, api.requests.count { it == "GET $base/events" })
        assertEquals(1, api.requests.count { it == "GET $base/members" })
        assertEquals(1, api.requests.count { it == "GET $base/usage" })
        assertTrue(api.requests.all { it.startsWith("GET ") })
        compose.capture(if (large) "calendar-recovered-dark-large" else "calendar-recovered-light")
    }

    @Test fun calendarKeepsUnavailableMem8ReminderDeletable() = removeMem8Reminder(false)
    @Test fun reminderSchedulesKeepUnavailableMem8ReminderDeletable() = removeMem8Reminder(true)

    private fun removeMem8Reminder(reminders: Boolean) {
        val path = "$base/events/mem8-reminder"
        api.on("$base/events", """[{"id":"mem8-reminder","member_id":"mem-1","title":"Take MEM8","questionnaire_key":"mem8","event_type":"assessment","status":"scheduled","scheduled_for":"2026-09-12","recurrence_interval":6,"recurrence_unit":"month"}]""")
            .onMethod(path, "DELETE", "", statusCode = 204)
        val repo = api.repository()
        compose.renderScreen {
            if (reminders) RemindersScreen(repo, testSession(), todayDate = java.time.LocalDate.parse("2026-09-09"))
            else CalendarScreen(repo, testSession(), {}, today = java.time.LocalDate.parse("2026-09-09"))
        }
        compose.awaitText("Take MEM8")
        compose.onAllNodes(hasText("Take MEM8") and hasClickAction()).onFirst().performScrollTo().performClick()
        compose.awaitText("Delete")
        compose.onNodeWithText("Delete", substring = false).performClick()
        compose.awaitText("Tap again to delete")
        api.on("$base/events", "[]")
        compose.onNodeWithText("Tap again to delete").performClick()
        compose.waitUntilShowing { api.requests.count { it == "DELETE $path" } == 1 }
        compose.onNodeWithText("Undo", substring = false).assertDoesNotExist()
    }

    /**
     * A resolve the network never answers must not hold the detail dialog. `mutate` gates every
     * exit on `mutating`, and OkHttp's socket timers end neither a DNS black hole nor a trickling
     * link, so the dialog sat busy — no buttons, no Close — for as long as the link stayed up. It
     * is now bounded at [OfflinePolicy.FORM_WRITE_DEADLINE_MS] on the composition's virtual clock;
     * the outcome is unknown, so the retry must replay the same Idempotency-Key.
     */
    @Test fun aResolveThatNeverAnswersFreesTheDialogAtTheFormDeadline() {
        val keys = java.util.Collections.synchronizedList(mutableListOf<String?>())
        val bodies = java.util.Collections.synchronizedList(mutableListOf<String>())
        api.on("$base/events", """[{"id":"event-1","member_id":"mem-1","title":"Cardiology follow-up","event_type":"appointment","status":"scheduled","scheduled_for":"2026-09-05","reminder_days_before":0}]""")
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            // The retained attempt dispatches its frozen bytes, so this is the overload that is called.
            override suspend fun resolveEvent(familyId: String, eventId: String, body: RequestBody, idempotencyKey: String?): EventOut {
                bodies += okio.Buffer().also(body::writeTo).readUtf8()
                keys += idempotencyKey
                awaitCancellation()
            }
        })
        compose.renderScreen { CalendarScreen(repo, testSession(), {}, today = java.time.LocalDate.parse("2026-09-09")) }
        compose.awaitText("Cardiology follow-up")
        fun attend() {
            compose.awaitText("Attended")
            compose.onNodeWithText("Attended").performClick()
        }
        fun expire(calls: Int) {
            compose.waitUntilShowing(10_000) { keys.size == calls }
            compose.advanceVirtualTime(OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2_000)
            assertEquals("still in flight before the deadline", 0, compose.countOf(KEYED_WRITE_UNKNOWN))
            compose.advanceVirtualTime(4_000)
            compose.awaitText(KEYED_WRITE_UNKNOWN)
        }
        compose.onAllNodes(hasText("Cardiology follow-up") and hasClickAction()).onFirst().performClick()
        attend()
        expire(1)
        // The dialog is free again (Close works) and offers Retry, which replays the first request's key.
        compose.onNodeWithText("Close").assertIsEnabled()
        compose.retryUnknownWrite()
        expire(2)
        assertNotNull(keys[0])
        assertEquals("a retry after an unknown outcome replays", keys[0], keys[1])
        assertEquals("for the day tapped", """{"status":"completed","scheduled_for":"2026-09-05"}""", bodies[0])
        assertEquals(bodies[0], bodies[1])
        compose.onNodeWithText("Close").assertIsEnabled().performClick()
        // An unconfirmed save asks before it is left (the attempt is kept, not erased).
        compose.onNodeWithText("Leave form").performClick()
        compose.waitUntilShowing(10_000) { compose.countOf("Attended") == 0 }
        assertEquals(0, api.requests.count { it.startsWith("POST ") })
    }

    /**
     * The event moved while its dialog was open. After the refusal is reviewed the dialog shows the
     * new day, and a refused attempt keeps that day: the draft still held the day first opened, so
     * the next tap answered for the old one.
     */
    @Test fun aMovedEventIsAnsweredForTheDayOnScreen() {
        fun list(day: String) = """[{"id":"event-1","member_id":"mem-1","title":"Cardiology follow-up","event_type":"appointment","status":"scheduled","scheduled_for":"$day","reminder_days_before":0}]"""
        val bodies = java.util.Collections.synchronizedList(mutableListOf<String>())
        api.on("$base/events", list("2026-09-05"))
            .onMethodResponse("$base/events/event-1/resolve", "POST") { request ->
                bodies += request.body.readUtf8()
                okhttp3.mockwebserver.MockResponse().setResponseCode(if (bodies.size == 1) 409 else 422)
                    .setHeader("Content-Type", "application/json").setBody("""{"detail":"refused"}""")
            }
        compose.renderScreen { CalendarScreen(api.repository(), testSession(), {}, today = java.time.LocalDate.parse("2026-09-09")) }
        compose.awaitText("Cardiology follow-up")
        compose.onAllNodes(hasText("Cardiology follow-up") and hasClickAction()).onFirst().performClick()
        compose.awaitText("Attended")
        compose.onNodeWithText("Attended").performClick()
        compose.awaitText("Start a new entry")
        api.on("$base/events", list("2026-09-08"))
        compose.onNodeWithText("Start a new entry").performClick()
        compose.onNodeWithText("Start new entry", substring = false).performClick()
        compose.waitUntilShowing(10_000) { compose.onAllNodes(hasText(fmtDate("2026-09-08"), substring = true) and hasAnyAncestor(isDialog())).fetchSemanticsNodes().isNotEmpty() }
        for (calls in 2..3) {
            compose.onNodeWithText("Attended").performClick()
            compose.waitUntilShowing(10_000) { bodies.size == calls }
            compose.waitUntilShowing(10_000) { runCatching { compose.onNodeWithText("Attended").assertIsEnabled() }.isSuccess }
        }
        assertEquals(
            listOf("2026-09-05", "2026-09-08", "2026-09-08"),
            bodies.map { com.google.gson.JsonParser.parseString(it).asJsonObject["scheduled_for"].asString },
        )
    }
}
