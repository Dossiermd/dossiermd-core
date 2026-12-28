package com.dossiermd.ui

import com.dossiermd.data.SleepEntryOut
import com.dossiermd.ui.design.RowTrail
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate

/** Regression tests for the pure logic behind the visual audit fixes. */
class VisualAuditFixesTest {

    @Test fun pregnancySizeArticleUsesAnBeforeVowelsAndABeforeConsonants() {
        assertEquals("an", pregnancySizeArticle("ear of corn"))
        assertEquals("an", pregnancySizeArticle("apple"))
        assertEquals("an", pregnancySizeArticle("avocado"))
        assertEquals("an", pregnancySizeArticle("eggplant"))
        assertEquals("a", pregnancySizeArticle("blueberry"))
        assertEquals("a", pregnancySizeArticle("small pumpkin"))
        val an = WEEKS.map { it.size }.filter { pregnancySizeArticle(it) == "an" }
        assertEquals(listOf("apple", "avocado", "ear of corn", "eggplant"), an)
    }

    @Test fun quickLogIconsDistinguishWeightReadingMedicationDoseAndSupplement() {
        val weight = quickLogIcon("reading:weight")
        val reading = quickLogIcon("measurement")
        val medication = quickLogIcon("medication")
        val dose = quickLogIcon("dose")
        val supplement = quickLogIcon("supplement")
        assertNotEquals(weight, reading)
        assertNotEquals(medication, dose)
        assertNotEquals(medication, supplement)
        assertNotEquals(dose, supplement)
        // A glyph of their own, never one that already means another page (the flask is Lab results).
        val pages = navGroups.flatMap { it.dests }.map { it.icon.name }
        for (own in listOf(weight, dose, supplement)) assertFalse(own.name, own.name in pages)
    }

    @Test fun untimedSleepTileDoesNotRepeatAsleepTimeNotRecorded() {
        val today = LocalDate.of(2026, 9, 29)
        val untimed = SleepEntryOut(
            id = "s1",
            member_id = "mem-1",
            night_of = today.toString(),
            duration_min = 480.0,
        )
        val tile = sleepTile(listOf(untimed), today, "mem-1")!!
        assertEquals("—", tile.value)
        assertEquals("Asleep time not recorded", tile.note)
        assertNotEquals(tile.value, tile.note)
    }

    @Test fun screeningNoRecordSectionUsesChevronInsteadOfRedundantTag() {
        val plan = listOf(
            ScreeningStatus(
                def = SCREENINGS.first(),
                state = ScreeningState.NO_RECORD,
                lastDone = null,
                nextDue = null,
                scheduledFor = null,
                hereditaryNote = null,
            ),
        )
        val sections = screeningRecordSections(plan) {}
        assertEquals(1, sections.size)
        assertEquals("Nothing recorded", sections.first().label)
        assertTrue(sections.first().rows.first().trail is RowTrail.Chevron)
    }
}
