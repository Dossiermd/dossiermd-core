import XCTest
@testable import DossierMD

final class CalendarChronologyTests: XCTestCase {
    func testContextualCalendarRouteUsesTheMemberQuery() throws {
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/App/RouteBuilder.swift")
        let source = try String(contentsOf: app, encoding: .utf8)
        XCTAssertTrue(source.contains("onOpenCalendar: { navigate(memberScopedRoute(Dest.Calendar.route, memberId: $0, queryKey: \"member\")) }"))
        XCTAssertEqual(memberScopedRoute(Dest.Calendar.route, memberId: "person-2", queryKey: "member"), "calendar?member=person-2")
    }
    func testPrivateMarkedEventCannotBeRescheduledAfterItsDocumentLinkIsCleared() throws {
        for privacy in [true, false] {
            let fixture = """
            {"id":"event-1","member_id":"person-1","event_type":"appointment","scheduled_for":"2026-10-12","status":"scheduled","title":"Visit","document_id":null,"exclude_from_processing":\(privacy)}
            """
            let event = try JSONDecoder().decode(EventOut.self, from: Data(fixture.utf8))
            XCTAssertEqual(canRescheduleEvent(event), !privacy)
        }
    }

    func testDocumentAndTreatmentLinksPreventRescheduleEvenAfterTypeEdit() throws {
        for link in ["document_id", "treatment_cycle_id"] {
            for type in ["appointment", "medication"] {
                let fixture = """
                {"id":"event-1","member_id":"person-1","event_type":"\(type)","\(link)":"linked-1","scheduled_for":"2026-10-12","status":"scheduled","title":"Visit"}
                """
                let event = try JSONDecoder().decode(EventOut.self, from: Data(fixture.utf8))
                XCTAssertEqual(link == "document_id" ? event.document_id : event.treatment_cycle_id, "linked-1")
                XCTAssertFalse(canRescheduleEvent(event), "\(link) still owns the event after type \(type)")
                let clone = rescheduledEventCreate(event, "2026-12-01")
                let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(clone)) as? NSDictionary)
                XCTAssertNil(body["document_id"])
                XCTAssertNil(body["treatment_cycle_id"])
                XCTAssertNil(body["supplement_id"])
            }
        }
    }

    // Same vectors as web eventActions.test.ts ↔ Android CalendarEventActionsTest.
    @MainActor func testAClockTimeNamesItsZoneOnlyWhenItIsNotTheAccounts() throws {
        defer { DateFormatPrefs.clear() }
        DateFormatPrefs.apply(AccountFormatPreferences(country: "GB", time_style: "h24", timezone: "Europe/London"))
        let fixture = """
        {"id":"event-1","member_id":"person-1","event_type":"appointment","scheduled_for":"2026-10-12","scheduled_time":"09:00","timezone":"Asia/Tokyo","status":"scheduled","title":"Visit"}
        """
        var event = try JSONDecoder().decode(EventOut.self, from: Data(fixture.utf8))
        XCTAssertEqual(eventTimeLabel(event), "09:00 · Tokyo time")
        let clone = rescheduledEventCreate(event, "2026-12-01")
        XCTAssertEqual(clone.scheduled_time, "09:00")
        XCTAssertEqual(clone.timezone, "Asia/Tokyo")
        event.timezone = "America/New_York"
        XCTAssertEqual(eventTimeLabel(event), "09:00 · New York time")
        event.timezone = "Europe/London"
        XCTAssertEqual(eventTimeLabel(event), "09:00")
        event.timezone = nil
        XCTAssertEqual(eventTimeLabel(event), "09:00")
        event.timezone = "Asia/Tokyo"
        event.scheduled_time = nil
        XCTAssertNil(eventTimeLabel(event))
        XCTAssertNil(eventZoneNote(event))

        var zoneless = event
        zoneless.scheduled_time = "09:00"
        zoneless.timezone = nil
        let tokyo = event
        XCTAssertEqual(eventTimezone("09:00"), "Europe/London")
        XCTAssertEqual(eventTimezone("09:00", existing: tokyo), "Asia/Tokyo")
        XCTAssertEqual(eventTimezone("", existing: tokyo), "Asia/Tokyo")
        XCTAssertNil(eventTimezone("09:00", existing: zoneless))
        XCTAssertEqual(eventTimezone("10:00", existing: zoneless), "Europe/London")
        XCTAssertNil(eventTimezone(""))
        XCTAssertNil(eventTimezone(nil))
    }

    func testAnEditSendsWhatTheFormClearedAsNull() throws {
        let edit = EventCreate(member_id: "person-1", event_type: "measurement",
                               scheduled_for: "2026-10-12", title: "Weight", notes: "Before breakfast")
        func json(_ clear: [EventUpdateBody.Key]) throws -> [String: Any] {
            try XCTUnwrap(JSONSerialization.jsonObject(
                with: JSONEncoder().encode(EventUpdateBody(event: edit, clear: clear))) as? [String: Any])
        }
        let cleared = try json(EventUpdateBody.formClears), plain = try json([])
        for key in EventUpdateBody.formClears where key != .notes {
            XCTAssertTrue(cleared[key.rawValue] is NSNull, key.rawValue)
            XCTAssertNil(plain[key.rawValue], key.rawValue)
        }
        XCTAssertEqual(cleared["notes"] as? String, "Before breakfast")
        // A link or zone the form does not own is left alone.
        for key in ["record_id", "questionnaire_key", "timezone"] { XCTAssertNil(cleared[key], key) }
    }

    func testAbsentAndNullTreatmentLinksStillAllowReschedule() throws {
        for link in ["", ", \"treatment_cycle_id\":null"] {
            let fixture = """
            {"id":"event-1","member_id":"person-1","event_type":"appointment","scheduled_for":"2026-10-12","status":"scheduled","title":"Visit"\(link)}
            """
            let event = try JSONDecoder().decode(EventOut.self, from: Data(fixture.utf8))
            XCTAssertNil(event.treatment_cycle_id)
            XCTAssertTrue(canRescheduleEvent(event))
        }
    }

    func testRegimenLinkStillOwnsDatesAfterTypeEdit() throws {
        let fixture = """
        {"id":"event-1","member_id":"person-1","event_type":"medication","supplement_id":"regimen-1","scheduled_for":"2026-10-12","status":"scheduled","title":"Take medication"}
        """
        var event = try JSONDecoder().decode(EventOut.self, from: Data(fixture.utf8))
        XCTAssertEqual(event.supplement_id, "regimen-1")
        XCTAssertFalse(canRescheduleEvent(event))
        let clone = rescheduledEventCreate(event, "2026-12-01")
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(clone)) as? NSDictionary)
        XCTAssertNil(body["supplement_id"])
        event.supplement_id = nil
        XCTAssertTrue(canRescheduleEvent(event))
    }

    func testSupplementDatesBelongToTheScheduleWhileOtherEventsCanBeRescheduled() throws {
        let fixture = """
        {"id":"event-1","member_id":"person-1","event_type":"supplement","scheduled_for":"2026-10-12","status":"scheduled","title":"Take supplement"}
        """
        var event = try JSONDecoder().decode(EventOut.self, from: Data(fixture.utf8))
        XCTAssertFalse(canRescheduleEvent(event))
        event.event_type = "assessment"
        XCTAssertTrue(canRescheduleEvent(event))
        event.event_type = "measurement"
        XCTAssertTrue(canRescheduleEvent(event))
        XCTAssertNil(rescheduledEventCreate(event, "2026-12-01").is_reminder)
        event.event_type = "other"
        event.is_reminder = true
        XCTAssertEqual(rescheduledEventCreate(event, "2026-12-01").is_reminder, true)
    }

    func testDetailUsesTheRescheduleRules() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let dialog = try String(contentsOf: screens.appendingPathComponent("EventDetailDialog.swift"), encoding: .utf8)
        XCTAssertTrue(dialog.contains("if canRescheduleEvent(e) && rescheduling"))
        XCTAssertTrue(dialog.contains("if canRescheduleEvent(e) && !rescheduling"))
        let calendar = try String(contentsOf: screens.appendingPathComponent("CalendarScreen.swift"), encoding: .utf8)
        XCTAssertTrue(calendar.contains("let clone = rescheduledEventCreate(e, date)"))
    }

    func testRescheduleKeepsWritableDetailsAndLinksWithoutStartingAnotherSeries() throws {
        let fixture = """
        {"id":"event-1","member_id":"person-1","event_type":"assessment","scheduled_for":"2026-10-12","scheduled_time":"09:30","status":"scheduled","title":"Retake assessment","notes":"Bring notes","location":"Clinic","reminder_days_before":3,"record_id":"record-1","metric_type":"other","custom_metric":"Energy","questionnaire_key":"phq9","recurrence_interval":2,"recurrence_unit":"week","recurrence_weekdays":"0,2","recurrence_until":"2027-01-01","recurrence_count":5,"document_id":"document-1","external_uid_hash":"opaque-uid"}
        """
        let event = try JSONDecoder().decode(EventOut.self, from: Data(fixture.utf8))
        let clone = rescheduledEventCreate(event, "2026-12-01")
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(clone)) as? NSDictionary)
        let expected: NSDictionary = [
            "member_id": "person-1", "event_type": "assessment", "scheduled_for": "2026-12-01",
            "scheduled_time": "09:30", "title": "Retake assessment", "notes": "Bring notes",
            "location": "Clinic", "reminder_days_before": 3, "record_id": "record-1",
            "metric_type": "other", "custom_metric": "Energy", "questionnaire_key": "phq9",
        ]
        XCTAssertEqual(body, expected)
        XCTAssertEqual(event.scheduled_for, "2026-10-12")
        XCTAssertEqual(event.recurrence_count, 5)
    }

    func testRescheduleKeepsAbsentLinksAbsent() throws {
        let fixture = """
        {"id":"event-1","member_id":"person-1","event_type":"appointment","scheduled_for":"2026-10-12","status":"scheduled","title":"Appointment","reminder_days_before":0}
        """
        let event = try JSONDecoder().decode(EventOut.self, from: Data(fixture.utf8))
        XCTAssertNil(event.supplement_id, "older event payloads have no regimen-link field")
        let clone = rescheduledEventCreate(event, "2026-12-01")
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(clone)) as? NSDictionary)
        XCTAssertEqual(body, [
            "member_id": "person-1", "event_type": "appointment", "scheduled_for": "2026-12-01",
            "title": "Appointment", "reminder_days_before": 0,
        ] as NSDictionary)
    }

    // SwiftUI cannot be rendered on Linux; pin the delete's failure branch at its call site.
    func testDeleteKeepsItsFailureInTheOpenDetail() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let source = try String(contentsOf: screens.appendingPathComponent("CalendarScreen.swift"), encoding: .utf8)
        let start = try XCTUnwrap(source.range(of: "onDelete: {"))
        let end = try XCTUnwrap(source.range(of: "onReschedule: {", range: start.upperBound..<source.endIndex))
        let delete = String(source[start.upperBound..<end.lowerBound])
        XCTAssertFalse(delete.contains("try?"), "a failed delete must not close the detail as if it landed")
        XCTAssertTrue(delete.contains("runFormWrite("), "delete must settle into the existing mutation error line")
        XCTAssertTrue(delete.contains("resolveError = failure"))
        XCTAssertTrue(delete.contains("Could not delete this event. Try again."))
        let success = try XCTUnwrap(delete.range(of: "} else {"))
        let close = try XCTUnwrap(delete.range(of: "detail = nil"))
        XCTAssertLessThan(success.lowerBound, close.lowerBound, "close the sheet only after a successful delete")
    }

    func testDateThenClockOrderPlacesUntimedEventsLast() throws {
        let fixtures = """
        [
          {"id":"late","member_id":"m","title":"Late","event_type":"appointment","status":"scheduled","scheduled_for":"2026-10-08","scheduled_time":"21:00"},
          {"id":"noon","member_id":"m","title":"Noon","event_type":"appointment","status":"scheduled","scheduled_for":"2026-10-08","scheduled_time":"12:00"},
          {"id":"morning","member_id":"m","title":"Morning","event_type":"appointment","status":"scheduled","scheduled_for":"2026-10-08","scheduled_time":"09:00"},
          {"id":"untimed","member_id":"m","title":"Untimed","event_type":"appointment","status":"scheduled","scheduled_for":"2026-10-08"},
          {"id":"tomorrow","member_id":"m","title":"Tomorrow","event_type":"appointment","status":"scheduled","scheduled_for":"2026-10-09","scheduled_time":"08:00"}
        ]
        """
        let events = try JSONDecoder().decode([EventOut].self, from: Data(fixtures.utf8))
        XCTAssertEqual(["morning", "noon", "late", "untimed", "tomorrow"], events.sorted(by: eventChronologicalOrder).map(\.id))
        let recurring = Array(events.filter { ["morning", "late"].contains($0.id) }.map { event -> EventOut in
            var occurrence = event
            if occurrence.id == "late" { occurrence.scheduled_for = "2026-10-07" }
            return occurrence
        })
        XCTAssertEqual(["morning", "late"], recurring.sorted(by: eventTimeOrder).map(\.id))
    }
}
