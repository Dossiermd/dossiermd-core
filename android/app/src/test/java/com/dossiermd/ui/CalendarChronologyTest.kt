package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CalendarChronologyTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("families/$FAMILY_ID/members", "[]")
        val times = listOf("21:00", "12:00", "09:00", null)
        val rows = times.mapIndexed { i, time -> """{"id":"e$i","member_id":"m","title":"Event $i","event_type":"appointment","status":"scheduled","scheduled_for":"2026-10-08"${time?.let { ",\"scheduled_time\":\"$it\"" } ?: ""}}""" }
        api.on("families/$FAMILY_ID/events", rows.joinToString(",", "[", "]"))
    }
    @After fun close() { api.stop(); OfflineState.markOnline() }
    @Test fun monthOrdersOccurrencesByClockEvenWhenRecurrenceStartedOnDifferentDays() {
        api.on("families/$FAMILY_ID/events", """[
            {"id":"late","member_id":"m","title":"Evening dose","event_type":"supplement","status":"scheduled","scheduled_for":"2026-10-07","scheduled_time":"21:00","recurrence_interval":1,"recurrence_unit":"day"},
            {"id":"early","member_id":"m","title":"Morning dose","event_type":"supplement","status":"scheduled","scheduled_for":"2026-10-08","scheduled_time":"09:00","recurrence_interval":1,"recurrence_unit":"day"}
        ]""")
        val repo = api.repository()
        compose.renderScreen(heightDp = 1600) { CalendarScreen(repo, testSession(), onOpenReminders = {}, today = LocalDate.of(2026, 10, 8)) }
        compose.awaitText("Morning dose")
        compose.onNodeWithText("Month view").performClick()
        // The view switch recomposes after the tap: asserting at once found neither view's rows on a slow
        // runner (CI, 2026-11-05). Both events also exist in the Agenda view, so waiting for them alone would
        // return before the switch; the toggle reads "Agenda view" only once Month view is showing.
        compose.awaitText("Agenda view")
        compose.awaitText("Morning dose")
        compose.awaitText("Evening dose")
        val morning = compose.onNodeWithText("Morning dose", useUnmergedTree = true).fetchSemanticsNode().boundsInRoot.top
        val evening = compose.onNodeWithText("Evening dose", useUnmergedTree = true).fetchSemanticsNode().boundsInRoot.top
        assertTrue("Today's occurrences must sort 09:00 before 21:00 regardless of recurrence start", morning < evening)
    }

    @Test fun agendaUsesClockOrderWithUntimedEventsLast() {
        val repo = api.repository()
        compose.renderScreen(heightDp = 1600) { CalendarScreen(repo, testSession(), onOpenReminders = {}, today = LocalDate.of(2026, 10, 8)) }
        compose.awaitText("Event 0")
        val y = listOf(2, 1, 0, 3).map { compose.onNodeWithText("Event $it", useUnmergedTree = true).fetchSemanticsNode().boundsInRoot.top }
        assertTrue("Agenda should show 09:00, 12:00, 21:00, then untimed: $y", y.zipWithNext().all { (a, b) -> a < b })
    }
}
