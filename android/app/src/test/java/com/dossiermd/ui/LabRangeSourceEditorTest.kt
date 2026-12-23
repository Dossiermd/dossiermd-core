package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.AnnotatedString
import com.dossiermd.data.*
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The panel editor records where each range came from and the report's
 * own flag, and an edit sends both back (results are replaced wholesale). Drives the real
 * AddLabPanelDialog and reads the body it hands to save. TWIN: web AddLabPanelDialog.test.tsx.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class LabRangeSourceEditorTest {
    @get:Rule val compose = createComposeRule()
    private val catalog = LabCatalog(
        analytes = listOf(AnalyteCatalogEntry("potassium", "Potassium", "mmol/L", 3.5, 5.1)),
        panels = listOf(PanelCatalogEntry("electrolytes", "Electrolytes", listOf("potassium"))),
    )

    private fun field(label: String) = compose.onNode(hasSetTextAction() and hasText(label, substring = false))
    private fun choice(analyte: String) = compose.onNodeWithContentDescription("$analyte: $REPORT_FLAG_LABEL")
    private fun stateIs(state: String) = SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, state)
    private fun replace(label: String, raw: String) = field(label).performScrollTo().performTextReplacement(raw)
    private fun holds(text: String) = SemanticsMatcher.expectValue(SemanticsProperties.EditableText, AnnotatedString(text))

    private fun create(seed: LabPanelSeed? = null): MutableList<LabPanelCreate> {
        val saved = mutableListOf<LabPanelCreate>()
        compose.renderScreen { AddLabPanelDialog("mem-1", catalog, {}, { saved += it }, seed = seed) }
        compose.awaitText("Record test results")
        return saved
    }

    private fun save(saved: List<LabPanelCreate>): LabResultIn {
        compose.onNodeWithText("Save results").performClick()
        return compose.runOnIdle { saved.last().results.single() }
    }

    private fun edit(result: LabResultOut): MutableList<LabPanelUpdate> {
        val panel = LabPanelOut("panel", "mem-1", panel_type = "electrolytes", panel_name = "Electrolytes",
            collected_on = "2026-10-01", results = listOf(result))
        val updates = mutableListOf<LabPanelUpdate>()
        compose.renderScreen {
            AddLabPanelDialog("mem-1", catalog, {}, {}, panel = panel, onUpdate = { update, _ -> updates += update })
        }
        compose.awaitText("Edit test results")
        return updates
    }

    private val recorded = LabResultOut("r", "potassium", value = 6.9, unit = "mmol/L", ref_low = 3.6, ref_high = 5.2,
        flag = "high")

    @Test fun theIntroNoLongerPromisesAutomaticFlags() {
        create()
        compose.onNodeWithText(LAB_DIALOG_INTRO).assertExists()
    }

    @Test fun aTemplateRangeSavedUnchangedIsSuggested() {
        val saved = create()
        replace("Value", "4.2")
        val row = save(saved)
        assertEquals(3.5, row.ref_low!!, 0.0)
        assertEquals("suggested", row.ref_source)
        assertNull("Not marked sends no flag", row.flag)
    }

    @Test fun typingInARangeFieldMakesItTheUsersRange() {
        val saved = create()
        replace("Value", "4.2")
        replace("Ref. high", "5.3")
        assertEquals("user", save(saved).ref_source)
    }

    @Test fun aRowClearedOfItsRangeSendsNoSource() {
        val saved = create()
        replace("Value", "4.2")
        replace("Ref. low", "")
        replace("Ref. high", "")
        val row = save(saved)
        assertNull(row.ref_low); assertNull(row.ref_high)
        assertNull(row.ref_source)
    }

    // A suggestion holds only in a unit it can be stated in (`LabRow.withUnit`). TWIN: web
    // AddLabPanelDialog.test.tsx "drops a suggested range when the unit changes…" / "keeps a range the
    // person typed when the unit changes" ↔ iOS LabSuggestedRangeUnitTests.
    @Test fun aSuggestedRangeIsDroppedWhenTheUnitChangesToOneItCannotBeStatedIn() {
        val saved = create()
        replace("Value", "95")
        compose.onNodeWithText("High", substring = false).assertExists()
        replace("Unit", "mg/dL")
        field("Ref. low").assert(holds(""))
        field("Ref. high").assert(holds(""))
        // No range left, so the value is no longer judged against potassium's mmol/L range.
        compose.onNodeWithText("High", substring = false).assertDoesNotExist()
        val row = save(saved)
        assertEquals(95.0, row.value!!, 0.0)
        assertEquals("mg/dL", row.unit)
        assertNull(row.ref_low); assertNull(row.ref_high)
        assertNull(row.ref_source)
    }

    // Typing passes through units the suggestion can't be stated in ("mmol/"): the row stays
    // suggested with blank bounds, so finishing the unit brings the range back.
    @Test fun aSuggestedRangeReturnsWhenTheUnitReturnsToTheCataloguesOwn() {
        val saved = create()
        replace("Value", "4.2")
        replace("Unit", "mmol/")
        field("Ref. low").assert(holds(""))
        field("Ref. high").assert(holds(""))
        replace("Unit", "mmol/l")
        field("Ref. low").assert(holds("3.5"))
        field("Ref. high").assert(holds("5.1"))
        val row = save(saved)
        assertEquals("mmol/l", row.unit)
        assertEquals(3.5, row.ref_low!!, 0.0); assertEquals(5.1, row.ref_high!!, 0.0)
        assertEquals("suggested", row.ref_source)
    }

    @Test fun aSuggestedRowBlankedByItsUnitIsSentWithNoRange() {
        val saved = create()
        replace("Value", "4.2")
        replace("Unit", "mmol/")
        val row = save(saved)
        assertEquals("mmol/", row.unit)
        assertNull(row.ref_low); assertNull(row.ref_high)
        assertNull("A blank suggested row is sent as no range", row.ref_source)
    }

    @Test fun aSuggestedRangeIsRestatedInAnotherSpellingOfItsUnit() {
        val saved = create()
        replace("Value", "4.2")
        replace("Unit", "mmol/l")
        field("Ref. low").assert(holds("3.5"))
        val row = save(saved)
        assertEquals("mmol/l", row.unit)
        assertEquals(3.5, row.ref_low!!, 0.0); assertEquals(5.1, row.ref_high!!, 0.0)
        assertEquals("suggested", row.ref_source)
    }

    @Test fun aRangeThePersonTypedSurvivesAUnitChange() {
        val saved = create()
        replace("Value", "16")
        replace("Ref. low", "13")
        replace("Ref. high", "20")
        replace("Unit", "mg/dL")
        val row = save(saved)
        assertEquals("mg/dL", row.unit)
        assertEquals(13.0, row.ref_low!!, 0.0); assertEquals(20.0, row.ref_high!!, 0.0)
        assertEquals("user", row.ref_source)
    }

    // TWIN: web AddLabPanelDialog.test.tsx ↔ iOS LabDisplayRegressionTests.
    @Test fun aReportsUnknownCollectionDateIsAskedForNotToday() {
        val saved = create(LabPanelSeed("electrolytes", "Electrolytes", null, "doc",
            listOf(ExtractedLabResult("potassium", "Potassium", 4.2, "mmol/L"))))
        compose.onNodeWithText(COLLECTION_DATE_NEEDED).assertExists()
        compose.onNodeWithText("Save results").assertIsNotEnabled()
        assertTrue(saved.isEmpty())
    }

    @Test fun aReviewedPrintedRangeIsTheReports() {
        val saved = create(LabPanelSeed("electrolytes", "Electrolytes", "2026-10-01", "doc",
            listOf(ExtractedLabResult("potassium", "Potassium", 4.2, "mmol/L", 3.6, 5.2))))
        val row = save(saved)
        assertEquals(3.6, row.ref_low!!, 0.0)
        assertEquals("report", row.ref_source)
    }

    @Test fun aPrintedBoundNeverBorrowsTheCataloguesOtherSide() {
        // The report printed "< 5.2" only: the low side stays open instead of taking our 3.5.
        val saved = create(LabPanelSeed("electrolytes", "Electrolytes", "2026-10-01", "doc",
            listOf(ExtractedLabResult("potassium", "Potassium", 4.2, "mmol/L", ref_high = 5.2))))
        val row = save(saved)
        assertNull(row.ref_low)
        assertEquals(5.2, row.ref_high!!, 0.0)
        assertEquals("report", row.ref_source)
    }

    @Test fun aReviewThatFallsBackToTheCatalogueIsSuggested() {
        val saved = create(LabPanelSeed("electrolytes", "Electrolytes", "2026-10-01", "doc",
            listOf(ExtractedLabResult("potassium", "Potassium", 4.2, "mmol/L"))))
        val row = save(saved)
        assertEquals(3.5, row.ref_low!!, 0.0)
        assertEquals("suggested", row.ref_source)
    }

    @Test fun aFlagReadFromTheReportIsRecorded() {
        val saved = create(LabPanelSeed("electrolytes", "Electrolytes", "2026-10-01", "doc",
            listOf(ExtractedLabResult("potassium", "Potassium", 5.6, "mmol/L", ref_high = 5.2, report_flag = "high"))))
        assertEquals("high", save(saved).flag)
    }

    // TWIN: web AddLabPanelDialog.test.tsx ↔ iOS LabDisplayRegressionTests.
    @Test fun aResultPrintedOnlyAsALimitStaysText() {
        val saved = create(LabPanelSeed("electrolytes", "Electrolytes", "2026-10-01", "doc", listOf(
            ExtractedLabResult("potassium", "Potassium", unit = "mmol/L", value_text = "< 1.5", ref_text = "3.5 - 5.1"))))
        compose.onNodeWithText("< 1.5 mmol/L").assertExists()
        compose.onNodeWithText("3.5 - 5.1").assertExists()
        val row = save(saved)
        assertEquals("< 1.5 mmol/L", row.value_text)
        assertEquals("3.5 - 5.1", row.ref_text)
        assertEquals("report", row.ref_source)
        assertNull(row.value); assertNull(row.ref_low); assertNull(row.flag)
    }

    @Test fun aRangeWeCouldNotReadIsNeverReplacedByTheCatalogues() {
        val saved = create(LabPanelSeed("electrolytes", "Electrolytes", "2026-10-01", "doc",
            listOf(ExtractedLabResult("potassium", "Potassium", 4.2, "mmol/L", range_unread = true))))
        compose.onNodeWithText(RANGE_UNREAD_NOTE).assertExists()
        replace("Ref. low", "3")
        compose.onNodeWithText(RANGE_UNREAD_NOTE).assertDoesNotExist()
        replace("Ref. low", "")
        val row = save(saved)
        assertNull(row.ref_low); assertNull(row.ref_high); assertNull(row.ref_source)
    }

    @Test fun theReportsOwnFlagIsPreviewedAndSent() {
        val saved = create()
        replace("Value", "6.9")
        // The range comparison alone says high — never critical from our catalogue.
        compose.onNodeWithText("High", substring = false).assertExists()
        // Each row's chooser is named for its analyte; the choice is its state.
        choice("Potassium").assert(stateIs(REPORT_FLAG_NOT_MARKED)).performScrollTo().performClick()
        // "Not marked" leads the choices.
        compose.onAllNodesWithText(REPORT_FLAG_NOT_MARKED, substring = false).assertCountEquals(2)
        compose.onNodeWithText("Critical high", substring = false).performClick()
        choice("Potassium").assert(stateIs("Critical high"))
        // The live chip follows the recorded flag.
        compose.onNode(hasText("Critical high", substring = false) and hasClickAction().not()).assertExists()
        val row = save(saved)
        assertEquals("critical_high", row.flag)
        assertEquals("suggested", row.ref_source)
    }

    @Test fun anUntouchedEditSendsBackTheRecordedFlagAndSource() {
        val updates = edit(recorded.copy(ref_source = "report", report_flag = "high"))
        choice("Potassium").assert(stateIs("High"))
        compose.onNodeWithText("Save changes").performClick()
        compose.runOnIdle {
            val row = updates.single().results!!.single()
            assertEquals("high", row.flag)
            assertEquals("report", row.ref_source)
            assertEquals(3.6, row.ref_low!!, 0.0)
        }
    }

    @Test fun anOldResultWithoutASourceIsNeverGivenOne() {
        val updates = edit(recorded)
        compose.onNodeWithText("Save changes").performClick()
        compose.runOnIdle {
            val row = updates.single().results!!.single()
            assertNull("A result saved before sources existed stays unknown", row.ref_source)
            assertNull(row.flag)
        }
    }

    @Test fun aStoredFlagOutsideTheChoicesOpensAsNotMarked() {
        val updates = edit(recorded.copy(ref_source = "user", report_flag = "normal"))
        choice("Potassium").assert(stateIs(REPORT_FLAG_NOT_MARKED))
        compose.onNodeWithText("Save changes").performClick()
        compose.runOnIdle {
            val row = updates.single().results!!.single()
            assertNull(row.flag)
            assertEquals("user", row.ref_source)
        }
    }

    @Test fun aQualitativeRowTakesTheReportsFlagToo() {
        val saved = mutableListOf<LabPanelCreate>()
        compose.renderScreen { AddLabPanelDialog("mem-1", LabCatalog(), {}, { saved += it }) }
        compose.awaitText("Record test results")
        compose.onNodeWithText("Add text result").performScrollTo().performClick()
        // Both custom rows: name the text one (the second) and give it a result.
        compose.onAllNodes(hasSetTextAction() and hasText("Analyte name", substring = false))[1]
            .performScrollTo().performTextReplacement("Hep C antibody")
        // The row with no name yet still has a name of its own (web: `label || "Analyte"`).
        choice("Analyte").assertExists()
        replace("Result", "Negative")
        replace("Expected", "Negative")
        choice("Hep C antibody").performScrollTo().performClick()
        compose.onNodeWithText("Abnormal", substring = false).performClick()
        compose.onNodeWithText("Save results").performClick()
        compose.runOnIdle {
            val row = saved.single().results.single()
            assertEquals("hep_c_antibody", row.analyte)
            assertEquals("abnormal", row.flag)
            assertEquals("Typing the expected text is the user's range", "user", row.ref_source)
        }
    }
}
