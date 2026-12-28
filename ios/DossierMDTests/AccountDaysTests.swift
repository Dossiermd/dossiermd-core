import XCTest
@testable import DossierMD

/// A day is the account's day, whatever zone the device is in. Shared vectors
/// (`tests/fixtures/account_days_v1.json`) with web `lib/accountDays.test.ts` and Android `AccountDaysTest.kt`.
final class AccountDaysTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Stamp: Decodable { let `case`: String; let zone: String; let day: String; let now: String; let at: String }
        struct Reading: Decodable { let zone: String; let at: String; let day: String }
        struct Total: Decodable { let zone: String; let start: String; let end: String; let bucket: String; let day: String }
        let logged_water: [Stamp]
        let day_totals: [Total]
        let chart_notes: [Stamp]
        let readings: [Reading]
        let day_buckets: [Reading]
    }

    private var before: String?
    override func setUp() { before = DateFormatPrefs.timeZone }
    override func tearDown() { DateFormatPrefs.timeZone = before }

    private func fixture() throws -> Fixture {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "account_days_v1", withExtension: "json"))
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
    }

    private func instant(_ iso: String) throws -> Date { try XCTUnwrap(ISO8601DateFormatter().date(from: iso), iso) }

    func testWaterIsStampedInsideTheChosenDay() throws {
        for v in try fixture().logged_water {
            DateFormatPrefs.timeZone = v.zone
            let stamp = hydrationMeasuredAt(v.day, now: try instant(v.now))
            XCTAssertEqual(try instant(stamp), try instant(v.at), v.case)
            XCTAssertEqual(newbornDayKey(stamp), v.day, v.case)
        }
    }

    func testAChartNoteIsStampedNowOrAtNoonOfItsDay() throws {
        for v in try fixture().chart_notes {
            DateFormatPrefs.timeZone = v.zone
            XCTAssertEqual(try instant(measuredAtIso(v.day, now: try instant(v.now))), try instant(v.at), v.case)
        }
    }

    func testReadingsCountOnTheirAccountDay() throws {
        for v in try fixture().readings {
            DateFormatPrefs.timeZone = v.zone
            XCTAssertEqual(newbornDayKey(v.at), v.day, v.at)
            let steps = MeasurementOut(id: v.at, member_id: "m", metric_type: "steps", unit: "steps", measured_at: v.at, value: 5)
            XCTAssertEqual(dailySeriesMap([steps], true), [v.day: 5], v.at)
        }
    }

    func testADayTotalKeepsItsOwnDay() throws {
        for v in try fixture().day_totals {
            DateFormatPrefs.timeZone = v.zone
            let window = MeasurementWindow(start: v.start, end: v.end, tz: v.zone, startDate: "", endDate: "", calendarDays: nil,
                                           startInstant: try instant(v.start), endExclusiveInstant: try instant(v.end))
            let bucket = try JSONDecoder().decode(MeasurementDailyOut.self, from: Data("""
            {"member_id":"m","metric_type":"steps","unit":"steps","day":"\(v.bucket)","grain":"day","hour":-1,"count":2,"total":120}
            """.utf8))
            let point = try XCTUnwrap(bucketToPoint(bucket, cumulative: true, within: window))
            XCTAssertEqual(newbornDayKey(point.measured_at), v.day, v.bucket)
        }
    }

    func testADayBucketIsLabelledWithItsOwnDay() throws {
        for v in try fixture().day_buckets {
            DateFormatPrefs.timeZone = v.zone
            let bucket = try JSONDecoder().decode(MeasurementDailyOut.self, from: Data("""
            {"member_id":"m","metric_type":"heart_rate","unit":"bpm","day":"\(v.day)","grain":"day","hour":-1,
             "count":2,"total":120,"mean":60,"min":55,"max":65}
            """.utf8))
            let point = try XCTUnwrap(bucketToPoint(bucket))
            XCTAssertEqual(try instant(point.measured_at), try instant(v.at), v.zone)
            XCTAssertEqual(fmtDate(point.measured_at), fmtDate(v.day), v.zone)
            // The medication lane under the chart draws the same day at the same place.
            XCTAssertEqual(dayCell(v.day), isoMillis(v.at), v.zone)
            XCTAssertEqual(isoDay(dayCell(v.day)), v.day, v.zone)
        }
    }

    /// These two zones are 25 hours apart, so they never share a date and the device can match
    /// at most one of them.
    func testTodayDefaultsComeFromTheAccountZone() throws {
        for zone in ["Pacific/Kiritimati", "Pacific/Pago_Pago"] {
            DateFormatPrefs.timeZone = zone
            let day = isoDate(in: try XCTUnwrap(TimeZone(identifier: zone)))
            let bounds = rangeBounds(TimeRangeSel(preset: "14d"))
            XCTAssertEqual(bounds.end, day, zone)
            XCTAssertEqual(bounds.start, minusDays(day, 14), zone)
            XCTAssertTrue(inRange(day, TimeRangeSel(preset: "14d")), zone)
            XCTAssertFalse(isActiveCondition(day), zone)
        }
    }
}
