import XCTest
@testable import DossierMD

/// The iOS-only halves of the sparse-series rules. The shared contract lives in TwinLogicTests; these
/// pin the pure pieces the Measurements screen and the shared chart are built on. Port of android
/// SparseSeriesTest.kt — keep the cases in lockstep.
final class SparseSeriesTests: XCTestCase {
    private let day: Int64 = 86_400_000
    private let now: Int64 = 1_790_424_000_000 // 2026-09-26T12:00:00Z

    private func window(
        _ first: Int64,
        _ last: Int64,
        _ count: Int,
        _ preset: String,
        _ domain: ChartDomain?,
        zoom: (Int64, Int64)? = nil
    ) -> (Int64, Int64) {
        let w = chartWindow(first, last, count, TimeRangeSel(preset: preset), zoom, domain)
        return (w.winMin, w.winMax)
    }

    // --- the all-time probe's exact total ------------------------------------------

    func testTheProbeTotalIsExactOnlyForAShortLiveAnswer() {
        XCTAssertEqual(50, seriesProbeLimit) // web's recent query asks for the same 50
        XCTAssertEqual(1, seriesProbeTotal(returned: 1, seriesCount: 1, live: true))
        XCTAssertEqual(49, seriesProbeTotal(returned: 49, seriesCount: 49, live: true))
        // A full page means there may be more — "3 readings so far" would be a guess.
        XCTAssertNil(seriesProbeTotal(returned: seriesProbeLimit, seriesCount: 3, live: true))
        // Offline, the vault ignores `limit` and holds only 90 days: never a total.
        XCTAssertNil(seriesProbeTotal(returned: 1, seriesCount: 1, live: false))
    }

    // --- the empty-window line -----------------------------------------------

    func testTheEmptyWindowLineShowsOnlyWhenTheNewestReadingPredatesTheWindow() {
        let today = "2026-09-26" // 30D starts 2026-08-27
        let d30 = TimeRangeSel(preset: "30d")
        XCTAssertTrue(newestPredatesWindow(measuredMillis("2026-08-25T10:00:00Z"), d30, today: today))
        XCTAssertFalse(newestPredatesWindow(measuredMillis("2026-08-27T00:00:00Z"), d30, today: today))
        XCTAssertFalse(newestPredatesWindow(measuredMillis("2026-09-01T10:00:00Z"), d30, today: today))
        XCTAssertFalse(newestPredatesWindow(nil, d30, today: today))
        // "All" has no start: nothing predates it.
        XCTAssertFalse(
            newestPredatesWindow(measuredMillis("2000-01-01T10:00:00Z"), TimeRangeSel(preset: "all"), today: today)
        )
        // A custom range that STARTS after the newest reading is provably empty…
        let spring = TimeRangeSel(preset: "custom", start: "2026-03-01", end: "2026-04-01")
        XCTAssertTrue(newestPredatesWindow(measuredMillis("2026-02-15T10:00:00Z"), spring, today: today))
        // …but one that ENDS before it is not: older readings may sit inside it, hidden only by
        // the ≤366-day fetch clamp. The regression: this said "No Mood readings in this date range".
        let winter = TimeRangeSel(preset: "custom", start: "2026-01-01", end: "2026-02-01")
        XCTAssertFalse(newestPredatesWindow(measuredMillis("2026-08-25T10:00:00Z"), winter, today: today))
    }

    // --- the chart's visible window ---------------------------------------

    func testAChartWithoutADomainKeepsItsDataAnchoredWindow() {
        let t = now - 32 * day
        // One reading: the old window collapsed onto it (the callers that pass no domain —
        // Sleep, Labs, Nutrition, … — must stay byte-identical).
        XCTAssertTrue(window(t, t, 1, "90d", nil) == (t, t))
        // A preset window is anchored on the latest reading and clamped to the first.
        XCTAssertTrue(window(now - 5 * day, now, 3, "90d", nil) == (now - 5 * day, now))
        XCTAssertTrue(window(now - 40 * day, now, 30, "14d", nil) == (now - 14 * day, now))
        // Its axis names exactly the window it draws.
        let w = chartWindow(now - 5 * day, now, 3, TimeRangeSel(preset: "90d"), nil, nil)
        XCTAssertEqual(w.winMin, w.labelMin)
        XCTAssertEqual(w.winMax, w.labelMax)
    }

