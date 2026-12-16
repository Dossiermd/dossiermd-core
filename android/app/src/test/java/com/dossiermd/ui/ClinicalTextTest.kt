package com.dossiermd.ui

import com.dossiermd.data.ImmunizationCreate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Clinical text vectors. TWIN: web `clinicalText.test.ts` ↔ iOS `ClinicalTextTests.swift` ↔ server
 *  `app/services/clinical_text.py`. */
class ClinicalTextTest {
    @Test fun countsUtf8BytesNotCharacters() {
        assertFalse(clinicalTextTooLarge("a".repeat(16_384)))
        assertTrue(clinicalTextTooLarge("a".repeat(16_385)))
        val pills = "💊".repeat(4_096) // 4 bytes each: exactly 16 KiB
        assertFalse(clinicalTextTooLarge(pills))
        assertTrue(clinicalTextTooLarge(pills + "a"))
        assertFalse(clinicalTextTooLarge(null))
        assertFalse(clinicalTextTooLarge(""))
    }

    @Test fun theMessageIsTheServers() {
        assertEquals(16_384, CLINICAL_TEXT_MAX_BYTES)
        assertEquals("This field is too long. Use 16 KiB or less.", CLINICAL_TEXT_MESSAGE)
        assertEquals(CLINICAL_TEXT_MESSAGE, clinicalTextError("a".repeat(16_385)))
        assertNull(clinicalTextError("fine"))
    }

    @Test fun theImmunisationBoundaryChecksAllFourTextFields() {
        val big = "a".repeat(16_385)
        val base = ImmunizationCreate(member_id = "m", vaccine_code = "mmr")
        assertFalse(immunizationTextTooLarge(base))
        assertTrue(immunizationTextTooLarge(base.copy(lot = big)))
        assertTrue(immunizationTextTooLarge(base.copy(provider = big)))
        assertTrue(immunizationTextTooLarge(base.copy(site = big)))
        assertTrue(immunizationTextTooLarge(base.copy(notes = big)))
    }

    @Test fun anOversizedJournalEntryCannotBeSaved() {
        val read = Result.success(emptyList<com.dossiermd.data.JournalEntryOut>())
        assertTrue(journalSaveEnabled(read, "a".repeat(16_384)))
        assertFalse(journalSaveEnabled(read, "a".repeat(16_385)))
    }
}
