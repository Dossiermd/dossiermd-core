import XCTest
@testable import DossierMD

/// When a reminder is due and the order events are listed in, on the vectors shared with
/// web/src/lib/reminderDue.test.ts and Android ReminderDueTest.kt.
final class ReminderDueTests: XCTestCase {
    private struct Bucket: Decodable {
        var now: String
        var due: [String]
        var upcoming: [String]
    }

    private func fixture() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "reminder_due_v1", withExtension: "json"),
                                "reminder_due_v1.json is missing from the test bundle")
        return try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    }

    // The fixture leaves out what these rules never read; the model needs it.
    private func events(_ json: [String: Any]) throws -> [EventOut] {
        let rows = try XCTUnwrap(json["events"] as? [[String: Any]]).map {
            $0.merging(["member_id": "mem-1", "title": "Reminder"]) { mine, _ in mine }
        }
        return try JSONDecoder().decode([EventOut].self, from: JSONSerialization.data(withJSONObject: rows))
    }

    func testOrdersEventsByDayClockTimeAndId() throws {
        let json = try fixture(), all = try events(json)
        XCTAssertEqual(all.sorted(by: eventChronologicalOrder).map(\.id), json["chronological"] as? [String])
        XCTAssertEqual(Array(all.reversed()).sorted(by: eventChronologicalOrder).map(\.id), json["chronological"] as? [String])
    }

    func testBucketsByTheDueInstant() throws {
        let json = try fixture(), all = try events(json)
        let buckets = try JSONDecoder().decode(
            [Bucket].self, from: JSONSerialization.data(withJSONObject: XCTUnwrap(json["buckets"])))
        XCTAssertFalse(buckets.isEmpty)
        let open = all.filter { $0.status == "scheduled" }.sorted(by: reminderDueOrder)
        for bucket in buckets {
            let now = try XCTUnwrap(parseNow(bucket.now))
            XCTAssertEqual(open.filter { isReminderDue($0, now) }.map(\.id), bucket.due, bucket.now)
            XCTAssertEqual(open.filter { !isReminderDue($0, now) }.map(\.id), bucket.upcoming, bucket.now)
            XCTAssertTrue(all.allSatisfy { $0.status == "scheduled" || !isReminderDue($0, now) })
        }
    }

    func testNotesAnUntimedReminderTodayAndAnUnknownZone() throws {
        let json = try fixture(), today = try XCTUnwrap(json["today"] as? String)
        let notes = try events(json).reduce(into: [String: String]()) { $0[$1.id] = reminderTimeNote($1, today) }
        XCTAssertEqual(notes, json["notes"] as? [String: String])
        let adopt = try XCTUnwrap(json["adopt_zone"] as? [String: String])
        XCTAssertEqual(adoptZoneLabel(try XCTUnwrap(adopt["zone"])), adopt["label"])
        XCTAssertEqual(adoptZoneHint(try XCTUnwrap(adopt["zone"])), adopt["hint"])
    }

    func testTellsRemindersFromAppointments() throws {
        struct Kind: Decodable { var event_type: String; var is_reminder: Bool; var status: String; var reminder: Bool; var listed: Bool; var lapses: Bool; var scheduled_for: String; var recurrence_interval: Int? }
        let json = try fixture()
        var event = try XCTUnwrap(events(json).first)
        let kinds = try JSONDecoder().decode([Kind].self, from: JSONSerialization.data(withJSONObject: XCTUnwrap(json["kinds"])))
        XCTAssertFalse(kinds.isEmpty)
        for kind in kinds {
            event.event_type = kind.event_type; event.is_reminder = kind.is_reminder; event.status = kind.status
            event.scheduled_for = kind.scheduled_for; event.recurrence_interval = kind.recurrence_interval
            XCTAssertEqual(isReminderEvent(event), kind.reminder, "\(kind)")
            XCTAssertEqual(showsInReminders(event, "2026-06-22"), kind.listed, "\(kind)")
            XCTAssertEqual(reminderLapses(event), kind.lapses, "\(kind)")
        }
    }

    func testAReminderThatIsOffIsNeitherDueNorListed() throws {
        struct Off: Decodable { var event_type: String; var is_reminder: Bool; var status: String; var remind: Bool; var off: Bool }
        let json = try fixture()
        var event = try XCTUnwrap(events(json).first)
        XCTAssertTrue(event.remind, "absent means on")
        let rows = try JSONDecoder().decode([Off].self, from: JSONSerialization.data(withJSONObject: XCTUnwrap(json["off"])))
        XCTAssertFalse(rows.isEmpty)
        for row in rows {
            event.event_type = row.event_type; event.is_reminder = row.is_reminder
            event.status = row.status; event.remind = row.remind
            XCTAssertEqual(isReminderOff(event), row.off, "\(row)")
            if !row.remind { XCTAssertFalse(isReminderDue(event, .distantFuture), "\(row)") }
        }
    }

    func testTheEditorAdoptsAZoneOnlyWhenAsked() throws {
        let event = try XCTUnwrap(events(fixture()).first { $0.id == "h" })
        XCTAssertNil(eventTimezone(event.scheduled_time, existing: event))
        XCTAssertEqual(eventTimezone(event.scheduled_time, existing: event, adopt: true), displayZone().identifier)
        XCTAssertNil(eventTimezone("", existing: event, adopt: true))
    }

    private func parseNow(_ iso: String) -> Date? {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = iso.contains(".") ? [.withInternetDateTime, .withFractionalSeconds] : [.withInternetDateTime]
        return formatter.date(from: iso)
    }
}