    func testASparseSeriesSpansTheWindowTheCallerFetched() {
        // The regression: one mood reading 32 days old in a 90-day window drew "Add another
        // reading to see a trend." It must sit at its date, inside the fetched window.
        let start = now - 90 * day
        let t = now - 32 * day
        let w = chartWindow(t, t, 1, TimeRangeSel(preset: "90d"), nil, ChartDomain(startMs: start, endMs: now))
        let pad = 90 * day * 3 / 100
        XCTAssertEqual(start - pad, w.winMin)
        XCTAssertEqual(now + pad, w.winMax)
        // The axis and caption name the fetched window itself, not its padding.
        XCTAssertEqual(start, w.labelMin)
        XCTAssertEqual(now, w.labelMax)
        // Neither edge: the reading sits 58/90 of the way along.
        XCTAssertTrue(t - w.winMin > 0 && w.winMax - t > 0)
        XCTAssertEqual(58.0 / 90.0, Double(t - w.labelMin) / Double(w.labelMax - w.labelMin), accuracy: 1e-9)
    }

    func testAnAllTimeDomainStartsAtTheFirstReading() {
        let first = now - 400 * day
        let pad = 400 * day * 3 / 100
        XCTAssertTrue(
            window(first, now - 10 * day, 3, "all", ChartDomain(startMs: nil, endMs: now))
                == (first - pad, now + pad)
        )
    }

    func testAReadingJustBeforeTheDomainStartIsNeverCut() {
        // the window is [min(startMs ?? first, first), max(endMs, last)]. A fetch
        // floor is a calendar DATE, so a reading can precede a precise startMs; it used to start
        // at startMs, and a reading further out than the 3 % pad was filtered off the chart.
        // (Web's own vector — 3 h before a 30-day start — sits inside its 21.6 h pad.)
        let hour: Int64 = 3_600_000
        let start = now - 7 * day
        let first = start - 10 * hour
        let w = chartWindow(first, first, 1, TimeRangeSel(preset: "7d"), nil, ChartDomain(startMs: start, endMs: now))
        XCTAssertEqual(first, w.labelMin)
        XCTAssertTrue(w.winMin < first && first <= w.winMax)
        // Two readings, the first 12 h before a 14-day start: both stay, and the axis names the
        // widened window.
        let start14 = now - 14 * day
        let early = start14 - 12 * hour
        let w14 = chartWindow(
            early, start14 + day, 2, TimeRangeSel(preset: "14d"), nil, ChartDomain(startMs: start14, endMs: now)
        )
        XCTAssertEqual(early, w14.labelMin)
        XCTAssertTrue(w14.winMin < early)
    }

    func testAZeroWidthSparseWindowWidensToADay() {
        let pad = day * 3 / 100
        XCTAssertTrue(
            window(now, now, 1, "all", ChartDomain(startMs: nil, endMs: now))
                == (now - day / 2 - pad, now + day / 2 + pad)
        )
    }

    func testAReadingStampedPastTheFetchEndStillShows() {
        // A clock-skewed reading after the fetch's "now" stretches the window rather than vanish.
        let start = now - 30 * day
        let hi = window(now - day, now + day, 2, "30d", ChartDomain(startMs: start, endMs: now)).1
        XCTAssertTrue(hi > now + day)
    }

    func testZoomAndDensityStillWinOverTheDomain() {
        let domain = ChartDomain(startMs: now - 90 * day, endMs: now)
        let zoom = (now - 10 * day, now - 5 * day)
        XCTAssertTrue(window(now - 20 * day, now, 2, "90d", domain, zoom: zoom) == zoom)
        // Five readings are no longer sparse: the chart fits the data as before.
        XCTAssertTrue(window(now - 20 * day, now, 5, "90d", domain) == (now - 20 * day, now))
    }

    func testASparseChartMarksEveryReading() {
        // with one to four readings the markers ARE the data — a bare line through
        // three readings with only the newest marked reads as a trajectory.
        let domain = ChartDomain(startMs: now - 90 * day, endMs: now)
        XCTAssertTrue(markEveryReading(false, appliesSparseDomain(1, domain)))
        XCTAssertTrue(markEveryReading(false, appliesSparseDomain(4, domain)))
        // A dense chart, or one whose caller passed no domain, keeps the latest-only marker.
        XCTAssertFalse(markEveryReading(false, appliesSparseDomain(5, domain)))
        XCTAssertFalse(markEveryReading(false, appliesSparseDomain(3, nil)))
        XCTAssertFalse(appliesSparseDomain(0, domain))
        // A discrete series (an instrument's sittings) marks every reading whatever its size.
        XCTAssertTrue(markEveryReading(true, appliesSparseDomain(30, nil)))
    }

