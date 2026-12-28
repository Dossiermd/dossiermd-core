package com.dossiermd.ui

import com.dossiermd.data.CycleLogOut
import com.dossiermd.data.offline.OfflineQueue
import org.junit.Assert.*
import org.junit.Test

class IntimacyHistoryTest {
    @Test fun intimacyCaptureStatusDistinguishesAcceptedWaitingAndRefusedEntries() {
        val capture = OfflineQueue.PendingWrite("intimacy-key", "intimacy", "family", "intimacy-log", "{}", 0)
        assertEquals("Waiting to send", intimacyCaptureStatus(capture))
        assertEquals("Saved", intimacyCaptureStatus(capture.copy(confirmedId = "saved-day")))
        assertEquals("Needs review", intimacyCaptureStatus(capture.copy(failureStatus = 422)))
    }

    @Test fun intimacyHistoryWorksWithoutPeriodsAndHidesPeriodFieldsFromCachedDays() {
        val rows = intimacyHistory(listOf(
            CycleLogOut("period", "m1", "2026-10-03", flow = "medium"),
            CycleLogOut("older", "m1", "2026-10-01", sexual_activity = "unprotected"),
            CycleLogOut("newer", "m1", "2026-10-02", flow = "medium", symptoms = listOf("cramps"),
                notes = "period note", bbt = 36.6, sexual_activity = "protected"),
        ))
        assertEquals(listOf("newer", "older"), rows.map { it.id })
        // A day that can't be opened may be an intimacy day, so it is listed, but not counted as one.
        val damaged = CycleLogOut("damaged", "m1", "2026-10-04", unreadable = "damaged")
        assertEquals(listOf(damaged), intimacyHistory(listOf(damaged)))
        assertFalse(intimacySummary(listOf(damaged)).hasData)
        assertEquals(listOf("protected", "unprotected"), rows.map { it.sexual_activity })
        assertTrue(rows.all { it.flow == null && it.symptoms.isEmpty() && it.notes == null && it.bbt == null })
    }

    @Test fun focusedHistoryIsGatedByIntimacyAndAvailableOffline() {
        assertEquals("intimacy_log", featureFlagForRoute("cycle/{memberId}/intimacy"))
        assertTrue(offlineRouteAvailable("cycle/{memberId}/intimacy"))
        assertEquals("cycle", featureFlagForRoute("cycle/{memberId}"))
        assertEquals("cycle/m2/intimacy", switchedScopedMemberRoute("cycle/{memberId}/intimacy", "m2"))
    }

    @Test fun intimacyHasItsOwnRouteGatedByIntimacyLogAloneAndAvailableOffline() {
        assertEquals("intimacy_log", featureFlagForRoute(Dest.Intimacy.route))
        assertEquals("intimacy_log", featureFlagForRoute("intimacy/{memberId}"))
        assertTrue(offlineRouteAvailable(Dest.Intimacy.route))
        assertTrue(offlineRouteAvailable("intimacy/{memberId}"))
        assertEquals("intimacy/m2", switchedScopedMemberRoute("intimacy/{memberId}", "m2"))
        // Cycle off must not hide it, and Cycle on must not be what shows it.
        assertTrue(Dest.Intimacy.visible { it == "intimacy_log" })
        assertTrue(!Dest.Intimacy.visible { it == "cycle" })
    }
}
