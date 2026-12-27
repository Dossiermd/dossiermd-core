package com.dossiermd

import com.dossiermd.data.MeasurementOut
import com.dossiermd.ui.ChartDomain
import com.dossiermd.ui.DateFormatPrefs
import com.dossiermd.ui.Grain
import com.dossiermd.ui.SERIES_PROBE_LIMIT
import com.dossiermd.ui.TimeRangeSel
import com.dossiermd.ui.analyzeSeries
import com.dossiermd.ui.appliesSparseDomain
import com.dossiermd.ui.chartDescription
import com.dossiermd.ui.chartReadingCount
import com.dossiermd.ui.chartExtents
import com.dossiermd.ui.ChartPointRange
import com.dossiermd.ui.LabPointRange
import com.dossiermd.ui.PER_POINT_RANGES_SPOKEN
import com.dossiermd.ui.chartGuides
import com.dossiermd.ui.chartPointRanges
import com.dossiermd.ui.withPointRangesSpoken
import com.dossiermd.ui.chartValueExtent
import com.dossiermd.ui.chartWindow
import com.dossiermd.ui.latestNoteWithin
import com.dossiermd.ui.markEveryReading
import com.dossiermd.ui.readingCountPhrase
import com.dossiermd.ui.deleteReadingPrompt
import com.dossiermd.ui.recentReadingLine
import com.dossiermd.ui.sampledReadingCount
import com.dossiermd.ui.metricInsightTiles
import com.dossiermd.ui.newestPredatesWindow
import com.dossiermd.ui.notesUntilMs
import com.dossiermd.ui.seriesProbeTotal
import com.dossiermd.ui.singleReadingTileLine
import com.dossiermd.ui.trendInsight
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant
import java.time.LocalDate

/**
 * The mobile halves of the sparse-series rules. The three-way contract lives in TwinLogicTest; these
 * pin the pure pieces the Measurements screen and the shared chart are built on, because the
 * :app module has no Compose UI tests to pin the rendering itself.
 * iOS port: DossierMDTests/SparseSeriesTests.swift — keep the cases in lockstep.
 */
class SparseSeriesTest {
    private val day = 86_400_000L
    private val now = Instant.parse("2026-09-26T12:00:00Z").toEpochMilli()

    // --- the all-time probe's exact total ------------------------------------------

    @Test
    fun the_probe_total_is_exact_only_for_a_short_live_answer() {
        assertEquals(1, seriesProbeTotal(returned = 1, seriesCount = 1, live = true))
        assertEquals(49, seriesProbeTotal(returned = 49, seriesCount = 49, live = true))
        // A full page means there may be more — "3 readings so far" would be a guess.
        assertNull(seriesProbeTotal(returned = SERIES_PROBE_LIMIT, seriesCount = 3, live = true))
        // Offline, the vault ignores `limit` and holds only 90 days: never a total.
        assertNull(seriesProbeTotal(returned = 1, seriesCount = 1, live = false))
    }

    // --- the empty-window line -----------------------------------------------

    @Test
    fun the_empty_window_line_shows_only_when_the_newest_reading_predates_the_window() {
        val today = LocalDate.parse("2026-09-26") // 30D starts 2026-08-27
        fun at(iso: String) = Instant.parse(iso).toEpochMilli()
        val d30 = TimeRangeSel(preset = "30d")
        assertTrue(newestPredatesWindow(at("2026-08-25T10:00:00Z"), d30, today))
        assertFalse(newestPredatesWindow(at("2026-08-27T00:00:00Z"), d30, today))
        assertFalse(newestPredatesWindow(at("2026-09-01T10:00:00Z"), d30, today))
        assertFalse(newestPredatesWindow(null, d30, today))
        // "All" has no start: nothing predates it.
        assertFalse(newestPredatesWindow(at("2000-01-01T10:00:00Z"), TimeRangeSel(preset = "all"), today))
        // A custom range that STARTS after the newest reading is provably empty…
        val spring = TimeRangeSel("custom", "2026-03-01", "2026-04-01")
        assertTrue(newestPredatesWindow(at("2026-02-15T10:00:00Z"), spring, today))
        // …but one that ENDS before it is not: older readings may sit inside it, hidden only by
        // the ≤366-day fetch clamp. The regression: this said "No Mood readings in this date range".
        val winter = TimeRangeSel("custom", "2026-01-01", "2026-02-01")
        assertFalse(newestPredatesWindow(at("2026-08-25T10:00:00Z"), winter, today))
    }

