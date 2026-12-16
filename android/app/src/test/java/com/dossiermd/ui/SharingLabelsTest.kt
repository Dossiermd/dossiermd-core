package com.dossiermd.ui

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Pure-logic regression coverage for the Shared links wording fixes: the view
 * count is worded one way everywhere, and an active link's expiry carries a relative countdown
 * inside 30 days rather than only ever a bare date.
 */
class SharingLabelsTest {
    @Test fun viewsLabelIsWordedOneWayEverywhere() {
        assertEquals("Not opened yet", shareViewsLabel(0))
        assertEquals("Opened once", shareViewsLabel(1))
        assertEquals("Opened 2 times", shareViewsLabel(2))
        assertEquals("Opened 14 times", shareViewsLabel(14))
    }

    @Test fun expiryLabelCountsDownInsideThirtyDaysAndFallsBackToTheAbsoluteDateBeyondIt() {
        val now = Instant.parse("2026-09-08T12:00:00Z")
        assertEquals("5 days left", activeExpiryLabel("2026-09-13T12:00:00Z", now))
        assertEquals("1 day left", activeExpiryLabel("2026-09-09T12:00:00Z", now))
        assertEquals("3 hours left", activeExpiryLabel("2026-09-08T15:00:00Z", now))
        assertEquals("Less than an hour left", activeExpiryLabel("2026-09-08T12:30:00Z", now))
        // 40 days out: beyond the 30-day countdown window, so the absolute date is shown instead.
        assertEquals("Expires ${fmtDate("2026-10-18T12:00:00Z")}", activeExpiryLabel("2026-10-18T12:00:00Z", now))
        // Already past its expiry (shouldn't normally reach an "active" item, but must not lie).
        assertEquals("Expires ${fmtDate("2026-09-01T12:00:00Z")}", activeExpiryLabel("2026-09-01T12:00:00Z", now))
        // Unparseable (e.g. a bare "YYYY-MM-DD" with no time component) falls back to the date.
        assertEquals("Expires ${fmtDate("2026-09-30")}", activeExpiryLabel("2026-09-30", now))
    }
}
