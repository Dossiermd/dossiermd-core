package com.dossiermd

import com.dossiermd.data.DocumentOut
import com.dossiermd.data.LabPanelOut
import com.dossiermd.ui.DocumentLabReview
import com.dossiermd.ui.autoFlag
import com.dossiermd.ui.extractionNote
import com.dossiermd.ui.SeedRange
import com.dossiermd.ui.seedRange
import com.dossiermd.ui.suggestedRangeIn
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import com.google.gson.JsonParser
import java.io.File
import org.junit.Test

/**
 * How a document names the readings the parser found in it.
 *
 * Regression: a document kept inviting a review ("3 candidate reading(s) — open Extract to
 * review.") after its readings had been reviewed, because nothing recorded the review. The
 * server now stamps `extraction_reviewed_at`; the prompt goes quiet once it is set. iOS twin:
 * `DocumentExtractionNoteTests.swift`.
 */
class DocumentExtractionNoteTest {
    @Test
    fun `a reviewed range is the report's whole or the catalogue's whole, never a mix`() {
        // TWIN: web AddLabPanelDialog.test.tsx ↔ iOS DocumentExtractionNoteTests.
        // An ALT printed "< 41" keeps its open low side rather than borrowing the catalogue's 7.
        assertEquals(SeedRange(null, 41.0, "report"), seedRange(null, 41.0, 7.0, 56.0))
        // Nothing printed: the catalogue's range, converted into the report's unit, is a suggestion.
        val stated = suggestedRangeIn("hba1c", 5.7, null, "%", "%")
        assertEquals(SeedRange(5.7, null, "suggested"), seedRange(null, null, stated?.first, stated?.second))
        // The catalogue's range in another unit fills nothing, so there is no source to record.
        val unconverted = suggestedRangeIn("hba1c", 5.7, null, "%", "unknown")
        assertEquals(SeedRange(null, null, null), seedRange(null, null, unconverted?.first, unconverted?.second))
        // No catalogue thresholds: an unranged value is never judged, however far out it is.
        assertEquals("indeterminate", autoFlag(500.0, null, null))
    }

    @Test
    fun `saved lab review cannot create again on reopen or reload`() {
        val panel = LabPanelOut("panel1", "m1", "d1", "custom", "Blood test", "2026-09-01")
        var review = DocumentLabReview("d1")
        org.junit.Assert.assertFalse(review.canCreate)
        review = review.copy(panels = emptyList())
        org.junit.Assert.assertTrue(review.canCreate)
        review = review.saved(panel).copy(panels = emptyList())
        org.junit.Assert.assertFalse(review.canCreate)
        assertEquals(listOf("panel1"), review.linked.map { it.id })
        org.junit.Assert.assertFalse(DocumentLabReview("d1", listOf(panel)).canCreate)
        org.junit.Assert.assertTrue(DocumentLabReview("other", listOf(panel)).canCreate)
    }

    @Test
    fun `every panel linked to the document is listed once, whoever it belongs to`() {
        val mine = LabPanelOut("p1", "m1", "d1", "custom", "Mine", "2026-09-01")
        val theirs = LabPanelOut("p2", "m2", "d1", "custom", "Theirs", "2026-09-01")
        val other = LabPanelOut("p3", "m1", "d2", "custom", "Other", "2026-09-01")
        val review = DocumentLabReview("d1", listOf(mine, theirs, other)).saved(theirs.copy(panel_name = "Theirs edited"))
        assertEquals(listOf("p1", "p2"), review.linked.map { it.id })
        org.junit.Assert.assertTrue(review.canAddAnother)
        org.junit.Assert.assertFalse(DocumentLabReview("d1").canAddAnother)
    }
    @Test
    fun `review ranges use the reported unit or remain blank`() {
        assertNull(suggestedRangeIn("hba1c", 5.7, null, "%", "mmol/mol"))
        assertNull(suggestedRangeIn("hba1c", 5.7, null, "%", "unknown"))
        assertEquals(42.0 / 10.929 + 2.15, suggestedRangeIn("hba1c", 42.0, null, "mmol/mol", "%")!!.first!!, 1e-9)
        // A printed bound is the report's own, whatever the catalogue could have suggested.
        assertEquals(SeedRange(41.0, null, "report"),
            seedRange(41.0, null, suggestedRangeIn("hba1c", 5.7, null, "%", "mmol/mol")?.first, null))
        assertEquals(5.7, suggestedRangeIn("hba1c", 5.7, null, "%", "%")!!.first!!, 0.0)
    }

    // TWIN: web DocumentExtractionNote.test.ts ↔ iOS DocumentExtractionNoteTests, all on
    // tests/fixtures/document_extraction_note_v1.json. A letter with no suggestions never reads as
    // a failed lab report, and a review is named by its method.
    @Test
    fun `the note follows the shared table`() {
        val file = sequenceOf(File("../tests/fixtures/document_extraction_note_v1.json"), File("../../tests/fixtures/document_extraction_note_v1.json"))
            .first { it.exists() }
        val cases = JsonParser.parseString(file.readText()).asJsonObject.getAsJsonArray("cases").map { it.asJsonObject }
        org.junit.Assert.assertTrue(cases.size >= 10)
        cases.forEach { c ->
            fun str(key: String) = c[key]?.takeUnless { it.isJsonNull }?.asString
            val doc = DocumentOut(
                id = "d1", member_id = "m1", filename = "file.pdf", content_type = "application/pdf",
                document_type = c["document_type"].asString,
                extracted_count = c["extracted_count"].asInt,
                parse_status = c["parse_status"].asString,
                exclude_from_processing = c["exclude_from_processing"].asBoolean,
                extraction_reviewed_at = if (c["reviewed"].asBoolean) "2026-09-02T10:00:00Z" else null,
                extraction_review_method = str("method"),
            )
            assertEquals(c["id"].asString, str("expected"), extractionNote(doc))
        }
    }
}