    // --- a chart note dated after the newest reading --------------------------------

    func testANoteAfterTheNewestReadingStretchesTheWindowToIt() {
        // Readings end five days ago; a note made now used to fall outside the data-anchored
        // window and was never drawn.
        let w = chartWindow(now - 10 * day, now - 5 * day, 6, TimeRangeSel(preset: "14d"), nil, nil, now)
        XCTAssertTrue((w.winMin, w.winMax) == (now - 10 * day, now))
        XCTAssertEqual(now, w.labelMax)
        let all = chartWindow(now - 10 * day, now - 5 * day, 6, TimeRangeSel(preset: "all"), nil, nil, now)
        XCTAssertTrue((all.winMin, all.winMax) == (now - 10 * day, now))
    }

    func testNoNoteLeavesEveryWindowUnchanged() {
        func same(_ count: Int, _ sel: TimeRangeSel, _ zoom: (Int64, Int64)?, _ domain: ChartDomain?) {
            XCTAssertEqual(
                chartWindow(now - 10 * day, now - 5 * day, count, sel, zoom, domain),
                chartWindow(now - 10 * day, now - 5 * day, count, sel, zoom, domain, nil)
            )
        }
        same(6, TimeRangeSel(preset: "14d"), (now - 8 * day, now - 6 * day), nil) // zoom
        same(2, TimeRangeSel(preset: "90d"), nil, ChartDomain(startMs: now - 30 * day, endMs: now)) // sparse
        same(6, TimeRangeSel(preset: "custom", start: "2026-09-10", end: "2026-09-20"), nil, nil) // custom
        same(6, TimeRangeSel(preset: "14d"), nil, nil)
        same(6, TimeRangeSel(preset: "all"), nil, nil)
    }

    func testANoteBeforeTheNewestReadingChangesNothing() {
        let w = chartWindow(now - 10 * day, now - 5 * day, 6, TimeRangeSel(preset: "14d"), nil, nil, now - 7 * day)
        XCTAssertTrue((w.winMin, w.winMax) == (now - 10 * day, now - 5 * day))
    }

    func testZoomWinsOverANote() {
        let zoom = (now - 9 * day, now - 7 * day)
        let w = chartWindow(now - 10 * day, now - 5 * day, 6, TimeRangeSel(preset: "14d"), zoom, nil, now)
        XCTAssertTrue((w.winMin, w.winMax) == zoom)
    }

    func testASparseWindowReachesANotePastItsFetchEnd() {
        // A web-created note stamped at a real instant can sit hours past the fetch's "now".
        let note = now + 2 * 3_600_000
        let start = now - 30 * day
        let w = chartWindow(
            now - 3 * day, now - 3 * day, 1, TimeRangeSel(preset: "30d"), nil,
            ChartDomain(startMs: start, endMs: now), note
        )
        XCTAssertTrue((w.labelMin, w.labelMax) == (start, note))
        let pad = (note - start) * 3 / 100
        XCTAssertTrue((w.winMin, w.winMax) == (start - pad, note + pad))
    }

    func testLatestNoteWithinIgnoresNotesAfterUntilAndOptsOutOnNil() {
        XCTAssertEqual(now, latestNoteWithin([now - 2 * day, now, now + 3 * day], now + 3_600_000))
        // A note exactly at the bound is inside it.
        XCTAssertEqual(now, latestNoteWithin([now], now))
        // A caller that passes no bound opts out.
        XCTAssertNil(latestNoteWithin([now - 2 * day, now], nil))
        XCTAssertNil(latestNoteWithin([], now))
        // A future-dated note never stretches the axis.
        XCTAssertNil(latestNoteWithin([now + 3 * day], now))
    }

    // --- the paired (BP) chart + truthful count -----------------------------------

