import XCTest
@testable import DossierMD

// Twin: android/app/src/test/java/com/dossiermd/data/SleepSemanticsWireTest.kt.
final class SleepSemanticsWireTests: XCTestCase {
    // TWIN: Kotlin changed clocks / web AddSleepDialog.test.tsx. Exercise the production
    // serializer AND patch encoder with an actual 07:00 -> 08:00 (and 23:00 -> 22:00) edit.
    func testChangedClocksUseTheNightZone() throws {
        let accountZone = DateFormatPrefs.timeZone
        let deviceZone = NSTimeZone.default
        NSTimeZone.default = TimeZone(identifier: "Pacific/Honolulu")!
        defer { DateFormatPrefs.timeZone = accountZone; NSTimeZone.default = deviceZone }
        for (zone, start, end, minutes) in [
            ("Asia/Kathmandu", "2026-07-01T23:00:00+05:45", "2026-07-02T07:00:00+05:45", 540.0),
            ("Europe/London", "2026-03-28T23:00:00+00:00", "2026-03-29T07:00:00+01:00", 480.0),
            ("Europe/London", "2026-10-24T23:00:00+01:00", "2026-10-25T07:00:00+00:00", 600.0)
        ] {
            for preferred in [zone, nil] as [String?] {
                DateFormatPrefs.timeZone = preferred
                let changedEnd = try XCTUnwrap(sleepClockIso(String(end.prefix(10)), "08:00", stored: end))
                let patch = sleepEditPatch(SleepEntryUpdate(sleep_end: changedEnd), changed: ["sleep_end"])
                let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(patch)) as? [String: Any])
                XCTAssertEqual(Set(body.keys), ["sleep_end"])
                let formatter = ISO8601DateFormatter()
                let startInstant = try XCTUnwrap(formatter.date(from: start))
                let endInstant = try XCTUnwrap(formatter.date(from: XCTUnwrap(body["sleep_end"] as? String)))
                XCTAssertEqual(endInstant.timeIntervalSince(startInstant) / 60, minutes, accuracy: 1e-9)
                let changedStart = try XCTUnwrap(sleepClockIso(String(start.prefix(10)), "22:00", stored: start))
                let bedPatch = sleepEditPatch(SleepEntryUpdate(sleep_start: changedStart), changed: ["sleep_start"])
                let bedBody = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(bedPatch)) as? [String: Any])
                XCTAssertEqual(Set(bedBody.keys), ["sleep_start"])
                let bedtime = try XCTUnwrap(formatter.date(from: XCTUnwrap(bedBody["sleep_start"] as? String)))
                XCTAssertEqual(try XCTUnwrap(formatter.date(from: end)).timeIntervalSince(bedtime) / 60, minutes, accuracy: 1e-9)
            }
        }
        // A UTC wire timestamp still edits in the account zone, as on web.
        DateFormatPrefs.timeZone = "Asia/Kathmandu"
        let utcWireEdit = try XCTUnwrap(sleepClockIso("2026-07-02", "08:00", stored: "2026-07-02T01:15:00Z"))
        XCTAssertEqual(ISO8601DateFormatter().date(from: utcWireEdit), ISO8601DateFormatter().date(from: "2026-07-02T02:15:00Z"))
    }

    func testNoteEditOmitsDefaultRoundedTotalsAndUnchangedTimes() throws {
        for total in [nil, 420.5] as [Double?] {
            for (start, end) in [
                ("2026-07-01T23:00:00Z", "2026-07-02T06:00:30Z"),
                ("2026-03-28T23:00:00+00:00", "2026-03-29T07:00:30+01:00"),
                ("2026-07-01T23:00:00+05:45", "2026-07-02T06:00:30+05:45")
            ] {
                let draft = SleepEntryUpdate(night_of: String(end.prefix(10)), sleep_start: start,
                    sleep_end: end, duration_min: total ?? 450, journal: "new note", duration_basis: "reported")
                let patch = sleepEditPatch(draft, changed: ["journal"])
                let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(patch)) as? [String: Any])
                XCTAssertEqual(Set(body.keys), ["journal"])
                XCTAssertEqual(body["journal"] as? String, "new note")
            }
        }
    }

    func testSelectingTimesClearsTheReportedTotal() throws {
        let draft = SleepEntryUpdate(sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z",
            clear: ["duration_min"], duration_basis: "unknown")
        let patch = sleepEditPatch(draft, changed: ["sleep_start", "sleep_end", "duration_min", "duration_basis"])
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(patch)) as? [String: Any])
        XCTAssertTrue(body["duration_min"] is NSNull)
        XCTAssertEqual(body["duration_basis"] as? String, "unknown")
    }

    func testUnreadableSleepIsNotASessionRefusal() {
        XCTAssertFalse(OfflinePolicy.isSessionRejected(ApiError.http(status:409,body:#"{"detail":{"code":"sleep_data_unreadable"}}"#)))
    }

    func testSleepSheetKeepsTheDraftUntilItsBoundedWriteSucceeds() throws {
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/SleepScreen.swift")
        let source = try String(contentsOf: file, encoding: .utf8)
        for copy in ["Time asleep isn't known from bed and wake times alone.",
                     "Sleep efficiency unavailable — awake time wasn't measured.",
                     "Recorded asleep time exceeds time in bed — excluded from calculations.",
                     "Time in bed — asleep time not recorded"] { XCTAssertTrue(source.contains(copy)) }
        XCTAssertTrue(source.contains("summary.eligibleNights > 0 ? summary.duration : summary.inBedDuration"))
        XCTAssertTrue(source.contains("sleepWrite.end(failure)"))
        XCTAssertTrue(source.contains("if failure == nil { showAdd = false; refresh += 1 }"))
        XCTAssertTrue(source.contains("FormActionMessage(error: write.error, onRetry: write.canRetry ? onRetry : nil"))
        XCTAssertTrue(source.contains(".disabled(write?.editsLocked == true || write?.saving == true || latencyProblem != nil || (mode == \"duration\" && durationTotal == nil))"))
    }

    func testBasisAndNullPatchAndOldCache() throws {
        let encoder = JSONEncoder()
        let create = SleepEntryCreate(member_id: "person", night_of: "2024-01-02",
                                      duration_min: 420, duration_basis: "reported")
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: encoder.encode(create)) as? [String: Any])
        XCTAssertEqual(body["duration_basis"] as? String, "reported")
        let omitted = try XCTUnwrap(JSONSerialization.jsonObject(with: encoder.encode(SleepEntryUpdate(quality: 4))) as? [String: Any])
        XCTAssertNil(omitted["duration_min"])
        XCTAssertNil(omitted["duration_basis"])
        let cleared = try XCTUnwrap(JSONSerialization.jsonObject(with: encoder.encode(SleepEntryUpdate(clear: ["duration_min", "duration_basis"]))) as? [String: Any])
        XCTAssertTrue(cleared["duration_min"] is NSNull)
        XCTAssertTrue(cleared["duration_basis"] is NSNull)
        let old = try JSONDecoder().decode(SleepEntryOut.self, from: Data("""
        {"id":"night","member_id":"person","night_of":"2024-01-02"}
        """.utf8))
        XCTAssertNil(old.duration_basis)
        XCTAssertNil(old.in_bed_min)
    }
}