    // --- the chart's visible window ---------------------------------------

    private fun window(
        first: Long,
        last: Long,
        count: Int,
        preset: String,
        domain: ChartDomain?,
        zoom: Pair<Long, Long>? = null,
    ): Pair<Long, Long> = chartWindow(first, last, count, TimeRangeSel(preset = preset), zoom, domain)
        .let { it.min to it.max }

    @Test
    fun a_chart_without_a_domain_keeps_its_data_anchored_window() {
        val t = now - 32 * day
        // One reading: the old window collapsed onto it (the caller that passes no domain —
        // Sleep, Labs, Nutrition, … — must stay byte-identical).
        assertEquals(t to t, window(t, t, 1, "90d", null))
        // A preset window is anchored on the latest reading and clamped to the first.
        assertEquals((now - 5 * day) to now, window(now - 5 * day, now, 3, "90d", null))
        assertEquals((now - 14 * day) to now, window(now - 40 * day, now, 30, "14d", null))
        // Its axis names exactly the window it draws.
        val w = chartWindow(now - 5 * day, now, 3, TimeRangeSel(preset = "90d"), null, null)
        assertEquals(w.min to w.max, w.labelMin to w.labelMax)
    }

    @Test
    fun a_sparse_series_spans_the_window_the_caller_fetched() {
        // The regression: one mood reading 32 days old in a 90-day window drew nothing (or a
        // dot pinned to the left edge). It must sit at its date, inside the fetched window.
        val start = now - 90 * day
        val t = now - 32 * day
        val w = chartWindow(t, t, 1, TimeRangeSel(preset = "90d"), null, ChartDomain(start, now))
        val pad = 90 * day * 3 / 100
        assertEquals(start - pad, w.min)
        assertEquals(now + pad, w.max)
        // The axis and caption name the fetched window itself, not its padding.
        assertEquals(start to now, w.labelMin to w.labelMax)
        // Neither edge: the reading sits 58/90 of the way along.
        assertTrue(t - w.min > 0 && w.max - t > 0)
        assertEquals(58.0 / 90.0, (t - w.labelMin).toDouble() / (w.labelMax - w.labelMin), 1e-9)
    }

    @Test
    fun an_all_time_domain_starts_at_the_first_reading() {
        val first = now - 400 * day
        val pad = 400 * day * 3 / 100
        assertEquals(
            (first - pad) to (now + pad),
            window(first, now - 10 * day, 3, "all", ChartDomain(null, now)),
        )
    }

    @Test
    fun a_reading_just_before_the_domain_start_is_never_cut() {
        // the window is [min(startMs ?? first, first), max(endMs, last)]. A fetch floor
        // is a calendar DATE, so a reading can precede a precise startMs; it used to start at
        // startMs, and a reading further out than the 3 % pad was filtered off the chart. (Web's
        // own vector — 3 h before a 30-day start — sits inside its 21.6 h pad and can't catch it.)
        val start = now - 7 * day
        val first = start - 10 * 3_600_000L
        val w = chartWindow(first, first, 1, TimeRangeSel(preset = "7d"), null, ChartDomain(start, now))
        assertEquals(first, w.labelMin)
        assertTrue(w.min < first && first <= w.max)
        // Two readings, the first 12 h before a 14-day start: both stay, and the axis names the
        // widened window.
        val start14 = now - 14 * day
        val early = start14 - 12 * 3_600_000L
        val w14 = chartWindow(early, start14 + day, 2, TimeRangeSel(preset = "14d"), null, ChartDomain(start14, now))
        assertEquals(early, w14.labelMin)
        assertTrue(w14.min < early)
    }

    @Test
    fun a_zero_width_sparse_window_widens_to_a_day() {
        val pad = day * 3 / 100
        assertEquals(
            (now - day / 2 - pad) to (now + day / 2 + pad),
            window(now, now, 1, "all", ChartDomain(null, now)),
        )
    }

    @Test
    fun a_reading_stamped_past_the_fetch_end_still_shows() {
        // A clock-skewed reading after the fetch's "now" stretches the window rather than vanish.
        val start = now - 30 * day
        val (_, hi) = window(now - day, now + day, 2, "30d", ChartDomain(start, now))
        assertTrue(hi > now + day)
    }

