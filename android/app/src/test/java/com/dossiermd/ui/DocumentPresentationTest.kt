package com.dossiermd.ui

import com.dossiermd.data.CollectionOut
import com.dossiermd.data.DocumentOut
import com.dossiermd.ui.theme.Tone
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class DocumentPresentationTest {
    private fun document(
        id: String,
        member: String = "member-1",
        filename: String = "report.pdf",
        contentType: String = "application/pdf",
        type: String = "other",
        bytes: Long = 2_000_000,
    ) = DocumentOut(
        id = id,
        member_id = member,
        filename = filename,
        content_type = contentType,
        document_type = type,
        size_bytes = bytes,
    )

    @Test
    fun `library totals count collection files and only their recorded bytes`() {
        val docs = listOf(document("one"), document("two", member = "member-2"))
        val collections = listOf(
            CollectionOut("series", "member-2", "Chest imaging", "imaging", document_count = 185, size_bytes = 74_000_000),
        )

        assertEquals("187 files across 2 people · 78 MB", documentLibraryTotals(docs, collections).label())
        assertEquals("187 available files across 2 people · 78 MB", documentLibraryTotals(docs, collections).label(partial = true))
    }

    @Test
    fun `library totals use singular file and person`() {
        val totals = documentLibraryTotals(listOf(document("one", bytes = 980)), emptyList())
        assertEquals("1 file across 1 person · 980 B", totals.label())
    }

    @Test
    fun `kind and file labels use only recorded metadata`() {
        assertEquals(DocumentKind("Lab", Tone.SAGE), documentKind(document("lab", type = "lab_report")))
        assertEquals(DocumentKind("Letter", Tone.STEEL), documentKind(document("letter", type = "letter")))
        assertEquals(DocumentKind("DICOM", Tone.PLUM), documentKind(document("dicom", type = "imaging", contentType = "application/dicom")))
        assertEquals(DocumentKind("Photo", Tone.TEAL), documentKind(document("photo", contentType = "image/jpeg")))
        assertEquals(DocumentKind("Other", Tone.MUTED), documentKind(document("unknown")))
        assertEquals(
            DocumentKind("DICOM", Tone.PLUM),
            collectionKind(CollectionOut("series", "member-1", "Chest X-ray", "imaging")),
        )
        assertEquals("PDF", fileKindLabel("application/pdf; charset=binary"))
        assertEquals("JPG", fileKindLabel("image/jpeg"))
        assertEquals("XML", fileKindLabel("application/hl7-v3+xml"))
        assertEquals("File", fileKindLabel("application/octet-stream"))
    }

    @Test
    fun `filename fallback is human readable without inventing a title`() {
        assertEquals("Discharge summary", documentDisplayTitle("discharge-summary.pdf"))
        assertEquals("HbA1c panel — Meridian", documentDisplayTitle("HbA1c_panel — Meridian.PDF"))
        assertEquals("Robert", documentPersonLabel("  Robert Ellison  "))
        assertNull(documentPersonLabel("  "))
    }
}
