package com.dossiermd.ui.onboarding

import com.dossiermd.data.AnalyteCatalogEntry
import com.dossiermd.data.LabResultIn
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

// TWIN: web/src/components/onboarding/LabStep.test.tsx (the request body is the same).
class LabStepTest {
    private val hba1c = AnalyteCatalogEntry("hba1c", "HbA1c", "%", 4.0, 5.6)
    private val potassium = AnalyteCatalogEntry("potassium", "Potassium", "mmol/L", 3.5, 5.0)
    private val fixture = requireNotNull(javaClass.getResourceAsStream("/lab_reference_ranges_v1.json"))
        .bufferedReader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
    private val catalog = listOf(hba1c, potassium)

    @Test fun saveNeedsANameAndANumericValue() {
        assertFalse(canSaveLab("", "6.2"))
        assertFalse(canSaveLab("HbA1c", ""))
        assertFalse(canSaveLab("HbA1c", "abc"))
        assertFalse(canSaveLab("***", "6.2"))
        assertTrue(canSaveLab("HbA1c", "6,2"))
    }

    @Test fun aNonNumericValueSaysHowToFixIt() {
        assertNull(labValueError(""))
        assertNull(labValueError("6.2"))
        assertEquals("Enter a number using a dot or comma.", labValueError("six"))
    }

    @Test fun aListedNameFillsItsUnit() {
        assertEquals("%", labUnitForName(catalog, "hba1c"))
        assertEquals("", labUnitForName(catalog, "Anti-Xa level"))
    }

    @Test fun aListedAnalyteIsSavedAsAOneResultPanelWithItsRange() {
        val body = labPanelBody("self-1", catalog, "HbA1c", "6,2", "%", "2026-11-04", false)
        assertEquals("self-1", body.member_id)
        assertEquals("custom", body.panel_type)
        assertEquals("HbA1c", body.panel_name)
        assertEquals("2026-11-04", body.collected_on)
        assertFalse(body.fasting)
        assertEquals(false, body.exclude_from_processing)
        // The catalogue range saved unchanged is an accepted SUGGESTED range.
        assertEquals(listOf(LabResultIn("hba1c", value = 6.2, unit = "%", ref_low = 4.0, ref_high = 5.6, ref_source = "suggested")), body.results)
    }

    @Test fun theSuggestedRangeItWillSaveIsShownFirst() {
        // TWIN: web LabStep.test.tsx ↔ iOS OnboardingStepsATests; copy from the shared fixture.
        val vector = fixture["onboarding_range_note"].asJsonArray.first().asJsonObject
        assertEquals("3.5–5.1", vector["band"].asString)
        val k = AnalyteCatalogEntry("potassium", "Potassium", "mmol/L", 3.5, 5.1)
        assertEquals(vector["expected"].asString, labRangeNote(listOf(k), "Potassium", "mmol/L", "en-GB"))
        assertEquals(
            "Suggested range 4.0–5.6 %. Saving accepts it; you can change it later in Labs.",
            labRangeNote(catalog, "HbA1c", "%", "en-GB"),
        )
        // It names the unit the person typed and will save, trimmed — not the catalogue's spelling.
        assertEquals("Suggested range 3.5–5.1 MMOL/l. Saving accepts it; you can change it later in Labs.",
            labRangeNote(listOf(k), "Potassium", " MMOL/l ", "en-GB"))
        // A unitless entry and a blank unit name no unit (the fixture's second vector).
        val unitless = fixture["onboarding_range_note"].asJsonArray[1].asJsonObject
        val tsh = AnalyteCatalogEntry("tsh", "TSH", null, 0.4, 4.0)
        assertEquals(unitless["expected"].asString, labRangeNote(listOf(tsh), "TSH", "", "en-GB"))
        // A one-sided range is still a suggested range.
        val ldl = AnalyteCatalogEntry("ldl", "LDL", "mmol/L", null, 3.0)
        assertEquals("Suggested range ≤ 3 mmol/L. Saving accepts it; you can change it later in Labs.",
            labRangeNote(listOf(ldl), "LDL", "mmol/L", "en-GB"))
    }

    @Test fun noRangeAppliesSoNothingIsShownOrSent() {
        assertNull(labRangeNote(catalog, "HbA1c", "mmol/mol", "en-GB"))
        assertNull(labRangeNote(catalog, "Anti-Xa level", "IU/mL", "en-GB"))
        val bare = AnalyteCatalogEntry("ferritin", "Ferritin", "µg/L")
        assertNull(labRangeNote(listOf(bare), "Ferritin", "µg/L", "en-GB"))
        assertNull(labPanelBody("s", listOf(bare), "Ferritin", "40", "µg/L", "2026-11-04", false).results.single().ref_source)
    }

    @Test fun anUnlistedAnalyteIsSavedUnderASlugWithNoRange() {
        val body = labPanelBody("self-1", catalog, " Anti-Xa level ", "0.7", "IU/mL", "2026-11-04", false)
        assertEquals("Anti-Xa level", body.panel_name)
        assertEquals(listOf(LabResultIn("anti_xa_level", value = 0.7, unit = "IU/mL")), body.results)
    }

    @Test fun theCataloguesRangeIsNotSentForAUnitItWasNotWrittenIn() {
        val body = labPanelBody("self-1", catalog, "HbA1c", "42", "mmol/mol", "2026-11-04", false)
        assertEquals(listOf(LabResultIn("hba1c", value = 42.0, unit = "mmol/mol")), body.results)
    }

    @Test fun aBlankUnitIsOmitted() {
        assertNull(labPanelBody("s", catalog, "Foo", "1", " ", "2026-11-04", false).results.single().unit)
    }

    @Test fun aSpaceThatDefaultsToPrivateKeepsTheResultPrivate() {
        assertEquals(true, labPanelBody("s", catalog, "HbA1c", "6", "%", "2026-11-04", true).exclude_from_processing)
    }

    @Test fun theFlagPreviewComparesWithTheRangeOnly() {
        assertEquals("High", labFlagPreview(catalog, "HbA1c", "6.2", "%"))
        assertEquals("Normal", labFlagPreview(catalog, "HbA1c", "5", "%"))
        // Our catalogue never says critical; only a report's own flag can.
        assertEquals("High", labFlagPreview(catalog, "Potassium", "6.8", "mmol/L"))
        assertNull(labFlagPreview(catalog, "Anti-Xa level", "0.7", "IU/mL"))
        assertNull(labFlagPreview(catalog, "HbA1c", "", "%"))
    }

    @Test fun suggestionsMatchTheTypedTextUntilTheNameIsListed() {
        assertEquals(listOf(hba1c), labSuggestions(catalog, "hb"))
        assertTrue(labSuggestions(catalog, "HbA1c").isEmpty())
        assertTrue(labSuggestions(catalog, "").isEmpty())
    }

    @Test fun recapShowsNameResultAndUnitAsTyped() {
        val item = labRecap("panel-1", "HbA1c", "6,2", "%")
        assertEquals("HbA1c 6,2 %", item.label); assertEquals("lab", item.kind); assertEquals("labs", item.route)
        assertEquals("Foo 1", labRecap("p", "Foo", "1", "").label)
    }

    @Test fun anyTypedFieldIsDirty() {
        assertFalse(labDirty("", " ", ""))
        assertTrue(labDirty("", "", "mg"))
    }
}