    @Test
    fun zoom_and_density_still_win_over_the_domain() {
        val domain = ChartDomain(now - 90 * day, now)
        val zoom = (now - 10 * day) to (now - 5 * day)
        assertEquals(zoom, window(now - 20 * day, now, 2, "90d", domain, zoom))
        // Five readings are no longer sparse: the chart fits the data as before.
        assertEquals((now - 20 * day) to now, window(now - 20 * day, now, 5, "90d", domain))
    }

    @Test
    fun a_sparse_chart_marks_every_reading() {
        // with one to four readings the markers ARE the data — a bare line through
        // three readings with only the newest marked reads as a trajectory.
        val domain = ChartDomain(now - 90 * day, now)
        assertTrue(markEveryReading(discrete = false, sparse = appliesSparseDomain(1, domain)))
        assertTrue(markEveryReading(discrete = false, sparse = appliesSparseDomain(4, domain)))
        // A dense chart, or one whose caller passed no domain, keeps the latest-only marker.
        assertFalse(markEveryReading(discrete = false, sparse = appliesSparseDomain(5, domain)))
        assertFalse(markEveryReading(discrete = false, sparse = appliesSparseDomain(3, null)))
        assertFalse(appliesSparseDomain(0, domain))
        // A discrete series (an instrument's sittings) marks every reading whatever its size.
        assertTrue(markEveryReading(discrete = true, sparse = appliesSparseDomain(30, null)))
    }

    // --- a chart note dated after the newest reading --------------------------------

    @Test
    fun a_note_after_the_newest_reading_stretches_the_window_to_it() {
        // Readings end five days ago; a note made now used to fall outside the data-anchored
        // window and was never drawn.
        val w = chartWindow(now - 10 * day, now - 5 * day, 6, TimeRangeSel(preset = "14d"), null, null, lastNoteMs = now)
        assertEquals((now - 10 * day) to now, w.min to w.max)
        assertEquals(now, w.labelMax)
        val all = chartWindow(now - 10 * day, now - 5 * day, 6, TimeRangeSel(preset = "all"), null, null, lastNoteMs = now)
        assertEquals((now - 10 * day) to now, all.min to all.max)
    }

    @Test
    fun no_note_leaves_every_window_unchanged() {
        fun same(count: Int, sel: TimeRangeSel, zoom: Pair<Long, Long>?, domain: ChartDomain?) = assertEquals(
            chartWindow(now - 10 * day, now - 5 * day, count, sel, zoom, domain),
            chartWindow(now - 10 * day, now - 5 * day, count, sel, zoom, domain, lastNoteMs = null),
        )
        same(6, TimeRangeSel(preset = "14d"), (now - 8 * day) to (now - 6 * day), null) // zoom
        same(2, TimeRangeSel(preset = "90d"), null, ChartDomain(now - 30 * day, now)) // sparse
        same(6, TimeRangeSel("custom", "2026-09-10", "2026-09-20"), null, null) // custom
        same(6, TimeRangeSel(preset = "14d"), null, null)
        same(6, TimeRangeSel(preset = "all"), null, null)
    }

    @Test
    fun a_note_before_the_newest_reading_changes_nothing() {
        val w = chartWindow(
            now - 10 * day, now - 5 * day, 6, TimeRangeSel(preset = "14d"), null, null, lastNoteMs = now - 7 * day,
        )
        assertEquals((now - 10 * day) to (now - 5 * day), w.min to w.max)
    }

    @Test
    fun zoom_wins_over_a_note() {
        val zoom = (now - 9 * day) to (now - 7 * day)
        val w = chartWindow(now - 10 * day, now - 5 * day, 6, TimeRangeSel(preset = "14d"), zoom, null, lastNoteMs = now)
        assertEquals(zoom, w.min to w.max)
    }

    @Test
    fun a_sparse_window_reaches_a_note_past_its_fetch_end() {
        // A web-created note stamped at a real instant can sit hours past the fetch's "now".
        val note = now + 2 * 3_600_000L
        val start = now - 30 * day
        val w = chartWindow(
            now - 3 * day, now - 3 * day, 1, TimeRangeSel(preset = "30d"), null, ChartDomain(start, now), lastNoteMs = note,
        )
        assertEquals(start to note, w.labelMin to w.labelMax)
        val pad = (note - start) * 3 / 100
        assertEquals((start - pad) to (note + pad), w.min to w.max)
    }

