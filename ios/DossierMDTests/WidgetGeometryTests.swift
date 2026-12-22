import XCTest
@testable import DossierMD

// Twin of android `app/src/test/.../WidgetGeometryTest.kt`. The numbers asserted here are the
// SAME numbers that file asserts — if one client's chart maths drifts, one of the two suites goes
// red rather than the two platforms quietly drawing different pictures of the same reading.
//
// Widget *rendering* is device-only on both platforms; this is the part that can be checked.
final class WidgetGeometryTests: XCTestCase {

    // MARK: - Rings

    func testRingFractionClampsAndHandlesAbsentTargets() {
        XCTAssertEqual(ringFraction(1000, 2000), 0.5, accuracy: 1e-6)
        // Overshoot draws a FULL ring, never one and a bit — a 130 %-of-goal day must not wrap.
        XCTAssertEqual(ringFraction(2600, 2000), 1, accuracy: 1e-6)
        // No goal, no reading, or a nonsense zero target: an empty ring, not a NaN.
        XCTAssertEqual(ringFraction(nil, 2000), 0, accuracy: 1e-6)
        XCTAssertEqual(ringFraction(500, nil), 0, accuracy: 1e-6)
        XCTAssertEqual(ringFraction(500, 0), 0, accuracy: 1e-6)
        XCTAssertEqual(ringFraction(-10, 2000), 0, accuracy: 1e-6)
    }

    func testSweepsCoverTheirArcs() {
        XCTAssertEqual(ringSweepDegrees(0), 0, accuracy: 1e-6)
        XCTAssertEqual(ringSweepDegrees(1), 360, accuracy: 1e-6)
        XCTAssertEqual(ringSweepDegrees(0.5), 180, accuracy: 1e-6)
    }

    func testGoalRingSegmentsTileAFullTurn() {
        let segs = goalRingSegments(count: 4, gapDegrees: 10)
        XCTAssertEqual(segs.count, 4)
        XCTAssertEqual(segs[0].start, -90, accuracy: 1e-6)
        XCTAssertEqual(segs[0].sweep, 80, accuracy: 1e-6)
        XCTAssertEqual(segs[1].start, 0, accuracy: 1e-6)
        XCTAssertTrue(goalRingSegments(count: 0).isEmpty)
    }

    func testLitSegmentsRoundToTheEnds() {
        XCTAssertEqual(litSegments(0, 14), 0)
        XCTAssertEqual(litSegments(1, 14), 14)
        XCTAssertEqual(litSegments(0.5, 14), 7)
        // Clamped, so an overshoot lights every segment rather than indexing past the end.
        XCTAssertEqual(litSegments(1.9, 14), 14)
    }


    // MARK: - Sparkline span

    func testSpanAlwaysContainsTheReferenceBand() {
        // Every reading sits well ABOVE the normal range. If the span ignored the band the chart
        // would look like an ordinary week — the whole point of drawing the band is that it shows.
        let span = sparkSpan([160, 158, 162, 165], bandLow: 110, bandHigh: 130)
        XCTAssertLessThanOrEqual(span.min, 110)
        XCTAssertGreaterThanOrEqual(span.max, 165)
    }

    func testAFlatSeriesStillDraws() {
        XCTAssertGreaterThan(sparkSpan([72, 72, 72]).range, 0)
    }

    func testAnEmptySeriesYieldsAUsableSpan() {
        XCTAssertGreaterThan(sparkSpan([]).range, 0)
    }

    // MARK: - Sparkline points

    func testPointsRunLeftToRightAndInvertTheYAxis() {
        let span = Span(min: 0, max: 100)
        let pts = sparkPoints([0, 50, 100], w: 100, h: 50, pad: 0, span: span)
        XCTAssertEqual(pts.count, 3)
        XCTAssertEqual(pts.first!.x, 0, accuracy: 1e-3)
        XCTAssertEqual(pts.last!.x, 100, accuracy: 1e-3)
        // Screen y grows downward, so the LOWEST value sits at the BOTTOM.
        XCTAssertEqual(pts.first!.y, 50, accuracy: 1e-3)
        XCTAssertEqual(pts.last!.y, 0, accuracy: 1e-3)
        XCTAssertEqual(pts[1].y, 25, accuracy: 1e-3)
    }

    func testASingleReadingIsCentred() {
        let pts = sparkPoints([42], w: 100, h: 40, pad: 0, span: Span(min: 0, max: 100))
        XCTAssertEqual(pts.count, 1)
        XCTAssertEqual(pts[0].x, 50, accuracy: 1e-3)
    }

    func testNoReadingsDrawsNothing() {
        XCTAssertTrue(sparkPoints([], w: 100, h: 40, pad: 2, span: Span(min: 0, max: 1)).isEmpty)
    }

    // MARK: - Band rect

    func testBandRectIsTopThenBottomInScreenCoordinates() {
        let rect = sparkBandRect(bandLow: 25, bandHigh: 75, h: 100, pad: 0, span: Span(min: 0, max: 100))
        XCTAssertNotNil(rect)
        // The HIGH value is nearer the top of the screen (smaller y).
        XCTAssertLessThan(rect!.top, rect!.bottom)
        XCTAssertEqual(rect!.top, 25, accuracy: 1e-3)
        XCTAssertEqual(rect!.bottom, 75, accuracy: 1e-3)
    }

    func testNoBandMeansNoRect() {
        XCTAssertNil(sparkBandRect(bandLow: nil, bandHigh: nil, h: 100, pad: 0, span: Span(min: 0, max: 100)))
        XCTAssertNil(sparkBandRect(bandLow: 50, bandHigh: nil, h: 100, pad: 0, span: Span(min: 0, max: 100)))
    }

    // MARK: - Snapshot schema

    func testSnapshotRoundTrips() throws {
        var s = WidgetSnapshot()
        s.familyId = "fam-1"
        s.memberId = "mem-1"
        s.agenda = [
            WidgetItem(title: "Metformin 500 mg", sub: "supplement", time: "08:00", tone: "plum", mark: "✓", done: true)
        ]
        s.water = WaterSnap(
            loggedMl: 1200, targetMl: 2000, display: "1200 ml", unit: "2000 ml",
            quickAddMl: 200, quickAddLabel: "+200 ml"
        )
        s.meds = [MedSnap(id: "s2", time: "20:00", name: "Lisinopril", taken: false)]
        s.vitals = [
            VitalSnap(
                key: "hrv", label: "HRV", value: "48", unit: "ms", delta: "▲ 3",
                deltaTone: "sage", status: "", tone: "primary", series: [44, 46, 48]
            )
        ]

        let data = try JSONEncoder().encode(s)
        let out = try JSONDecoder().decode(WidgetSnapshot.self, from: data)
        XCTAssertEqual(out, s)
        // An unbanded metric keeps null bounds — a band must never be invented for HRV.
        XCTAssertNil(out.vitals[0].bandLow)
        XCTAssertNil(out.vitals[0].bandHigh)
        // The quick-action targets survive, or every widget tap silently no-ops.
        XCTAssertEqual(out.familyId, "fam-1")
        XCTAssertEqual(out.meds.first?.id, "s2")
    }

    func testRedactedCountPluralises() {
        XCTAssertEqual(redactedCount(1, "reminder", "reminders", "due"), "1 reminder due")
        XCTAssertEqual(redactedCount(3, "reminder", "reminders", "due"), "3 reminders due")
        XCTAssertEqual(redactedCount(0, "reading", "readings", "logged"), "0 readings logged")
    }
}
