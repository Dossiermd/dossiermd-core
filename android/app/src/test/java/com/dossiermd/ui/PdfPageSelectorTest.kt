package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.hasScrollAction
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performScrollToIndex
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The page count is what a PDF CLAIMS (`/Count`), so a tiny one-page file can declare a
 * million pages. The selector used `repeat(pageCount)` in a scrolling Row and composed every tile on
 * the main thread. It must compose only what is on screen and offer at most [PDF_PAGE_TILES_MAX].
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PdfPageSelectorTest {
    @get:Rule val compose = createComposeRule()

    private val pageTile = SemanticsMatcher("a page tile") {
        it.config.getOrElse(SemanticsProperties.ContentDescription) { emptyList() }.any { d -> d.startsWith("Page ") }
    }

    @Test fun aClaimedMillionPagesComposesOnlyTheVisibleTilesAndCapsTheRow() {
        compose.setContent { PdfPageSelector(pageCount = 1_000_000, selectedPage = 0, onSelect = {}) }
        compose.onNodeWithContentDescription("Page 1 of 1000000").assertExists()
        val composed = compose.onAllNodes(pageTile).fetchSemanticsNodes().size
        assertTrue("composed $composed tiles for one screen", composed in 1..50)

        compose.onNode(hasScrollAction()).performScrollToIndex(PDF_PAGE_TILES_MAX - 1)
        compose.onNodeWithContentDescription("Page $PDF_PAGE_TILES_MAX of 1000000").assertExists()
        compose.onNodeWithContentDescription("Page ${PDF_PAGE_TILES_MAX + 1} of 1000000").assertDoesNotExist()
    }

    @Test fun aShortDocumentStillOffersEveryPage() {
        compose.setContent { PdfPageSelector(pageCount = 3, selectedPage = 1, onSelect = {}) }
        for (n in 1..3) compose.onNodeWithContentDescription("Page $n of 3").assertExists()
    }
}
