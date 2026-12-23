package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The one confirmation dialog, restyled: serif title, outlined Cancel
 * beside a **filled** confirm, and a type-to-confirm gate for the account-level deletes.
 *
 * The button treatment is the point. A design audit found the shipped dialog was
 * two Material text buttons with the destructive one tinted clay — a tone used as a text colour,
 * which is the one thing the kit forbids and the only place high contrast still showed a colour.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ConfirmDialogTest {
    @get:Rule val compose = createComposeRule()
    private var confirmed = 0
    private var dismissed = 0

    @After fun cleanup() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }

    private val body =
        "This removes 1,842 measurements, 96 documents, 4 people and every share link. " +
            "It cannot be undone, and support cannot recover it."

    private fun dialog(
        theme: ThemeMode = ThemeMode.LIGHT,
        contrast: Boolean = false,
        busy: Boolean = false,
        error: String? = null,
        typeToConfirm: String? = "DELETE",
        scale: Float = 1f,
        body: String = this.body,
    ) {
        compose.renderScreen(theme = theme, fontScale = scale) {
            DossierMDTheme(mode = theme, highContrast = contrast) {
                ConfirmDialog(
                    title = "Delete the Ellison family record?",
                    body = body,
                    confirmLabel = "Delete everything",
                    onConfirm = { confirmed++ },
                    onDismiss = { dismissed++ },
                    destructive = true,
                    busy = busy,
                    error = error,
                    typeToConfirm = typeToConfirm,
                )
            }
        }
        compose.awaitText("Delete the Ellison family record?")
    }

    private fun shot(suffix: String, theme: ThemeMode = ThemeMode.LIGHT, contrast: Boolean = false) {
        dialog(theme = theme, contrast = contrast)
        compose.onNodeWithTag("confirm-type-to-confirm").performTextInput("DELETE")
        compose.waitForIdle()
        compose.captureDialog("confirm-dialog-redesign$suffix")
        // A capture is a no-op under a plain testDebugUnitTest, so assert the tree as well.
        compose.shows("Delete the Ellison family record?")
        compose.onNodeWithText("Cancel", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Delete everything", substring = false).assertIsEnabled()
    }

    @Test fun light() = shot("")
    @Test fun dark() = shot("-dark", theme = ThemeMode.DARK)
    @Test fun highContrast() = shot("-high-contrast", contrast = true)

    @Test fun theTypedWordGatesTheDestructiveAction() {
        dialog()
        compose.onNodeWithText("Delete everything", substring = false).assertIsNotEnabled()
        compose.onNodeWithTag("confirm-type-to-confirm").performTextInput("delete")
        compose.onNodeWithText("Delete everything", substring = false).assertIsNotEnabled()
        compose.onNodeWithTag("confirm-type-to-confirm").performTextReplacement("DELETE")
        compose.onNodeWithText("Delete everything", substring = false).assertIsEnabled().performClick()
        assertEquals(1, confirmed)
        assertEquals(0, dismissed)
    }

    @Test fun cancelIsOfferedFirstAndReportsTheDismissal() {
        dialog(typeToConfirm = null)
        compose.onNodeWithText("Delete everything", substring = false).assertIsEnabled()
        compose.onNodeWithText("Cancel", substring = false).performClick()
        assertEquals(1, dismissed)
        assertEquals(0, confirmed)
    }

    @Test fun aRunningConfirmationDisablesBothButtons() {
        dialog(typeToConfirm = null, busy = true)
        compose.onNodeWithText("Delete everything…", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        assertEquals("a busy dialog must not fire again", 0, confirmed)
    }

    @Test fun aFailedConfirmationKeepsTheDialogAndSaysWhatWentWrong() {
        dialog(typeToConfirm = null, error = "HTTP 503")
        compose.shows("HTTP 503")
        compose.shows("Delete the Ellison family record?")
        compose.onNodeWithText("Delete everything", substring = false).assertIsEnabled()
    }

    @Test fun aFailureUnderALongBodyIsStillInView() {
        dialog(typeToConfirm = null, error = "HTTP 503", body = body.repeat(20), scale = 2f)
        compose.onNodeWithText("HTTP 503").assertIsDisplayed()
    }
}
