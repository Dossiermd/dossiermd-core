import XCTest
@testable import DossierMD

/// Pure-logic tests for the on-device CGM helpers — the twin of the backend
/// `app/services/libreview.py` (region guard, timestamp rules, original mg/dL,
/// minute-dedup) and of android CgmMappingTest.kt. Keep in lockstep.
final class CgmMappingTests: XCTestCase {

    // --- Region host guard (SSRF defence) — twin of _host_for_region ----------------------

    func testHostForRegionHappyPath() throws {
        XCTAssertEqual("api.libreview.io", try hostForRegion(nil))
        XCTAssertEqual("api.libreview.io", try hostForRegion(""))
        XCTAssertEqual("api-eu.libreview.io", try hostForRegion("eu"))
        XCTAssertEqual("api-us.libreview.io", try hostForRegion("us"))
    }

    func testHostForRegionRejectsInjection() {
        // Same 7 negatives as the Python test — authority/path separators, odd case/length.
        for bad in ["eu/evil", "eu.attacker.com", "EU", "a", "toolongregionx", "eu:443", "../eu"] {
            XCTAssertThrowsError(try hostForRegion(bad), "expected LibreLinkUpException for region '\(bad)'") {
                XCTAssertTrue($0 is LibreLinkUpException)
            }
        }
    }

    // --- Timestamp parsing (FactoryTimestamp is UTC and preferred) -------------------------

    private func isoDate(_ s: String) -> Date { ISO8601DateFormatter().date(from: s)! }

    func testReadingTsPrefersFactoryTimestampUtc() {
        // Timestamp is device-local (BST 10:46), FactoryTimestamp is the true UTC (9:46).
        let item: [String: Any] = [
            "Timestamp": "5/27/2025 10:46:00 AM",
            "FactoryTimestamp": "5/27/2025 9:46:00 AM",
        ]
        XCTAssertEqual(isoDate("2025-05-27T09:46:00Z"), readingTs(item))
    }

    func testReadingTsFallsBackToTimestampWhenNoFactory() {
        let item: [String: Any] = ["Timestamp": "5/27/2025 9:46:00 AM"]
        XCTAssertEqual(isoDate("2025-05-27T09:46:00Z"), readingTs(item))
    }

    func testParseTsHandlesBothFormatsAndRejectsGarbage() {
        XCTAssertEqual(isoDate("2025-05-27T09:46:00Z"), parseLibreTs("5/27/2025 9:46 AM"))
        XCTAssertEqual(isoDate("2025-05-27T09:46:05Z"), parseLibreTs("5/27/2025 9:46:05 AM"))
        XCTAssertNil(parseLibreTs(nil))
        XCTAssertNil(parseLibreTs(""))
        XCTAssertNil(parseLibreTs("garbage"))
    }

    // --- buildGlucoseDrafts: originals + minute-dedup + watermark + overwrite -----------------

    private func rd(_ iso: String, _ mgdl: Double) -> GlucoseReading {
        GlucoseReading(measuredAt: isoDate(iso), valueMgdl: mgdl)
    }

    func testPreservesMgdlAndStampsDeviceGlucose() {
        let drafts = buildGlucoseDrafts(
            readings: [
                rd("2024-03-01T09:00:00Z", 90.0),
                rd("2024-03-01T09:15:00Z", 95.0),
                rd("2024-03-01T09:30:00Z", 100.0),
            ],
            memberId: "m1",            
            watermark: nil
        )
        XCTAssertEqual(3, drafts.count)
        // Original provider numbers reach the server without conversion.
        XCTAssertEqual(90.0, drafts[0].value)
        XCTAssertEqual(95.0, drafts[1].value)
        XCTAssertEqual(100.0, drafts[2].value)
        XCTAssertTrue(drafts.allSatisfy {
            $0.member_id == "m1" &&
                $0.metric_type == "blood_glucose" &&
                $0.unit == "mg/dL" &&
                $0.source == "device" &&
                $0.overwrite == true
        })
    }

