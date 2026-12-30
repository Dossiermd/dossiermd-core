import XCTest
@testable import DossierMD

// TWIN vectors: web/src/lib/measurementBackEntry.test.ts ↔ Android
// MeasurementBackEntryLogicTest.kt — every literal copied unchanged.
final class MeasurementBackEntryLogicTests: XCTestCase {
    private func at(_ iso: String) -> Int64 {
        Int64(ISO8601DateFormatter().date(from: iso)!.timeIntervalSince1970 * 1000)
    }
    private let london = TimeZone(identifier: "Europe/London")!

    func testAdvancesThroughMidnightAndClampsToNow() {
        XCTAssertEqual(nextMeasurementTime(savedAtMs: at("2026-10-15T22:59:00Z"), nowMs: at("2026-10-16T12:00:00Z"), zone: london),
                       MeasurementEntryTime(instantMs: at("2026-10-15T23:00:00Z"), date: "2026-10-16", time: "00:00", offsetMinutes: 60))
        XCTAssertEqual(nextMeasurementTime(savedAtMs: at("2026-10-16T11:59:45Z"), nowMs: at("2026-10-16T12:00:00Z"), zone: london).instantMs,
                       at("2026-10-16T12:00:00Z"))
    }

    func testAdvancementTable() {
        let later = at("2026-10-26T12:00:00Z")
        let cases: [(String, String, String, String, String, Int)] = [
            ("Europe/London", "2026-03-29T00:59:00Z", "2026-03-29T01:00:00Z", "2026-03-29", "02:00", 60),
            ("Europe/London", "2026-10-25T00:59:00Z", "2026-10-25T01:00:00Z", "2026-10-25", "01:00", 0),
            ("Asia/Kathmandu", "2026-10-15T18:14:00Z", "2026-10-15T18:15:00Z", "2026-10-16", "00:00", 345),
            ("America/Los_Angeles", "2026-10-16T06:59:00Z", "2026-10-16T07:00:00Z", "2026-10-16", "00:00", -420),
            ("UTC", "2026-10-15T08:15:00Z", "2026-10-15T08:16:00Z", "2026-10-15", "08:16", 0),
        ]
        for (zone, saved, instant, date, time, offset) in cases {
            XCTAssertEqual(nextMeasurementTime(savedAtMs: at(saved), nowMs: later, zone: TimeZone(identifier: zone)!),
                           MeasurementEntryTime(instantMs: at(instant), date: date, time: time, offsetMinutes: offset))
        }
    }

    func testKeepsTheExactInstantWhenNowIsTheCap() {
        let now = at("2026-10-16T12:00:30Z")
        XCTAssertEqual(nextMeasurementTime(savedAtMs: now, nowMs: now, zone: london),
                       MeasurementEntryTime(instantMs: now, date: "2026-10-16", time: "13:00", offsetMinutes: 60))
    }

    func testAccountZoneDecidesTheDay() {
        let later = at("2026-10-26T12:00:00Z")
        XCTAssertEqual(nextMeasurementTime(savedAtMs: at("2026-10-16T06:59:00Z"), nowMs: later, zone: TimeZone(identifier: "Asia/Kathmandu")!).time, "12:45")
        XCTAssertEqual(nextMeasurementTime(savedAtMs: at("2026-10-16T06:59:00Z"), nowMs: later, zone: TimeZone(identifier: "America/Los_Angeles")!).date, "2026-10-16")
    }

    func testRejectsAGapAndRepresentsBothRepeatedHourChoices() {
        XCTAssertEqual(measurementTimeOptions(date: "2026-03-29", time: "01:30", zone: london), [])
        let overlap = measurementTimeOptions(date: "2026-10-25", time: "01:30", zone: london)
        XCTAssertEqual(overlap.map { $0.instantMs }, [at("2026-10-25T00:30:00Z"), at("2026-10-25T01:30:00Z")])
        XCTAssertEqual(overlap.map { $0.offsetMinutes }, [60, 0])
        XCTAssertEqual(measurementTimeOptions(date: "2026-02-30", time: "12:00", zone: london), [])
    }

