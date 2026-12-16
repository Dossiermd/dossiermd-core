package com.dossiermd.ui

import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.ui.theme.Tone
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TrendRowMetadataTest {
    @get:Rule val compose = createComposeRule()
    private val metadata = "Latest yesterday · 29 September"

    private fun check(fontScale: Float) {
        compose.renderScreen(widthDp = 360, fontScale = fontScale) {
            TrendRow("Blood pressure", Icons.Outlined.MonitorHeart, Tone.TEAL, metadata,
                "Above range" to Tone.OCHRE, "132/84", "mmHg", listOf(130.0, 132.0), Tone.TEAL, null, {})
        }
        val layouts = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText(metadata, useUnmergedTree = true).performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(layouts) }
        assertEquals(1, layouts.size)
        val layout = layouts.single()
        assertFalse("Freshness must wrap completely without ellipsis", (0 until layout.lineCount).any(layout::isLineEllipsized))
        assertEquals(metadata, layout.layoutInput.text.text)
        assertFalse("Every freshness line must fit vertically", layout.didOverflowHeight)
        assertEquals("The final freshness character must stay visible", metadata.length, layout.getLineEnd(layout.lineCount - 1, visibleEnd = true))
        // A paragraph retains its offered width when Text sizes to its content, so compare actual glyph bounds.
        (0 until layout.lineCount).forEach { line ->
            assertTrue("Freshness line $line must fit its wrapping column", layout.getLineLeft(line) >= 0f &&
                kotlin.math.ceil(layout.getLineRight(line)) <= layout.size.width)
        }
    }
    @Test fun freshnessIsCompleteAtOrdinarySize() = check(1f)
    @Test fun freshnessIsCompleteWithEnlargedText() = check(2f)
}