    func testDraftsPreserveMgdlWithoutRounding() {
        let drafts = buildGlucoseDrafts(
            readings: [rd("2026-10-03T09:00:01Z", 90.091)], memberId: "p", watermark: nil,
            nowMillis: Int64(isoDate("2026-10-03T10:00:00Z").timeIntervalSince1970 * 1000))
        XCTAssertEqual(drafts.count, 1)
        XCTAssertEqual(drafts[0].value, 90.091)
        XCTAssertEqual(drafts[0].unit, "mg/dL")
        XCTAssertEqual(drafts[0].measured_at, "2026-10-03T09:00:00Z")
        XCTAssertTrue(drafts[0].overwrite)
    }

    func testMinuteDedupCollapsesTheCurrentRepeat() {
        // LibreLinkUp appends the "current" reading in addition to graphData, usually
        // repeating the last graph point at the same minute — dedup at minute precision
        // collapses it, keeping the FIRST occurrence (mirrors the backend behaviour).
        let drafts = buildGlucoseDrafts(
            readings: [rd("2024-03-01T09:00:00Z", 90.0), rd("2024-03-01T09:00:30Z", 95.0)],
            memberId: "m1",            
            watermark: nil
        )
        XCTAssertEqual(1, drafts.count)
        XCTAssertEqual(90.0, drafts[0].value)
    }

    func testWatermarkKeepsOnlyNewerReadings() {
        let watermark = Int64(isoDate("2024-03-01T09:00:00Z").timeIntervalSince1970 * 1000)
        let drafts = buildGlucoseDrafts(
            readings: [rd("2024-03-01T09:00:00Z", 90.0), rd("2024-03-01T09:15:00Z", 100.0)],
            memberId: "m1",
            watermark: watermark
        )
        XCTAssertEqual(1, drafts.count)
        XCTAssertEqual("2024-03-01T09:15:00Z", drafts[0].measured_at)
    }

    func testDraftsSortedAscendingByTime() {
        let drafts = buildGlucoseDrafts(
            readings: [rd("2024-03-01T09:30:00Z", 100.0), rd("2024-03-01T09:00:00Z", 90.0)],
            memberId: "m1",            
            watermark: nil
        )
        XCTAssertEqual(
            ["2024-03-01T09:00:00Z", "2024-03-01T09:30:00Z"],
            drafts.map(\.measured_at)
        )
    }

    func testFutureReadingsAreExcluded() {
        // A reading ahead of "now" (clock skew, or a blank FactoryTimestamp that fell back
        // to a device-local Timestamp stamped UTC in a +offset zone) is dropped, so the
        // server never rejects it and it can't poison the watermark.
        let now = Int64(isoDate("2024-03-01T09:05:00Z").timeIntervalSince1970 * 1000)
        let drafts = buildGlucoseDrafts(
            readings: [rd("2024-03-01T09:00:00Z", 90.0), rd("2024-03-01T09:15:00Z", 100.0)],
            memberId: "m1",
            watermark: nil,
            nowMillis: now
        )
        XCTAssertEqual(1, drafts.count)
        XCTAssertEqual("2024-03-01T09:00:00Z", drafts[0].measured_at)
    }

    func testSubMinuteTimestampIsTruncatedToTheMinute() {
        // Truncation makes the batch endpoint's exact-timestamp overwrite match across
        // re-posts even if the minute's representative shifts seconds between polls.
        let drafts = buildGlucoseDrafts(readings: [rd("2024-03-01T09:00:37Z", 90.0)], memberId: "m1", watermark: nil)
        XCTAssertEqual(1, drafts.count)
        XCTAssertEqual("2024-03-01T09:00:00Z", drafts[0].measured_at)
    }

    func testEmptyReadingsYieldNoDrafts() {
        XCTAssertEqual(0, buildGlucoseDrafts(readings: [], memberId: "m1", watermark: nil).count)
    }
}
