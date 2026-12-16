package com.dossiermd

import com.dossiermd.data.SleepEntryCreate
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.data.WorkoutSessionOut
import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test

class ConnectorActivityModelsTest {
    private val gson = Gson()
    @Test fun provenanceAndLegacyRowsDecode() {
        val sleep = gson.fromJson(
            """{"id":"s","member_id":"m","night_of":"2024-01-16","source":"device","source_app":"Oura"}""",
            SleepEntryOut::class.java,
        )
        assertEquals("Oura", sleep.source_app)
        val workout = gson.fromJson(
            """{"id":"w","member_id":"m","performed_on":"2024-01-15","source":"oura","source_app":"Oura","external_id":"oura:1","elapsed_seconds":600,"calories":42.5}""",
            WorkoutSessionOut::class.java,
        )
        assertEquals("oura:1", workout.external_id)
        assertEquals(600, workout.elapsed_seconds)
        assertEquals(42.5, workout.calories!!, 0.0)
        val old = gson.fromJson(
            """{"id":"w","member_id":"m","performed_on":"2024-01-15"}""",
            WorkoutSessionOut::class.java,
        )
        assertNull(old.source_app)
        assertNull(old.external_id)
        val request = SleepEntryCreate(member_id = "m", night_of = "2024-01-16", source_app = "Oura")
        assertTrue(gson.toJson(request).contains("\"source_app\":\"Oura\""))
    }
}
