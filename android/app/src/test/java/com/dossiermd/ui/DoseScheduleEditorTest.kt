package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.platform.testTag
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.assertIsNotFocused
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.DoseScheduleDto
import com.dossiermd.data.DoseSlotDto
import com.dossiermd.ui.theme.ThemeMode
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The canonical editor's timing reconciliation (vectors T1–T9
 * in TwinLogicTest.timingSharedVectors). TWIN: web DoseScheduleEditor.test.tsx "timing
 * reconciliation", iOS RegimenSaveFlowTests' editor cases.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DoseScheduleEditorTest {
    @get:Rule val compose = createComposeRule()

    private var latest: DoseScheduleDto? = null
    private var resolved = 0
    private val refusal = ScheduleTimingRefusal(
        "schedule_label_time_conflict", "Check timing: ‘At night’ is saved with 08:00.", 0, "night", "08:00", "21:00",
    )

    private fun sched(vararg slots: DoseSlotDto) = DoseScheduleDto(
        pattern = "daily", anchor_date = "2026-09-07", slots = slots.toList(), tz = "Europe/London",
    )

    private fun host(
        start: DoseScheduleDto,
        original: DoseScheduleDto? = null,
        refused: ScheduleTimingRefusal? = null,
        theme: ThemeMode = ThemeMode.LIGHT,
        fontScale: Float = 1f,
    ) {
        compose.renderScreen(theme = theme, fontScale = fontScale, highContrast = fontScale > 1f) {
            var value by remember { mutableStateOf(start) }
            var pending by remember { mutableStateOf(refused) }
            // The editor lives on a Surface in the app; without one its text falls back to the default
            // (black) content colour, which the dark capture then bakes in as dark-on-dark.
            androidx.compose.material3.Surface(color = androidx.compose.material3.MaterialTheme.colorScheme.background) {
                Box(Modifier.verticalScroll(rememberScrollState()).testTag("dose-schedule-editor")) {
                    DoseScheduleEditor(value, originalSchedule = original, refusal = pending,
                        onRefusalResolved = { pending = null; resolved++ }) { value = it; latest = it }
                }
            }
        }
    }

    private fun button(text: String) = compose.onNode(hasText(text, substring = false) and hasClickAction())

    @Test fun pendingTypedTimeAsksAndNeverRepairsOnItsOwn() {
        // a labelled slot at another time asks "Use time only" / "Keep label time".
        host(sched(DoseSlotDto("08:00", "night")))
        compose.onNodeWithText("Check timing: ‘At night’ is saved with 08:00.").assertExists()
        compose.onNode(hasTestTag("dose-slot-time-0") and SemanticsMatcher.keyIsDefined(SemanticsProperties.Error)).assertExists()
        button("Use time only").performScrollTo().performClick()
        assertEquals(listOf(DoseSlotDto("08:00", null)), latest?.slots)
        compose.onNodeWithText("Use time only").assertDoesNotExist()
    }

    @Test fun pendingKeepLabelTimeRestoresTheLabelTime() {
        host(sched(DoseSlotDto("08:00", "night")))
        button("Keep label time").performScrollTo().performClick()
        assertEquals(listOf(DoseSlotDto("21:00", "night")), latest?.slots)
    }

    @Test fun storedConflictIsReviewedWithBothExplicitChoices() {
        // opening writes nothing; each choice is an explicit edit.
        val stored = sched(DoseSlotDto("08:00", "night"))
        host(stored, original = stored)
        assertEquals(null, latest)
        button("Use time only").assertDoesNotExist()
        button("Use 21:00").performScrollTo().performClick()
        assertEquals(listOf(DoseSlotDto("21:00", "night")), latest?.slots)
    }

    @Test fun storedConflictKeepTimeWithoutLabel() {
        val stored = sched(DoseSlotDto("08:00", "night"))
        host(stored, original = stored)
        button("Keep 08:00 without a label").performScrollTo().performClick()
        assertEquals(listOf(DoseSlotDto("08:00", null)), latest?.slots)
    }

    @Test fun serverRefusalFocusesItsSlotAndLeavesTheOtherAlone() {
        host(sched(DoseSlotDto("08:00"), DoseSlotDto("12:00")), refused = refusal)
        compose.waitForIdle()
        compose.onNode(hasTestTag("dose-slot-time-0")).assertIsFocused()
        compose.onNode(hasTestTag("dose-slot-time-1")).assertIsNotFocused()
        button("Use 21:00").performScrollTo().performClick()
        assertEquals(listOf(DoseSlotDto("21:00", "night"), DoseSlotDto("12:00")), latest?.slots)
        assertEquals(1, resolved)
        button("Use 21:00").assertDoesNotExist()
    }

    @Test fun refusalForASlotTheDraftDoesNotHaveTargetsNothing() {
        host(sched(DoseSlotDto("09:00")), refused = refusal)
        compose.waitForIdle()
        button("Use 21:00").assertDoesNotExist()
        compose.onNode(hasTestTag("dose-slot-time-0")).assertIsNotFocused()
    }

    @Test fun duplicateKeepsItsAlertAheadOfTiming() {
        // T5 precedence: the duplicate error stays visible.
        host(sched(DoseSlotDto("08:00", "night"), DoseSlotDto("08:00")))
        compose.onNodeWithText("Each time can only be used once.").assertExists()
    }

    @Test fun anotherZoneOffersTheViewersOwn() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "Europe/London"))
        try {
            val sydney = sched(DoseSlotDto("18:00")).copy(remind = true, tz = "Australia/Sydney")
            host(sydney)
            button("Use London time").performScrollTo()
            compose.captureTagged("dose-schedule-editor", "regimen-other-time-zone-light")
            button("Use London time").performClick()
            assertEquals(sydney.copy(tz = "Europe/London"), latest)
            button("Use London time").assertDoesNotExist()
        } finally {
            DateFormatPrefs.clear()
        }
    }

    @Test fun removeButtonsNameTheirDose() {
        host(sched(DoseSlotDto("08:00"), DoseSlotDto()))
        compose.onNode(hasContentDescription("Remove the 08:00 dose")).assertExists()
        compose.onNode(hasContentDescription("Remove dose 2")).assertExists()
    }

    /** The one recording selector for `regimen-timing-review-dark-large.png`. */
    @Test fun legacyTimingReviewDarkLarge() {
        val stored = sched(DoseSlotDto("08:00", "night"))
        host(stored, original = stored, theme = ThemeMode.DARK, fontScale = 2f)
        button("Keep 08:00 without a label").performScrollTo()
        button("Use 21:00").assertExists()
        compose.captureTagged("dose-schedule-editor", "regimen-timing-review-dark-large")
    }
}
