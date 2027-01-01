package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.isToggleable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performTextInput
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.TextButton
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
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

    @Test fun aTappedChoiceIsAskedAboutAndDiscardClearsTheDraft() {
        var choice by mutableStateOf("a")
        var on by mutableStateOf(false)
        var cleared = 0
        compose.renderScreen {
            if (open) FormSheet(
                onDiscard = { cleared++ },
                onDismissRequest = { closes++; open = false },
                title = { Text("New note") },
                text = {
                    Column {
                        ChipRow(listOf("a" to "Morning", "b" to "Evening"), choice) { choice = it }
                        ToggleRow("Keep private", on) { on = it }
                    }
                },
                confirmButton = { Button(onClick = {}) { Text("Save") } },
            )
        }
        compose.onNodeWithText("Evening").performClick()
        swipeAway()
        assertEquals(0, closes)
        compose.onNodeWithText("Discard").performClick()
        compose.waitForIdle()
        assertEquals(1, closes)
        assertEquals(1, cleared)

        compose.runOnIdle { open = true }
        compose.waitForIdle()
        compose.onNode(isToggleable()).performClick()
        swipeAway()
        compose.onNodeWithText("Discard your changes?").assertIsDisplayed()
    }

    @Test fun aLaterStepGoesBackInsteadOfOut() {
        var step by mutableIntStateOf(2)
        compose.renderScreen {
            if (open) FormSheet(
                page = true, onBack = if (step > 1) ({ step-- }) else null,
                onDismissRequest = { closes++; open = false },
                title = { Text("Step $step") },
                text = {},
                confirmButton = { Button(onClick = {}) { Text("Next") } },
            )
        }
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Step 1").assertIsDisplayed()
        assertEquals(0, closes)
        compose.onNodeWithContentDescription("Back").performClick()
        assertEquals(1, closes)
    }

    @Test fun actionsThatDontFitBesideEachOtherAreStacked() {
        var long by mutableStateOf(false)
        compose.renderScreen {
            FormSheet(
                onDismissRequest = {},
                title = { Text("Member") },
                text = {},
                confirmButton = { Button(onClick = {}) { Text("Done") } },
                dismissButton = { TextButton(onClick = {}) { Text(if (long) "Remove this person from the family and from every shared record" else "Cancel") } },
            )
        }
        val done = { compose.onNodeWithText("Done").fetchSemanticsNode().boundsInRoot }
        val beside = compose.onNodeWithText("Cancel").fetchSemanticsNode().boundsInRoot
        assertTrue(beside.left >= done().right)
        compose.runOnIdle { long = true }
        compose.waitForIdle()
        val under = compose.onNodeWithText("Remove this", substring = true).fetchSemanticsNode().boundsInRoot
        assertTrue(under.top >= done().bottom)
    }
}