    func testASampledRawPayloadReportsTheTrueReadingCount() {
        // Web's own vector: a 14-day CGM window of 3948 readings, min/max-decimated to the fetch's
        // max_points of 1000.
        XCTAssertEqual(3948, sampledReadingCount(1000, 3948, .raw, false))
        // The phrase names what the window SHOWS: web's "(showing N)" is the
        // visible point count, the sample test is against the payload.
        XCTAssertEqual("3948 readings (showing 950)", readingCountPhrase(950, 3948))
        XCTAssertEqual("3948 readings (showing 1000)", readingCountPhrase(1000, 3948))
        // An undecimated payload is its own count.
        XCTAssertNil(sampledReadingCount(2, 2, .raw, false))
        XCTAssertEqual("2 readings", readingCountPhrase(2, nil))
        XCTAssertEqual("1 reading", readingCountPhrase(1, nil))
        // A count below the payload (a legacy other:hrv fold, a stale summary) is never a sample.
        XCTAssertNil(sampledReadingCount(1000, 900, .raw, false))
        // An unknown count (offline, the coverage fallback, every caller but the Measurements screen).
        XCTAssertNil(sampledReadingCount(1000, nil, .raw, false))
        // Buckets are aggregates, not a sample; a cumulative chart's points are day totals.
        XCTAssertNil(sampledReadingCount(82, 3948, .day, false))
        XCTAssertNil(sampledReadingCount(14, 3000, .raw, true))
    }

    func testTheChartDescriptionNamesTheTrueCountAndBothSeries() {
        // The paired phrase follows the count.
        XCTAssertEqual(
            "Measurement chart, 3948 readings (showing 950), systolic and diastolic, latest 120/80 mmHg",
            chartDescription(.raw, false, 950, 3948, true, 60, 135, "120/80 mmHg")
        )
        XCTAssertEqual(
            "Measurement chart, 3 readings, latest 82 kg",
            chartDescription(.raw, false, 3, nil, false, 80, 82, "82 kg")
        )
        XCTAssertEqual(
            "Measurement chart, 1 reading",
            chartDescription(.raw, false, 1, nil, false, 80, 80, nil)
        )
        // A bucketed chart names its grain and states the true data range.
        XCTAssertEqual(
            "Measurement chart, 82 days, systolic and diastolic — daily mean, shaded daily range, range 60–135",
            chartDescription(.day, false, 82, nil, true, 60, 135, nil)
        )
        XCTAssertEqual(
            "Measurement chart, 1 hour — hourly mean, shaded hourly range, range 5.2–6.8",
            chartDescription(.hour, false, 1, nil, false, 5.2, 6.8, nil)
        )
        XCTAssertEqual(
            "Measurement chart, 14 days — daily total, range 0–12000",
            chartDescription(.day, true, 14, nil, false, 0, 12000, nil)
        )
    }

    func testASingleBloodPressureReadingIsTwoPointsOnTheScale() {
        // Before U3 the extent collapsed to 120–120 and the diastolic dot fell off the plot.
        XCTAssertTrue(chartValueExtent([120], [80], []) == (80, 120))
        // Both bands stay on the scale.
        XCTAssertTrue(chartValueExtent([120], [80], [90, 120, 60, 80]) == (60, 120))
        // An unpaired series is unchanged.
        XCTAssertTrue(chartValueExtent([5, 7], [], []) == (5, 7))
        XCTAssertTrue(chartValueExtent([5], [nil], [4]) == (4, 5))
        // One reading in a 90-day window marks every reading — so both of its dots draw.
        XCTAssertTrue(markEveryReading(false, appliesSparseDomain(1, ChartDomain(startMs: now - 90 * day, endMs: now))))
    }

