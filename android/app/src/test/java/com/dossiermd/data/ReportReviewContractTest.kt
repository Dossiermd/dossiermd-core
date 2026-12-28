package com.dossiermd.data

import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The review preview decodes the WHOLE reviewed report (treatments included) and
 * the mint/template bodies carry the receipt. TWIN: iOS ReportReviewContractTests.swift.
 */
class ReportReviewContractTest {
    private val gson = Gson()

    @Test fun previewDecodesTheFullReportAndReceipt() {
        val body = """
            {"report": {"member_name": "Fixture", "generated_at": "2026-11-01T12:00:00Z",
              "expires_at": "2026-11-15T12:00:00Z", "sections": ["records", "treatments"],
              "records": [{"record_type": "condition", "title": "Fixture asthma"}],
              "treatments": [{"regimen": "Fixture regimen", "status": "active",
                "started_on": "2026-10-20", "cycle_length_days": 21, "current_cycle": 2}]},
             "review_token": "fixture.receipt", "review_expires_at": "2026-11-01T12:10:00Z"}
        """.trimIndent()
        val out = gson.fromJson(body, ReportPreviewOut::class.java)
        assertEquals("fixture.receipt", out.review_token)
        assertEquals("2026-11-01T12:10:00Z", out.review_expires_at)
        assertEquals(listOf("records", "treatments"), out.report.sections)
        assertEquals("Fixture regimen", out.report.treatments.single().regimen)
        assertEquals(2, out.report.treatments.single().current_cycle)
    }

    @Test fun anOlderReportWithoutTreatmentsStillDecodes() {
        val out = gson.fromJson(
            """{"member_name": "F", "generated_at": "x", "expires_at": "y"}""",
            ReportOut::class.java,
        )
        assertTrue(out.treatments.isEmpty())
    }

    @Test fun mintAndTemplateBodiesCarryTheReceiptOnlyWhenSet() {
        val mint = JsonParser.parseString(
            gson.toJson(ReportLinkPrepare(sections = listOf("records"), review_token = "r", label = "GP")),
        ).asJsonObject
        assertEquals("r", mint["review_token"].asString)
        assertEquals("GP", mint["label"].asString)
        val bare = JsonParser.parseString(gson.toJson(ReportTemplateUpdate(name = "New"))).asJsonObject
        // Omitted, never null: a null member_id is refused and a null receipt means nothing.
        assertFalse(bare.has("member_id"))
        assertFalse(bare.has("review_token"))
        val preview = JsonParser.parseString(gson.toJson(ReportPreviewRequest())).asJsonObject
        assertFalse(preview.has("sections"))
        assertEquals(14, preview["expires_in_days"].asInt)
    }
}