    @Test
    fun latest_note_within_ignores_notes_after_until_and_opts_out_on_null() {
        assertEquals(now, latestNoteWithin(listOf(now - 2 * day, now, now + 3 * day), now + 3_600_000L))
        // A note exactly at the bound is inside it.
        assertEquals(now, latestNoteWithin(listOf(now), now))
        // A caller that passes no bound opts out.
        assertNull(latestNoteWithin(listOf(now - 2 * day, now), null))
        assertNull(latestNoteWithin(emptyList(), now))
        // A future-dated note never stretches the axis.
        assertNull(latestNoteWithin(listOf(now + 3 * day), now))
    }

    // --- the paired (BP) chart + truthful count -----------------------------------

    @Test
    fun a_sampled_raw_payload_reports_the_true_reading_count() {
        // Web's own vector: a 14-day CGM window of 3948 readings, min/max-decimated to the fetch's
        // max_points of 1000.
        assertEquals(3948, sampledReadingCount(1000, 3948, Grain.RAW, false))
        // The phrase names what the window SHOWS: web's "(showing N)" is the
        // visible point count, the sample test is against the payload.
        assertEquals("3948 readings (showing 950)", readingCountPhrase(950, 3948))
        assertEquals("3948 readings (showing 1000)", readingCountPhrase(1000, 3948))
        // An undecimated payload is its own count.
        assertNull(sampledReadingCount(2, 2, Grain.RAW, false))
        assertEquals("2 readings", readingCountPhrase(2, null))
        assertEquals("1 reading", readingCountPhrase(1, null))
        // A count below the payload (a legacy other:hrv fold, a stale summary) is never a sample.
        assertNull(sampledReadingCount(1000, 900, Grain.RAW, false))
        // An unknown count (offline, the coverage fallback, every caller but the Measurements screen).
        assertNull(sampledReadingCount(1000, null, Grain.RAW, false))
        // Buckets are aggregates, not a sample; a cumulative chart's points are day totals.
        assertNull(sampledReadingCount(82, 3948, Grain.DAY, false))
        assertNull(sampledReadingCount(14, 3000, Grain.RAW, true))
    }

    @Test
    fun the_chart_description_names_the_true_count_and_both_series() {
        // The paired phrase follows the count.
        assertEquals(
            "Measurement chart, 3948 readings (showing 950), systolic and diastolic, latest 120/80 mmHg",
            chartDescription(Grain.RAW, false, 950, 3948, true, 60.0, 135.0, "120/80 mmHg"),
        )
        assertEquals(
            "Measurement chart, 3 readings, latest 82 kg",
            chartDescription(Grain.RAW, false, 3, null, false, 80.0, 82.0, "82 kg"),
        )
        assertEquals(
            "Measurement chart, 1 reading",
            chartDescription(Grain.RAW, false, 1, null, false, 80.0, 80.0, null),
        )
        // A bucketed chart names its grain and states the true data range.
        assertEquals(
            "Measurement chart, 82 days, systolic and diastolic — daily mean, shaded daily range, range 60–135",
            chartDescription(Grain.DAY, false, 82, null, true, 60.0, 135.0, null),
        )
        assertEquals(
            "Measurement chart, 1 hour — hourly mean, shaded hourly range, range 5.2–6.8",
            chartDescription(Grain.HOUR, false, 1, null, false, 5.2, 6.8, null),
        )
        assertEquals(
            "Measurement chart, 14 days — daily total, range 0–12000",
            chartDescription(Grain.DAY, true, 14, null, false, 0.0, 12000.0, null),
        )
    }

    @Test
    fun a_single_blood_pressure_reading_is_two_points_on_the_scale() {
        // Before U3 the extent collapsed to 120–120 and the diastolic dot fell off the plot.
        assertEquals(80.0 to 120.0, chartValueExtent(listOf(120.0), listOf(80.0), emptyList()))
        // Both bands stay on the scale.
        assertEquals(60.0 to 120.0, chartValueExtent(listOf(120.0), listOf(80.0), listOf(90.0, 120.0, 60.0, 80.0)))
        // An unpaired series is unchanged.
        assertEquals(5.0 to 7.0, chartValueExtent(listOf(5.0, 7.0), emptyList(), emptyList()))
        assertEquals(4.0 to 5.0, chartValueExtent(listOf(5.0), listOf(null), listOf(4.0)))
        // One reading in a 90-day window marks every reading — so both of its dots draw.
        assertTrue(markEveryReading(discrete = false, sparse = appliesSparseDomain(1, ChartDomain(now - 90 * day, now))))
    }

