package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.design.LocalScreenTrailing
import com.dossiermd.ui.design.SCREEN_HEADER_TAG
import com.dossiermd.ui.design.ScreenHeader
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The header's top-right slot holds the shell's chip AND the screen's own action.
 *
 * `LocalScreenTrailing` is how the shell puts the person-switcher chip on every person-scoped
 * screen without threading it through thirteen signatures — but a screen that declared a trailing
 * action of its own replaced it, so the chip was present on the Track screens with nothing to say
 * and absent on the three that had an action. "Who am I looking at" then disappeared exactly where
 * the screen offered to change something.
 *
 * Both halves must also stay individually labelled: a composed slot that merges into one node is
 * two controls a screen reader can only reach as one.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ScreenHeaderTrailingTest {
    @get:Rule val compose = createComposeRule()

    private var chipTaps = 0
    private var actionTaps = 0

    private val chip: @Composable () -> Unit = {
        TextButton(onClick = { chipTaps += 1 }) { Text(CHIP) }
    }

    @Test fun aScreenActionAndTheShellChipBothRenderAndAreSeparatelyReachable() {
        compose.renderScreen(trailing = chip) {
            ScreenHeader(
                title = "Measurements",
                eyebrow = "Track · Measurements",
                trailing = { TextButton(onClick = { actionTaps += 1 }) { Text(ACTION) } },
            )
        }

        compose.onAllNodesWithText(CHIP, substring = false).assertCountEquals(1)
        compose.onAllNodesWithText(ACTION, substring = false).assertCountEquals(1)

        compose.onNodeWithText(ACTION, substring = false).performClick()
        compose.onNodeWithText(CHIP, substring = false).performClick()
        assertEquals("the screen's own action must still fire", 1, actionTaps)
        assertEquals("the person chip must still fire", 1, chipTaps)
    }

    @Test fun aScreenWithNoActionOfItsOwnStillCarriesTheChipExactlyOnce() {
        compose.renderScreen(trailing = chip) {
            ScreenHeader(title = "Sleep", eyebrow = "Track · Sleep")
        }

        compose.onAllNodesWithText(CHIP, substring = false).assertCountEquals(1)
    }

    @Test fun aScreenThatForwardsTheAmbientChipDrawsItOnceNotTwice() {
        // The Immunisations shape: a screen that rebuilds the header itself and passes the ambient
        // slot straight back through. It is the same lambda, so it is one chip.
        compose.renderScreen(trailing = chip) {
            ScreenHeader(
                title = "Immunisations",
                eyebrow = "More · Records",
                trailing = LocalScreenTrailing.current,
            )
        }

        compose.onAllNodesWithText(CHIP, substring = false).assertCountEquals(1)
    }

    @Test fun enlargedTextKeepsBothOnTheirOwnRow() {
        compose.renderScreen(fontScale = 2f, trailing = chip) {
            ScreenHeader(
                title = "Measurements",
                eyebrow = "Track · Measurements",
                trailing = { TextButton(onClick = { actionTaps += 1 }) { Text(ACTION) } },
            )
        }

        compose.onNodeWithText(CHIP, substring = false).assertIsDisplayed()
        compose.onNodeWithText(ACTION, substring = false).assertIsDisplayed()
    }

    @Test fun theChipSitsInTheSamePlaceWhateverTheTextBesideIt() {
        // Track's header is a title and a one-line intro; Allergies adds an eyebrow and a longer
        // intro. Bottom-aligned, the chip followed that text down a line on Allergies and
        // Immunisations, so it moved as you went from Track to More. Pinned to the top, it doesn't.
        compose.renderScreen(trailing = chip) {
            Column {
                ScreenHeader(title = "Track", intro = "Last 90 days", modifier = Modifier.testTag(TRACK))
                ScreenHeader(
                    title = "Allergies & intolerances",
                    eyebrow = "More · Records",
                    intro = "Severe reactions first — this page is read in a hurry.",
                    modifier = Modifier.testTag(ALLERGIES),
                )
            }
        }

        val chips = compose.onAllNodesWithText(CHIP, substring = false)
        chips.assertCountEquals(2)
        val trackOffset = chips[0].bounds().top - compose.onNodeWithTag(TRACK).bounds().top
        val allergiesOffset = chips[1].bounds().top - compose.onNodeWithTag(ALLERGIES).bounds().top
        assertEquals("the chip must not drop with a taller header", trackOffset, allergiesOffset, 0.5f)
    }

    @Test fun theEyebrowIsDrawnInCapitalsButAnnouncedAsWritten() {
        // Screen readers can spell out words written in capitals.
        compose.renderScreen { ScreenHeader(title = "Allergies", eyebrow = "More · Records") }

        compose.onNodeWithText("More · Records", substring = false).assertIsDisplayed()
        compose.onAllNodesWithText("MORE · RECORDS", substring = false).assertCountEquals(0)
        compose.onNodeWithText("MORE · RECORDS", substring = false, useUnmergedTree = true).assertExists()
    }

    @Test fun aScreensOwnActionStillSitsOnTheBottomLine() {
        // Only the person slot is pinned: a screen's action stays level with the last line of text.
        compose.renderScreen {
            ScreenHeader(
                title = "Notifications",
                eyebrow = "More · System",
                // Three lines, so the text block is far taller than the action's 48dp touch target
                // and the two alignments land clearly apart.
                intro = LONG_INTRO,
                trailing = { TextButton(onClick = {}) { Text(ACTION) } },
            )
        }

        val introBottom = compose.onNodeWithText(LONG_INTRO).bounds().bottom
        val actionBottom = compose.onNodeWithText(ACTION, substring = false).bounds().bottom
        assertEquals("the action must stay level with the last line of text", introBottom, actionBottom, 8f)
    }

    @Test fun aPushedPageKeepsBackTitleAndChipOnOneLine() {
        compose.renderScreen(trailing = chip) {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                ScreenColumn("Treatment cycles", intro = "2 waiting on you") {}
            }
        }

        val title = compose.onNodeWithText("Treatment cycles").bounds()
        listOf(compose.onNodeWithContentDescription("Back"), compose.onNodeWithText(CHIP)).forEach {
            assertEquals("one line", title.center.y, it.bounds().center.y, 2f)
        }
        // The sentence is the page's first line, not the header's second.
        compose.onNode(hasText("2 waiting on you") and hasAnyAncestor(hasTestTag(SCREEN_HEADER_TAG))).assertDoesNotExist()
        compose.onNodeWithText("2 waiting on you").assertIsDisplayed()
    }

    @Test fun aPushedPageMovesItsActionsUnderATitleTheyWouldCut() {
        compose.renderScreen(fontScale = 2f, trailing = chip) {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                ScreenHeader(title = "Measurements", trailing = { TextButton(onClick = {}) { Text(ACTION) } })
            }
        }

        val titleBottom = compose.onNodeWithText("Measurements").bounds().bottom
        assertTrue(compose.onNodeWithText(CHIP).bounds().top >= titleBottom)
        assertTrue(compose.onNodeWithText(ACTION).bounds().top >= titleBottom)
    }

    @Test fun aPushedPageMovesItsActionsUnderALongTitle() {
        // Every word fits beside the actions, but the whole name does not: it must be readable.
        val name = "Full blood count and differential with film"
        compose.renderScreen(trailing = chip) {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                ScreenHeader(title = name, trailing = { TextButton(onClick = {}) { Text(ACTION) } })
            }
        }

        assertTrue(compose.onNodeWithText(CHIP).bounds().top >= compose.onNodeWithText(name).bounds().bottom)
    }

    private fun SemanticsNodeInteraction.bounds() = fetchSemanticsNode().boundsInRoot

    private companion object {
        const val CHIP = "Robert"
        const val ACTION = "Log a reading"
        const val TRACK = "track-header"
        const val ALLERGIES = "allergies-header"
        const val LONG_INTRO = "Three unread since yesterday: a reply from support, a new sign-in on a " +
            "tablet, and a reminder that a repeat prescription is due before the weekend."
    }
}
