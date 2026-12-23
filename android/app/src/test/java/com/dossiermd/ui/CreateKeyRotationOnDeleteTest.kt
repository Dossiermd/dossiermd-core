package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The old scenario here - a create commits but its answer is lost, the recovery re-read shows the
 * landed row, the user deletes it (Clear reminder / Edit schedule) and the next create re-sends the
 * old key, which the server answers 404 because it replays a receipt of a deleted resource - is
 * UNREACHABLE by design now: an unknown create locks the surface on its
 * frozen request, and the only way on is Retry under the SAME key. The three tests that drove the
 * rotation are retired as superseded; this one pins the lock that makes them so.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CreateKeyRotationOnDeleteTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val events = "$base/events"

    @Before fun setup() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi()
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
        DateFormatPrefs.clear()
    }

    @Test fun whileAReminderCreateIsUnknownClearAndEditScheduleAreDisabledAndOnlyRetryIsOffered() {
        val older = """{"id":"sleep-0","member_id":"mem-1","title":"Log your sleep","event_type":"sleep","status":"scheduled","scheduled_for":"2026-09-14","scheduled_time":"07:00","recurrence_interval":1,"recurrence_unit":"day","reminder_days_before":0}"""
        val landed = """{"id":"sleep-1","member_id":"mem-1","title":"Log your sleep","event_type":"sleep","status":"scheduled","scheduled_for":"2026-09-14","scheduled_time":"22:00","recurrence_interval":1,"recurrence_unit":"day","reminder_days_before":0}"""
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/sleep-entries", "[]")
            .on(events, "[$older]")
            .onMethod(events, "POST", landed, statusCode = 201)
            // The create commits on the server and its answer is lost on the way back.
            .loseResponses(events)
        val repo = api.repository()
        compose.renderScreen(heightDp = 900) { SleepScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("No sleep logged yet")
        compose.onNodeWithText("Reminders", substring = false).performScrollTo().performClick()
        compose.awaitText("Remind me to log sleep")

        compose.onNodeWithText("Set reminder", substring = false).performScrollTo().performClick()
        compose.awaitText("Retry reminder")
        compose.awaitText(KEYED_WRITE_UNKNOWN)

        // The surface is locked on the frozen request: the existing reminder cannot be cleared, the
        // schedule cannot be edited, and a second create is not offered under a new key.
        compose.awaitText("Clear reminder")
        compose.onNodeWithText("Clear reminder", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Edit schedule", substring = false).assertIsNotEnabled()
        compose.onNode(hasText("Retry reminder", substring = false) and hasClickAction()).assertExists()
        assertEquals("one send so far; Retry resends under the same key", 1, api.requests.count { it == "POST $events" })
    }
}