    @Test
    fun the_stated_range_is_the_data_never_a_band_or_baseline() {
        // The caption read "range 60–135 mmHg" for readings 125–135/82–88 — 60 was the
        // diastolic band's floor, stated as if it were one of the patient's readings.
        val bp = chartExtents(
            listOf(125.0, 130.0, 128.0, 135.0, 132.0),
            listOf(82.0, 85.0, 84.0, 88.0, 86.0),
            bucketExtremes = emptyList(),
            guides = listOf(90.0, 120.0, 60.0, 80.0),
            yDomain = null,
        )
        assertEquals(82.0 to 135.0, bp.dataLo to bp.dataHi)
        // The plot still holds both bands.
        assertEquals(60.0 to 135.0, bp.scaleLo to bp.scaleHi)
        // A heart rate of 62–75 bpm is not "range 60–100", and a target is not a reading either.
        val hr = chartExtents(listOf(62.0, 75.0), emptyList(), emptyList(), listOf(60.0, 100.0, 70.0), null)
        assertEquals(62.0 to 75.0, hr.dataLo to hr.dataHi)
        assertEquals(60.0 to 100.0, hr.scaleLo to hr.scaleHi)
        // A day-total bar chart reads from zero; its stated range doesn't start there.
        val steps = chartExtents(listOf(5000.0, 8000.0), emptyList(), emptyList(), listOf(0.0), null)
        assertEquals(5000.0 to 8000.0, steps.dataLo to steps.dataHi)
        assertEquals(0.0 to 8000.0, steps.scaleLo to steps.scaleHi)
        // A bucketed chart states its readings' true extremes — the buckets' min/max ARE data.
        val day = chartExtents(listOf(100.0, 110.0), emptyList(), listOf(90.0, 104.0, 98.0, 130.0), listOf(70.0, 180.0), null)
        assertEquals(90.0 to 130.0, day.dataLo to day.dataHi)
        assertEquals(70.0 to 180.0, day.scaleLo to day.scaleHi)
        // A caller's fixed scale is the axis, never the stated range.
        val fixed = chartExtents(listOf(4.0, 9.0), emptyList(), emptyList(), listOf(3.9, 10.0), 0.0 to 20.0)
        assertEquals(4.0 to 9.0, fixed.dataLo to fixed.dataHi)
        assertEquals(0.0 to 20.0, fixed.scaleLo to fixed.scaleHi)
    }

    // --- each lab result with its own range -----------------------------

    private fun result(id: String, at: String, value: Double) =
        MeasurementOut(id = id, member_id = "m", metric_type = "potassium", unit = "mmol/L", measured_at = at, value = value)

    @Test
    fun each_reading_keeps_its_own_range_keyed_by_its_id() {
        val points = listOf(result("r1", "2026-01-01T00:00:00", 4.2), result("r2", "2026-01-01T00:00:00", 5.4), result("r3", "2026-02-01T00:00:00", 4.6))
        val ranges = mapOf(
            "r1" to LabPointRange(3.5, 5.1, false),
            "r2" to LabPointRange(null, 40.0, false),
            "r3" to LabPointRange(null, null, true),
        )
        // Two results on one date stay apart by id; a result without a bound draws nothing.
        assertEquals(
            listOf(ChartPointRange("r1", Instant.parse("2026-01-01T00:00:00Z").toEpochMilli(), 3.5, 5.1),
                ChartPointRange("r2", Instant.parse("2026-01-01T00:00:00Z").toEpochMilli(), null, 40.0)),
            chartPointRanges(points, ranges, cumulative = false),
        )
        // A day total is not a result: a cumulative chart draws no whiskers.
        assertTrue(chartPointRanges(points, ranges, cumulative = true).isEmpty())
        assertTrue(chartPointRanges(points, emptyMap(), cumulative = false).isEmpty())
    }

