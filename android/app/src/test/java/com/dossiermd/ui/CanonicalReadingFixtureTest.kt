package com.dossiermd.ui

import com.google.gson.JsonParser
import org.junit.Assert.*
import org.junit.Test

class CanonicalReadingFixtureTest {
    @Test fun any_explicit_canonical_field_preserves_the_original_payload() {
        val original = """{"id":"r","member_id":"p","metric_type":"weight","value":70,"unit":"kg","measured_at":"2026-10-16T08:15:00Z"}"""
        for (field in listOf("canonical_value", "canonical_value2", "canonical_unit", "canonical_status", "canonical_version")) {
            val row = JsonParser.parseString(original).asJsonObject
            row.add(field, com.google.gson.JsonNull.INSTANCE)
            val hydrated = JsonParser.parseString(canonicalReadingsJson("[$row]")).asJsonArray.single()
            assertEquals(field, row, hydrated)
        }
        val hydrated = JsonParser.parseString(canonicalReadingsJson("[$original]")).asJsonArray.single().asJsonObject
        assertEquals("ready", hydrated["canonical_status"].asString)
        assertEquals(70.0, hydrated["canonical_value"].asDouble, 0.0)
    }
}
