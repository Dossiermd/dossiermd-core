package com.dossiermd

import com.dossiermd.data.DocumentExtract
import com.dossiermd.data.DocumentLabExtract
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DocumentUpdate
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Twin: iOS DocumentReviewContractTests.swift; optional fields preserve old vault/server data. */
class DocumentReviewContractTest {
    private val gson = Gson()
    private fun document(extra: String = "") = gson.fromJson(
        """{"id":"doc","member_id":"person","filename":"synthetic.txt","content_type":"text/plain","document_type":"other"$extra}""",
        DocumentOut::class.java,
    )

    @Test fun `missing or null versions remain unknown and old stamps remain legacy`() {
        assertNull(document().extraction_review_version)
        assertNull(document(",\"extraction_review_version\":null").extraction_review_version)
        assertNull(document().reviewMethod)
        assertEquals("legacy_unknown", document(",\"extraction_reviewed_at\":\"2026-10-16T10:00:00Z\"").reviewMethod)
        assertEquals("legacy_unknown", document(",\"extraction_reviewed_at\":\"2026-10-16T10:00:00Z\",\"extraction_review_method\":null").reviewMethod)
        assertNull(document(",\"extraction_review_method\":\"explicit\"").reviewMethod)
    }

    @Test fun `new review and both preview tokens decode additively`() {
        val doc = document(",\"extraction_reviewed_at\":\"2026-10-16T10:00:00Z\",\"extraction_review_method\":\"explicit\",\"extraction_review_version\":7")
        assertEquals("explicit", doc.reviewMethod)
        assertEquals(7, doc.extraction_review_version)
        for (extra in listOf("", ",\"extraction_review_version\":null", ",\"extraction_review_version\":7")) {
            val json = """{"member_id":"person","text_preview":"","candidates":[]$extra}"""
            val expected = if (extra.endsWith("7")) 7 else null
            assertEquals(expected, gson.fromJson(json, DocumentExtract::class.java).extraction_review_version)
            assertEquals(expected, gson.fromJson(json, DocumentLabExtract::class.java).extraction_review_version)
        }
    }

    @Test fun `completion includes opened version and reopening sends false without unrelated nulls`() {
        fun fields(body: DocumentUpdate) = JsonParser.parseString(gson.toJson(body))
        assertEquals(JsonParser.parseString("""{"extraction_reviewed":true,"review_version":7}"""),
            fields(DocumentUpdate(extraction_reviewed = true, review_version = 7)))
        assertEquals(JsonParser.parseString("""{"extraction_reviewed":false}"""),
            fields(DocumentUpdate(extraction_reviewed = false)))
        assertEquals(JsonParser.parseString("""{"tags":["clinic"]}"""), fields(DocumentUpdate(tags = listOf("clinic"))))
    }
}