    func testTheStatedRangeIsTheDataNeverABandOrBaseline() {
        // The caption read "range 60–135 mmHg" for readings 125–135/82–88 — 60 was the
        // diastolic band's floor, stated as if it were one of the patient's readings.
        XCTAssertEqual(
            ChartExtents(scaleLo: 60, scaleHi: 135, dataLo: 82, dataHi: 135),
            chartExtents([125, 130, 128, 135, 132], [82, 85, 84, 88, 86], [], [90, 120, 60, 80])
        )
        // A heart rate of 62–75 bpm is not "range 60–100", and a target is not a reading either.
        XCTAssertEqual(
            ChartExtents(scaleLo: 60, scaleHi: 100, dataLo: 62, dataHi: 75),
            chartExtents([62, 75], [], [], [60, 100, 70])
        )
        // A day-total bar chart reads from zero; its stated range doesn't start there.
        XCTAssertEqual(
            ChartExtents(scaleLo: 0, scaleHi: 8000, dataLo: 5000, dataHi: 8000),
            chartExtents([5000, 8000], [], [], [0])
        )
        // A bucketed chart states its readings' true extremes — the buckets' min/max ARE data.
        XCTAssertEqual(
            ChartExtents(scaleLo: 70, scaleHi: 180, dataLo: 90, dataHi: 130),
            chartExtents([100, 110], [], [90, 104, 98, 130], [70, 180])
        )
        // (Android also pins a caller's fixed yDomain; the iOS chart has none.)
    }

    // --- each lab result with its own range -----------------------------

    private func result(_ id: String, _ at: String, _ value: Double) -> MeasurementOut {
        MeasurementOut(id: id, member_id: "m", metric_type: "potassium", unit: "mmol/L", measured_at: at, value: value)
    }

    func testEachReadingKeepsItsOwnRangeKeyedByItsId() {
        let points = [result("r1", "2026-01-01T00:00:00", 4.2), result("r2", "2026-01-01T00:00:00", 5.4), result("r3", "2026-02-01T00:00:00", 4.6)]
        let ranges = [
            "r1": LabPointRange(low: 3.5, high: 5.1, suggested: false),
            "r2": LabPointRange(low: nil, high: 40, suggested: false),
            "r3": LabPointRange(low: nil, high: nil, suggested: true),
        ]
        // Two results on one date stay apart by id; a result without a bound draws nothing.
        let jan1 = measuredMillis("2026-01-01T00:00:00")
        XCTAssertEqual(
            chartPointRanges(points, ranges, cumulative: false),
            [ChartPointRange(id: "r1", t: jan1, low: 3.5, high: 5.1), ChartPointRange(id: "r2", t: jan1, low: nil, high: 40)]
        )
        // A day total is not a result: a cumulative chart draws no whiskers.
        XCTAssertTrue(chartPointRanges(points, ranges, cumulative: true).isEmpty)
        XCTAssertTrue(chartPointRanges(points, [:], cumulative: false).isEmpty)
    }

    func testAReadingsOwnRangeJoinsTheScaleNeverTheStatedRange() {
        let ranged = [ChartPointRange(id: "r1", t: 0, low: 3.5, high: 5.1), ChartPointRange(id: "r2", t: 1, low: nil, high: 40)]
        let guides = chartGuides(nil, nil, ranged, nil, zeroBaseline: false)
        XCTAssertEqual(guides, [3.5, 5.1, 40])
        // A bound of 40 over readings of 4–5 is inside the plot, but the caption still says 4.2–5.4.
        XCTAssertEqual(ChartExtents(scaleLo: 3.5, scaleHi: 40, dataLo: 4.2, dataHi: 5.4), chartExtents([4.2, 5.4], [], [], guides))
        // A non-finite bound never stretches the axis.
        XCTAssertEqual(chartGuides(nil, nil, [ChartPointRange(id: "r", t: 0, low: 3.5, high: .infinity)], nil, zeroBaseline: false), [3.5])
        // The existing guides are unchanged: both bands, the target and a bar chart's zero.
        XCTAssertEqual(chartGuides((90, 120), (60, 80), [], 100, zeroBaseline: true), [90, 120, 60, 80, 100, 0])
    }

    func testAChartWithPerReadingRangesMarksEveryReadingAndSaysSo() {
        let ranged = [ChartPointRange(id: "r1", t: 0, low: 3.5, high: 5.1)]
        XCTAssertTrue(markEveryReading(false, false, true))
        XCTAssertFalse(markEveryReading(false, false, false))
        XCTAssertEqual(withPointRangesSpoken("Measurement chart, 2 readings.", ranged), "Measurement chart, 2 readings. \(PER_POINT_RANGES_SPOKEN)")
        XCTAssertEqual(withPointRangesSpoken("Measurement chart, 2 readings.", []), "Measurement chart, 2 readings.")
    }

    // --- the Measurements screen's truthful count + note bound --------------

