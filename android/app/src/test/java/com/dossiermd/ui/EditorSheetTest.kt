package com.dossiermd.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.EditorDialog
import com.dossiermd.ui.design.EditorPresentation
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * `EditorDialog(Sheet)` is a real bottom sheet.
 *
 * It used to be a `Dialog` holding a bottom-aligned `Surface` — it looked like a sheet and had
 * none of a sheet's behaviour: no drag handle, no swipe, nothing but a
 * Cancel button. These tests pin the two gestures `android/CLAUDE.md` (UI conventions) gives a sheet, and the
 * draft guard that stands in front of both.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class EditorSheetTest {
    @get:Rule val compose = createComposeRule()
    private var dismissed = 0
    private var discarded = 0

    @After fun cleanup() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }

    private fun sheet(startTyped: String = "") {
        compose.renderScreen {
            var title by remember { mutableStateOf(startTyped) }
            EditorDialog(
                presentation = EditorPresentation.Sheet,
                onDismissRequest = { dismissed++ },
                dirty = title.isNotBlank(),
                onDiscard = { discarded++ },
                title = {
                    Text("Edit record")
                    Text("Robert · added 2 Jul 2026")
                },
                confirmButton = {
                    Button(onClick = {}, modifier = Modifier.fillMaxWidth()) { Text("Save") }
                },
                dismissButton = { OutlinedButton(onClick = {}) { Text("Delete") } },
                text = {
                    OutlinedTextField(
                        value = title,
                        onValueChange = { title = it },
                        label = { Text("Condition") },
                        modifier = Modifier.fillMaxWidth(),
                    )
                },
            )
        }
        compose.awaitText("Edit record")
    }

    /** The sheet's own dismissal gesture, taken through the handle's accessibility action so the
     *  assertion does not ride a fling animation. */
    private fun swipeAway() {
        compose.onNodeWithContentDescription("Drag handle")
            .performSemanticsAction(SemanticsActions.Dismiss)
    }

    @Test fun theSheetCarriesADragHandleAndItsHeadingAboveTheForm() {
        sheet()
        compose.onNodeWithContentDescription("Drag handle").assertExists()
        compose.onNodeWithText("Edit record", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Robert · added 2 Jul 2026", substring = false).assertIsDisplayed()
        compose.onNodeWithTag("editor-surface").assertExists()
        compose.onNodeWithTag("editor-footer").assertExists()
    }

    @Test fun anUntouchedSheetIsDismissedByTheGesture() {
        sheet()
        swipeAway()
        compose.waitUntil(5_000) { dismissed == 1 }
        assertEquals("an untouched sheet has no draft to discard", 0, discarded)
    }

    @Test fun aSheetWithContentAsksBeforeItGoes() {
        sheet(startTyped = "Type 2 diabetes")
        swipeAway()
        compose.awaitText("Discard your changes?")
        assertEquals("the sheet closed before asking", 0, dismissed)
        compose.onNodeWithText("Keep editing").performClick()
        compose.waitUntil(5_000) { compose.countOf("Discard your changes?") == 0 }
        compose.onNodeWithText("Type 2 diabetes").assertExists()
        assertEquals(0, dismissed)

        swipeAway()
        compose.awaitText("Discard your changes?")
        compose.onNodeWithText("Discard").performClick()
        compose.waitUntil(5_000) { dismissed == 1 }
        assertEquals(1, discarded)
    }
}
