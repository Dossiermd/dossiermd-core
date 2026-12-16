package com.dossiermd

import com.dossiermd.data.DocumentOut
import com.dossiermd.data.LabPanelOut
import com.dossiermd.ui.DocumentLabReview
import com.dossiermd.ui.autoFlag
import com.dossiermd.ui.extractionNote
import com.dossiermd.ui.extractionPrompt
import com.dossiermd.ui.SeedRange
import com.dossiermd.ui.seedRange
import com.dossiermd.ui.suggestedRangeIn
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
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
        assertEquals("panel1", review.savedPanel?.id)
        org.junit.Assert.assertFalse(DocumentLabReview("d1", listOf(panel)).canCreate)
        org.junit.Assert.assertTrue(DocumentLabReview("other", listOf(panel)).canCreate)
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

    private fun doc(count: Int, reviewedAt: String? = null) = DocumentOut(
        id = "d1",
        member_id = "m1",
        filename = "labs.pdf",
        content_type = "application/pdf",
        document_type = "lab_report",
        extracted_count = count,
        parse_status = "parsed",
        extraction_reviewed_at = reviewedAt,
    )

    @Test
    fun `empty parse offers a next step`() {
        assertEquals("Text read. No results recognised. You can add lab results by hand.", extractionNote(doc(0)))
        assertEquals("Text read. No results recognised. Review this document or add lab results by hand.", extractionPrompt(doc(0)))
    }

    @Test
    fun `unavailable extraction offers manual entry rather than implying failure`() {
        assertEquals("Automatic suggestions aren't available here. You can add lab results by hand.", extractionNote(doc(3), false))
        assertNull(extractionNote(doc(0).copy(exclude_from_processing = true)))
        assertNull(extractionNote(doc(0).copy(parse_status = "pending")))
    }

    @Test
    fun `found readings invite a review`() {
        assertEquals("3 reading(s) found", extractionNote(doc(3)))
        assertEquals("3 candidate reading(s) — open Extract to review.", extractionPrompt(doc(3)))
    }

    @Test
    fun `reviewed readings stop inviting one`() {
        val reviewed = doc(3, reviewedAt = "2026-09-30T10:00:00Z")
        assertEquals("3 reading(s) reviewed", extractionNote(reviewed))
        assertEquals("3 reading(s) reviewed — open Extract to see them again.", extractionPrompt(reviewed))
    }
}
