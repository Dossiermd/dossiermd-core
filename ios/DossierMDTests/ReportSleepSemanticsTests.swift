import XCTest
@testable import DossierMD

// TWIN: Android ui/ReportSleepSemanticsTest.kt and web ReportView.test.tsx.
final class ReportSleepSemanticsTests: XCTestCase {
    private func summary(_ json: String) throws -> ReportSleepSummary {
        try JSONDecoder().decode(ReportSleepSummary.self, from: Data(json.utf8))
    }

    func testOldCachedMeansAndRowsNeverClaimAsleep() throws {
        let old = try summary(#"{"nights_logged":1,"avg_duration_min":480,"nights":[]}"#)
        XCTAssertEqual(reportSleepLabel(old), "Asleep time not recorded")
        XCTAssertNil(reportSleepMinutes(old))
        let row = try JSONDecoder().decode(ReportSleepNight.self, from: Data(#"{"night_of":"2026-07-02","duration_min":480}"#.utf8))
        XCTAssertEqual(reportSleepNightLines(row), ["Asleep time not recorded"])
    }

    func testFallbackAndMixedSummaryStaySeparate() throws {
        var value = try summary(#"{"nights_logged":3,"eligible_nights":0,"avg_in_bed_min":480,"in_bed_nights":3}"#)
        XCTAssertEqual(reportSleepLabel(value), "Time in bed — asleep time not recorded")
        XCTAssertEqual(reportSleepMinutes(value), 480)
        XCTAssertEqual(reportSleepCounts(value), "0 eligible asleep nights · 3 timed nights")
        value.eligible_nights = 2
        value.avg_duration_min = 405
        XCTAssertEqual(reportSleepLabel(value), "Avg time asleep")
        XCTAssertEqual(reportSleepMinutes(value), 405)
        XCTAssertEqual(reportSleepCounts(value), "2 eligible asleep nights · 3 timed nights")
    }

    func testKnownInconsistentAndLegacyTotalsAreLabelled() throws {
        var row = try JSONDecoder().decode(ReportSleepNight.self, from: Data(#"{"night_of":"2026-07-02","duration_min":600,"duration_basis":"device","in_bed_min":480}"#.utf8))
        XCTAssertEqual(reportSleepNightLines(row), ["Recorded asleep 10h", "Time in bed 8h",
            "Recorded asleep time exceeds time in bed — excluded from calculations."])
        row.duration_min = nil
        row.duration_basis = "unknown"
        row.legacy_duration_min = 480
        XCTAssertEqual(reportSleepNightLines(row), ["Asleep time not recorded", "Time in bed 8h",
            "Earlier recorded total 8h"])
        row.duration_min = 420
        row.duration_basis = "reported"
        row.in_bed_min = nil
        row.legacy_duration_min = nil
        XCTAssertEqual(reportSleepNightLines(row), ["Reported asleep 7h"])
    }

    func testRepairedOuraDeviceTotalStaysEstablishedAlongsideEarlierTotal() throws {
        let row = try JSONDecoder().decode(ReportSleepNight.self, from: Data(#"{"night_of":"2026-07-02","duration_min":180,"duration_basis":"device","in_bed_min":480,"legacy_duration_min":180}"#.utf8))
        XCTAssertEqual(reportSleepNightLines(row), ["Recorded asleep 3h", "Time in bed 8h", "Earlier recorded total 3h"])
    }
}
