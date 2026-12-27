package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MeasurementOut
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** TWIN: iOS BodyCompositionRenderTests / web measurementDomainConsumers.test.tsx. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class BodyCompositionRenderTest {
    @get:Rule val compose = createComposeRule()

    private fun reading(metric: String, value: Double, excluded: Boolean = false): MeasurementOut =
        canonicalReadingFixture(MeasurementOut(metric, "p", metric,
            measured_at = "2026-10-16T08:00:00Z", value = value,
            value2 = if (metric == "blood_pressure") 82.0 else null)).let {
            if (excluded) it.copy(canonical_value = null, canonical_value2 = null,
                canonical_status = "unconvertible") else it
        }

    private fun render(rows: List<MeasurementOut>) {
        compose.renderScreen { BodyCompositionCard(rows, "female") }
    }

    @Test fun nonBodyReadingsDoNotCreateAnUnavailableCard() {
        render(listOf(reading("blood_pressure", 128.0)))
        compose.onNodeWithText("Body composition", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText("Body composition unavailable").assertDoesNotExist()
    }

    @Test fun weightWithoutHeightDoesNotCreateAnUnavailableCard() {
        render(listOf(reading("weight", 70.0)))
        compose.onNodeWithText("Body composition", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText("Body composition unavailable").assertDoesNotExist()
    }

    @Test fun excludedNonBodyReadingsDoNotCreateAnUnavailableCard() {
        render(listOf(reading("blood_pressure", 999.0, excluded = true)))
        compose.onNodeWithText("Body composition unavailable").assertDoesNotExist()
        compose.onNodeWithText("excluded from calculations", substring = true).assertDoesNotExist()
    }

    @Test fun excludedBodyReadingsKeepTheUnavailableCardAndOnlyTheirCount() {
        render(listOf(reading("weight", 999.0, excluded = true), reading("blood_pressure", 999.0, excluded = true)))
        compose.onNodeWithText("Body composition unavailable").assertExists()
        compose.onNodeWithText("1 excluded from calculations — Unit needs review.").assertExists()
    }

    @Test fun eligibleBodyTilesDoNotCountUnrelatedExclusions() {
        render(listOf(reading("weight", 70.0), reading("height", 175.0), reading("blood_pressure", 999.0, excluded = true)))
        compose.onNodeWithText("BMI").assertExists()
        compose.onNodeWithText("22.9").assertExists()
        compose.onNodeWithText("Body composition unavailable").assertDoesNotExist()
        compose.onNodeWithText("excluded from calculations", substring = true).assertDoesNotExist()
    }

    // A known child's BMI (30 kg / 120 cm = 20.8) gets the Growth note, never an adult band.
    @Test fun aKnownChildGetsTheGrowthNoteInsteadOfAnAdultCategory() {
        var opened = 0
        val rows = listOf(reading("weight", 30.0), reading("height", 120.0))
        compose.renderScreen { BodyCompositionCard(rows, "female", minor = true, onOpenGrowth = { opened++ }) }
        compose.onNodeWithText("Healthy weight").assertDoesNotExist()
        compose.onNodeWithText(BMI_CHILD_NOTE).assertHasClickAction().performClick()
        org.junit.Assert.assertEquals(1, opened)
    }

    // 60 cm waist and hip at 120 cm: on adult bands "Increased risk", "High risk" and "Very lean".
    private val shape = listOf(reading("height", 120.0), reading("waist", 60.0), reading("hip", 60.0))

    @Test fun aKnownChildsShapeFiguresHaveNoAdultCategoryAndOneNote() {
        compose.renderScreen { BodyCompositionCard(shape, "female", minor = true) }
        listOf("Waist-to-height", "Waist-to-hip", "Body roundness", "0.50").forEach { compose.onNodeWithText(it).assertExists() }
        listOf("Healthy", "Increased risk", "Abdominal obesity", "High risk", "Very lean", "Elevated").forEach {
            compose.onNodeWithText(it).assertDoesNotExist()
        }
        compose.onAllNodesWithText(SHAPE_CHILD_NOTE).assertCountEquals(1)
        compose.onNodeWithText(BMI_CHILD_NOTE).assertDoesNotExist()
    }

    // While the person's row is unread nothing is judged, and nobody is told they are under 18.
    @Test fun anUnreadPersonGetsNeitherACategoryNorAChildNote() {
        compose.renderScreen { BodyCompositionCard(shape + reading("weight", 30.0), "female", minor = null) }
        compose.onNodeWithText("0.50").assertExists()
        listOf("Healthy weight", "Increased risk", "High risk", "Very lean", SHAPE_CHILD_NOTE, BMI_CHILD_NOTE).forEach {
            compose.onNodeWithText(it).assertDoesNotExist()
        }
    }

    @Test fun anUnknownAgeKeepsTheAdultShapeCategories() {
        render(shape)
        compose.onNodeWithText("Increased risk").assertExists()
        compose.onNodeWithText("High risk").assertExists()
        compose.onNodeWithText(SHAPE_CHILD_NOTE).assertDoesNotExist()
    }

    @Test fun anAdultKeepsTheAdultCategory() {
        val rows = listOf(reading("weight", 30.0), reading("height", 120.0))
        compose.renderScreen { BodyCompositionCard(rows, "female", minor = false) }
        compose.onNodeWithText("Healthy weight").assertExists()
        compose.onNodeWithText(BMI_CHILD_NOTE).assertDoesNotExist()
    }
}
