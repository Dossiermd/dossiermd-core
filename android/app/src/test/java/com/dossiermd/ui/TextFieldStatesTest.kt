package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.theme.Accent
import com.dossiermd.ui.theme.ThemeMode
import com.dossiermd.ui.theme.dossierColorScheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import kotlin.math.abs

/** The shared text field shows which field is active, which is wrong and which is locked. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TextFieldStatesTest {
    @get:Rule val compose = createComposeRule()

    @Test fun light() = verify(ThemeMode.LIGHT, highContrast = false, "text-field-states")

    @Test fun dark() = verify(ThemeMode.DARK, highContrast = false, "text-field-states-dark")

    @Test fun lightHighContrast() = verify(ThemeMode.LIGHT, highContrast = true, "text-field-states-high-contrast")

    @Test fun darkHighContrast() = verify(ThemeMode.DARK, highContrast = true, "text-field-states-dark-high-contrast")

    private fun verify(theme: ThemeMode, highContrast: Boolean, golden: String) {
        val scheme = dossierColorScheme(darkTheme = theme == ThemeMode.DARK, highContrast = highContrast)
        val disabledAlpha = if (highContrast) 0.6f else 0.38f
        compose.renderScreen(theme = theme, highContrast = highContrast, heightDp = 420) {
            // As in the app, the page's surface sets the text colour a label inherits.
            Surface(color = MaterialTheme.colorScheme.background) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                    DossierTextField("Resting", "At rest", {}, Modifier.testTag(REST))
                    DossierTextField("Active", "Focused", {}, Modifier.testTag(FOCUSED))
                    DecimalField("abc", "Refused", { _, _ -> }, error = "Enter a number", fieldModifier = Modifier.testTag(REFUSED))
                    DossierTextField("Locked", "Disabled", {}, Modifier.testTag(DISABLED), enabled = false)
                }
            }
        }
        compose.onNodeWithTag(FOCUSED).requestFocus()
        compose.waitForIdle()

        assertOutline(REST, scheme.outlineVariant)
        assertOutline(FOCUSED, scheme.primary)
        assertOutline(REFUSED, scheme.error)
        assertOutline(DISABLED, scheme.outlineVariant.copy(alpha = disabledAlpha).compositeOver(scheme.surface))
        compose.onNodeWithTag(DISABLED).assertIsNotEnabled()
        assertTrue("a locked field's label is dimmer than an active one's",
            strongestInk(DISABLED, scheme) < strongestInk(REST, scheme) - 1f)
        compose.capture(golden)
    }

    @Test fun focusAndErrorOutlinesStandOutInEveryTheme() {
        for (accent in Accent.entries) for (dark in listOf(false, true)) for (contrast in listOf(false, true)) {
            val scheme = dossierColorScheme(dark, accent, contrast)
            for ((name, colour) in listOf("focus" to scheme.primary, "error" to scheme.error)) {
                val ratio = contrast(colour, scheme.surface)
                assertTrue("$name outline, $accent dark=$dark contrast=$contrast is $ratio:1", ratio >= 3f)
            }
        }
    }

    /** The outline's colour somewhere down the middle of the field, above its text. */
    private fun assertOutline(tag: String, expected: Color) {
        val pixels = compose.onNodeWithTag(tag).captureToImage().toPixelMap()
        val x = pixels.width / 2
        val closest = (0 until pixels.height).minOf { distance(pixels[x, it], expected) }
        assertEquals("$tag outline is $expected", 0f, closest, 0.02f)
    }

    /** Contrast of the strongest pixel in the label's band (the top of the field) against the page. */
    private fun strongestInk(tag: String, scheme: ColorScheme): Float {
        val pixels = compose.onNodeWithTag(tag).captureToImage().toPixelMap()
        val band = with(compose.density) { 12.dp.roundToPx() }
        return (0 until pixels.width / 2).maxOf { x -> (0 until band).maxOf { y -> contrast(pixels[x, y], scheme.background) } }
    }

    private fun distance(a: Color, b: Color) = maxOf(abs(a.red - b.red), abs(a.green - b.green), abs(a.blue - b.blue))

    private fun contrast(a: Color, b: Color): Float {
        val (hi, lo) = listOf(a.luminance(), b.luminance()).sortedDescending()
        return (hi + 0.05f) / (lo + 0.05f)
    }

    private companion object {
        const val REST = "rest"
        const val FOCUSED = "focused"
        const val REFUSED = "refused"
        const val DISABLED = "disabled"
    }
}
