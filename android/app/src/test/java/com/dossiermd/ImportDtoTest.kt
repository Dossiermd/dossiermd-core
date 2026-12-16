package com.dossiermd

import com.dossiermd.data.ImportPreviewOut
import com.dossiermd.data.ImportRunListOut
import com.dossiermd.data.MeasurementImportResult
import com.dossiermd.ui.importPreviewIssues
import com.dossiermd.ui.importSeriesStatus
import com.dossiermd.ui.importSeriesText
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Wire-shape cover for the two-phase file import (preview → commit) and the import-history
 * list. These are hand-written Gson DTOs, so the risk they carry is a field name that does
 * not match the contract: it deserializes to null/0 silently and only breaks on a device.
 *
 * NOTE ON GSON: Gson allocates without calling the constructor, so a Kotlin default does NOT
 * apply to an ABSENT JSON key. That is safe here because FastAPI serializes every field of a
 * response model, including defaults — so the fixtures below are complete payloads, exactly
 * as the server sends them. The only nulls asserted are fields the contract declares nullable.
 */
class ImportDtoTest {

    private val gson = Gson()

    @Test
    fun `old absent and explicit null issue fields stay unknown`() {
        // Swift twin: ImportPreviewTests.testOldAndNullImportFieldsStayUnknown.
        for (state in listOf("absent", "null", "empty")) {
            val wire = JsonParser.parseString(previewJson).asJsonObject
            if (state != "absent") {
                wire.add("issues", JsonParser.parseString(if (state == "null") "null" else "[]"))
                for (field in listOf("min_value2", "max_value2", "value2_count")) {
                    wire.getAsJsonArray("series")[0].asJsonObject.add(field, null)
                }
            }
            val preview = gson.fromJson(wire, ImportPreviewOut::class.java)
            if (state == "empty") assertTrue(preview.issues.orEmpty().isEmpty())
            else assertNull(preview.issues)
            assertNull(preview.series[0].min_value2)
            assertNull(preview.series[0].max_value2)
            assertNull(preview.series[0].value2_count)
            assertEquals(5, preview.skipped)
            val bp = preview.series[0].copy(metric_type = "blood_pressure", unit = "mmHg")
            assertEquals("Systolic 71.2–78.9 mmHg · Diastolic unavailable", importSeriesText(bp))
            assertNull(importSeriesStatus(bp))
        }
    }

    @Test
    fun `paired summary and typed issue survive wire decoding`() {
        // Swift twin: ImportPreviewTests.testPairedSummaryAndIssueWireDecode.
        val wire = JsonParser.parseString(previewJson).asJsonObject
        wire.add("issues", JsonParser.parseString("""[{"row":8,"column":"Value",
            "code":"not_number","value":"abc","message":"Row 8: 'abc' isn't a number."}]"""))
        val summary = wire.getAsJsonArray("series")[0].asJsonObject
        summary.addProperty("metric_type", "blood_pressure")
        summary.addProperty("min_value2", 82.0)
        summary.addProperty("max_value2", 90.0)
        summary.addProperty("value2_count", 2)
        val preview = gson.fromJson(wire, ImportPreviewOut::class.java)
        assertEquals(82.0, preview.series[0].min_value2!!, 0.0)
        assertEquals(90.0, preview.series[0].max_value2!!, 0.0)
        assertEquals(2, preview.series[0].value2_count)
        assertEquals(8, preview.issues!![0].row)
        assertEquals("not_number", preview.issues[0].code)
        assertEquals("abc", preview.issues[0].value)
        assertEquals(preview.issues, importPreviewIssues(preview))
        val result = gson.fromJson("""{"created":1,"skipped":1,"errors":[],
            "duplicates":2,"rejected":[],"normalised_units":{"Kilogrammes":"kg"},
            "issues":${wire.get("issues")}}""", MeasurementImportResult::class.java)
        assertEquals(2, result.duplicates)
        assertEquals("kg", result.normalised_units["Kilogrammes"])
        assertEquals(preview.issues, result.issues)
        assertNull(gson.fromJson("""{"created":1,"skipped":0,"errors":[]}""",
            MeasurementImportResult::class.java).issues)
    }

