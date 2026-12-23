package com.dossiermd

import com.dossiermd.data.ImportIssue
import com.dossiermd.data.ImportPreviewOut
import com.dossiermd.data.ImportSeriesSummary
import com.dossiermd.ui.*
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.Assert.*
import org.junit.Test

/** Twins: web lib/importPreview.test.ts ↔ iOS ImportPreviewTests.swift. */
class ImportPreviewTest {
    // A delivered server policy in the preview's unit; without one, no comparison.
    private val policy = testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0)
    private val warningPreviewJSON = """{
  "run_id": "11111111-1111-1111-1111-111111111111",
  "member_id": "22222222-2222-2222-2222-222222222222",
  "format": "csv", "detection": "unknown", "filename": "fixture.csv",
  "rows": 10000, "staged": 10000, "duplicates": 0, "skipped": 0, "truncated": 10000,
  "rejected": [], "normalised_units": {}, "span_start": null, "span_end": null,
  "series": [],
  "warnings": [
    "stopped after 20000 readings (very large export)",
    "Additional input was not counted; split the file to import the rest.",
    "only the first 10000 new readings will be imported (10000 more are ready for a second import)"
  ],
  "errors": [],
  "limits": {"max_import_rows": 10000, "max_parse_rows": 20000, "max_upload_mb": 25},
  "expires_at": "2026-10-17T12:00:00Z"
}"""
    private val generic = "We couldn't read this file. Check its format and try again."
    private val tail = "Additional input was not counted; split the file to import the rest."
    private val issue = ImportIssue(8, "Value", "not_number", "abc", "Row 8: 'abc' isn't a number.")
    private fun preview() = Gson().fromJson(warningPreviewJSON, ImportPreviewOut::class.java)
    private fun bp() = ImportSeriesSummary(
        metric_type = "blood_pressure", label = "Blood pressure", unit = "mmHg", count = 1,
        min_value = 128.0, max_value = 128.0, min_value2 = 82.0, max_value2 = 82.0, value2_count = 1,
        first_at = "2026-10-16T12:00:00Z", last_at = "2026-10-16T12:00:00Z",
    )

    @Test fun singlePairSurvivesWireDecode() {
        val json = """{"metric_type":"blood_pressure","custom_metric":null,
            "label":"Blood pressure","unit":"mmHg","count":1,
            "min_value":128,"max_value":128,"min_value2":82,"max_value2":82,
            "value2_count":1,"first_at":"2026-10-16T12:00:00Z",
            "last_at":"2026-10-16T12:00:00Z"}"""
        val summary = Gson().fromJson(json, ImportSeriesSummary::class.java)
        assertEquals("128/82 mmHg", importSeriesText(summary))
        assertEquals("high", importSeriesStatus(summary, policy))
        assertNull(importSeriesStatus(summary))
        assertNull(importSeriesStatus(summary.copy(value2_count = null), policy))
        assertEquals("Use two numbers separated by / and import the file again.", importIssueAction("invalid_bp"))
    }

    @Test fun separateRangesAndUnknownSecondaryCoverage() {
        assertEquals("128/82 mmHg", importSeriesText(bp()))
        val range = bp().copy(count = 2, max_value = 140.0, max_value2 = 90.0, value2_count = 2)
        assertEquals("Systolic 128–140 mmHg · Diastolic 82–90 mmHg", importSeriesText(range))
        assertEquals("Systolic 128–140 mmHg · Diastolic 82–90 mmHg · 2 of 3 readings have both values",
            importSeriesText(range.copy(count = 3)))
        for (count in listOf(0, null)) {
            assertEquals("Systolic 128 mmHg · Diastolic unavailable",
                importSeriesText(bp().copy(min_value2 = null, max_value2 = null, value2_count = count)))
        }
        assertEquals("70–70.3 kg", importSeriesText(bp().copy(metric_type = "weight", min_value = 70.0, max_value = 70.25, unit = "kg")))
        assertEquals("8000–12000", importSeriesText(bp().copy(metric_type = "steps", min_value = 8000.0, max_value = 12000.0, unit = null)))
    }

    @Test fun onlyCompleteSinglePairsReceiveTheExistingBandVerdict() {
        for ((sys, dia, expected) in listOf(Triple(118.0, 95.0, "high"), Triple(118.0, 75.0, "normal"),
            Triple(85.0, 55.0, "low"), Triple(85.0, 95.0, "high"))) {
            assertEquals(expected, importSeriesStatus(bp().copy(min_value = sys, max_value = sys, min_value2 = dia, max_value2 = dia), policy))
        }
        for (s in listOf(bp().copy(count = 2, value2_count = 2), bp().copy(value2_count = null),
            bp().copy(value2_count = 0), bp().copy(min_value2 = null), bp().copy(max_value2 = null),
            bp().copy(unit = "unknown"), bp().copy(metric_type = "weight"), bp().copy(max_value = 140.0), bp().copy(max_value2 = 90.0))) {
            assertNull(importSeriesStatus(s, policy))
        }
    }

    @Test fun aOneSidedOrPartialPolicyNeverSaysWithin() {
        // A complete personal pair: within on both is "normal".
        assertEquals("normal", importSeriesStatus(bp().copy(min_value = 118.0, max_value = 118.0, min_value2 = 75.0, max_value2 = 75.0), policy))
        // Only the systolic pair is the person's: an unset diastolic pair is no verdict, never "normal".
        val systolicOnly = testDelivered("mmHg", 90.0, 120.0)
        assertNull(importSeriesStatus(bp().copy(min_value = 118.0, max_value = 118.0, min_value2 = 75.0, max_value2 = 75.0), systolicOnly))
        // ...but outside the set edge is still reported.
        assertEquals("high", importSeriesStatus(bp().copy(min_value = 130.0, max_value = 130.0, min_value2 = 75.0, max_value2 = 75.0), systolicOnly))
        // A one-sided band can say above/below its edge, never "within".
        assertNull(classifyRange(5.0, null, testDelivered("kg", null, 8.0), paired = false))
        assertEquals("high", classifyRange(9.0, null, testDelivered("kg", null, 8.0), paired = false))
    }

    @Test fun warningOnlyOldPreviewHasNoUnreadableFileIssue() {
        for (state in listOf("absent", "null", "empty")) {
            val wire = JsonParser.parseString(warningPreviewJSON).asJsonObject
            if (state != "absent") wire.add("issues", JsonParser.parseString(if (state == "null") "null" else "[]"))
            val p = Gson().fromJson(wire, ImportPreviewOut::class.java)
            assertTrue(importPreviewIssues(p).isEmpty())
            assertEquals(p.warnings, importPreviewWarnings(p))
            assertEquals(0, p.skipped)
        }
    }

    @Test fun fractionalBoundariesMatchWebToFixed() {
        for ((value, expected) in listOf(
            70.05 to "70.0", 70.15 to "70.2", 70.25 to "70.3", 70.35 to "70.3",
            70.75 to "70.8", 0.05 to "0.1", 0.15 to "0.1",
            -70.25 to "-70.3", -70.35 to "-70.3", -0.01 to "-0.0", -0.0 to "0",
        )) {
            assertEquals("$expected kg", importSeriesText(bp().copy(
                metric_type = "weight", unit = "kg", min_value = value, max_value = value,
            )))
        }
    }

    @Test fun oldWireSecondaryFieldsStayUnknownInPresentation() {
        val json = """{"metric_type":"blood_pressure","label":"Blood pressure","unit":"mmHg",
            "count":1,"min_value":128,"max_value":128,"first_at":"2026-10-16T12:00:00Z","last_at":"2026-10-16T12:00:00Z"}"""
        for (state in listOf("absent", "null")) {
            val wire = JsonParser.parseString(json).asJsonObject
            if (state == "null") for (key in listOf("min_value2", "max_value2", "value2_count")) wire.add(key, com.google.gson.JsonNull.INSTANCE)
            val summary = Gson().fromJson(wire, ImportSeriesSummary::class.java)
            assertNull(summary.value2_count)
            assertNull(importSeriesStatus(summary, policy))
            assertEquals("Systolic 128 mmHg · Diastolic unavailable", importSeriesText(summary))
        }
    }

    @Test fun mixedLegacyWarningsRetainOnlySafeNotices() {
        val p = preview().copy(warnings = listOf(tail, "ValueError PHI_SENTINEL /srv/patient.xml"))
        assertEquals(listOf(generic), importPreviewIssues(p).map { it.message })
        assertEquals(listOf(tail), importPreviewWarnings(p))
        assertFalse((importPreviewIssues(p).toString() + importPreviewWarnings(p)).contains("PHI_SENTINEL"))
        assertFalse((importPreviewIssues(p).toString() + importPreviewWarnings(p)).contains("ValueError"))
        assertFalse((importPreviewIssues(p).toString() + importPreviewWarnings(p)).contains("/srv/"))
        assertEquals(listOf(issue), importPreviewIssues(p.copy(issues = listOf(issue))))
        assertEquals(listOf(tail), importPreviewWarnings(p.copy(issues = listOf(issue))))
        assertTrue(importPreviewIssues(p.copy(issues = emptyList())).isEmpty())
        assertEquals(0, p.skipped)
    }

    @Test fun everyOperationalTemplateIsRecognizedInBothChannelsAndDeduplicated() {
        for (warning in listOf("stopped after 20000 readings (very large export)", tail,
            "only the first 1 new readings will be imported (20000 more are ready for a second import)",
            "20000 reading(s) are already in this person's history", "refused 1 implausible reading(s)",
            "only the first 20000 readings were imported", "skipped 1 reading(s) already imported",
            "left out 3 reading(s) from a time when stored readings can't be read")) {
            val p = preview().copy(warnings = listOf(warning), errors = listOf(warning))
            assertEquals(listOf(warning), importPreviewWarnings(p))
            assertTrue(importPreviewIssues(p).isEmpty())
        }
    }

    @Test fun alteredWarningsAndMalformedIssuesNeverReachTheDisplay() {
        for (warning in listOf("$tail extra", "$tail\n", "x".repeat(241), "refused 0 implausible reading(s)",
            "refused 01 implausible reading(s)", "refused 20001 implausible reading(s)",
            "refused 99999999999999999999 implausible reading(s)", "refused １ implausible reading(s)",
            "<Record PHI_SENTINEL/>", "/srv/patient.csv")) {
            val p = preview().copy(warnings = listOf(warning))
            assertTrue(importPreviewWarnings(p).isEmpty())
            assertEquals(listOf(generic), importPreviewIssues(p).map { it.message })
        }
        for (bad in listOf(issue.copy(code = "new_code"), issue.copy(column = "PHI_SENTINEL"),
            issue.copy(message = "ValueError PHI_SENTINEL"), issue.copy(value = "/srv/patient.csv"),
            issue.copy(value = "abc\n"), issue.copy(value = "x".repeat(81)), issue.copy(row = 0))) {
            assertEquals(listOf(generic), importPreviewIssues(preview().copy(issues = listOf(bad))).map { it.message })
        }
        // Gson can bypass non-null constructor declarations; do not call code/message methods blindly.
        val malformed = Gson().fromJson("""{"issues":[null,{"row":8}],"warnings":null,"errors":null}""", ImportPreviewOut::class.java)
        assertEquals(listOf(generic), importPreviewIssues(malformed).map { it.message })
        assertTrue(importPreviewWarnings(malformed).isEmpty())
    }

    @Test fun boundedIssuesNeverRecalculateSkipped() {
        val p = preview().copy(skipped = 812, issues = List(25) { issue }, errors = listOf("ValueError PHI_SENTINEL"))
        assertEquals(25, importPreviewIssues(p).size)
        assertEquals(812, p.skipped)
        assertEquals(20812, importInFile(p.rows, p.truncated, p.skipped))
        assertTrue(importPreviewIssues(p.copy(issues = emptyList())).isEmpty())
        assertEquals(listOf(generic), importPreviewIssues(p.copy(issues = List(26) { issue })).map { it.message })
    }

    @Test fun supportedReasonsAreReconstructedWithoutRawInput() {
        val reasons = mapOf(
            "not_number" to "enter a number.",
            "missing_value" to "a required value is missing.",
            "invalid_date" to "the date could not be read.",
            "invalid_bp" to "enter blood pressure as two numbers, such as 128/82.",
            "unsupported_row" to "this row could not be read.",
        )
        for ((code, reason) in reasons) {
            val supported = ImportIssue(8, "Value", code, null, "Row 8: $reason")
            assertEquals(listOf(supported), importPreviewIssues(preview().copy(issues = listOf(supported))))
            assertEquals(reason, importPreviewIssues(preview().copy(
                issues = listOf(supported.copy(row = null, message = reason)),
            )).single().message)
        }
    }

    @Test fun actionsUseTheClosedVocabulary() {
        val actions = mapOf(
            "not_number" to "Replace this with a number and import the file again.",
            "missing_value" to "Fill in the missing value and import the file again.",
            "invalid_date" to "Use a date such as 2026-10-16 and import the file again.",
            "invalid_bp" to "Use two numbers separated by / and import the file again.",
            "unsupported_row" to "Check this row against the selected format and import the file again.",
            "unreadable_file" to "Choose the matching export format and try again.",
            "unknown" to "Choose the matching export format and try again.",
        )
        for ((code, action) in actions) assertEquals(action, importIssueAction(code))
    }
}
