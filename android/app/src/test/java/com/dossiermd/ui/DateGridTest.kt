package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.width
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.Modifier
import androidx.compose.ui.MotionDurationScale
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.unit.dp
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.LocalDate

// G1–G3: web/src/lib/dateGrid.test.ts ↔ iOS DateGridTests.swift.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class DateGridTest {
    @get:Rule val compose = createComposeRule(effectContext = object : MotionDurationScale { override val scaleFactor = 0f })
    @Suppress("DEPRECATION")
    private fun assertScreenReaderAnnouncement(start: String, end: String, active: String) {
        val text = "Visible dates: ${fmtDate(start)} to ${fmtDate(end)}. Active date: ${fmtDate(active)}."
        // The non-drawing live region must still have on-screen bounds and TalkBack semantics.
        compose.onNodeWithContentDescription(text).assertExists().assertIsDisplayed()
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
            .assert(SemanticsMatcher.keyNotDefined(SemanticsProperties.HideFromAccessibility))
            .assert(SemanticsMatcher.keyNotDefined(SemanticsProperties.InvisibleToUser))
        // The announcement is semantics-only; no Text node renders the sentence.
        compose.onNodeWithText(text).assertDoesNotExist()
        compose.onAllNodes(SemanticsMatcher.keyIsDefined(SemanticsProperties.LiveRegion)).assertCountEquals(1)
    }
    @Test fun g1g2VisualRows() {
        listOf(
            Triple("ArrowLeft", "2026-09-08", "2026-09-02"), Triple("ArrowRight", "2026-09-10", "2026-09-16"),
            Triple("ArrowUp", "2026-09-02", "2026-09-08"), Triple("ArrowDown", "2026-09-16", "2026-09-10"),
            Triple("Home", "2026-09-07", "2026-09-06"), Triple("End", "2026-09-13", "2026-09-12"),
        ).forEach { (key, month, heatmap) ->
            Assert.assertEquals(month, dateGridMove("2026-09-09", key, "month", "2026-08-31", "2026-10-11", 1))
            Assert.assertEquals(heatmap, dateGridMove("2026-09-09", key, "heatmap", "2026-09-01", "2026-09-30", 0))
        }
    }
    @Test fun g3PagesAndBounds() {
        listOf(
            Triple("2026-01-31", "PageDown", "2026-02-28"), Triple("2024-01-31", "PageDown", "2024-02-29"),
            Triple("2026-03-31", "PageUp", "2026-02-28"), Triple("2026-12-31", "PageDown", "2027-01-31"),
            Triple("2026-01-31", "PageUp", "2025-12-31"), Triple("2026-03-28", "ArrowRight", "2026-03-29"),
            Triple("2026-10-25", "ArrowRight", "2026-10-26"),
        ).forEach { (day, key, expected) -> Assert.assertEquals(expected, dateGridMove(day, key, "month", "2024-01-01", "2027-12-31", 1)) }
        Assert.assertEquals("2026-09-07", dateGridMove("2026-09-07", "ArrowLeft", "month", "2026-09-07", "2026-09-30", 1))
        Assert.assertEquals("2026-09-30", dateGridMove("2026-09-09", "PageDown", "heatmap", "2026-09-07", "2026-09-30", 0))
        Assert.assertEquals("2026-09-07", dateGridFallback("2026-08-20", "2026-09-07", "2026-09-30"))
        Assert.assertEquals("2026-09-30", dateGridFallback("2030-01-01", "2026-09-07", "2026-09-30"))
        Assert.assertEquals("2026-09-09", dateGridFallback("2026-09-09", "2026-09-07", "2026-09-30"))
    }
    @Test fun monthKeyboardSelectsEmptyDayWithoutEventActions() {
        var actions = 0
        compose.renderScreen(widthDp = 840, heightDp = 1100, fontScale = 2f, highContrast = true) {
            MonthGrid(emptyList(), emptyList(), false, LocalDate.parse("2026-09-09"), { actions++ })
        }
        compose.onNodeWithTag("date-2026-09-09").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithTag("date-2026-09-09").performKeyInput { pressKey(Key.DirectionRight) }
        compose.onNodeWithTag("date-2026-09-10").assertIsFocused()
            .performKeyInput { pressKey(Key.DirectionLeft) }
        compose.onNodeWithTag("date-2026-09-09").assertIsFocused().performKeyInput { pressKey(Key.DirectionUp) }
        compose.onNodeWithTag("date-2026-09-02").assertIsFocused().performKeyInput { pressKey(Key.DirectionDown) }
        compose.onNodeWithTag("date-2026-09-09").assertIsFocused().performKeyInput { pressKey(Key.MoveHome) }
        compose.onNodeWithTag("date-2026-09-07").assertIsFocused().performKeyInput { pressKey(Key.MoveEnd) }
        compose.onNodeWithTag("date-2026-09-13").assertIsFocused().performKeyInput { pressKey(Key.PageUp) }
        // Paging replaces dates at the same row/column. Focus belongs to the requested ISO date,
        // not the old focus node's recycled position (or its old FocusRequester).
        compose.onNodeWithTag("date-2026-08-13").assertIsFocused()
        assertScreenReaderAnnouncement("2026-07-27", "2026-09-06", "2026-08-13")
        compose.onNodeWithTag("date-2026-08-13").performKeyInput { pressKey(Key.PageDown) }
        compose.onNodeWithTag("date-2026-09-13").assertIsFocused()
        assertScreenReaderAnnouncement("2026-08-31", "2026-10-11", "2026-09-13")
        compose.onNodeWithTag("date-2026-09-13").performKeyInput { pressKey(Key.DirectionLeft) }
        compose.onNodeWithTag("date-2026-09-12").performKeyInput { pressKey(Key.DirectionLeft) }
        compose.onNodeWithTag("date-2026-09-11").performKeyInput { pressKey(Key.DirectionLeft) }
        compose.onNodeWithTag("date-2026-09-10").performKeyInput { pressKey(Key.PageDown) }
        compose.onNodeWithTag("date-2026-10-10").assertIsFocused().performKeyInput { pressKey(Key.Enter) }
        compose.onNodeWithText("0 events").assertExists()
        compose.onNodeWithText("Go back").performClick()
        compose.onNodeWithTag("date-2026-10-10").assertIsFocused()
            .performKeyInput { keyDown(Key.ShiftLeft); pressKey(Key.Tab); keyUp(Key.ShiftLeft) }
        compose.onNodeWithTag("date-2026-10-10").assertIsNotFocused()
        Assert.assertEquals(0, actions)
    }
    @Test fun denseDayLastEventRemainsReachableAtLargestText() {
        val events = (1..24).map { com.dossiermd.data.EventOut(id = "event-$it", member_id = "person",
            event_type = "appointment", scheduled_for = "2026-09-09", status = "scheduled", title = "Visit $it") }
        var selected: String? = null
        compose.renderScreen(widthDp = 839, heightDp = 900, fontScale = 2f, highContrast = true) {
            MonthGrid(events, emptyList(), false, LocalDate.parse("2026-09-09"), { selected = it.id })
        }
        compose.onNodeWithTag("date-2026-09-09").performClick()
        compose.onNodeWithText("24 events").assertExists()
        compose.onNodeWithText("Visit 24").performScrollTo().assertIsDisplayed().performClick()
        Assert.assertEquals("event-24", selected)
    }
    @Test fun narrowDayNumbersFitWithoutLosingEitherDigit() {
        compose.renderScreen(widthDp = 320, heightDp = 1366, fontScale = 3f, highContrast = true) {
            Column(Modifier.width(24.dp)) {
                (1..31).forEach { day ->
                    DateGridDayNumber(day, isToday = day == 12, color = MaterialTheme.colorScheme.onSurface)
                }
            }
        }
        (1..31).forEach { day ->
            val node = compose.onNodeWithText(day.toString(), useUnmergedTree = true).assertIsDisplayed().fetchSemanticsNode()
            val layouts = mutableListOf<TextLayoutResult>()
            node.config[SemanticsActions.GetTextLayoutResult].action!!(layouts)
            val layout = layouts.single()
            Assert.assertEquals(day.toString(), layout.layoutInput.text.text)
            Assert.assertEquals(1, layout.lineCount)
            Assert.assertFalse("$day is clipped", layout.hasVisualOverflow)
            Assert.assertFalse("$day is ellipsized", layout.isLineEllipsized(0))
            Assert.assertEquals(day.toString().length, layout.getLineEnd(0, visibleEnd = true))
            Assert.assertTrue(node.positionInRoot.x + layout.getLineRight(0) <= node.boundsInRoot.right + 1f)
            Assert.assertTrue(node.positionInRoot.y + layout.getLineBottom(0) <= node.boundsInRoot.bottom + 1f)
        }
    }
    @Test fun cycleMonthChangesAnnounceTheRangeAndClampedActiveDate() {
        var selections = 0
        compose.renderScreen(widthDp = 840, heightDp = 1100) {
            CycleCalendarCard(today = "2026-03-31", logByDay = emptyMap(),
                stats = analyzeCycles(emptyList(), "2026-03-31"), selected = "2026-01-31",
                onSelect = { selections++ })
        }
        compose.onNodeWithContentDescription("Next month").performClick()
        assertScreenReaderAnnouncement("2026-02-01", "2026-02-28", "2026-02-01")
        compose.onNodeWithContentDescription("Previous month").performClick()
        assertScreenReaderAnnouncement("2026-01-01", "2026-01-31", "2026-01-31")
        compose.onNodeWithTag("date-2026-01-31").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithTag("date-2026-01-31").performKeyInput { pressKey(Key.PageDown) }
        compose.onNodeWithTag("date-2026-02-28").assertIsFocused()
        assertScreenReaderAnnouncement("2026-02-01", "2026-02-28", "2026-02-28")
        compose.onNodeWithTag("date-2026-02-28").performKeyInput { pressKey(Key.PageUp) }
        compose.onNodeWithTag("date-2026-01-28").assertIsFocused()
        assertScreenReaderAnnouncement("2026-01-01", "2026-01-31", "2026-01-28")
        Assert.assertEquals(0, selections)
    }
    @Test fun historyWindowClampAnnouncesWithoutAddingVisibleTextOrMovingTheLegend() {
        val today = LocalDate.parse("2026-01-31")
        var start by mutableStateOf(LocalDate.parse("2026-01-01"))
        var selections = 0
        val supplement = com.dossiermd.data.SupplementOut(id = "regimen", member_id = "person",
            name = "Example medicine", frequency = "daily", started_on = "2026-01-01")
        compose.renderScreen(widthDp = 840, heightDp = 1100, fontScale = 2f, highContrast = true) {
            androidx.compose.foundation.layout.Column {
                IntakeHeatmap(supplement, emptyList(), start, today, onDayTap = { selections++ }, personName = "Pat")
                DoseHistoryKey(asNeeded = false, off = true, unknown = false)
            }
        }
        val legend = "All taken"
        val legendTop = compose.onNodeWithText(legend).fetchSemanticsNode().boundsInRoot.top
        compose.onNodeWithTag("date-2026-01-31").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithTag("date-2026-01-31").performKeyInput { pressKey(Key.PageUp) }
        compose.onNodeWithTag("date-2026-01-01").assertIsFocused()
        compose.runOnIdle { start = LocalDate.parse("2026-01-20") }
        compose.onNodeWithTag("date-2026-01-01").assertDoesNotExist()
        assertScreenReaderAnnouncement("2026-01-20", "2026-01-31", "2026-01-20")
        Assert.assertEquals(legendTop, compose.onNodeWithText(legend).fetchSemanticsNode().boundsInRoot.top, 0f)
        Assert.assertEquals(0, selections)
    }
}
