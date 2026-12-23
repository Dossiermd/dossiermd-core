package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.unit.dp
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import kotlin.concurrent.thread

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = android.app.Application::class)
class SteadyActionsTest {
    @get:Rule val compose = createComposeRule()
    private var shown by mutableStateOf(true)
    private var enabled by mutableStateOf(true)
    private var above by mutableStateOf(0)
    private var taps = 0

    private fun render() = compose.setContent {
        Column(Modifier.verticalScroll(rememberScrollState())) {
            Spacer(Modifier.height(above.dp))
            if (shown) Button({ taps++ }, enabled = enabled) { Text("Save") }
        }
    }

    /** What an answer that takes a while does to the screen. */
    private fun soon(change: () -> Unit) = thread { Thread.sleep(300); change() }

    @Test fun aTapWaitsForTheButtonToUnlock() {
        enabled = false
        render()
        soon { enabled = true }
        compose.onNodeWithText("Save").performClick()
        assertEquals(1, taps)
    }

    @Test fun aTapWaitsForTheButtonToAppear() {
        shown = false
        render()
        soon { shown = true }
        compose.onNodeWithText("Save").performScrollTo().performClick()
        assertEquals(1, taps)
    }

    @Test fun aTapFollowsAButtonPushedOffTheScreen() {
        render()
        compose.onNodeWithText("Save").performScrollTo()
        above = 3_000
        compose.onNodeWithText("Save").performClick()
        assertEquals(1, taps)
    }

    @Test fun aTapOnAButtonNothingCanScrollToFails() {
        compose.setContent {
            Box(Modifier.size(100.dp).clipToBounds()) { Button({ taps++ }, Modifier.offset(y = 3_000.dp)) { Text("Save") } }
        }
        assertThrows(AssertionError::class.java) { compose.onNodeWithText("Save").performClick() }
        assertThrows(AssertionError::class.java) { compose.onNodeWithText("Save").tapEvenIfDisabled() }
        assertEquals(0, taps)
    }

    @Test fun aTapOnAButtonThatStaysLockedFailsAndOneMeantForItDoesNothing() {
        enabled = false
        render()
        assertThrows(AssertionError::class.java) { compose.onNodeWithText("Save").performClick() }
        compose.onNodeWithText("Save").tapEvenIfDisabled()
        assertEquals(0, taps)
    }

    /** Compose's own scroll would never return here. */
    @Test(timeout = 60_000) fun aTapOnAHiddenButtonFailsWhileTheClockIsStopped() {
        above = 3_000
        render()
        compose.waitForIdle()
        compose.mainClock.autoAdvance = false
        assertThrows(AssertionError::class.java) { compose.onNodeWithText("Save").performClick() }
        assertEquals(0, taps)
    }
}
