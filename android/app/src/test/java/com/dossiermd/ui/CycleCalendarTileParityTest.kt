package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.CycleLogOut
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class CycleCalendarTileParityTest {
    @get:Rule val compose = createComposeRule()
    private val today = "2026-08-30"
    private val logs = listOf("2026-06-21", "2026-07-19", "2026-08-16").flatMap { start ->
        (0..4).map { offset ->
            val date = LocalDate.parse(start).plusDays(offset.toLong()).toString()
            CycleLogOut(id = date, member_id = "mem-1", logged_on = date, flow = "medium")
        }
    }
    private val stats = analyzeCycles(logs, today)

    @Test fun calendarTilesKeepPhaseLabelsSelectionAndFutureGuard() = exercise(false)
    @Test fun darkDoubleTextCalendarKeepsClassifiedDaysAndMonthNavigation() = exercise(true)

    private fun exercise(large: Boolean) {
        val selected = mutableStateOf(today)
        val choices = mutableListOf<String>()
        compose.renderScreen(widthDp = 412, heightDp = 1080,
            theme = if(large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if(large) 2f else 1f) {
            ScreenColumn("Cycle") {
                CycleCalendarCard(today = today, logByDay = logs.associateBy { it.logged_on }, stats = stats,
                    selected = selected.value, onSelect = { selected.value = it; choices += it })
            }
        }
        fun day(date: String, mark: String, selected: Boolean = false) = compose.onNodeWithContentDescription(
            fmtDate(date) + ", $mark" + if(selected) ", selected" else "")
        day("2026-08-16", "Period").assertIsEnabled()
        day("2026-08-25", "Fertile window").assertIsEnabled()
        day(today, "Ovulation", true).assertIsEnabled()
        day("2026-08-31", "Fertile window").assertIsNotEnabled()
        compose.capture(if(large) "cycle-calendar-phase-tiles-dark-large" else "cycle-calendar-phase-tiles-light")
        day("2026-08-18", "Period").performScrollTo().performClick()
        day("2026-08-18", "Period", true).assertExists()
        assertEquals(listOf("2026-08-18"), choices)
        compose.onNodeWithContentDescription("Next month").performScrollTo().performClick()
        compose.onNodeWithText("September 2026").assertExists()
        // Forecast blocks remain visible for planning but never open a future-day editor.
        day("2026-09-13", "Predicted period").assertIsNotEnabled()
        day("2026-09-17", "Predicted period").assertIsNotEnabled()
        compose.capture(if(large) "cycle-calendar-predicted-tiles-dark-large" else "cycle-calendar-predicted-tiles-light")
        compose.onNodeWithContentDescription("Previous month").performScrollTo().performClick()
        day("2026-08-18", "Period", true).assertExists()
        assertEquals(listOf("2026-08-18"), choices)
    }

    @Test fun readOnlyCalendarRetainsPhaseMeaningWithoutEditorActions() {
        compose.renderScreen {
            ScreenColumn("Cycle") {
                CycleCalendarCard(enabled = false, today = today, logByDay = logs.associateBy { it.logged_on },
                    stats = stats, selected = today, onSelect = { fail("Read-only day opened an editor") })
            }
        }
        compose.onNodeWithContentDescription(fmtDate("2026-08-16") + ", Period").assertIsNotEnabled()
        compose.onNodeWithContentDescription(fmtDate(today) + ", Ovulation, selected").assertIsNotEnabled()
    }
}