    func testTheSummaryCountIsTheActiveSeriesRow() {
        let custom = [
            SeriesSummaryOut(metric_type: "other", custom_metric: "mood", n: 12),
            SeriesSummaryOut(metric_type: "other", custom_metric: "energy", n: 40),
        ]
        XCTAssertEqual(40, summaryCountFor(custom, "other", "energy"))
        XCTAssertEqual(
            3948,
            summaryCountFor([SeriesSummaryOut(metric_type: "blood_glucose", custom_metric: nil, n: 3948)], "blood_glucose", nil)
        )
        // A window holding none of the series has no row: no count (never 0), so the chart keeps its own.
        XCTAssertNil(summaryCountFor([], "weight", nil))
        XCTAssertNil(summaryCountFor([SeriesSummaryOut(metric_type: "heart_rate", custom_metric: nil, n: 9)], "weight", nil))
        XCTAssertNil(summaryCountFor(custom, "other", "sleep quality"))
    }

    func testOnlyACurrentRawUnpromotedCountReachesTheChart() {
        XCTAssertEqual(3948, chartReadingCount(3948, current: true, grain: .raw, promoted: false, cumulative: false))
        // The load keeps the previous window's answer until the new one lands — never compare it.
        XCTAssertNil(chartReadingCount(3948, current: false, grain: .raw, promoted: false, cumulative: false))
        // A bucket is not a reading; a promoted window is every reading (never decimated); a
        // cumulative chart's points are day totals.
        XCTAssertNil(chartReadingCount(3948, current: true, grain: .hour, promoted: false, cumulative: false))
        XCTAssertNil(chartReadingCount(300, current: true, grain: .raw, promoted: true, cumulative: false))
        XCTAssertNil(chartReadingCount(3000, current: true, grain: .raw, promoted: false, cumulative: true))
        // Offline or failed: no count, so the chart says what its payload holds.
        XCTAssertNil(chartReadingCount(nil, current: true, grain: .raw, promoted: false, cumulative: false))
    }

    func testChartNotesReachTheEndOfTheFetchedWindow() {
        let hour: Int64 = 3_600_000
        // A preset at noon: a note dated today is stamped T12:00:00Z, so the bound is the UTC end
        // of the window's last date (2026-09-26T23:59:59.999Z), not "now".
        XCTAssertEqual(now + 12 * hour - 1, notesUntilMs(now, "2026-09-26"))
        // A UTC-minus evening: the device's date is still the 26th, but "now" (2026-09-27T03:00Z) is
        // past its UTC end — a note another client stamped at a real instant this evening is inside.
        XCTAssertEqual(now + 15 * hour, notesUntilMs(now + 15 * hour, "2026-09-26"))
        // A custom range: the domain already ends at the end of its last date (2026-09-20T23:59:59.999Z),
        // so a note after the chosen range never stretches it.
        let customEnd = now - 6 * day + 12 * hour - 1
        XCTAssertEqual(customEnd, notesUntilMs(customEnd, "2026-09-20"))
    }

    // --- the chart-header trend -------------------------------------------------------

    func testTheChartTrendWaitsForFiveReadings() {
        func pts(_ n: Int) -> [MeasurementOut] {
            (0..<n).map { i in
                MeasurementOut(
                    id: "p\(i)", member_id: "m", metric_type: "weight",
                    measured_at: ISO8601DateFormatter().string(
                        from: Date(timeIntervalSince1970: Double(now - Int64(n - i) * day) / 1000.0)
                    ),
                    value: 70.0 + Double(i) * 5, source: "manual"
                )
            }
        }
        // Four readings used to print "↑ 13%" while the panel says patterns start at five.
        XCTAssertNil(trendInsight(pts(4)))
        XCTAssertNotNil(trendInsight(pts(5)))
    }

    func testATemperatureNeverShowsAPercentageTrend() {
        func pts(_ metric: String, _ unit: String) -> [MeasurementOut] {
            (0..<6).map { i in
                MeasurementOut(
                    id: "t\(i)", member_id: "m", metric_type: metric, unit: unit,
                    measured_at: ISO8601DateFormatter().string(
                        from: Date(timeIntervalSince1970: Double(now - Int64(6 - i) * day) / 1000.0)
                    ),
                    value: 36.0 + Double(i), source: "manual"
                )
            }
        }
        // The same rise is 8% in °C and 5% in °F.
        XCTAssertNil(trendInsight(pts("temperature", "°C")))
        XCTAssertNil(trendInsight(pts("temperature", "°F")))
        XCTAssertNil(trendInsight(pts("other", "°C"))) // the cycle page's waking temperature
        XCTAssertNotNil(trendInsight(pts("other", "ml")))
    }

