package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.dossiermd.ui.theme.Tone
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * High contrast must reach the card that matters most.
 *
 * `SectionCard` dropped its hairline whenever a tone was set, on the reasoning that a tint carries
 * its own edge. In high contrast the tints move towards the page, so on the Allergies screen the
 * Active and Resolved cards were outlined and the clay emergency card — the one a stranger needs to
 * find — was the only card on the screen without an edge.
 *
 * The same capture pins the status tag on a toned card: the pill is uppercase and tracked in one
 * place (the component), while what a screen reader announces stays sentence case.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TonedCardContrastTest {
    @get:Rule val compose = createComposeRule()

    @Test fun aTonedCardIsOutlinedInHighContrast() {
        compose.renderScreen {
            DossierMDTheme(mode = ThemeMode.LIGHT, highContrast = true) {
                Box(Modifier.padding(16.dp)) {
                    SectionCard(title = "Emergency", tone = Tone.CLAY) {
                        Text("Peanuts")
                        StatusTag(TAG, Tone.CLAY)
                    }
                }
            }
        }

        compose.shows("Peanuts")
        // Sentence case in the semantics tree: a reader spelling out "L-I-F-E" is the cost of
        // shouting there, so only the glyphs are uppercased.
        compose.onNodeWithText(TAG, substring = false).assertExists()
        compose.capture("section-card-toned-high-contrast")
    }

    private companion object {
        const val TAG = "Life-threatening"
    }
}
