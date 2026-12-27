package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.SegmentedControl
import org.junit.Assert
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FormControlAuditTest {
    @get:Rule val compose = createComposeRule()

    @Test fun aTypedDatePastTheLimitCannotBeConfirmed() {
        val picked = mutableListOf<String>()
        compose.renderScreen { DateField("Date given", "2026-12-27", maxDate = "2026-12-27") { picked += it } }
        compose.onNodeWithContentDescription("Date given picker").performClick()
        compose.onNodeWithText("OK").assertIsEnabled()
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction() and hasAnyAncestor(isDialog())).performTextReplacement("12272062")
        compose.onNodeWithText("OK").assertIsNotEnabled()
        compose.onNode(hasSetTextAction() and hasAnyAncestor(isDialog())).performTextReplacement("12262026")
        compose.onNodeWithText("OK").performClick()
        compose.runOnIdle { Assert.assertEquals(listOf("2026-12-26"), picked) }
    }

    @Test fun mountedAccountPickersUpdateWithoutChangingDraftOrOpenSelection() {
        val previous = DateFormatPrefs.context
        var changes = 0
        var picked: String? = null
        val draft = mutableStateOf("keep draft")
        val wallTime = mutableStateOf("08:05")
        try {
            compose.runOnIdle { DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "UTC")) }
            compose.renderScreen {
                Column {
                    field(draft.value, "Format draft") { draft.value = it }
                    DateField("Civil day", "2024-02-29") { changes++ }
                    TimeField("Wall time", wallTime.value) { wallTime.value = it; picked = it; changes++ }
                }
            }
            compose.onNodeWithText("29/02/2024").assertExists()
            compose.onNodeWithContentDescription("Wall time picker").performClick()
            // Material3 clears the dial number's text semantics and names it by hour cycle.
            compose.onNodeWithContentDescription("10 hours").assertHasClickAction().performClick()
            compose.runOnIdle { DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "Asia/Tokyo")) }
            compose.onNodeWithText("AM", useUnmergedTree = true).assertExists()
            compose.runOnIdle { DateFormatPrefs.apply(AccountFormatPreferences(country = "US", time_style = "h24", timezone = "Asia/Tokyo")) }
            compose.onNodeWithText("AM", useUnmergedTree = true).assertDoesNotExist()
            compose.runOnIdle { DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "Asia/Tokyo")) }
            compose.onNodeWithText("AM", useUnmergedTree = true).assertExists()
            compose.runOnIdle {
                org.junit.Assert.assertEquals(0, changes)
                org.junit.Assert.assertEquals("08:05", wallTime.value)
            }
            compose.onNodeWithText("OK").performClick()
            compose.runOnIdle {
                org.junit.Assert.assertEquals(1, changes)
                org.junit.Assert.assertEquals("10:05", picked)
                changes = 0
            }
            compose.onNodeWithText("02/29/2024").assertExists()
            compose.onNodeWithContentDescription("Civil day picker").assert(
                SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.StateDescription, "02/29/2024"))
            compose.onNodeWithText("10:05 AM").assertExists()
            compose.runOnIdle {
                org.junit.Assert.assertEquals("keep draft", draft.value)
                org.junit.Assert.assertEquals(0, changes)
            }
        } finally {
            compose.runOnIdle { DateFormatPrefs.apply(AccountFormatPreferences(previous.country, previous.dateStyle, previous.timeStyle, previous.timezone)) }
        }
    }

    @Test fun sharedFormControlsPropagateEveryInteraction() {
        val single = mutableStateOf("one")
        val multi = mutableStateOf(setOf("alpha"))
        val toggled = mutableStateOf(false)
        val typed = mutableStateOf("")
        var deleted = false
        compose.renderScreen {
            Column {
                field(typed.value, "Audit text") { typed.value = it }
                ChipRow(listOf("one" to "Choice one", "two" to "Choice two"), single.value) { single.value = it }
                MultiChipRow(listOf("alpha" to "Alpha option", "beta" to "Beta option"), multi.value) { value ->
                    multi.value = if (value in multi.value) multi.value - value else multi.value + value
                }
                ToggleRow("Audit toggle", toggled.value) { toggled.value = it }
                DeleteRow("audit item") { deleted = true }
            }
        }

        compose.onNodeWithText("Audit text").performTextInput("changed")
        compose.onNodeWithText("Choice two").performClick()
        compose.onNodeWithText("Beta option").performClick()
        compose.onNodeWithContentDescription("Audit toggle").performClick()
        compose.onNodeWithText("Delete audit item").performClick()
        compose.onNodeWithText("Tap again to delete").performClick()

        compose.runOnIdle {
            Assert.assertEquals("changed", typed.value)
            Assert.assertEquals("two", single.value)
            Assert.assertEquals(setOf("alpha", "beta"), multi.value)
            Assert.assertTrue(toggled.value)
            Assert.assertTrue(deleted)
        }
    }

    @Test fun disabledSharedControlsAreTruthfullyDisabled() {
        var callbacks = 0
        compose.renderScreen {
            Column {
                field("locked", "Disabled text", enabled = false) { callbacks++ }
                ChipRow(listOf("one" to "Disabled choice"), "", enabled = false) { callbacks++ }
                MultiChipRow(listOf("alpha" to "Disabled multi choice"), emptySet(), enabled = false) { callbacks++ }
                ToggleRow("Disabled toggle", false, enabled = false) { callbacks++ }
                DateField("Disabled date", "", enabled = false) { callbacks++ }
                SegmentedControl(listOf("a" to "Disabled segment"), "", onSelect = { callbacks++ }, enabled = false)
            }
        }

        compose.onNodeWithText("locked", substring = false).assert(hasSetTextAction().not())
        listOf("Disabled choice", "Disabled multi choice", "Disabled segment").forEach { label ->
            compose.onNodeWithText(label, substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        }
        compose.onNodeWithContentDescription("Disabled toggle").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithContentDescription("Disabled date picker").assertIsNotEnabled().tapEvenIfDisabled()
        compose.runOnIdle { Assert.assertEquals(0, callbacks) }
        compose.onNode(isDialog()).assertDoesNotExist()
    }

    @Test fun readOnlyPickerFieldsExposeNamedTapTargetsAndOpenTheirDialogs() {
        compose.renderScreen {
            Column {
                DateField("Start date", "2026-09-16") {}
                TimeField("Reminder time", "09:00") {}
                YearField("1980") {}
                SearchablePickerField(
                    label = "Metric",
                    value = "weight",
                    options = listOf("weight" to "Weight", "height" to "Height"),
                    onPick = {},
                )
            }
        }

        listOf("Start date picker", "Reminder time picker", "Year of birth picker", "Metric picker").forEach { label ->
            compose.onNodeWithContentDescription(label).assertHasClickAction()
        }

        compose.onNodeWithContentDescription("Start date picker").performClick()
        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithText("Cancel").performClick()

        compose.onNodeWithContentDescription("Reminder time picker").performClick()
        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithText("Cancel").performClick()

        compose.onNodeWithContentDescription("Year of birth picker").performClick()
        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithText("Cancel").performClick()

        compose.onNodeWithContentDescription("Metric picker").performClick()
        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithText("Cancel").performClick()
    }

    @Test fun disabledTimePickerHasNoClickAction() {
        compose.renderScreen { TimeField("Reminder time", "09:00", enabled = false) {} }
        compose.onNodeWithContentDescription("Reminder time picker").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNode(isDialog()).assertDoesNotExist()
    }
}
