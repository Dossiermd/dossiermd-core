package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.ui.theme.ThemeMode
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SleepReminderRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val family = "families/$FAMILY_ID"
    private val events = "$family/events"

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$family/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$family/sleep-entries", "[]")
        api.on(events, "[]")
    }

    @After fun cleanup() {
        api.stop()
        ActivePerson.memberId = null
    }

    private fun open(scale: Float = 1f) {
        compose.renderScreen(
            heightDp = 900,
            fontScale = scale,
            theme = if (scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT,
        ) {
            SleepScreen(api.repository(), testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("No sleep logged yet")
        // Reminders is the foot row now, not a header toggle button.
        compose.onNodeWithText("Reminders", substring = false).performScrollTo().performClick()
        compose.awaitText("Remind me to log sleep")
    }

    @Test fun anOffReminderIsTurnedOnAgain() {
        val row = { on: Boolean -> """[{"id":"e1","member_id":"mem-1","event_type":"sleep","remind":$on,"title":"Log your sleep","scheduled_for":"2026-06-22","scheduled_time":"22:00","status":"scheduled","recurrence_interval":1,"recurrence_unit":"day"}]""" }
        api.on(events, row(false)).onMethod("$events/e1", "PATCH", row(true).trim('[', ']'))
        open()
        compose.awaitText("Turn on")
        api.on(events, row(true))
        compose.onNodeWithText("Turn on", substring = false).performScrollTo().performClick()
        compose.waitUntil(10_000) { api.requestBodies.any { it.first == "PATCH" && it.third == """{"remind":true}""" } }
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Turn on").fetchSemanticsNodes().isEmpty() }
        Assert.assertTrue(api.createKeys(events).isEmpty())
    }

    @Test fun aRefusedReminderCanBeChangedAndSetAgainUnderTheSameKey() {
        api.onMethod(events, "POST", """{"detail":"Check the fictional schedule"}""", 422)
        open()
        compose.onNodeWithText("Set reminder", substring = false).performScrollTo().performClick()
        compose.awaitText("Check the fictional schedule")
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
        compose.onNode(hasText("Specific days", substring = false) and hasClickAction()).performSemanticsAction(SemanticsActions.OnClick)
        compose.awaitText("Mon")
        compose.onNode(hasText("Mon", substring = false) and hasClickAction()).performSemanticsAction(SemanticsActions.OnClick)
        compose.onNodeWithText("Set reminder", substring = false).performScrollTo().assertIsEnabled().performClick()
        compose.waitUntil(10_000) { api.createKeys(events).size == 2 }
        val bodies = api.requestBodies.filter { it.first == "POST" && it.second == events }.map { it.third }
        Assert.assertTrue(bodies[1].contains("\"recurrence_weekdays\":\"0\""))
        Assert.assertEquals(1, api.createKeys(events).distinct().size)
    }

    @Test fun failedCreateKeepsExactWeekdayScheduleForRetryAtDoubleText() {
        api.onMethod(events, "POST", "{}", 503)
        open(2f)

        val modeRow = hasScrollAction() and
            hasAnyDescendant(hasText("Every day", substring = false)) and
            hasAnyDescendant(hasText("Specific days", substring = false))
        compose.onAllNodes(modeRow).onLast().performTouchInput { swipeLeft() }
        compose.onNode(hasText("Specific days", substring = false) and hasClickAction()).performSemanticsAction(SemanticsActions.OnClick)
        compose.awaitText("Mon")
        compose.onNode(hasText("Mon", substring = false) and hasClickAction()).performSemanticsAction(SemanticsActions.OnClick)
        compose.onNode(hasText("Wed", substring = false) and hasClickAction()).performSemanticsAction(SemanticsActions.OnClick)
        compose.onNodeWithText("Set reminder", substring = false).assertIsEnabled().performScrollTo().performClick()

        // A 5xx may hide a committed reminder, so the keyed create reports UNKNOWN and
        // Retry replays the frozen schedule under the same key (asserted below).
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Mon", substring = false).assertIsNotEnabled()
        // UNKNOWN locks the card (its own "Retry reminder" button included); the recovery
        // message's Retry is the one way to resend the frozen create.
        compose.onNodeWithText("Retry reminder", substring = false).performScrollTo().assertIsDisplayed().assertIsNotEnabled()
        compose.onNodeWithText("Retry", substring = false).performScrollTo().assertIsDisplayed().assertIsEnabled()
        // The rest of the screen is still there — a failed create did not navigate away.
        compose.onNodeWithText("No sleep logged yet", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Reminders", substring = false).assertIsDisplayed()
        compose.capture("sleep-reminder-save-failed-large")

        val saved = """{"id":"sleep-1","member_id":"mem-1","title":"Log your sleep","event_type":"sleep","status":"scheduled","scheduled_for":"2026-09-14","scheduled_time":"22:00","recurrence_interval":1,"recurrence_unit":"week","recurrence_weekdays":"0,2","reminder_days_before":0}"""
        api.onMethod(events, "POST", saved, 200, 1200)
        api.on(events, "[$saved]")
        compose.onNodeWithText("Retry", substring = false).performScrollTo().performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…", substring = false).assertIsNotEnabled()
        compose.awaitText("Mon, Wed at ${fmtTime("22:00")}")

        val bodies = api.requestBodies.filter { it.first == "POST" && it.second == events }.map { it.third }
        Assert.assertEquals(2, bodies.size)
        Assert.assertEquals(bodies[0], bodies[1])
        Assert.assertTrue(bodies[1].contains("\"recurrence_weekdays\":\"0,2\""))
        Assert.assertTrue(bodies[1].contains("\"scheduled_time\":\"22:00\""))
        // The retry replays the first create if its answer was lost; the card outlives a landed
        // write, so the next reminder it sets is a new create with a new key.
        val first = api.assertOneCreateKey(events)
        compose.onNodeWithText("Set reminder", substring = false).performScrollTo().performClick()
        compose.waitUntil(10_000) { api.createKeys(events).size == 3 }
        Assert.assertNotEquals(first, api.createKeys(events).last())
    }

    @Test fun failedClearKeepsReminderAndRetriesOnlyItsId() {
        val saved = """{"id":"sleep-1","member_id":"mem-1","title":"Log your sleep","event_type":"sleep","status":"scheduled","scheduled_for":"2026-09-14","scheduled_time":"22:00","recurrence_interval":1,"recurrence_unit":"week","recurrence_weekdays":"0,2","reminder_days_before":0}"""
        api.on(events, "[$saved]")
        api.onMethod("$events/sleep-1", "DELETE", "{}", 503)
        open()

        compose.awaitText("Clear reminder")
        compose.onNodeWithText("Clear reminder", substring = false).performScrollTo().performClick()
        compose.awaitText("Could not clear the sleep reminder. Try again.")
        compose.onNodeWithText("Log your sleep", substring = false).assertExists()
        compose.onNodeWithText("Retry clear", substring = false).performScrollTo().assertIsDisplayed().assertIsEnabled()
        // The rest of the screen is still there — a failed clear did not navigate away.
        compose.onNodeWithText("No sleep logged yet", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Reminders", substring = false).assertIsDisplayed()
        compose.capture("sleep-reminder-clear-failed")

        api.onMethod("$events/sleep-1", "DELETE", "", 204)
        api.on(events, "[]")
        compose.onNodeWithText("Retry clear", substring = false).performScrollTo().performClick()
        // The error goes as soon as the retry is tapped, so wait for the second delete and for the row to go too.
        compose.waitUntilShowing(20_000) {
            api.requestBodies.count { it.first == "DELETE" } == 2 &&
                compose.onAllNodesWithText("Retry clear", substring = false).fetchSemanticsNodes().isEmpty() &&
                compose.onAllNodesWithText("Clear reminder", substring = false).fetchSemanticsNodes().isEmpty()
        }
        val deletes = api.requestBodies.filter { it.first == "DELETE" }
        Assert.assertEquals(listOf("$events/sleep-1", "$events/sleep-1"), deletes.map { it.second })
    }

    /**
     * A failed (or pending) events read must not collapse into
     * the same "Off" the row shows for a landed read with genuinely nothing scheduled —
     * "no data" is said only after a successful read. The row stays tappable
     * either way.
     */
    @Test fun failedEventsReadSaysCouldntCheckNeverOff() {
        api.onMethod(events, "GET", "{}", 500, bodyDelayMs = 250)
        compose.renderScreen(heightDp = 900) {
            SleepScreen(api.repository(), testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("No sleep logged yet")
        // The entries read can land before the independent events read settles.
        compose.awaitText("Couldn't check")
        compose.onNodeWithText("Couldn't check", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Off", substring = false).assertDoesNotExist()
        // Still tappable — opens the reminder card despite the failed read.
        compose.onNodeWithText("Reminders", substring = false).performClick()
        compose.awaitText("Remind me to log sleep")
    }
}
