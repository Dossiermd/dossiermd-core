package com.dossiermd.ui.onboarding

import com.dossiermd.data.DoseScheduleDto
import com.dossiermd.data.DoseSlotDto
import com.dossiermd.data.SupplementCatalogItemOut
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

// TWIN: web/src/components/onboarding/MedicationStep.test.tsx (the request body is the same).
class MedicationStepTest {
    private val metformin = SupplementCatalogItemOut(
        id = "c1", kind = "medication", name = "Metformin", default_dose = 500.0, default_unit = "mg",
        form = "tablet", category = "other", unii = "9100L32L2N",
    )

    @Test fun saveNeedsAName() {
        assertFalse(canSaveMedication(""))
        assertFalse(canSaveMedication("   "))
        assertTrue(canSaveMedication("Metformin"))
    }

    @Test fun onlyTypedTextIsDirty() {
        assertFalse(medicationDirty(""))
        assertFalse(medicationDirty("  "))
        assertTrue(medicationDirty("Met"))
    }

    @Test fun anUnlistedNameIsSavedAsTyped() {
        val body = medicationBody("self-1", "  Metformin ", "twice", null, "2026-11-04", "Europe/Zurich", false)
        assertEquals("self-1", body.member_id)
        assertEquals("medication", body.kind)
        assertEquals("Metformin", body.name)
        assertNull(body.dose); assertNull(body.dose_unit); assertNull(body.form)
        assertEquals("other", body.supplement_class)
        assertNull(body.unii_code); assertNull(body.unii_display)
        assertEquals("2026-11-04", body.started_on)
        assertFalse(body.is_course)
        assertFalse(body.exclude_from_processing!!)
        assertEquals(
            DoseScheduleDto(pattern = "daily", slots = listOf(DoseSlotDto("08:00"), DoseSlotDto("20:00")),
                remind = false, tz = "Europe/Zurich"),
            body.schedule,
        )
    }

    @Test fun aListedNameCarriesItsDoseFormClassAndCode() {
        val body = medicationBody("self-1", "metformin", "once", pickedMedication("metformin", listOf(metformin)),
            "2026-11-04", "UTC", false)
        assertEquals(500.0, body.dose!!, 0.0)
        assertEquals("mg", body.dose_unit)
        assertEquals("tablet", body.form)
        assertEquals("other", body.supplement_class)
        assertEquals("9100L32L2N", body.unii_code)
        assertEquals("Metformin", body.unii_display)
    }

    @Test fun aSpaceThatDefaultsToPrivateKeepsTheMedicationPrivate() {
        assertTrue(medicationBody("s", "Ramipril", "once", null, "2026-11-04", "UTC", true).exclude_from_processing!!)
    }

    @Test fun everyPresetBuildsAValidScheduleInTheCallersZone() {
        com.dossiermd.ui.SCHEDULE_PRESETS.forEach { p ->
            val schedule = medicationBody("s", "X", p.key, null, "2026-11-04", "UTC", false).schedule!!
            assertEquals(p.slots, schedule.slots)
            assertEquals("UTC", schedule.tz)
        }
    }

    @Test fun suggestionsNeedTwoCharactersAndStopOnceTheNameIsListed() {
        val items = listOf(metformin, metformin.copy(id = "c2", name = "Metformin XR"))
        assertTrue(medicationSuggestions("M", items).isEmpty())
        assertEquals(2, medicationSuggestions("Metf", items).size)
        assertTrue(medicationSuggestions("Metformin", items).isEmpty())
    }

    @Test fun recapLinksToTheMedicationsScreen() {
        val item = medicationRecap("med-1", " Metformin ")
        assertEquals("medication", item.kind); assertEquals("med-1", item.id)
        assertEquals("Metformin", item.label); assertEquals("medications", item.route)
    }
}
