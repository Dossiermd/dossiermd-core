package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RangeMenuTest {
    @get:Rule val compose = createComposeRule()

    @Test fun labelsReadAsWords() {
        assertEquals("7 days", rangeMenuLabel(TimeRangeSel("7d")))
        assertEquals("90 days", rangeMenuLabel(TimeRangeSel("90d")))
        assertEquals("1 year", rangeMenuLabel(TimeRangeSel("1y")))
        assertEquals("All time", rangeMenuLabel(TimeRangeSel("all")))
    }

    @Test fun choosingAPresetChangesTheRange() {
        var picked: TimeRangeSel? = null
        compose.renderScreen {
            var value by remember { mutableStateOf(TimeRangeSel("90d")) }
            RangeMenu(value, onChange = { value = it; picked = it })
        }
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performClick()
        compose.onNodeWithText("30 days").performClick()
        compose.waitForIdle()
        assertEquals(TimeRangeSel("30d"), picked)
        compose.onNodeWithContentDescription("Time range, 30 days. Change").assertExists()
    }

    @Test fun customOpensADialogWithATitleAndApplies() {
        var picked: TimeRangeSel? = null
        compose.renderScreen { RangeMenu(TimeRangeSel("90d"), onChange = { picked = it }) }
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performClick()
        compose.onNodeWithText("Custom…").performClick()
        compose.onNodeWithText("Custom range").assertExists()
        compose.onNodeWithText("Apply").performClick()
        compose.waitForIdle()
        assertEquals("custom", picked?.preset)
    }
}
