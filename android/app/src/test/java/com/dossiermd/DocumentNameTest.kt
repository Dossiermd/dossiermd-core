package com.dossiermd

import com.dossiermd.data.CollectionDetailOut
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.RecordDocumentsOut
import com.dossiermd.data.DocumentUpdate
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Test

/** Twin: iOS DocumentNameTests.swift. The original filename remains a file identifier. */
class DocumentNameTest {
    private val gson = Gson()
    private val original = "987hsdf98.pdf"
    private fun decode(name: String = "") = gson.fromJson(
        """{"id":"doc","member_id":"person","filename":"$original","content_type":"application/pdf","document_type":"sleep_study"$name}""",
        DocumentOut::class.java,
    )

    @Test fun `old and unnamed documents keep their original label`() {
        assertEquals(original, decode().displayName)
        assertEquals(original, decode(", \"display_name\": null").displayName)
    }

    @Test fun `custom names are shown verbatim without changing the original filename`() {
        val doc = decode(", \"display_name\": \"sleep test results\"")
        assertEquals("sleep test results", doc.displayName)
        assertEquals(original, doc.filename)
    }

    // Plain Gson (production's converter) may bypass constructor defaults.
    @Test fun legacyAndCurrentAvailabilityDecodeWithoutConstructorDefaults() {
        assertEquals(true, decode().file_available)
        assertEquals(true, decode(", \"file_available\": true").file_available)
        val missing = decode(", \"file_available\": false")
        assertEquals(false, missing.file_available)
        assertEquals(false, gson.fromJson(gson.toJson(missing), DocumentOut::class.java).file_available)
        // One wire field only: the computed getter is never serialized twice.
        assertEquals(1, Regex("\"file_available\"").findAll(gson.toJson(missing)).count())
    }

    @Test fun collectionLinksAndCombinedListsDefaultEmpty() {
        val base = """{"id":"c","member_id":"m","name":"Study","document_type":"imaging","documents":[]"""
        val old = gson.fromJson("$base}", CollectionDetailOut::class.java)
        assertEquals(emptyList<String>(), old.linked_record_ids)
        val linked = gson.fromJson("""$base,"linked_record_ids":["record-a"]}""", CollectionDetailOut::class.java)
        assertEquals(listOf("record-a"), gson.fromJson(gson.toJson(linked), CollectionDetailOut::class.java).linked_record_ids)
        val combined = gson.fromJson("{}", RecordDocumentsOut::class.java)
        assertEquals(0, combined.documents.size + combined.collections.size)
    }

    @Test fun `rename sends only the custom name`() {
        assertEquals(
            """{"display_name":"sleep test results"}""",
            gson.toJson(DocumentUpdate(display_name = "sleep test results")),
        )
    }
}
