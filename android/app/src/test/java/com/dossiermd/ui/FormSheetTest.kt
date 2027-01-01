package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performTextInput
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.DossierTextField
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** What a swipe does to a form: it closes, asks about what was typed, or comes back while saving. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FormSheetTest {
    @get:Rule val compose = createComposeRule()
    private var open by mutableStateOf(true)
    private var busy by mutableStateOf(false)
    private var typed by mutableStateOf("")
    private var closes by mutableIntStateOf(0)

    private fun show(asks: Boolean = true) = compose.renderScreen {
        if (open) FormSheet(
            busy = busy, asksToDiscard = asks,
            onDismissRequest = { closes++; open = false },
            title = { Text("New note") },
            text = { DossierTextField(typed, "Note", { typed = it }) },
            confirmButton = { Button(onClick = {}) { Text("Save") } },
        )
    }

    private fun swipeAway() {
        compose.onNodeWithContentDescription("Drag handle")
            .performSemanticsAction(SemanticsActions.Dismiss) { it() }
        compose.waitForIdle()
    }

    @Test fun anUntouchedFormClosesAtOnce() {
        show(); swipeAway()
        assertEquals(1, closes)
        compose.onNodeWithText("New note").assertDoesNotExist()
    }

    @Test fun typedTextIsAskedAboutAndKept() {
        show()
        compose.onNodeWithText("Note").performTextInput("After lunch")
        swipeAway()
        assertEquals(0, closes)
        compose.onNodeWithText("Keep editing").performClick()
        compose.onNodeWithText("After lunch").assertIsDisplayed()
        swipeAway()
        compose.onNodeWithText("Discard").performClick()
        compose.waitForIdle()
        assertEquals(1, closes)
    }

    @Test fun aSearchOrAShownResultIsNotAskedAbout() {
        show(asks = false)
        compose.onNodeWithText("Note").performTextInput("vitamin")
        swipeAway()
        assertEquals(1, closes)
    }

    @Test fun aFormBeingSavedComesBack() {
        busy = true
        show()
        compose.onNodeWithText("Note").performTextInput("After lunch")
        swipeAway()
        assertEquals(0, closes)
        compose.onNodeWithText("Discard your changes?").assertDoesNotExist()
        compose.onNodeWithText("New note").assertIsDisplayed()
    }
}
