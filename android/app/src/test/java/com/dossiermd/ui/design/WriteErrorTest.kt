package com.dossiermd.ui.design

import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.ui.renderScreen
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class WriteErrorTest {
    @get:Rule val compose = createComposeRule()

    @Test fun aMessageIsAnnounced() {
        compose.renderScreen { WriteError("Couldn't save. Try again.") }
        compose.onNodeWithText("Couldn't save. Try again.")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
    }

    /** A wait changes its own words every second; TalkBack hears it once, not sixty times. */
    @Test fun aCountdownIsAnnouncedOnce() {
        var message by mutableStateOf("Too many attempts. Try again in 45 seconds.")
        compose.renderScreen { WriteError(message) }
        val polite = SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite)
        compose.onNodeWithText(message).assert(polite)
        message = "Too many attempts. Try again in 44 seconds."
        compose.onNodeWithText(message).assert(SemanticsMatcher.keyNotDefined(SemanticsProperties.LiveRegion))
        message = "Couldn't save. Try again."
        compose.onNodeWithText(message).assert(polite)
    }

    /** `AuthRetryState.errorMessage` is empty once its wait has run out: no banner without words. */
    @Test fun anEmptyMessageDrawsNothing() {
        compose.renderScreen {
            Column(Modifier.testTag("form")) {
                WriteError("", Modifier.testTag("banner"))
                WriteError(null, Modifier.testTag("banner"))
            }
        }
        compose.onNodeWithTag("form").assertExists()
        compose.onAllNodesWithTag("banner").assertCountEquals(0)
    }
}
