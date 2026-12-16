package com.dossiermd

import com.dossiermd.ui.IMPORT_FORMATS
import com.dossiermd.ui.IMPORT_MIME_TYPES
import com.dossiermd.ui.resolveImportMemberId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Android file-import format registry, its picker filter, and the person-picker precedence.
 *
 * The format list has drifted 4-vs-7 against the backend twice; the TwinLogicTest case
 * pins it against the backend IMPORTERS keys. THIS test pins the things that are purely
 * local: that the picker filter covers every format (a format with no MIME entry would launch
 * a picker that shows nothing), that each filter admits the extensions the web `accept`
 * attribute admits for the same format, and that `resolveImportMemberId` — extracted out of
 * `ImportFromFileCard` specifically so it is framework-free and pinnable without a Robolectric
 * harness (`ScreenTimeTest.kt`'s docstring explains why this repo does that) — picks the right
 * person: an explicit override beats the header's active person, which beats the signed-in
 * user's own person, and all three absent disables the import button (a null memberId).
 */
class ImportFormatsTest {

    @Test
    fun `the seven formats are declared once, in the backend's order`() {
        assertEquals(
            listOf("csv", "apple_health", "google_fit", "libreview", "dexcom", "fitbit", "garmin"),
            IMPORT_FORMATS.map { it.first },
        )
        // Every format carries a human label; a blank chip is a bug.
        for ((value, label) in IMPORT_FORMATS) {
            assertTrue(value, label.isNotBlank())
        }
    }

    @Test
    fun `every format has a non-empty picker filter`() {
        assertEquals(IMPORT_FORMATS.map { it.first }.toSet(), IMPORT_MIME_TYPES.keys)
        for ((key, types) in IMPORT_MIME_TYPES) {
            assertTrue(key, types.isNotEmpty())
        }
    }

    @Test
    fun `csv-bearing formats admit csv and zip-bearing formats admit zip`() {
        // Twin: web FORMATS[].accept in web/src/pages/ImportDataPage.tsx.
        for (key in listOf("csv", "google_fit", "libreview", "dexcom", "garmin")) {
            assertTrue(key, IMPORT_MIME_TYPES.getValue(key).contains("text/csv"))
        }
        for (key in listOf("apple_health", "google_fit", "fitbit", "garmin")) {
            assertTrue(key, IMPORT_MIME_TYPES.getValue(key).contains("application/zip"))
        }
        assertTrue(IMPORT_MIME_TYPES.getValue("apple_health").contains("text/xml"))
        assertTrue(IMPORT_MIME_TYPES.getValue("fitbit").contains("application/json"))
    }

    @Test
    fun `an explicit override wins over the active person and self`() {
        assertEquals("override", resolveImportMemberId("override", "active", "self"))
    }

    @Test
    fun `the active person wins over self when there is no override`() {
        assertEquals("active", resolveImportMemberId(null, "active", "self"))
    }

    @Test
    fun `self is the fallback when neither override nor active is set`() {
        assertEquals("self", resolveImportMemberId(null, null, "self"))
    }

    @Test
    fun `all three absent yields null, which disables the import button`() {
        assertNull(resolveImportMemberId(null, null, null))
    }
}
