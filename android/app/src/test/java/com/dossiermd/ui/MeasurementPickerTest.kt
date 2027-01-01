package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MeasurementOut
import com.dossiermd.ui.theme.ThemeMode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

/** Finds [option] in the measurement list and chooses it. */
fun ComposeContentTestRule.pickMeasurement(option: String, search: String = option) {
    onNodeWithContentDescription("All measurements").performClick()
    onNodeWithText("Search measurements").performTextInput(search)
    onNode(hasText(option) and hasClickAction() and !hasSetTextAction() and hasAnyAncestor(isDialog())).performClick()
}

/** Finds [option] in the searchable list behind the field [label] and chooses it. */
fun ComposeContentTestRule.pickFrom(label: String, option: String) {
    onNodeWithContentDescription("$label picker").performClick()
    onNodeWithText("Search").performTextInput(option)
    onNode(hasText(option) and hasClickAction() and !hasSetTextAction() and hasAnyAncestor(isDialog())).performClick()
}

/** TWIN: web `measurementPicker.test.ts`, iOS `MeasurementPickerTests`. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class MeasurementPickerTest {
    @get:Rule val compose = createComposeRule()

    private fun reading(metric: String, at: String, value: Double = 1.0, source: String = "manual", custom: String? = null) =
        MeasurementOut("$metric-$at", "mem-1", metric, "u", at, value, source = source, custom_metric = custom)

    @Test fun recentIsWhatThePersonTypedNewestFirstNeverASync() {
        val rows = listOf(
            reading("steps", "2026-12-30T09:00:00Z", source = "health_app"),
            reading("weight", "2026-12-28T09:00:00Z"),
            reading("other", "2026-12-29T09:00:00Z", custom = "Ketones"),
            reading("heart_rate", "2026-12-27T09:00:00Z", source = "home_test"),
            reading("other", "2026-12-30T10:00:00Z"),
        )
        assertEquals(listOf("other:Ketones", "weight", "heart_rate"), recentTypedSeries(rows))
    }

    @Test fun theOpenedSeriesLeadsAndTheUsualThreeFillTheRest() {
        assertEquals(listOf("blood_pressure", "weight", "blood_glucose"), shortcutSeries("blood_pressure", "blood_pressure", emptyList()))
        assertEquals(listOf("steps", "inr", "blood_pressure"), shortcutSeries("steps", "steps", listOf("inr")))
        assertEquals(listOf("weight", "inr", "hrv"), shortcutSeries("weight", "weight", listOf("inr", "weight", "hrv", "height")))
    }

    @Test fun choosingATileMovesNothingAndChoosingFromTheListTakesTheLastTile() {
        val recent = listOf("weight", "inr")
        assertEquals(shortcutSeries("blood_pressure", "blood_pressure", recent), shortcutSeries("blood_pressure", "inr", recent))
        assertEquals(listOf("blood_pressure", "weight", "hrv"), shortcutSeries("blood_pressure", "hrv", recent))
    }

    @Test fun theListHoldsEveryMetricOnceAndThePersonsOwnSeries() {
        val sections = measurementSections(recent = listOf("weight"), own = listOf("Ketones"))
        assertEquals("Recent", sections.first().title)
        val listed = sections.drop(1).flatMap { it.options }.map { it.first }
        assertEquals(METRIC_OPTIONS.map { it.first }.toSet() + setOf("other:Ketones", "other"), listed.toSet())
        assertEquals(listed.distinct(), listed)
        assertTrue(measurementSections().none { it.title == "Recent" })
    }

    @Test fun anOldReadingShowsItsYear() {
        val hint = latestReadingHints(listOf(reading("other", "2024-01-08T09:00:00Z", 1.4, custom = "Ketones").copy(canonical_status = "custom", canonical_version = 1)), null, LocalDate.of(2026, 12, 31)).values.single()
        assertTrue(hint, hint.contains("2024"))
    }

    @Test fun aMetricThePhonesDoNotListKeepsItsName() {
        assertEquals("BMI", metricFieldSections("bmi").first().options.single().second)
        assertEquals(measurementSections(other = "Other"), metricFieldSections("weight"))
    }

    private var picked by mutableStateOf("blood_pressure")
    private var created by mutableStateOf<String?>(null)
    private var readings by mutableStateOf<List<MeasurementOut>?>(null)

    private fun show(scale: Float = 1f, theme: ThemeMode = ThemeMode.LIGHT) = compose.renderScreen(theme = theme, fontScale = scale) {
        MeasurementPicker("blood_pressure", picked, readings, null, LocalDate.of(2026, 12, 31), true, { picked = it }, { created = it })
    }

    @Test fun noTileChangesNameWhileTheReadIsOnItsWay() {
        show()
        compose.onNode(hasText("Blood pressure") and isSelected()).assertIsDisplayed()
        compose.onAllNodes(isSelectable()).assertCountEquals(1)
        compose.runOnIdle { readings = listOf(reading("inr", "2026-12-30T09:00:00Z")) }
        compose.awaitText("INR")
        compose.onAllNodes(isSelectable()).assertCountEquals(3)
    }

    @Test fun theListSearchesByOtherWordsAndTakesANewName() {
        readings = emptyList()
        show()
        compose.pickMeasurement("Heart rate", search = "pulse")
        assertEquals("heart_rate", picked)
        compose.onNodeWithContentDescription("All measurements").performClick()
        compose.onNodeWithText("Search measurements").performTextInput("Mood ")
        compose.onNodeWithText("Add “Mood” as your own measurement").performClick()
        assertEquals("Mood", created)
        compose.onNodeWithText("Search measurements").assertDoesNotExist()
    }

    @Test fun aNameTheListAlreadyHasIsNotOfferedAsNew() {
        readings = listOf(reading("other", "2026-12-30T09:00:00Z", custom = "Ketones"))
        show()
        compose.onNodeWithContentDescription("All measurements").performClick()
        compose.onNodeWithText("Search measurements").performTextInput("ketones")
        compose.onNodeWithText("as your own measurement", substring = true).assertDoesNotExist()
    }

    @Test fun drawnList() {
        readings = listOf(reading("weight", "2026-12-28T09:00:00Z", 71.4), reading("inr", "2026-12-20T09:00:00Z", 2.4))
        show(theme = ThemeMode.DARK)
        compose.onNodeWithContentDescription("All measurements").performClick()
        compose.awaitText("Heart and circulation")
        compose.captureDialog("measurement-picker-list-dark")
    }
}
