package com.dossiermd.ui

import com.dossiermd.data.SleepEntryOut
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** The sentence above the Sleep overview card's figure. */
class SleepHeadlineTest {
    private fun n(d: String, min: Double) = SleepEntryOut(id = d, member_id = "m", night_of = d, source = "manual", duration_min = min, duration_basis = "reported")

    @Test fun manualFallbackIsNeverUnderAsleepTarget() {
        val nights=(1..3).map { SleepEntryOut(id="$it",member_id="m",night_of="2026-07-0$it",
            sleep_start="2026-07-01T23:00:00Z",sleep_end="2026-07-02T07:00:00Z",duration_basis="unknown") }
        assertEquals("Time in bed — asleep time not recorded",sleepHeadline(nights))
    }

    @Test fun needsThreeNights() = assertNull(sleepHeadline(listOf(n("2026-09-28", 400.0), n("2026-09-29", 400.0))))

    @Test fun underTarget() = assertEquals(
        "Averaging 6h 50m — 1h 10m under your 8h target",
        sleepHeadline(listOf(n("2026-09-27", 410.0), n("2026-09-28", 410.0), n("2026-09-29", 410.0))),
    )

    @Test fun onTarget() = assertEquals(
        "Averaging 8h — on target",
        sleepHeadline(listOf(n("2026-09-27", 480.0), n("2026-09-28", 475.0), n("2026-09-29", 485.0))),
    )

    /**
     * The headline must show the SAME number the overview card's own figure shows for the same
     * window — the card's "average" is [avgSleepMetric] over every entry (per-entry weighting;
     * a cross-platform twin, so this project can't change its aggregation on Android alone), and
     * a night logged twice must not make the headline and the card disagree on screen. Pinned
     * against [avgSleepMetric] directly rather than a literal string, so a future drift between
     * the two call sites fails this test instead of only showing up on screen.
     */
    @Test fun matchesTheCardsOwnAverageForADuplicateNight() {
        val duplicateNight = listOf(
            SleepEntryOut(id = "a1", member_id = "m", night_of = "2026-09-27", source = "manual", duration_min = 500.0, duration_basis = "reported"),
            SleepEntryOut(id = "a2", member_id = "m", night_of = "2026-09-27", source = "device", duration_min = 700.0, duration_basis = "device"),
            n("2026-09-28", 400.0),
            n("2026-09-29", 200.0),
        )
        val cardAverage = avgSleepMetric(duplicateNight, SLEEP_METRICS.first { it.key == "duration" })!!
        val diff = SLEEP_TARGET_MIN - cardAverage
        assertEquals(
            "Averaging ${fmtDuration(cardAverage)} — ${fmtDuration(diff)} under your " +
                "${fmtDuration(SLEEP_TARGET_MIN)} target",
            sleepHeadline(duplicateNight),
        )
    }

    /** Made the target variable and the line read "against a 8h night" (golden diff, 2026-11-08). */
    @Test fun debtLineTakesTheArticleTheTargetIsSaidWith() {
        assertEquals(
            "2h 56m of sleep debt against an 8h night · 5 eligible asleep nights.",
            sleepDebtLine(176.0, 480.0, 5),
        )
        assertEquals("an 11h night", sleepDebtLine(60.0, 660.0, 3).substringAfter("against ").substringBefore(" ·"))
        for (target in listOf(240.0, 300.0, 420.0, 450.0, 540.0, 600.0, 720.0, 840.0)) {
            val phrase = sleepDebtLine(60.0, target, 3).substringAfter("against ")
            assertEquals("target $target: $phrase", "a ", phrase.take(2))
        }
    }
}