    // --- the sparse panel's insight block ------------------------------------------

    private func readings(_ metric: String, _ values: [Double], value2: Double? = nil) -> [MeasurementOut] {
        values.enumerated().map { i, v in
            MeasurementOut(
                id: "\(metric)\(i)", member_id: "m", metric_type: metric,
                measured_at: ISO8601DateFormatter().string(
                    from: Date(timeIntervalSince1970: Double(now - Int64(values.count - i) * day) / 1000.0)
                ),
                value: v, value2: value2, source: "manual"
            )
        }
    }

    private func insightLabels(
        _ metric: String,
        _ series: [MeasurementOut],
        _ sparse: Bool,
        _ low: Double? = nil,
        _ high: Double? = nil
    ) -> [String] {
        metricInsightTiles(metric, series, analyzeSeries(series, false)!, nil, low, high, sparse).map { $0.0 }
    }

    func testASparsePanelWithholdsPercentageOfReadingsSharesFromItsInsights() {
        // The rendered FewReadings panel led with "100% · Within range" for three readings — the
        // very claim the sparse tier removed the time-in-range bar to avoid.
        // The BP category of a mean needs five readings of each value (bpMeanSufficient),
        // so three readings show no Category tile; five of each bring it back.
        let bp = readings("blood_pressure", [118, 124, 121], value2: 76)
        XCTAssertEqual(["Average BP", "Below 130/80"], insightLabels("blood_pressure", bp, false))
        XCTAssertEqual(["Average BP"], insightLabels("blood_pressure", bp, true))
        let bp5 = readings("blood_pressure", [118, 124, 121, 119, 122], value2: 76)
        XCTAssertEqual(["Average BP", "Category", "Below 130/80"], insightLabels("blood_pressure", bp5, false))
        let hr = readings("heart_rate", [58, 72, 110])
        // No fixed-band share ("In 60–100 bpm"): a reading is judged only against the person's own range.
        XCTAssertEqual(["Resting (lowest)", "Peak"], insightLabels("heart_rate", hr, false))
        XCTAssertEqual(["Resting (lowest)", "Peak"], insightLabels("heart_rate", hr, true))
        // A block left with nothing renders nothing (no "In 12–20 /min" share any more).
        let rr = readings("respiratory_rate", [14, 16, 22])
        XCTAssertEqual([String](), insightLabels("respiratory_rate", rr, false))
        XCTAssertEqual([String](), insightLabels("respiratory_rate", rr, true))
        // TTR is a Rosendaal interpolation between readings — across two to four of them, noise.
        let inr = readings("inr", [2.2, 2.8, 3.4])
        XCTAssertEqual(
            ["TTR (2–3)", "Interpolated over", "Latest INR"],
            insightLabels("inr", inr, false, 2.0, 3.0)
        )
        XCTAssertEqual(["Latest INR"], insightLabels("inr", inr, true, 2.0, 3.0))
        let mood = readings("other", [3, 4, 4])
        XCTAssertEqual(["Within range"], insightLabels("other", mood, false, 1.0, 5.0))
        XCTAssertEqual([String](), insightLabels("other", mood, true, 1.0, 5.0))
        // Counts, extremes and ratios stay: they are as true of three readings as of three hundred.
        let spo2 = readings("oxygen_saturation", [97, 93, 96])
        XCTAssertEqual(["Lowest SpO₂"], insightLabels("oxygen_saturation", spo2, true))
        // Nor a fixed "Feverish readings" count: a temperature keeps only its extreme.
        let temp = readings("temperature", [36.6, 38.2, 37.0])
        XCTAssertEqual(["Highest"], insightLabels("temperature", temp, false))
        let weight = readings("weight", [80, 79.2, 78.9])
        XCTAssertEqual(insightLabels("weight", weight, false), insightLabels("weight", weight, true))
    }

    // --- the single-reading sparkline tile ---------------------------------------

