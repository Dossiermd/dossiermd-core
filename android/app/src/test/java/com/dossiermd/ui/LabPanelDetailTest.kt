package com.dossiermd.ui

import com.dossiermd.data.*
import org.junit.Assert.*
import org.junit.Test

class LabPanelDetailTest {
    @Test fun reportedTextAndZeroBoundsSurviveFormatting() {
        val zero = LabResultOut("a", "test", value = 0.0, ref_low = 0.0, ref_high = 10.0)
        assertEquals("0", labResultNumber(zero))
        assertEquals("0–10", labResultRange(zero))
        assertEquals("≤ 10", labResultRange(zero.copy(ref_low = null)))
        assertEquals("≥ 0", labResultRange(zero.copy(ref_high = null)))
        assertEquals("Negative", labResultNumber(zero.copy(value = null, value_text = "Negative")))
        assertEquals("Negative", labResultRange(zero.copy(ref_text = "Negative")))
        assertEquals("Not provided", labResultRange(zero.copy(ref_low = null, ref_high = null)))
    }
    @Test fun labDisplayRetainsSourcePrecisionUnitsAndFlag() {
        val result = LabResultOut("a", "hba1c", value = convertLabValue("hba1c", 62.0, "mmol/mol", "%"),
            unit = "%", ref_low = 4.05, ref_high = 6.45, flag = "critical_low")
        val before = result.copy()
        assertEquals("7.8", labResultNumber(result, "en-GB"))
        assertEquals("4.1–6.5", labResultRange(result, "en-GB"))
        assertEquals("Critical low", labResultFlag(result))
        assertEquals("62", labResultNumber(result.copy(value = 62.0, unit = "mmol/mol"), "en-GB"))
        assertEquals("Not detected <0.004", labResultNumber(result.copy(value = null, value_text = "Not detected <0.004"), "en-GB"))
        assertEquals("0.0", labResultNumber(result.copy(value = 0.0), "en-GB"))
        assertEquals(before, result)
    }
    @Test fun aSuggestedRangeSaysSoAndNoOtherSourceDoes() {
        // TWIN: web LabsPage/ReportView ↔ iOS ReportsScreen.
        val k = LabResultOut("a", "potassium", value = 4.2, unit = "mmol/L", ref_low = 3.5, ref_high = 5.1)
        assertEquals("3.5–5.1 (suggested)", labResultRange(k.copy(ref_source = "suggested"), "en-GB"))
        for (source in listOf("report", "user", null)) assertEquals("3.5–5.1", labResultRange(k.copy(ref_source = source), "en-GB"))
        // Nothing recorded is never labelled, whatever the source says.
        assertEquals("Not provided", labResultRange(k.copy(ref_low = null, ref_high = null, ref_source = "suggested"), "en-GB"))
        val report = ReportLabResultItem("potassium", value = 4.2, unit = "mmol/L", ref_low = 3.5, ref_high = 5.1, ref_source = "suggested")
        assertEquals(" (3.5–5.1) (suggested)", reportLabRange(report, "en-GB"))
        assertEquals(" (3.5–5.1)", reportLabRange(report.copy(ref_source = "report"), "en-GB"))
        assertEquals(" (–5.1)", reportLabRange(report.copy(ref_low = null, ref_source = null), "en-GB"))
        assertEquals("", reportLabRange(report.copy(ref_low = null, ref_high = null), "en-GB"))
    }
    @Test fun labChartCaptionsUseTheReadingFormatter() {
        val format: (Double) -> String = { formatLabValue("hba1c", it, "%", "en-GB") }
        assertEquals(listOf("reference range 4.1–6.5 %"), bandCaptions("reference range", 4.05 to 6.45, null, false, " %", format))
        assertTrue(chartDescription(Grain.DAY, false, 2, null, false, 7.8229801445694935, 8.05, null, format).contains("range 7.8–8.1"))
    }
    @Test fun comparisonExcludesSameDayOtherPersonAndDifferentType() {
        val current = LabPanelOut("now", "self", panel_type = "metabolic", panel_name = "Panel", collected_on = "2026-08-24")
        val previous = current.copy(id = "prior", collected_on = "2026-05-12")
        val history = listOf(previous, current.copy(id = "other", member_id = "other", collected_on = "2026-08-20"),
            current.copy(id = "wrong-type", panel_type = "lipid", collected_on = "2026-08-21"), current.copy(id = "same-day"))
        assertEquals(previous, previousLabPanel(current, history))
        assertNull(previousLabPanel(previous, history))
    }
}
