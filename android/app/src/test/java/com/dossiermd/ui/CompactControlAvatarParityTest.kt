package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.SegmentedControl
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CompactControlAvatarParityTest {
    @get:Rule val compose = createComposeRule()
    @Test fun normalPaintIsCompactWhileUnpaintedTargetStillSelects() = render(false)
    @Test fun enlargedDarkTextRetainsFullTargetsAndFlatAvatars() = render(true)
    private fun render(large: Boolean) {
        var selected by mutableStateOf("vitals")
        var background = Color.Unspecified
        compose.renderScreen(widthDp = 412, heightDp = 600, theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            background = MaterialTheme.colorScheme.background
            Column(Modifier.padding(18.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                Text("Person", color = MaterialTheme.colorScheme.onBackground)
                SegmentedControl(listOf("vitals" to "Vitals", "meds" to "Meds", "labs" to "Labs", "docs" to "Docs"), selected, { selected = it })
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    listOf("B", "C", "D", "E", "F", "G").forEach { name ->
                        Box(Modifier.testTag("avatar-$name")) { GeneratedCircle(name, 34.dp) }
                    }
                }
            }
        }
        val meds = compose.onNode(hasText("Meds") and isSelectable())
        val bounds = meds.fetchSemanticsNode().boundsInRoot
        Assert.assertTrue(bounds.height >= 44f && bounds.width >= 44f)
        if (!large) {
            Assert.assertEquals(44f, bounds.height, 1f)
            val pixels = meds.captureToImage().toPixelMap()
            // The top strip is an actual clickable target, but has no painted pill track.
            Assert.assertEquals(background, pixels[pixels.width / 2, 1])
            Assert.assertNotEquals(background, pixels[pixels.width / 2, pixels.height / 2])
        }
        for (name in listOf("B", "C", "D", "E", "F", "G")) {
            val pixels = compose.onNodeWithTag("avatar-$name").captureToImage().toPixelMap()
            Assert.assertEquals(pixels[pixels.width / 2, 4], pixels[pixels.width / 2, pixels.height - 5])
            Assert.assertEquals(avatarHue(name), avatarHue("  ${name.lowercase()}  "))
        }
        // Capture the reference's stable initial selection before exercising the raw touch.
        compose.onNode(hasText("Vitals") and isSelectable()).assertIsSelected()
        compose.capture(if (large) "compact-controls-avatars-dark-large" else "compact-controls-avatars-light")
        meds.performTouchInput { click(Offset(width / 2f, 1f)) }
        meds.assertIsSelected()
        compose.runOnIdle { Assert.assertEquals("meds", selected) }
    }
}
