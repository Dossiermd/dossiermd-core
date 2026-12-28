package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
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
class ConnectionStateRedesignTest {
    @get:Rule val compose = createComposeRule()
    private val message = "We couldn't reach DossierMD, and there's no offline copy on this device yet. Nothing has been signed out."
    private fun render(name: String, theme: ThemeMode = ThemeMode.LIGHT, width: Int = 412, height: Int = 900, scale: Float = 1f) {
        var retries = 0
        var signOuts = 0
        compose.renderScreen(theme = theme, widthDp = width, heightDp = height, fontScale = scale) {
            UnreachableScreen(message, { retries++ }, { signOuts++ })
        }
        compose.onNodeWithText("Can't connect").assertExists()
        compose.onNodeWithText("Try again").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Sign out").performScrollTo().assertIsDisplayed()
        compose.capture(name)
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        assertEquals(1, retries)
        assertEquals(0, signOuts)
        compose.onNodeWithText("Sign out").performScrollTo().performClick()
        assertEquals(1, signOuts)
    }
    @Test fun unreachableLightKeepsExplicitRecoveryActions() = render("unreachable-redesign")
    @Test fun unreachableDark() = render("unreachable-redesign-dark", theme = ThemeMode.DARK)
    @Test fun enlargedLandscapeKeepsBothActionsReachable() = render("unreachable-redesign-landscape-large", width = 900, height = 412, scale = 2f)
    @Test fun enlargedPhoneKeepsBothActionsReachable() = render("unreachable-redesign-large", scale = 2f)
    @Test fun aRetryKeepsSignOutInReach() {
        var signOuts = 0
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            UnreachableScreen(message, { error("a retry is already running") }, { signOuts++ }, retrying = true)
        }
        compose.onNodeWithText(message).assertIsDisplayed()
        compose.onNodeWithText("Retrying…").assertIsNotEnabled()
        compose.capture("unreachable-retrying")
        compose.onNodeWithText("Sign out").performClick()
        assertEquals(1, signOuts)
    }
    @Test fun compactWindowCanScrollToRecoveryActions() = render("unreachable-redesign-compact-large", width = 412, height = 360, scale = 2f)

}
