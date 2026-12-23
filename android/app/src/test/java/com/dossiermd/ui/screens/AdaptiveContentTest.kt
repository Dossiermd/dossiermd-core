package com.dossiermd.ui.screens

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.ui.capture
import com.dossiermd.ui.renderScreen
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.ScreenHeader
import org.junit.Assert.assertFalse
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AdaptiveContentTest {
    @get:Rule val compose = createComposeRule()

    @Test fun largeTextKeepsTheWholeRecordReadable() {
        val title = "Hydrochlorothiazide / lisinopril 12.5 mg / 20 mg combination tablet"
        val subtitle = "Robert · one in the morning with food; follow the instructions from your clinician."
        compose.renderScreen(fontScale = 2f) {
            RecordListBody(listOf(RecordSection("All regimens", listOf(
                RecordRow(title, subtitle, RowTrail.Plain("08:00")),
            ))))
        }
        for (text in listOf(title, subtitle)) {
            val layouts = mutableListOf<TextLayoutResult>()
            compose.onNodeWithText(text).fetchSemanticsNode().config[SemanticsActions.GetTextLayoutResult].action!!(layouts)
            assertFalse("Large text must wrap: $text", layouts.single().hasVisualOverflow)
        }
        compose.capture("adaptive-record-full-text")
    }

    @Test fun landscapeCollapsesHeaderContext() {
        compose.renderScreen(widthDp = 800, heightDp = 412) {
            ScreenHeader("Measurements", eyebrow = "Track", intro = "Readings and trends")
        }
        compose.onNodeWithText("Track", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText("Readings and trends").assertDoesNotExist()
        compose.capture("adaptive-landscape-header")
    }
}
