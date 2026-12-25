package com.dossiermd.ui

import com.dossiermd.data.SleepEntryOut
import com.dossiermd.ui.design.RowTrail
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate

/** Regression tests for pure UI/UX logic fixed from android/docs/ANDROID_VISUAL_AUDIT.md. */
class VisualAuditFixesTest {

    @Test fun pregnancySizeArticleUsesAnBeforeVowelsAndABeforeConsonants() {
        assertEquals("an", pregnancySizeArticle("ear of corn"))
        assertEquals("an", pregnancySizeArticle("apple"))
        assertEquals("an", pregnancySizeArticle("avocado"))
        assertEquals("an", pregnancySizeArticle("eggplant"))
        assertEquals("a", pregnancySizeArticle("blueberry"))
        assertEquals("a", pregnancySizeArticle("small pumpkin"))
        for (info in WEEKS) {
            val expected = if (info.size.first().lowercaseChar() in setOf('a', 'e', 'i', 'o', 'u')) "an" else "a"
            assertEquals("week ${info.week} (${info.size})", expected, pregnancySizeArticle(info.size))
        }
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
