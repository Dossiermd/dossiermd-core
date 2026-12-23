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

    func testATypedDurationKeepsEveryMinute() throws {
        let utc = try XCTUnwrap(TimeZone(identifier: "UTC"))
        XCTAssertEqual(episodeWindow(date: "2026-06-22", time: "08:00", hours: 8.2, zone: utc)?.ended, "2026-06-22T16:12:00Z")
    }

    /// TWIN: web episodes.test.ts, Android EpisodeCaptureWorkflowTest.kt.
    func testADoseChangeIsStampedAtMiddayOrNowWhenMiddayIsStillToCome() throws {
        let auckland = try XCTUnwrap(TimeZone(identifier: "Pacific/Auckland"))
        let honolulu = try XCTUnwrap(TimeZone(identifier: "Pacific/Honolulu"))
        let iso = ISO8601DateFormatter()
        let later = try XCTUnwrap(iso.date(from: "2026-12-20T00:00:00Z"))
        XCTAssertEqual(doseChangeStart("2026-12-07", now: later, zone: auckland), "2026-12-07T12:00:00+13:00")
        XCTAssertEqual(doseChangeStart("2026-12-07", now: later, zone: honolulu), "2026-12-07T12:00:00-10:00")
        let morning = try XCTUnwrap(iso.date(from: "2026-12-06T20:30:00Z"))
        XCTAssertEqual(doseChangeStart("2026-12-07", now: morning, zone: auckland), "2026-12-07T09:30:00+13:00")
        let afternoon = try XCTUnwrap(iso.date(from: "2026-12-07T01:00:00Z"))
        XCTAssertEqual(doseChangeStart("2026-12-07", now: afternoon, zone: auckland), "2026-12-07T12:00:00+13:00")
    }

    /// TWIN: web episodes.test.ts, Android TwinLogicTest.kt.
    func testAnEveningEpisodeCountsOnTheAccountDayInTheTriggerPatterns() {
        let previous = DateFormatPrefs.timeZone
        defer { DateFormatPrefs.timeZone = previous }
        DateFormatPrefs.timeZone = "America/New_York"
        // 21:00 in New York on 4, 7, 10 and 13 June, each the evening after a short night.
        let episodes = ["05", "08", "11", "14"].map {
            EpisodeOut(id: $0, member_id: "m-1", started_at: "2026-06-\($0)T01:00:00Z", kind: "migraine")
        }
        var sleep: [String: Double] = [:]
        for day in 1...12 { sleep[String(format: "2026-06-%02d", day)] = day % 3 == 0 ? 5 : 8 }
        let out = episodeTriggerCorrelations(episodes, [("Sleep", sleep)])
        XCTAssertEqual(out.count, 1)
        XCTAssertEqual(out.first?.r ?? 0, -1, accuracy: 1e-9)
        XCTAssertEqual(out.first?.episodeDays, 4)
    }
}
