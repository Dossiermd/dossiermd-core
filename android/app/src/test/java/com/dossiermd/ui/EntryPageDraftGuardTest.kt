package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.EntryPage
import com.dossiermd.ui.design.FullPageForm
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The draft guard `android/CLAUDE.md` (UI conventions) asks for: "if any field has content, dismissal asks and
 * offers to keep the draft".
 *
 * Before this, every entry page but the workout editor dropped what had been typed on a back press
 * without a word. These tests pin the four outcomes that matter — asks,
 * keeps, discards, and stays out of the way while a write is in flight — for both hosts, the
 * route-hosted `EntryPage` and the `FullPageForm` window.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class EntryPageDraftGuardTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var back: OnBackPressedDispatcher
    private var dismissed = 0
    private var discarded = 0

    @After fun cleanup() {
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
    }

    /** The route-hosted page: back reaches it through the activity's dispatcher. */
    private fun page(busy: Boolean = false, receipt: String? = null) {
        compose.renderScreen {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            var note by remember { mutableStateOf("") }
            EntryPage(
                title = { Text("Log a reading") },
                onDismiss = { dismissed++ },
                busy = busy,
                dirty = note.isNotBlank(),
                onDiscard = { discarded++ },
                intro = "Nothing leaves this device until you save.",
                receipt = receipt,
                footnote = "Encrypted on save · visible to co-members of the Ellison unit",
                secondary = { TextButton(onClick = {}) { Text("Say again") } },
                footer = {
                    Button(onClick = {}, modifier = Modifier.fillMaxWidth()) { Text("Save reading") }
                },
            ) {
                OutlinedTextField(
                    value = note,
                    onValueChange = { note = it },
                    label = { Text("Note") },
                    enabled = !busy,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }

    private fun type(value: String) {
        compose.onNodeWithText("Note").performTextInput(value)
        compose.awaitText(value)
    }

    @Test fun backWithTypedContentAsksAndKeepEditingKeepsTheDraft() {
        page()
        type("138 over 86")
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("Discard this entry?")
        assertEquals("the page closed before asking", 0, dismissed)
        compose.onNodeWithText("Keep editing").performClick()
        compose.waitUntil(5_000) { compose.countOf("Discard this entry?") == 0 }
        compose.onNodeWithText("138 over 86").assertExists()
        assertEquals(0, dismissed)
        assertEquals(0, discarded)
    }

    @Test fun discardClosesThePageOnceAndTellsTheCallerToDropItsDraft() {
        page()
        type("138 over 86")
        compose.onNodeWithContentDescription("Close").performClick()
        compose.awaitText("Discard this entry?")
        compose.onNodeWithText("Discard").performClick()
        compose.waitUntil(5_000) { dismissed == 1 }
        assertEquals(1, discarded)
    }

    @Test fun anEmptyPageClosesWithoutAsking() {
        page()
        compose.runOnIdle { back.onBackPressed() }
        compose.waitUntil(5_000) { dismissed == 1 }
        compose.onNodeWithText("Discard this entry?").assertDoesNotExist()
    }

    @Test fun aWriteInFlightBlocksBothBackAndTheCloseButton() {
        page(busy = true)
        compose.onNodeWithContentDescription("Close").assertIsNotEnabled()
        // The page registers its BackHandler disabled while a write is in flight: system back
        // must not take the form away from an error that has not been shown yet. Asserting the
        // dispatcher rather than pressing back keeps the unhandled press (which would finish the
        // host activity) out of the test.
        assertFalse(compose.runOnIdle { back.hasEnabledCallbacks() })
        assertEquals("busy must not close the page", 0, dismissed)
    }

    @Test fun theFooterCarriesTheReceiptTheFootnoteAndTheSecondaryAction() {
        page(receipt = OFFLINE_RECEIPT)
        compose.onNodeWithTag("entry-receipt").assertIsDisplayed()
        compose.shows(OFFLINE_RECEIPT)
        compose.shows("Encrypted on save · visible to co-members of the Ellison unit")
        compose.shows("Nothing leaves this device until you save.")
        compose.onNodeWithText("Say again").assertIsDisplayed()
    }

    @Test fun fullPageFormForwardsTheGuardToItsOwnWindow() {
        var closed = 0
        lateinit var dialogBack: OnBackPressedDispatcher
        compose.renderScreen {
            FullPageForm(
                onDismissRequest = { closed++ },
                busy = false,
                title = { Text("Log an episode") },
                dirty = true,
                confirmButton = {
                    Button(onClick = {}, modifier = Modifier.fillMaxWidth()) { Text("Save") }
                },
                text = {
                    // A dialog carries its own OnBackPressedDispatcher; this is the one the page's
                    // BackHandler registers against.
                    dialogBack = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
                    Text("Kind · Migraine")
                },
            )
        }
        compose.awaitText("Kind · Migraine")
        compose.runOnIdle { dialogBack.onBackPressed() }
        compose.awaitText("Discard this entry?")
        assertEquals("the window closed before asking", 0, closed)
        compose.onNodeWithText("Discard").performClick()
        compose.waitUntil(5_000) { closed == 1 }
    }
}
