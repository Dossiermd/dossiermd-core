package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PinSetupParityTest {
    @get:Rule val compose = createComposeRule()

    @Test fun darkSetupKeepsMaskedDraftAndCancelDoesNotEnableLock() {
        var cancelled = false
        var saved: Pair<String, String?>? = null
        compose.renderScreen(theme = ThemeMode.DARK) {
            PinSetupDialog({ cancelled = true }, { pin, duress -> saved = pin to duress })
        }
        compose.onNodeWithText("PIN").performScrollTo().performTextInput("123456")
        compose.onNodeWithText("Confirm PIN").performScrollTo().performTextInput("123456")
        compose.onNodeWithText("Turn on PIN lock").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Cancel").assertIsDisplayed()
        compose.captureDialog("pin-setup-dark-controls")
        compose.onNodeWithText("Cancel").performClick()
        assertTrue(cancelled)
        assertNull(saved)
    }

    @Test fun doubleTextDarkActionsStayPinnedAndValidateDistinctDuress() {
        var saved: Pair<String, String?>? = null
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) {
            PinSetupDialog({}, { pin, duress -> saved = pin to duress })
        }
        compose.onNodeWithText("PIN").performScrollTo().performTextInput("123456")
        compose.onNodeWithText("Confirm PIN").performScrollTo().performTextInput("123456")
        compose.onNodeWithText("Duress PIN (optional)").performScrollTo().performTextInput("123456")
        val save = compose.onNodeWithText("Turn on PIN lock")
        val cancel = compose.onNodeWithText("Cancel")
        save.assertIsDisplayed().performClick()
        compose.onNodeWithText("The duress PIN must differ from your PIN.").performScrollTo().assertIsDisplayed()
        assertNull(saved)
        save.assertIsDisplayed()
        cancel.assertIsDisplayed()
        val saveBounds = save.fetchSemanticsNode().boundsInRoot
        val cancelBounds = cancel.fetchSemanticsNode().boundsInRoot
        assertTrue("Enlarged actions stack instead of squeezing labels", cancelBounds.top >= saveBounds.bottom)
        assertEquals(saveBounds.width, cancelBounds.width, 1f)
        compose.captureDialog("pin-setup-dark-large-controls-error")
        compose.onNodeWithText("Duress PIN (optional)").performScrollTo().performTextReplacement("567890")
        save.performClick()
        assertEquals("123456" to "567890", saved)
    }

    @Test fun setupRefusesAFourDigitPinAndSaysWhatItNeeds() {
        // Verification is pure trial decryption — no server round trip,
        // so nothing rate-limits a guess and the whole 4-digit space is ~1–3 hours through the
        // app's own UI. Six digits multiplies that by 100×. SETUP only: the unlock screen still
        // takes four, or every PIN set before this change becomes untypable.
        var saved: Pair<String, String?>? = null
        compose.renderScreen { PinSetupDialog({}, { pin, duress -> saved = pin to duress }) }
        compose.onNodeWithText("PIN").performScrollTo().performTextInput("1234")
        compose.onNodeWithText("Confirm PIN").performScrollTo().performTextInput("1234")
        compose.onNodeWithText("Turn on PIN lock").performClick()
        compose.onNodeWithText("Use at least 6 digits.").performScrollTo().assertIsDisplayed()
        assertNull("a four-digit PIN must not be sealed", saved)

        // A duress PIN is held to the same length — it opens an app just as much as the real one.
        compose.onNodeWithText("PIN").performScrollTo().performTextReplacement("123456")
        compose.onNodeWithText("Confirm PIN").performScrollTo().performTextReplacement("123456")
        compose.onNodeWithText("Duress PIN (optional)").performScrollTo().performTextInput("5678")
        compose.onNodeWithText("Turn on PIN lock").performClick()
        compose.onNodeWithText("The duress PIN needs at least 6 digits.").performScrollTo().assertIsDisplayed()
        assertNull(saved)

        compose.onNodeWithText("Duress PIN (optional)").performScrollTo().performTextReplacement("567890")
        compose.onNodeWithText("Turn on PIN lock").performClick()
        assertEquals("123456" to "567890", saved)
    }
}
