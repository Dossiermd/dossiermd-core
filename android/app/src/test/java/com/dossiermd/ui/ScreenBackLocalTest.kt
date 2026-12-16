package com.dossiermd.ui

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.design.ScreenHeader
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
class ScreenBackLocalTest {
    @get:Rule val compose = createComposeRule()

    @Test fun screenColumnDrawsTheShellBackOnce() {
        var backs = 0
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides { backs++ }) { ScreenColumn("Sleep") {} }
        }
        assertEquals(1, compose.onAllNodesWithContentDescription("Back").fetchSemanticsNodes().size)
        compose.onNodeWithContentDescription("Back").performClick()
        assertEquals(1, backs)
    }

    @Test fun anExplicitBackWins() {
        var shell = 0
        var own = 0
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides { shell++ }) { ScreenColumn("Night", onBack = { own++ }) {} }
        }
        compose.onNodeWithContentDescription("Back").performClick()
        assertEquals(0, shell)
        assertEquals(1, own)
    }

    @Test fun lazyScreenColumnDrawsTheShellBackOnce() {
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) { LazyScreenColumn("All entries") {} }
        }
        assertEquals(1, compose.onAllNodesWithContentDescription("Back").fetchSemanticsNodes().size)
    }

    @Test fun aDirectScreenHeaderUsesTheShellBack() {
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                DossierScreen(header = { ScreenHeader(title = "Exercise") }) {}
            }
        }
        assertEquals(1, compose.onAllNodesWithContentDescription("Back").fetchSemanticsNodes().size)
    }

    @Test fun noShellBackMeansNoButton() {
        compose.renderScreen { ScreenColumn("Trends") {} }
        assertEquals(0, compose.onAllNodesWithContentDescription("Back").fetchSemanticsNodes().size)
    }
}