    @Test
    fun a_readings_own_range_joins_the_scale_never_the_stated_range() {
        val ranged = listOf(ChartPointRange("r1", 0L, 3.5, 5.1), ChartPointRange("r2", 1L, null, 40.0))
        val guides = chartGuides(band = null, band2 = null, ranged = ranged, target = null, zeroBaseline = false)
        assertEquals(listOf(3.5, 5.1, 40.0), guides)
        val extents = chartExtents(listOf(4.2, 5.4), emptyList(), emptyList(), guides, null)
        // A bound of 40 over readings of 4–5 is inside the plot, but the caption still says 4.2–5.4.
        assertEquals(3.5 to 40.0, extents.scaleLo to extents.scaleHi)
        assertEquals(4.2 to 5.4, extents.dataLo to extents.dataHi)
        // A non-finite bound never stretches the axis.
        assertEquals(listOf(3.5), chartGuides(null, null, listOf(ChartPointRange("r", 0L, 3.5, Double.POSITIVE_INFINITY)), null, false))
        // The existing guides are unchanged: both bands, the target and a bar chart's zero.
        assertEquals(listOf(90.0, 120.0, 60.0, 80.0, 100.0, 0.0),
            chartGuides(90.0 to 120.0, 60.0 to 80.0, emptyList(), 100.0, zeroBaseline = true))
    }

    @Test
    fun a_chart_with_per_reading_ranges_marks_every_reading_and_says_so() {
        val ranged = listOf(ChartPointRange("r1", 0L, 3.5, 5.1))
        assertTrue(markEveryReading(discrete = false, sparse = false, ranged = true))
        assertFalse(markEveryReading(discrete = false, sparse = false, ranged = false))
        assertEquals("Measurement chart, 2 readings. $PER_POINT_RANGES_SPOKEN", withPointRangesSpoken("Measurement chart, 2 readings.", ranged))
        assertEquals("Measurement chart, 2 readings.", withPointRangesSpoken("Measurement chart, 2 readings.", emptyList()))
    }

    // --- the Measurements screen's truthful count + note bound --------------

    @Test
    fun only_a_current_raw_unpromoted_count_reaches_the_chart() {
        assertEquals(3948, chartReadingCount(3948, current = true, grain = Grain.RAW, promoted = false, cumulative = false))
        // load() keeps the previous window's answer until the new one lands — never compare it.
        assertNull(chartReadingCount(3948, current = false, grain = Grain.RAW, promoted = false, cumulative = false))
        // A bucket is not a reading; a promoted window is every reading (never decimated); a
        // cumulative chart's points are day totals.
        assertNull(chartReadingCount(3948, current = true, grain = Grain.HOUR, promoted = false, cumulative = false))
        assertNull(chartReadingCount(300, current = true, grain = Grain.RAW, promoted = true, cumulative = false))
        assertNull(chartReadingCount(3000, current = true, grain = Grain.RAW, promoted = false, cumulative = true))
        // Offline or failed: no count, so the chart says what its payload holds.
        assertNull(chartReadingCount(null, current = true, grain = Grain.RAW, promoted = false, cumulative = false))
    }

    @Test
    fun chart_notes_reach_the_end_of_the_fetched_window() {
        fun at(iso: String) = Instant.parse(iso).toEpochMilli()
        // A preset at noon: a note dated today is stamped T12:00:00Z, so the bound is the UTC end
        // of the window's last date, not "now".
        assertEquals(at("2026-09-26T23:59:59.999Z"), notesUntilMs(now, "2026-09-26"))
        // A UTC-minus evening: the device's date is still the 26th, but "now" is past its UTC end —
        // a note another client stamped at a real instant this evening is still inside.
        assertEquals(at("2026-09-27T03:00:00Z"), notesUntilMs(at("2026-09-27T03:00:00Z"), "2026-09-26"))
        // A custom range: the domain already ends at the end of its last date, so a note after the
        // chosen range never stretches it.
        assertEquals(
            at("2026-09-20T23:59:59.999Z"),
            notesUntilMs(at("2026-09-20T23:59:59.999Z"), "2026-09-20"),
        )
    }

    // --- the chart-header trend -------------------------------------------------------

    @Test
    fun the_chart_trend_waits_for_five_readings() {
        fun pts(n: Int) = (0 until n).map { i ->
            MeasurementOut(
                id = "p$i", member_id = "m", metric_type = "weight",
                measured_at = Instant.ofEpochMilli(now - (n - i) * day).toString(), value = 70.0 + i * 5,
            )
        }
        // Four readings used to print "↑ 13%" while the panel says patterns start at five.
        assertNull(trendInsight(pts(4)))
        assertNotNull(trendInsight(pts(5)))
    }

