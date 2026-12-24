package com.dossiermd.ui

import android.view.View
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Android 15 and later draw the app behind the status bar and the navigation buttons. The sign-in
 *  form's last line used to sit underneath the buttons, where it couldn't be read. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SignedOutSystemBarsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { api = FakeApi() }
    @After fun stop() { resetOpaqueSignIn(); api.stop() }

    @Test fun theSignInFormStaysBetweenTheSystemBars() {
        val repo = api.repository()
        compose.clearSessionStore(repo.tokens)
        val vm = testViewModel(repo)
        compose.waitForSessionCondition { vm.auth == AuthState.LoggedOut }
        lateinit var view: View
        compose.renderScreen(widthDp = 412, heightDp = 892) {
            view = LocalView.current
            AppRootContent(vm, foregroundServices = false)
        }
        val titleTop = { compose.onNodeWithText("DossierMD").assertIsDisplayed().fetchSemanticsNode().positionInRoot.y }
        val before = titleTop()
        val top = 52
        val bottom = 48
        compose.runOnIdle {
            ViewCompat.dispatchApplyWindowInsets(
                view,
                WindowInsetsCompat.Builder()
                    .setInsets(WindowInsetsCompat.Type.systemBars(), Insets.of(0, top, 0, bottom)).build(),
            )
        }
        compose.waitForIdle()
        val height = compose.onRoot().fetchSemanticsNode().size.height
        val footer = compose.onNodeWithText("Server: ", substring = true)
            .assertIsDisplayed().fetchSemanticsNode()
        assertEquals("the form starts below the status bar", before + top, titleTop(), 1f)
        assertTrue(
            "footer under the navigation buttons: ${footer.positionInRoot} ${footer.size} of $height",
            footer.positionInRoot.y + footer.size.height <= height - bottom,
        )
        compose.capture("login-between-system-bars")
    }
}
