package com.dossiermd.data

import com.dossiermd.data.offline.*
import com.dossiermd.ui.DateFormatPrefs
import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test

class PendingProjectionTest {
    @Test fun hydrationCapturesUseTheCapturedKathmanduDay() {
        val window = com.dossiermd.ui.measurementFetchBounds(com.dossiermd.ui.TimeRangeSel("custom", "2026-10-16", "2026-10-16"), java.time.ZoneId.of("Asia/Kathmandu"))
        val writes = listOf("2026-10-15T18:14:59.999999Z", "2026-10-15T18:15:00Z", "2026-10-15T20:00:00Z", "2026-10-16T18:15:00Z").mapIndexed { i, at ->
            capture("cup-$i", "measurement", MeasurementCreate("member", "other", value = 250.0, unit = "ml", custom_metric = "hydration", measured_at = at))
        }
        val oldZone = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "Pacific/Honolulu"
            assertEquals(listOf("pending:cup-1", "pending:cup-2"), projectHydration(emptyList(), writes, "family", "member", "2026-10-16", window).map { it.id })
        } finally { DateFormatPrefs.timeZone = oldZone }
    }

    private fun capture(key: String, kind: String, body: Any, confirmed: String? = null) =
        OfflineQueue.PendingWrite(key, kind, "family", kind, Gson().toJson(body), 0, confirmedId = confirmed)

    @Test fun doseChangeReceiptsFollowScopedCaptureStateRatherThanCallbackOrder() {
        val body = EpisodeCreate("member", "2026-10-08T12:00:00Z", kind = "dose_change")
        val older = capture("older", "episode", body, "server-older")
        val newer = capture("newer", "episode", body)
        val unrelated = capture("other", "episode", body.copy(member_id = "other-member"))
        assertEquals(listOf("newer"), doseChangeCaptures(listOf(older, newer, unrelated), "family", "member").filter { it.willReplay }.map { it.idempotencyKey })
        // An ACK received before the form's return cannot reinstall Pending.
        assertFalse(doseChangeCaptures(listOf(newer.copy(confirmedId = "server-newer")), "family", "member").any { it.willReplay })
        // A visible review receipt is no longer a promise to send.
        val refused = doseChangeCaptures(listOf(newer.copy(failureStatus = 422)), "family", "member").single()
        assertEquals(422, refused.failureStatus)
        assertFalse(refused.willReplay)
        assertTrue(doseChangeCaptures(listOf(newer.copy(bodyJson = "{}")), "family", "member").isEmpty())
    }

    @Test fun aReadBeforeAcknowledgementCannotAddTheSameCupTwice() {
        val projection = PendingProjection<MeasurementOut>()
        val saved = MeasurementOut("before", "member", "other", "ml", "2026-10-08T08:00:00Z", 250.0, custom_metric = "hydration")
        projection.baseline(listOf(saved), false)
        val after = saved.copy(id = "server-capture")
        assertEquals(listOf(saved), projection.baseline(listOf(saved, after), true))
        assertEquals(listOf(saved, after), projection.baseline(listOf(saved, after), false))
        assertNull(PendingProjection<MeasurementOut>().baseline(listOf(after), true))
    }

    @Test fun refreshKeepsTheConfirmedBaselineUntilItsAnswerLands() {
        val model = PendingProjection<Int>()
        assertEquals(listOf(250), model.baseline(listOf(250), false))
        assertEquals(listOf(250), model.baseline(null, false))
        assertNull(model.baseline(null, false, failed = true))
    }

    @Test fun twoIdenticalCupsCountAsTwoCapturesAndConfirmExactlyOnce() {
        val body = MeasurementCreate("member", "other", value = 236.588, unit = "ml",
            custom_metric = "hydration", measured_at = "2026-10-08T08:00:00Z")
        val a = capture("capture-a", "measurement", body)
        val b = capture("capture-b", "measurement", body)
        val projection = PendingProjection<MeasurementOut>()
        assertEquals(473.176, projectHydration(emptyList(), projection.update(listOf(a, b), emptySet()), "family", "member", "2026-10-08").sumOf { it.value }, 0.0001)
        val saved = MeasurementOut("server-a", "member", "other", "ml", body.measured_at!!, body.value, custom_metric = "hydration")
        val acknowledged = a.copy(confirmedId = "server-a")
        val pending = projection.update(listOf(acknowledged, b), setOf(saved.id))
        assertEquals(473.176, projectHydration(listOf(saved), pending, "family", "member", "2026-10-08").sumOf { it.value }, 0.0001)
        assertEquals(listOf("capture-b"), pending.map { it.idempotencyKey })
    }

    @Test fun acknowledgmentCannotSubtractACaptureBeforeTheReadShowsIt() {
        val body = SleepEntryCreate("member", "2026-10-08", duration_min = 480.0)
        val queued = capture("capture-night", "sleep", body, "server-night")
        val projection = PendingProjection<SleepEntryOut>()
        projection.update(listOf(queued), emptySet())
        val retained = projection.update(emptyList(), emptySet())
        assertEquals(480.0, projectSleep(emptyList(), retained, "family", "member").single().duration_min)
        val saved = SleepEntryOut("server-night", "member", "2026-10-08", duration_min = 480.0)
        assertTrue(projection.update(emptyList(), setOf(saved.id)).isEmpty())
    }

    @Test fun pendingNightKeepsInBedSeparateAndDoesNotDoubleCountAnExistingNight() {
        val body = SleepEntryCreate("member", "2026-10-08", sleep_start = "2026-10-07T23:00:00Z", sleep_end = "2026-10-08T07:00:00Z")
        val queued = capture("capture-night", "sleep", body)
        val rows = projectSleep(emptyList(), listOf(queued), "family", "member")
        assertNull(rows.single().duration_min)
        assertEquals("unknown",rows.single().duration_basis)
        assertEquals(480.0,rows.single().in_bed_min)
        assertEquals(1, projectSleep(listOf(SleepEntryOut("server", "member", body.night_of)), listOf(queued), "family", "member").size)
    }
}