    @Test
    fun a_temperature_never_shows_a_percentage_trend() {
        fun pts(metric: String, unit: String) = (0 until 6).map { i ->
            MeasurementOut(
                id = "t$i", member_id = "m", metric_type = metric, unit = unit,
                measured_at = Instant.ofEpochMilli(now - (6 - i) * day).toString(), value = 36.0 + i,
            )
        }
        // The same rise is 8% in °C and 5% in °F.
        assertNull(trendInsight(pts("temperature", "°C")))
        assertNull(trendInsight(pts("temperature", "°F")))
        assertNull(trendInsight(pts("other", "°C"))) // the cycle page's waking temperature
        assertNotNull(trendInsight(pts("other", "ml")))
    }

    // --- the sparse panel's insight block ------------------------------------------

    private fun readings(metric: String, vararg values: Double, value2: Double? = null) =
        values.mapIndexed { i, v ->
            MeasurementOut(
                id = "$metric$i", member_id = "m", metric_type = metric,
                measured_at = Instant.ofEpochMilli(now - (values.size - i) * day).toString(),
                value = v, value2 = value2,
            )
        }

    private fun insightLabels(
        metric: String,
        series: List<MeasurementOut>,
        sparse: Boolean,
        low: Double? = null,
        high: Double? = null,
    ): List<String> =
        metricInsightTiles(metric, series, analyzeSeries(series, false)!!, null, low, high, sparse).map { it.first }

    @Test
    fun a_sparse_panel_withholds_percentage_of_readings_shares_from_its_insights() {
        // The rendered FewReadings panel led with "100% · Within range" for three readings — the
        // very claim the sparse tier removed the time-in-range bar to avoid.
        // The BP category of a mean needs five readings of each value (bpMeanSufficient),
        // so three readings show no Category tile; five of each bring it back.
        val bp = readings("blood_pressure", 118.0, 124.0, 121.0, value2 = 76.0)
        assertEquals(listOf("Average BP", "Below 130/80"), insightLabels("blood_pressure", bp, false))
        assertEquals(listOf("Average BP"), insightLabels("blood_pressure", bp, true))
        val bp5 = readings("blood_pressure", 118.0, 124.0, 121.0, 119.0, 122.0, value2 = 76.0)
        assertEquals(listOf("Average BP", "Category", "Below 130/80"), insightLabels("blood_pressure", bp5, false))
        val hr = readings("heart_rate", 58.0, 72.0, 110.0)
        // User-owned ranges: no fixed-band share ("In 60–100 bpm") for any heart rate.
        assertEquals(listOf("Resting (lowest)", "Peak"), insightLabels("heart_rate", hr, false))
        assertEquals(listOf("Resting (lowest)", "Peak"), insightLabels("heart_rate", hr, true))
        // Respiratory rate has no fixed "In 12–20 /min" tile; with no personal band it renders nothing.
        val rr = readings("respiratory_rate", 14.0, 16.0, 22.0)
        assertEquals(emptyList<String>(), insightLabels("respiratory_rate", rr, false))
        assertEquals(emptyList<String>(), insightLabels("respiratory_rate", rr, true))
        // ...and with the person's own band it is the generic share, dropped when sparse.
        assertEquals(listOf("Within range"), insightLabels("respiratory_rate", rr, false, 12.0, 20.0))
        assertEquals(emptyList<String>(), insightLabels("respiratory_rate", rr, true, 12.0, 20.0))
        // TTR is a Rosendaal interpolation between readings — across two to four of them, noise.
        val inr = readings("inr", 2.2, 2.8, 3.4)
        assertEquals(
            listOf("TTR (2–3)", "Interpolated over", "Latest INR"),
            insightLabels("inr", inr, false, 2.0, 3.0),
        )
        assertEquals(listOf("Latest INR"), insightLabels("inr", inr, true, 2.0, 3.0))
        val mood = readings("other", 3.0, 4.0, 4.0)
        assertEquals(listOf("Within range"), insightLabels("other", mood, false, 1.0, 5.0))
        assertEquals(emptyList<String>(), insightLabels("other", mood, true, 1.0, 5.0))
        // Counts, extremes and ratios stay: they are as true of three readings as of three hundred.
        val spo2 = readings("oxygen_saturation", 97.0, 93.0, 96.0)
        assertEquals(listOf("Lowest SpO₂"), insightLabels("oxygen_saturation", spo2, true))
        val temp = readings("temperature", 36.8, 38.4, 37.0)
        assertEquals(listOf("Highest"), insightLabels("temperature", temp, false))
        val weight = readings("weight", 80.0, 79.2, 78.9)
        assertEquals(insightLabels("weight", weight, false), insightLabels("weight", weight, true))
    }

