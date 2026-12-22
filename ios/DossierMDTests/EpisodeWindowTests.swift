import XCTest
@testable import DossierMD

/// The instants a typed episode is sent with. TWIN: Android EpisodeCaptureWorkflowTest.kt.
final class EpisodeWindowTests: XCTestCase {
    private func window(_ date: String, _ time: String, _ hours: Double?, _ zone: String) throws -> (started: String, ended: String?) {
        try XCTUnwrap(episodeWindow(date: date, time: time, hours: hours, zone: XCTUnwrap(TimeZone(identifier: zone))))
    }

    func testATypedEpisodeCarriesTheOffsetOfTheAccountZoneAcrossMidnight() throws {
        let ahead = try window("2026-09-07", "23:30", 3, "Europe/Athens")
        XCTAssertEqual(ahead.started, "2026-09-07T23:30:00+03:00")
        XCTAssertEqual(ahead.ended, "2026-09-08T02:30:00+03:00")
        let behind = try window("2026-09-07", "08:30", 6.2, "America/New_York")
        XCTAssertEqual(behind.started, "2026-09-07T08:30:00-04:00")
        XCTAssertEqual(behind.ended, "2026-09-07T14:42:00-04:00")
    }

    func testAnOngoingEpisodeHasNoEndAndADurationIsElapsedTime() throws {
        XCTAssertNil(try window("2026-09-07", "09:15", nil, "Europe/London").ended)
        XCTAssertNil(try window("2026-09-07", "09:15", 0, "Europe/London").ended)
        // Across the autumn clock change: 2 h logged at 01:30 BST ends at 02:30 GMT, still 2 h.
        let autumn = try window("2026-10-25", "01:30", 2, "Europe/London")
        XCTAssertEqual(autumn.started, "2026-10-25T01:30:00+01:00")
        XCTAssertEqual(autumn.ended, "2026-10-25T02:30:00Z")
        XCTAssertEqual(try window("2026-09-07", "", nil, "Europe/London").started, "2026-09-07T12:00:00+01:00")
    }
}