    func testNamesOneInstantForAnOrdinaryTime() {
        XCTAssertEqual(measurementTimeOptions(date: "2026-10-15", time: "08:15", zone: london),
                       [MeasurementEntryTime(instantMs: at("2026-10-15T07:15:00Z"), date: "2026-10-15", time: "08:15", offsetMinutes: 60)])
        XCTAssertEqual(measurementTimeOptions(date: "2026-10-16", time: "00:00", zone: TimeZone(identifier: "Asia/Kathmandu")!),
                       [MeasurementEntryTime(instantMs: at("2026-10-15T18:15:00Z"), date: "2026-10-16", time: "00:00", offsetMinutes: 345)])
    }

    func testInvalidInputsYieldNoCandidate() {
        for (date, time) in [("2026-10-15", "24:00"), ("2026-10-15", "8:15"), ("2026-13-01", "08:00"),
                             ("", "08:00"), ("2026-10-15", ""), ("2026-10-15", "08:60")] {
            XCTAssertEqual(measurementTimeOptions(date: date, time: time, zone: london), [], "\(date) \(time)")
        }
    }

    func testDaySummary() {
        XCTAssertEqual(measurementDaySummary(total: 5, confirmed: 3, queued: 0), "3 of 5 readings saved. Retry the remaining 2.")
        XCTAssertEqual(measurementDaySummary(total: 5, confirmed: 2, queued: 1), "2 of 5 readings confirmed. 1 saved on this device — waiting to sync. Retry the remaining 2.")
        XCTAssertEqual(measurementDaySummary(total: 5, confirmed: 2, queued: 2, needsReview: 1), "2 of 5 readings confirmed. 2 saved on this device — waiting to sync. 1 entry needs review.")
        XCTAssertEqual(measurementDaySummary(total: 1, confirmed: 0, queued: 0), "0 of 1 reading saved. Retry the remaining 1.")
        XCTAssertEqual(measurementDaySummary(total: 1, confirmed: 1, queued: 0), "1 of 1 reading saved.")
        XCTAssertEqual(measurementDaySummary(total: 0, confirmed: 0, queued: 0), "0 of 0 readings saved.")
        XCTAssertEqual(measurementDaySummary(total: 100, confirmed: 100, queued: 0), "100 of 100 readings saved.")
        XCTAssertEqual(measurementDaySummary(total: 5, confirmed: 0, queued: 5), "0 of 5 readings confirmed. 5 saved on this device — waiting to sync.")
        XCTAssertEqual(measurementDaySummary(total: 5, confirmed: 3, queued: 0, needsReview: 2), "3 of 5 readings confirmed. 2 entries need review.")
    }

    func testSharedCopy() {
        XCTAssertEqual(MAX_DAY_READINGS, 100)
        XCTAssertEqual(READING_SAVED_NEXT, "Reading saved. Add the next reading.")
        XCTAssertEqual(READING_SAVED_ON_DEVICE, "Saved on this device — waiting to sync.")
        XCTAssertEqual(MEASUREMENT_TIME_GAP, "This time doesn't exist in your timezone. Choose another time.")
        XCTAssertEqual(MEASUREMENT_OFFSET_REQUIRED, "Choose the time offset for this repeated hour.")
        XCTAssertEqual(MEASUREMENT_FUTURE_TIME, "Measurement time can't be in the future.")
        XCTAssertEqual(IMPORT_UNAVAILABLE, "File import isn't available here. You can still enter readings above.")
        XCTAssertEqual(importForPersonBanner("Bob"), "Importing for Bob. Check the preview: the file may contain other measurements.")
    }

    func testOffsetLabels() {
        XCTAssertEqual([60, 0, 345, -420, -570].map(utcOffsetLabel), ["UTC+01:00", "UTC+00:00", "UTC+05:45", "UTC-07:00", "UTC-09:30"])
    }

    func testASeriesRouteKeepsAnAmpersandInItsName() {
        let route = parseRoute(personMetricRoute("m1", "other:Glucose & ketones"))
        XCTAssertEqual(route.args, ["m1"])
        XCTAssertEqual(route.query["metric"], "other:Glucose & ketones")
    }

    func testImportContextDecodesToTheSameValues() {
        let path = measurementImportPath(memberId: "m1", seriesKey: "other:Ketones & AM")
        let items = URLComponents(string: path)?.queryItems ?? []
        XCTAssertTrue(path.hasPrefix("import-data?"))
        XCTAssertEqual(items.first { $0.name == "member" }?.value, "m1")
        XCTAssertEqual(items.first { $0.name == "metric" }?.value, "other:Ketones & AM")
        XCTAssertEqual(items.count, 2)
    }
}
