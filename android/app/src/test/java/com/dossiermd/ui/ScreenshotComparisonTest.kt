package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.dp
import com.github.takahirom.roborazzi.RoborazziTaskType
import com.github.takahirom.roborazzi.captureRoboImage
import org.junit.Assert.assertThrows
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** What the screenshot suite must notice, and what must never reach a screenshot. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ScreenshotComparisonTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()

    private val options by lazy {
        SCREENSHOT_OPTIONS.copy(
            compareOptions = SCREENSHOT_OPTIONS.compareOptions.copy(outputDirectoryPath = temp.root.path),
        )
    }

    /** What `recordRoborazziDebug` and `verifyRoborazziDebug` do with a capture, against a golden of this test's own. */
    private fun capture(taskType: RoborazziTaskType) =
        compose.onRoot().captureRoboImage("${temp.root.path}/golden.png", options.copy(taskType = taskType))

    @Test fun oneChangedWordOfSmallTextFailsTheComparison() {
        var note by mutableStateOf("Shared with your family")
        compose.renderScreen {
            Column(Modifier.padding(18.dp)) {
                Text("Blood pressure", style = MaterialTheme.typography.titleLarge)
                Text(note, style = MaterialTheme.typography.bodySmall)
            }
        }
        capture(RoborazziTaskType.Record)
        capture(RoborazziTaskType.Verify)
        note = "Shared with your doctor"

        assertThrows(AssertionError::class.java) { capture(RoborazziTaskType.Verify) }
    }

    @Test fun aTapLeavesNoRippleInTheScreenshot() {
        compose.renderScreen { TextButton(onClick = {}, Modifier.padding(80.dp)) { Text("Retry") } }
        capture(RoborazziTaskType.Record)

        compose.onNodeWithText("Retry").performClick()

        // A ripple grows and fades over a few hundred milliseconds of real time.
        repeat(3) {
            Thread.sleep(50)
            compose.waitForIdle()
            capture(RoborazziTaskType.Verify)
        }
    }
}
