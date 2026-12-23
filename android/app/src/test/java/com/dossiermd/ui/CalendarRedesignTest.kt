package com.dossiermd.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performClick
import com.dossiermd.ui.theme.ThemeMode
import org.junit.After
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
class CalendarRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() {
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[
            {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
            {"id":"mem-2","display_name":"Nadia Ellison"}
        ]""")
        api.on("families/$FAMILY_ID/events", """[
            {"id":"e1","member_id":"mem-2","title":"Annual bloods","event_type":"test","status":"scheduled","scheduled_for":"2026-08-12"},
            {"id":"e2","member_id":"mem-1","title":"Cardiology follow-up","event_type":"appointment","status":"scheduled","scheduled_for":"2026-09-12","scheduled_time":"10:30","location":"Dr Aline Vasquez"},
            {"id":"e3","member_id":"mem-2","title":"Dental check","event_type":"appointment","status":"scheduled","scheduled_for":"2026-09-26","scheduled_time":"15:40","location":"Northgate Dental"},
            {"id":"e4","member_id":"mem-1","title":"Repeat prescription due","event_type":"appointment","status":"scheduled","scheduled_for":"2026-10-02"},
            {"id":"e5","member_id":"mem-1","title":"Cardiology consult","event_type":"appointment","status":"completed","scheduled_for":"2026-07-28"},
            {"id":"e6","member_id":"mem-1","title":"Old sleep reminder","event_type":"sleep","status":"scheduled","scheduled_for":"2026-07-01"}
        ]""")
    }
    @After fun teardown() = api.stop()

    @Test fun `calendar phone date groups`() {
        render("screen-calendar")
        compose.shows("5 events · 1 overdue")
        // Natural-case semantics text (the uppercase-semantics fix in `SectionLabel`).
        compose.shows("Overdue")
        compose.shows("Upcoming")
        compose.shows("Past")
        compose.onNodeWithText("Annual bloods").performClick()
        compose.shows("Attended")
        compose.shows("Missed")
    }
    @Test fun `calendar dark phone`() = render("screen-calendar-dark", ThemeMode.DARK)
    @Test fun `calendar enlarged phone`() = render("screen-calendar-large-text", fontScale = 2f)
    @Test fun `calendar month switch preserves agenda`() {
        render("screen-calendar-month-switch", capture = false)
        compose.onNodeWithText("Month view").performClick()
        compose.shows("Agenda view")
        compose.shows("August 2026")
        compose.capture("screen-calendar-month-switch")
        compose.onNodeWithText("Agenda view").performClick()
        compose.shows("Month view")
        compose.shows("Annual bloods")
        compose.shows("5 events · 1 overdue")
    }

    @Test fun `month dates inspect empty and single event without writes`() {
        render("unused", capture = false)
        compose.onNodeWithText("Month view").performClick()
        compose.onNodeWithTag("date-2026-08-12").performClick()
        compose.shows("1 event")
        compose.onNodeWithText("Go back").performClick()
        compose.onNodeWithTag("date-2026-08-13").performClick()
        compose.shows("0 events")
        compose.onNodeWithText("Go back").performClick()
        org.junit.Assert.assertTrue(api.requests.none {
            it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ")
        })
    }

    private fun render(
        name: String,
        theme: ThemeMode = ThemeMode.LIGHT,
        fontScale: Float = 1f,
        capture: Boolean = true,
    ) {
        val repo = api.repository()
        var expectedOverdueInk = androidx.compose.ui.graphics.Color.Unspecified
        compose.renderScreen(heightDp = 900, theme = theme, fontScale = fontScale) {
            expectedOverdueInk = com.dossiermd.ui.theme.toneColor(com.dossiermd.ui.theme.Tone.CLAY)
            CalendarScreen(repo, testSession(), onOpenReminders = {}, today = java.time.LocalDate.parse("2026-08-29"))
        }
        compose.awaitText("Annual bloods")
        compose.awaitText("Nadia Ellison")
        compose.awaitText("Robert Ellison")
        compose.onNodeWithText("Add an event").assertIsDisplayed().assertIsEnabled()
        val layouts = mutableListOf<androidx.compose.ui.text.TextLayoutResult>()
        compose.onAllNodesWithText("12", substring = false, useUnmergedTree = true).onFirst()
            .performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.GetTextLayoutResult) { it(layouts) }
        org.junit.Assert.assertEquals(expectedOverdueInk, layouts.single().layoutInput.style.color)
        if (capture) compose.capture(name)
    }
}
