package com.dossiermd.ui

import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class BetaBadgeTest {
    @get:Rule val compose = createComposeRule()

    @Test fun announces_beta_once_without_a_click_action() {
        compose.setContent {
            DossierMDTheme(mode = ThemeMode.DARK, highContrast = true) { BetaBadge() }
        }
        compose.onNodeWithText("Beta", substring = false).assertExists()
        compose.onAllNodesWithText("Beta", substring = false, useUnmergedTree = true)
            .assertCountEquals(1)
        compose.onAllNodes(hasClickAction()).assertCountEquals(0)
    }
}
