package com.dossiermd.ui
import org.junit.Assert.*
import org.junit.Test
import java.time.ZoneId
class CaptureDraftTest {
    @get:org.junit.Rule val tmp = org.junit.rules.TemporaryFolder()
    @Test fun queuedMeasurementNotesAndTimeSurviveEncryptedRestart() = kotlinx.coroutines.runBlocking {
        val gson = com.google.gson.Gson()
        val body = com.dossiermd.data.MeasurementCreate("member", "blood_pressure", 128.0, 82.0, "mmHg", "2026-09-08T08:30:00Z", notes="After breakfast — seated")
        val key = javax.crypto.spec.SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
        fun queue() = com.dossiermd.data.offline.OfflineQueue(tmp.root, { key }, "user")
        queue().enqueue(com.dossiermd.data.offline.OfflineQueue.PendingWrite("capture-test-key", "measurement", "family", "measurements", gson.toJson(body), 1000L))
        val restored = queue().peek()!!
        assertEquals(body, gson.fromJson(restored.bodyJson, com.dossiermd.data.MeasurementCreate::class.java))
        assertEquals(1000L, restored.capturedAtEpochMs)
    }
    @Test fun editedSleepDoesNotFallBackToParsedDuration() {
        assertNull(voiceSleepMinutes("", "")); assertNull(voiceSleepMinutes("wrong", "15"))
        assertNull(voiceSleepMinutes("-1", "15")); assertNull(voiceSleepMinutes("1", "75"))
        assertNull(voiceSleepMinutes("999999999999", "0")); assertEquals(435, voiceSleepMinutes("7", "15"))
    }
    @Test fun nonFiniteCorrectedValuesAreRejected() {
        assertNull(voiceFinite("NaN")); assertNull(voiceFinite("Infinity")); assertEquals(138.0,voiceFinite("138"))
    }
    @Test fun selectedLocalTimeUsesDisplayZoneAndRejectsMalformedDate() {
        assertEquals("2026-09-08T08:30:00Z",readingTimestamp("2026-09-08","09:30",ZoneId.of("Europe/London")))
        assertNull(readingTimestamp("2026-02-30","09:30",ZoneId.of("UTC")))
    }
}