    private val previewJson = """
        {
          "run_id": "11111111-1111-1111-1111-111111111111",
          "member_id": "22222222-2222-2222-2222-222222222222",
          "format": "garmin",
          "detection": "ask",
          "filename": "Garmin_Weight.csv",
          "rows": 120,
          "staged": 100,
          "duplicates": 19,
          "skipped": 5,
          "truncated": 0,
          "rejected": [
            {"metric": "weight", "value": 900.0, "unit": "kg",
             "measured_at": "2026-08-01T09:00:00Z", "reason": "implausible weight"}
          ],
          "normalised_units": {"Kilogrammes": "kg"},
          "span_start": "2026-06-01T06:00:00Z",
          "span_end": "2026-08-01T09:00:00Z",
          "series": [
            {"metric_type": "weight", "custom_metric": null, "label": "Weight",
             "unit": "kg", "count": 100, "min_value": 71.2, "max_value": 78.9,
             "first_at": "2026-06-01T06:00:00Z", "last_at": "2026-08-01T09:00:00Z"}
          ],
          "warnings": ["only the first 10000 new readings will be imported (25 more are ready for a second import)"],
          "errors": ["row 14: unrecognised date/time 'yesterday'"],
          "limits": {"max_import_rows": 10000, "max_parse_rows": 20000, "max_upload_mb": 25},
          "expires_at": "2026-08-26T09:00:00Z"
        }
    """.trimIndent()

    private val historyJson = """
        {
          "runs": [
            {
              "id": "33333333-3333-3333-3333-333333333333",
              "member_id": "22222222-2222-2222-2222-222222222222",
              "format": "apple_health",
              "filename": "apple_health_export.zip",
              "status": "completed",
              "rows": 4209,
              "created": 4120,
              "duplicates": 88,
              "skipped": 0,
              "truncated": 0,
              "rejected_count": 1,
              "source_id": "44444444-4444-4444-4444-444444444444",
              "created_at": "2026-08-23T10:00:00Z",
              "completed_at": "2026-08-23T10:00:12Z"
            },
            {
              "id": "55555555-5555-5555-5555-555555555555",
              "member_id": "22222222-2222-2222-2222-222222222222",
              "format": "dexcom",
              "filename": "dexcom_clarity.csv",
              "status": "failed",
              "rows": 0,
              "created": 0,
              "duplicates": 0,
              "skipped": 812,
              "truncated": 0,
              "rejected_count": 0,
              "source_id": null,
              "created_at": "2026-08-18T10:00:00Z",
              "completed_at": null
            }
          ],
          "limits": {"max_import_rows": 10000, "max_parse_rows": 20000, "max_upload_mb": 25}
        }
    """.trimIndent()

    @Test
    fun `preview decodes every field the server sends`() {
        val p = gson.fromJson(previewJson, ImportPreviewOut::class.java)
        assertEquals("garmin", p.format)
        assertEquals("ask", p.detection)
        assertEquals("Garmin_Weight.csv", p.filename)
        assertEquals(120, p.rows)
        assertEquals(100, p.staged)
        assertEquals(19, p.duplicates)
        assertEquals(5, p.skipped)
        assertEquals(0, p.truncated)
        assertEquals(1, p.rejected.size)
        assertEquals("implausible weight", p.rejected[0].reason)
        assertEquals("kg", p.normalised_units["Kilogrammes"])
        assertEquals(1, p.series.size)
        assertEquals("Weight", p.series[0].label)
        assertEquals(78.9, p.series[0].max_value, 1e-9)
        assertEquals(1, p.warnings.size)
        assertEquals(1, p.errors.size)
        assertEquals(25, p.limits.max_upload_mb)
        assertEquals(20000, p.limits.max_parse_rows)
        assertEquals(10000, p.limits.max_import_rows)
    }

    @Test
    fun `preview counts satisfy the rows invariant`() {
        // rows == staged + duplicates + rejected (the server's own invariant; if a field name
        // were misspelled it would decode 0 and this arithmetic would break).
        val p = gson.fromJson(previewJson, ImportPreviewOut::class.java)
        assertEquals(p.rows, p.staged + p.duplicates + p.rejected.size)
    }

    @Test
    fun `history decodes both a completed and a failed run`() {
        val list = gson.fromJson(historyJson, ImportRunListOut::class.java)
        assertEquals(2, list.runs.size)
        assertEquals(25, list.limits.max_upload_mb)

        val done = list.runs[0]
        assertEquals("completed", done.status)
        assertEquals("apple_health_export.zip", done.filename)
        assertEquals(4120, done.created)
        assertEquals(88, done.duplicates)
        assertEquals(1, done.rejected_count)
        assertEquals(done.rows, done.created + done.duplicates + done.rejected_count)
        assertTrue(done.completed_at != null)

        val failed = list.runs[1]
        assertEquals("failed", failed.status)
        assertEquals(812, failed.skipped)
        assertNull(failed.source_id)
        assertNull(failed.completed_at)
    }
}