    func testATileWithOneValueNamesItsReadingInTheUsersDateFormatAndZone() {
        let prevStyle = DateFormatPrefs.dateStyle
        let prevZone = DateFormatPrefs.timeZone
        defer {
            DateFormatPrefs.dateStyle = prevStyle
            DateFormatPrefs.timeZone = prevZone
        }
        // A SHORT date, as web renders it (formatDate(t, { month: "short", day: "numeric" })):
        // "Sep 26", never "2026-09-26" — the tile is 132 pt wide.
        DateFormatPrefs.dateStyle = "ymd"
        // 20:00 UTC is already the next morning in Auckland — the date must be the user's.
        DateFormatPrefs.timeZone = "Pacific/Auckland"
        XCTAssertEqual("1 reading · Sep 26", singleReadingTileLine(1, "2026-09-25T20:00:00Z", nowMs: now))
        // Several readings folded into one value (a cumulative day total) aren't "1 reading".
        XCTAssertEqual("Latest · Sep 26", singleReadingTileLine(3, "2026-09-25T20:00:00Z", nowMs: now))
        // The year is the user's too: New Year's Eve in UTC is already January in Auckland.
        let jan = measuredMillis("2026-01-10T00:00:00Z")
        XCTAssertEqual("1 reading · Jan 1", singleReadingTileLine(1, "2025-12-31T20:00:00Z", nowMs: jan))

        XCTAssertEqual("2025 Aug 26", fmtShortDay(measuredMillis("2025-08-25T12:00:00Z"), nowMs: now))
        DateFormatPrefs.timeZone = "UTC"
        XCTAssertEqual("2025 Aug 25", fmtShortDay(measuredMillis("2025-08-25T12:00:00Z"), nowMs: now))
        DateFormatPrefs.dateStyle = "dmy"
        XCTAssertEqual("1 reading · 25 Aug", singleReadingTileLine(1, "2026-08-25T10:00:00Z", nowMs: now))
        // A tile fed a 1Y/All window can hold a reading from years back — name its year.
        XCTAssertEqual("1 reading · 25 Aug 2025", singleReadingTileLine(1, "2025-08-25T10:00:00Z", nowMs: now))
        DateFormatPrefs.dateStyle = "mdy"
        XCTAssertEqual("1 reading · Aug 25", singleReadingTileLine(1, "2026-08-25T10:00:00Z", nowMs: now))
        XCTAssertEqual("1 reading · Aug 25, 2025", singleReadingTileLine(1, "2025-08-25T10:00:00Z", nowMs: now))
    }

    // --- the recent-readings list -----------------------------------------------------

    func testTheRecentReadingsLabelCountsTheRowsItShows() {
        // "Show recent readings (50)" over 12 rows promised rows the list didn't hold; the rest
        // are one tap away in the Data table.
        XCTAssertEqual(12, recentRowsShown)
        XCTAssertEqual("Show recent readings (12)", recentReadingsLabel(false, 50))
        XCTAssertEqual("Hide recent readings (12)", recentReadingsLabel(true, 13))
        XCTAssertEqual("Show recent readings (5)", recentReadingsLabel(false, 5))
    }

    func testARecentReadingNamesItsTimeInTheUsersZoneAndFormat() {
        let prevDate = DateFormatPrefs.dateStyle
        let prevTime = DateFormatPrefs.timeStyle
        let prevZone = DateFormatPrefs.timeZone
        defer {
            DateFormatPrefs.dateStyle = prevDate
            DateFormatPrefs.timeStyle = prevTime
            DateFormatPrefs.timeZone = prevZone
        }
        DateFormatPrefs.dateStyle = "ymd"
        DateFormatPrefs.timeStyle = "h24"
        DateFormatPrefs.timeZone = "Europe/London"
        // Two same-day readings used to read "2026-09-25 · Manual" twice — the UTC date alone.
        let morning = MeasurementOut(
            id: "a", member_id: "m", metric_type: "weight", unit: "kg",
            measured_at: "2026-09-25T06:05:00Z", value: 82.4, source: "manual"
        )
        var evening = morning
        evening.id = "b"
        evening.measured_at = "2026-09-25T19:40:00Z"
        XCTAssertEqual("2026-09-25 07:05 · Manual", recentReadingLine(morning))
        XCTAssertEqual("2026-09-25 20:40 · Manual", recentReadingLine(evening))
        XCTAssertEqual("82.4 kg on 2026-09-25 20:40 will be removed.", deleteReadingPrompt(evening))
    }
}
