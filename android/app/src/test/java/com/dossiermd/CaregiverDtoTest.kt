package com.dossiermd

import com.dossiermd.data.CaregiverOverviewOut
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

// Same wire fixtures: ios/DossierMDTests/CaregiverDtoTests.swift.
class CaregiverDtoTest {
    private val gson = Gson()
    private val current = """{"generated_on":"2026-10-19","adherence_window_days":14,"members":[{"member_id":"m","member_name":"Robin","labs_recent":3,"appointments_tracked":2,"supplements_tracked":7,"supplements_assessed":4,"supplements_unassessed":3,"supplements_behind":2,"supplement_adherence":0.5,"supplement_adherence_window_days":28,"last_lab_on":"2026-08-14","last_appointment_on":"2026-07-02"}]}"""
    private val legacy = """{"generated_on":"2026-10-19","members":[{"member_id":"m","member_name":"Robin","supplements_tracked":7,"supplements_behind":0}]}"""

    private fun decode(json: String) = gson.fromJson(json, CaregiverOverviewOut::class.java)

    @Test fun currentCoverageSurvivesCacheRoundTrip() {
        val decoded = decode(current)
        for (value in listOf(decoded, decode(gson.toJson(decoded)))) {
            val row = value.members.single()
            assertEquals(14, value.adherence_window_days)
            assertEquals(4, row.supplements_assessed)
            assertEquals(3, row.supplements_unassessed)
            assertEquals(3, row.labs_recent)
            assertEquals(2, row.appointments_tracked)
            assertEquals(7, row.supplements_tracked)
            assertEquals(2, row.supplements_behind)
            assertEquals(0.5, row.supplement_adherence)
            assertEquals(28, row.supplement_adherence_window_days)
            assertEquals("2026-08-14", row.last_lab_on)
            assertEquals("2026-07-02", row.last_appointment_on)
        }
    }

    @Test fun legacyCoverageStaysUnavailableEvenWithAPercentage() {
        for (json in listOf(legacy, legacy.replace("\"supplements_behind\":0", "\"supplements_behind\":0,\"supplement_adherence\":0.9"))) {
            val decoded = decode(json)
            for (value in listOf(decoded, decode(gson.toJson(decoded)))) {
                val row = value.members.single()
                assertNull(value.adherence_window_days)
                assertNull(row.supplements_assessed)
                assertNull(row.supplements_unassessed)
                assertNull(row.last_lab_on)
                assertNull(row.last_appointment_on)
                assertEquals(0, row.labs_recent)
                assertEquals(0, row.appointments_tracked)
            }
        }
    }

    @Test fun unknownServerFieldsAreIgnored() {
        assertEquals(decode(current), decode(current.replace("\"adherence_window_days\":14", "\"future_field\":true,\"adherence_window_days\":14")))
    }
}
