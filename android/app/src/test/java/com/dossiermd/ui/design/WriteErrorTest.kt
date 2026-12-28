package com.dossiermd.ui.design

import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.Snapshot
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

    /** A wait changes its own words every second; TalkBack hears it once, not at every tick. */
    @Test fun aCountdownIsAnnouncedOncePerRefusal() {
        fun wait(left: String) = "Too many attempts. Try again in $left."
        val polite = SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite)
        val quiet = SemanticsMatcher.keyNotDefined(SemanticsProperties.LiveRegion)
        var message by mutableStateOf(wait("2 minutes"))
        compose.mainClock.autoAdvance = false
        compose.renderScreen { WriteError(message) }
        fun shows(text: String, millis: Long, announced: SemanticsMatcher) {
            message = text
            Snapshot.sendApplyNotifications()
            compose.mainClock.advanceTimeBy(millis)
            compose.waitForIdle()
            compose.onNodeWithText(text).assert(announced)
        }
        shows(wait("2 minutes"), 100, polite)
        // A tick that follows at once must not cut the first announcement off.
        shows(wait("1 minute"), 100, polite)
        shows(wait("1 minute"), 1_500, quiet)
        shows(wait("59 seconds"), 100, quiet)
        shows(wait("1 second"), 100, quiet)
        // Refused again while the wait was showing: more time left, so it is news.
        shows(wait("40 seconds"), 100, polite)
        shows(wait("40 seconds"), 1_500, polite)
        shows(wait("39 seconds"), 100, quiet)
        shows("Couldn't save. Try again.", 1_500, polite)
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
