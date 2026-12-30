package com.dossiermd.ui

import android.view.View
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.unit.dp
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import com.dossiermd.ui.design.ModalBottomSheet
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** A sheet almost as tall as the screen used to bounce for ever once it was pulled up: Material pads a
 *  sheet by the part of the status bar it covers, so its height, and with it its resting place, moved
 *  whenever it did. */
@OptIn(ExperimentalMaterial3Api::class)
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class BottomSheetRestTest {
    @get:Rule val compose = createComposeRule()

    @Test fun aSheetPulledUpComesToRestBelowTheStatusBar() {
        var contentDp by mutableIntStateOf(600)
        lateinit var view: View
        compose.renderScreen(widthDp = 412, heightDp = 892) {
            ModalBottomSheet(onDismissRequest = {}, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
                view = LocalView.current
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    Text("Heading")
                    Spacer(Modifier.fillMaxWidth().height(contentDp.dp))
                }
            }
        }
        compose.waitForIdle()
        val statusBar = 52
        compose.runOnIdle {
            ViewCompat.dispatchApplyWindowInsets(
                view.rootView,
                WindowInsetsCompat.Builder()
                    .setInsets(WindowInsetsCompat.Type.systemBars(), Insets.of(0, statusBar, 0, 48)).build(),
            )
        }
        compose.waitForIdle()
        val top = { compose.onNodeWithText("Heading").fetchSemanticsNode().positionInRoot.y }

        compose.mainClock.autoAdvance = false
        val moving = mutableListOf<Int>()
        for (height in 600..900 step 10) {
            contentDp = height
            compose.mainClock.advanceTimeBy(2_000)
            compose.onNodeWithText("Heading").performTouchInput {
                down(center)
                repeat(10) { moveBy(Offset(0f, -40f), delayMillis = 8) }
                up()
            }
            compose.mainClock.advanceTimeBy(3_000)
            val seen = (1..30).map { compose.mainClock.advanceTimeByFrame(); top() }.toSet()
            if (seen.size > 1) moving += height
            assertTrue("heading under the status bar at $height: $seen", seen.all { it >= statusBar })
        }
        assertEquals("content heights at which the sheet never came to rest", emptyList<Int>(), moving)
    }
}