    // --- the single-reading sparkline tile ---------------------------------------

    @Test(timeout = 10_000)
    fun a_tile_with_one_value_names_its_reading_in_the_users_date_format_and_zone() {
        val prevStyle = DateFormatPrefs.dateStyle
        val prevZone = DateFormatPrefs.timeZone
        try {
            // A SHORT date, as web renders it (formatDate(t, { month: "short", day: "numeric" })):
            // "Sep 26", never "2026-09-26" — the tile is 132 dp wide.
            DateFormatPrefs.dateStyle = "ymd"
            // 20:00 UTC is already the next morning in Auckland — the date must be the user's.
            DateFormatPrefs.timeZone = "Pacific/Auckland"
            assertEquals("1 reading · Sep 26", singleReadingTileLine(1, "2026-09-25T20:00:00Z", now))
            // Several readings folded into one value (a cumulative day total) aren't "1 reading".
            assertEquals("Latest · Sep 26", singleReadingTileLine(3, "2026-09-25T20:00:00Z", now))
            // The year is the user's too: New Year's Eve in UTC is already January in Auckland.
            val jan = Instant.parse("2026-01-10T00:00:00Z").toEpochMilli()
            assertEquals("1 reading · Jan 1", singleReadingTileLine(1, "2025-12-31T20:00:00Z", jan))

            assertEquals("2025 Aug 26", com.dossiermd.ui.fmtShortDay(Instant.parse("2025-08-25T12:00:00Z").toEpochMilli(), now))
            DateFormatPrefs.timeZone = "UTC"
            assertEquals("2025 Aug 25", com.dossiermd.ui.fmtShortDay(Instant.parse("2025-08-25T12:00:00Z").toEpochMilli(), now))
            DateFormatPrefs.dateStyle = "dmy"
            assertEquals("1 reading · 25 Aug", singleReadingTileLine(1, "2026-08-25T10:00:00Z", now))
            // A tile fed a 1Y/All window can hold a reading from years back — name its year.
            assertEquals("1 reading · 25 Aug 2025", singleReadingTileLine(1, "2025-08-25T10:00:00Z", now))
            DateFormatPrefs.dateStyle = "mdy"
            assertEquals("1 reading · Aug 25", singleReadingTileLine(1, "2026-08-25T10:00:00Z", now))
            assertEquals("1 reading · Aug 25, 2025", singleReadingTileLine(1, "2025-08-25T10:00:00Z", now))
        } finally {
            DateFormatPrefs.dateStyle = prevStyle
            DateFormatPrefs.timeZone = prevZone
        }
    }

    // --- the recent-readings list -----------------------------------------------------

    @Test
    fun a_recent_reading_names_its_time_in_the_users_zone_and_format() {
        val prevDate = DateFormatPrefs.dateStyle
        val prevTime = DateFormatPrefs.timeStyle
        val prevZone = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.dateStyle = "ymd"
            DateFormatPrefs.timeStyle = "h24"
            DateFormatPrefs.timeZone = "Europe/London"
            // Two same-day readings used to read "2026-09-25 · Manual" twice — the UTC date alone.
            val morning = MeasurementOut(
                id = "a", member_id = "m", metric_type = "weight", unit = "kg",
                measured_at = "2026-09-25T06:05:00Z", value = 82.4, source = "manual",
            )
            val evening = morning.copy(id = "b", measured_at = "2026-09-25T19:40:00Z")
            assertEquals("2026-09-25 07:05 · Manual", recentReadingLine(morning))
            assertEquals("2026-09-25 20:40 · Manual", recentReadingLine(evening))
            assertEquals("82.4 kg on 2026-09-25 20:40 will be removed.", deleteReadingPrompt(evening))
        } finally {
            DateFormatPrefs.dateStyle = prevDate
            DateFormatPrefs.timeStyle = prevTime
            DateFormatPrefs.timeZone = prevZone
        }
    }
}
