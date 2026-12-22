package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.recordSectionItems
import com.dossiermd.ui.theme.Space
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RecordListHitTargetTest {
    @get:Rule val compose = createComposeRule()

    @Test fun clickableRowsKeepFullTargetsAtStandardText() = verifyRows(fontScale = 1f)

    @Test fun clickableRowsKeepFullTargetsAtLargeText() = verifyRows(fontScale = 2f)

    @Test
    fun selectableRowsInsetTitlesAndMetadataClearOfRoundedCorners() {
        compose.renderScreen(widthDp = 340, heightDp = 240) {
            RecordListBody(
                listOf(
                    RecordSection(
                        label = "History",
                        rows = listOf(
                            RecordRow(
                                "Typed condition",
                                trail = RowTrail.Plain("2 d"),
                                onClick = {},
                                selected = false,
                            ),
                            RecordRow(
                                "Migraine",
                                trail = RowTrail.Plain("48 h"),
                                onClick = {},
                                selected = true,
                            ),
                        ),
                    ),
                ),
            )
        }

        val safeHorizontal = 9.dp
        val safeVertical = 3.dp
        val selectableRows = compose.onAllNodes(isSelectable(), useUnmergedTree = true)
        selectableRows.assertCountEquals(2)
        listOf("Typed condition" to "2 d", "Migraine" to "48 h").forEachIndexed { index, (title, trail) ->
            val row = selectableRows[index].getUnclippedBoundsInRoot()
            val titleBounds = compose.onNodeWithText(title, substring = false, useUnmergedTree = true)
                .getUnclippedBoundsInRoot()
            val trailBounds = compose.onNodeWithText(trail, substring = false, useUnmergedTree = true)
                .getUnclippedBoundsInRoot()
            assertTrue("$title starts inside the rounded row", titleBounds.left - row.left >= safeHorizontal)
            assertTrue("$trail ends inside the rounded row", row.right - trailBounds.right >= safeHorizontal)
            assertTrue("$title clears the rounded row top", titleBounds.top - row.top >= safeVertical)
        }
    }

    @Test
    fun sectionLabelsAreAnnouncedAsWrittenNotInCapitals() {
        val sections = listOf(RecordSection(label = "Past records", rows = listOf(RecordRow("Asthma"))))
        compose.renderScreen {
            Column {
                RecordListBody(sections)
                LazyColumn { recordSectionItems("past", "Past records", 1, rowAt = { sections[0].rows[it] }) }
            }
        }

        compose.onAllNodesWithText("Past records", substring = false).assertCountEquals(2)
        compose.onAllNodesWithText("PAST RECORDS", substring = false).assertCountEquals(0)
    }

    private fun verifyRows(fontScale: Float) {
        var titleOnlyClicks = 0
        var subtitleClicks = 0
        compose.renderScreen(heightDp = 360, fontScale = fontScale) {
            RecordListBody(
                listOf(
                    RecordSection(
                        label = "Records",
                        rows = listOf(
                            RecordRow("Title only", onClick = { titleOnlyClicks += 1 }),
                            RecordRow("Read-only row"),
                            RecordRow(
                                "Title and subtitle",
                                subtitle = "Supporting detail",
                                onClick = { subtitleClicks += 1 },
                            ),
                        ),
                    ),
                ),
            )
        }

        val titleOnly = compose.onNode(hasText("Title only", substring = false) and hasClickAction())
        val withSubtitle = compose.onNode(hasText("Title and subtitle", substring = false) and hasClickAction())
        val minimumHeightPx = with(compose.density) { 44.dp.toPx() }
        assertMinimumHeight(titleOnly, minimumHeightPx, "title-only row at ${fontScale}x")
        assertMinimumHeight(withSubtitle, minimumHeightPx, "title-and-subtitle row at ${fontScale}x")

        compose.onNode(hasText("Read-only row", substring = false) and hasClickAction()).assertDoesNotExist()
        val readOnly = compose.onNodeWithText("Read-only row", substring = false)
        readOnly.fetchSemanticsNode()
        if (fontScale == 1f) {
            val readOnlyBounds = readOnly.fetchSemanticsNode().boundsInRoot
            val followingBounds = withSubtitle.fetchSemanticsNode().boundsInRoot
            val expectedGapPx = with(compose.density) { Space.rowGap.toPx() }
            assertEquals(
                "read-only row gained minimum-target height",
                expectedGapPx,
                followingBounds.top - readOnlyBounds.bottom,
                1f,
            )
        }

        titleOnly.performTouchInput { click(Offset(1f, 1f)) }
        compose.runOnIdle { assertEquals(1, titleOnlyClicks) }
        withSubtitle.performTouchInput { click(Offset(width - 1f, height - 1f)) }
        compose.runOnIdle { assertEquals(1, subtitleClicks) }
    }

    private fun assertMinimumHeight(node: SemanticsNodeInteraction, minimumHeightPx: Float, label: String) {
        val actualHeightPx = node.fetchSemanticsNode().boundsInRoot.height
        assertTrue("$label was ${actualHeightPx}px, below the 44dp target (${minimumHeightPx}px)", actualHeightPx >= minimumHeightPx)
    }
}
