package com.dossiermd.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotSelected
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * `ChipRow` must not put an option off the edge of the screen with no way to know it is there.
 *
 * The default branch was `Row(...horizontalScroll(...))` with no fade, no chevron and no
 * scrollbar, at 102 of 108 call sites. Two of the reported cases are specifically about the SELECTED
 * chip being the one that straddles the edge: the leading `Check` icon (the `leadingIcon` in
 * `WriteDialogs.kt`'s `ChipRow`) widens it ~24dp, so all that survives the cut is a bare tick and
 * the user cannot read their own selection. Ten reported cases came down to this one default.
 *
 * `assertIsDisplayed()` is the assertion that matters — `assertExists()` passes for a composed
 * node that is entirely outside the window, which is exactly the bug.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ChipRowWrapTest {
    @get:Rule val compose = createComposeRule()

    /** Longer than one phone width, in the reported shape: a report's diary-window row. */
    private val manyOptions = listOf(
        "7" to "Last 7 days", "14" to "Last 14 days", "30" to "Last 30 days",
        "90" to "Last 90 days", "180" to "Last 6 months", "365" to "Last 12 months",
    )

    @Test
    fun `every option is on screen at phone width`() {
        compose.renderScreen(widthDp = 412) {
            ChipRow(manyOptions, selected = "7", enabled = true) {}
        }
        manyOptions.forEach { (_, label) ->
            compose.onNodeWithText(label).assertIsDisplayed()
        }
    }

    @Test
    fun `the selected option's label survives, not just its tick`() {
        // The selected chip carries a 16dp leading Check (the `leadingIcon` in
        // `WriteDialogs.kt`'s `ChipRow`) that widens it ~24dp, so when it is the chip straddling
        // the edge the tick is all that is left. Select the LAST option — furthest from the start.
        compose.renderScreen(widthDp = 412) {
            ChipRow(manyOptions, selected = "365", enabled = true) {}
        }
        compose.onNodeWithText("Last 12 months").assertIsDisplayed()
    }

    @Test
    fun `the selected state is announced by the chip, not by the tick`() {
        // Why the leading Check keeps `contentDescription = null` now that it no longer costs a
        // clipped label: the chip itself carries the selected state, so a screen reader already
        // says "selected". Describing the icon as well would make TalkBack read "check" after
        // every selected chip, for no information.
        compose.renderScreen(widthDp = 412) {
            ChipRow(manyOptions, selected = "365", enabled = true) {}
        }
        compose.onNodeWithText("Last 12 months").assertIsSelected()
        compose.onNodeWithText("Last 7 days").assertIsNotSelected()
        assertEquals(
            0,
            compose.onAllNodesWithContentDescription("check", ignoreCase = true)
                .fetchSemanticsNodes().size,
        )
    }

    @Test
    fun `every option is still on screen at 200 percent text`() {
        // At larger text the date-format option was cut off the right edge entirely.
        compose.renderScreen(widthDp = 412, heightDp = 1400, fontScale = 2.0f) {
            ChipRow(manyOptions, selected = "7", enabled = true) {}
        }
        manyOptions.forEach { (_, label) ->
            compose.onNodeWithText(label).assertIsDisplayed()
        }
    }
}
