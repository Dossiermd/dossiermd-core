package com.dossiermd.data

import com.dossiermd.ui.DateFormatPrefs
import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test

// Twin: ios/DossierMDTests/SleepSemanticsWireTests.swift.
class SleepSemanticsWireTest {
    // Actual changed-clock serialization, then merge the PATCH with the untouched endpoint.
    // TWIN: Swift testChangedClocksUseTheNightZone / web AddSleepDialog.test.tsx.
    @Test fun `changed clocks use the account zone or stored offset never the device zone`() {
        val accountZone = DateFormatPrefs.timeZone
        val deviceZone = java.util.TimeZone.getDefault()
        java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Pacific/Honolulu"))
        try {
            for ((zone, start, end, minutes) in listOf(
                listOf("Asia/Kathmandu", "2026-07-01T23:00:00+05:45", "2026-07-02T07:00:00+05:45", "540"),
                listOf("Europe/London", "2026-03-28T23:00:00+00:00", "2026-03-29T07:00:00+01:00", "480"),
                listOf("Europe/London", "2026-10-24T23:00:00+01:00", "2026-10-25T07:00:00+00:00", "600"),
            )) for (preferred in listOf(zone, null)) {
                DateFormatPrefs.timeZone = preferred
                val changedEnd = com.dossiermd.ui.sleepClockIso(end.take(10), "08:00", end)
                val patch = com.dossiermd.ui.sleepEditPatch(SleepEntryUpdate(sleep_end = changedEnd), setOf("sleep_end"))
                assertEquals(setOf("sleep_end"), patch.keySet())
                val startInstant = java.time.OffsetDateTime.parse(start).toInstant()
                val endInstant = java.time.OffsetDateTime.parse(patch["sleep_end"].asString).toInstant()
                assertEquals(minutes.toLong(), java.time.Duration.between(startInstant, endInstant).toMinutes())
                val changedStart = com.dossiermd.ui.sleepClockIso(start.take(10), "22:00", start)
                val bedPatch = com.dossiermd.ui.sleepEditPatch(SleepEntryUpdate(sleep_start = changedStart), setOf("sleep_start"))
                assertEquals(setOf("sleep_start"), bedPatch.keySet())
                assertEquals(minutes.toLong(), java.time.Duration.between(
                    java.time.OffsetDateTime.parse(bedPatch["sleep_start"].asString).toInstant(),
                    java.time.OffsetDateTime.parse(end).toInstant()).toMinutes())
            }
            // A UTC wire timestamp still edits in the account zone, as on web.
            DateFormatPrefs.timeZone = "Asia/Kathmandu"
            assertEquals(java.time.Instant.parse("2026-07-02T02:15:00Z"), java.time.OffsetDateTime.parse(
                com.dossiermd.ui.sleepClockIso("2026-07-02", "08:00", "2026-07-02T01:15:00Z")).toInstant())
        } finally {
            DateFormatPrefs.timeZone = accountZone
            java.util.TimeZone.setDefault(deviceZone)
        }
    }

    @Test fun `note edits drop default and rounded totals and rebuilt timestamps`() {
        for (total in listOf(null, 420.5)) {
            for ((start, end) in listOf(
                "2026-07-01T23:00:00Z" to "2026-07-02T06:00:30Z",
                "2026-03-28T23:00:00+00:00" to "2026-03-29T07:00:30+01:00",
                "2026-07-01T23:00:00+05:45" to "2026-07-02T06:00:30+05:45",
            )) {
                val draft = SleepEntryUpdate(night_of = end.take(10), sleep_start = start,
                    sleep_end = end, duration_min = total ?: 450.0, duration_basis = "reported", journal = "new note")
                val body = com.dossiermd.ui.sleepEditPatch(draft, setOf("journal"))
                assertEquals(setOf("journal"), body.keySet())
                assertEquals("new note", body["journal"].asString)
            }
        }
    }

    @Test fun `selecting times clears the reported total`() {
        val draft = SleepEntryUpdate(sleep_start = "2026-07-01T23:00:00Z",
            sleep_end = "2026-07-02T07:00:00Z", duration_basis = "unknown")
        val body = com.dossiermd.ui.sleepEditPatch(draft,
            setOf("sleep_start", "sleep_end", "duration_min", "duration_basis"))
        assertTrue(body["duration_min"].isJsonNull)
        assertEquals("unknown", body["duration_basis"].asString)
        assertNull(com.dossiermd.ui.eligibleAsleepMinutes(SleepEntryOut("n", "p", "2026-07-02",
            duration_min = null, duration_basis = "unknown")))
    }

    @Test fun `asleep basis is sent and an explicit clear differs from omission`() {
        val create = Gson().toJsonTree(SleepEntryCreate("person", "2024-01-02",
            duration_min = 420.0, duration_basis = "reported")).asJsonObject
        assertEquals("reported", create["duration_basis"].asString)
        val omitted = SleepEntryUpdate(quality = 4).toBody()
        assertFalse(omitted.has("duration_min"))
        assertFalse(omitted.has("duration_basis"))
        val cleared = SleepEntryUpdate().toBody(clear = setOf("duration_min", "duration_basis"))
        assertTrue(cleared["duration_min"].isJsonNull)
        assertTrue(cleared["duration_basis"].isJsonNull)
        val old = Gson().fromJson("""{"id":"night","member_id":"person","night_of":"2024-01-02"}""",
            SleepEntryOut::class.java)
        assertNull(old.in_bed_min)
        assertTrue(old.duration_basis == null || old.duration_basis == "unknown")
    }
}
