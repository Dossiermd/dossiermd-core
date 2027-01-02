package com.dossiermd.ui

import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SearchablePickerTest {
    @get:Rule val compose = createComposeRule()
    private val options = (0..80).map { "$it" to "Option $it" }

    private fun open() {
        compose.setContent { SearchablePickerField("Country", "60", options, onPick = {}) }
        compose.onNodeWithContentDescription("Country picker").performClick()
        compose.onNode(isSelected()).assertIsDisplayed().assertTextEquals("Option 60")
    }

    @Test fun clearReturnsToCommittedRow() {
        open()
        compose.onNodeWithContentDescription("Search").performTextInput("Option 1")
        compose.onNode(hasText("Option 1") and isNotSelected()).assertIsDisplayed()
        compose.onNodeWithContentDescription("Search").performTextClearance()
        compose.onNode(isSelected()).assertIsDisplayed().assertTextEquals("Option 60")
    }

    @Test fun punctuationReturnsToCommittedRow() {
        open()
        compose.onNodeWithContentDescription("Search").performTextInput("Option 1")
        compose.onNodeWithContentDescription("Search").performTextReplacement("---")
        compose.onNode(isSelected()).assertIsDisplayed().assertTextEquals("Option 60")
    }

    @Test fun noMatchesIsAPoliteLiveRegion() {
        open()
        compose.onNodeWithContentDescription("Search").performTextInput("Freedonia")
        compose.onNodeWithText("No matches for “Freedonia”")
            .assertIsDisplayed()
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
    }
}
