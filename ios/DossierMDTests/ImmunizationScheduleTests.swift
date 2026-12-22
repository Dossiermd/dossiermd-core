import XCTest
@testable import DossierMD

// TWIN: shared vectors tests/fixtures/immunization_schedule_v1.json ↔ web immunizations.test.ts
// ↔ Android ImmunizationScheduleTest.kt. Screening for someone who has died ↔ web
// screening.test.ts ↔ Android ScreeningStateTest.kt.
final class ImmunizationScheduleTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Age: Decodable {
            let name: String
            let birth_date: String?
            let is_deceased: Bool
            let deceased_on: String?
            let today: String
            let months: Int?
        }
        struct Record: Decodable { let code: String; let given_on: String?; let dose: Int }
        struct Summary: Decodable { let recorded: Int; let given: Int; let due: Int; let overdue: Int }
        struct Row: Decodable { let code: String; let dose: Int; let status: String; let given_on: String?; let label: String }
        struct Schedule: Decodable {
            let name: String
            let age_months: Int
            let records: [Record]
            let summary: Summary
            let expect: [Row]
        }
        struct HasDied: Decodable { let name: String; let line: String }
        let adult_age_months: Int
        let labels: [String: String]
        let had_it_date_unknown: String
        let has_died: HasDied
        let ages: [Age]
        let schedules: [Schedule]
    }

    private func fixture() throws -> Fixture {
        let url = try XCTUnwrap(Bundle(for: ImmunizationScheduleTests.self)
            .url(forResource: "immunization_schedule_v1", withExtension: "json"))
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
    }

    private func name(_ s: DoseStatus) -> String { String(describing: s).lowercased() }

    func testAgesInMonthsMatchTheSharedVectors() throws {
        for row in try fixture().ages {
            let today = try XCTUnwrap(LocalDate.parse(row.today))
            XCTAssertEqual(ageInMonths(row.birth_date, row.is_deceased, row.deceased_on, today), row.months, row.name)
        }
    }

    func testSchedulesMatchTheSharedVectors() throws {
        for row in try fixture().schedules {
            let records = row.records.enumerated().map { i, r in
                ImmunizationOut(id: "r\(i)", member_id: "m1", vaccine_code: r.code, dose_number: r.dose, given_on: r.given_on)
            }
            let schedule = scheduleStatus(records, row.age_months)
            let summary = summarize(schedule, records)
            XCTAssertEqual([summary.recorded, summary.given, summary.due, summary.overdue],
                           [row.summary.recorded, row.summary.given, row.summary.due, row.summary.overdue], row.name)
            for want in row.expect {
                let s = try XCTUnwrap(schedule.first { $0.vaccine.code == want.code && $0.dose.dose == want.dose })
                XCTAssertEqual([name(s.status), s.givenOn, doseStatusLabel(s)], [want.status, want.given_on, want.label],
                               "\(row.name): \(want.code) \(want.dose)")
            }
        }
    }

    func testTheAdultAgeAndTheCopyMatchTheSharedFixture() throws {
        let f = try fixture()
        XCTAssertEqual(ADULT_AGE_MONTHS, f.adult_age_months)
        XCTAssertEqual(Dictionary(uniqueKeysWithValues: STATUS_LABEL.map { (name($0.key), $0.value) }), f.labels)
        XCTAssertEqual(HAD_IT_DATE_UNKNOWN, f.had_it_date_unknown)
        XCTAssertEqual(hasDiedLine(f.has_died.name), f.has_died.line)
    }

    func testSomeoneWhoHasDiedKeepsPastScreeningsAndGetsNoPlan() throws {
        let member = try JSONDecoder().decode(MemberDto.self, from: Data(#"""
        {"id":"m1","display_name":"Sam","sex":"female","birth_date":"1986-01-01","is_deceased":true,"deceased_on":"2025-01-01","journal_visibility":"private"}
        """#.utf8))
        let events = try JSONDecoder().decode([EventOut].self, from: Data(#"""
        [{"id":"e1","member_id":"m1","event_type":"screening","title":"Dental check-up","scheduled_for":"2019-05-01","completed_on":"2019-05-01","status":"completed"},
         {"id":"e2","member_id":"m1","event_type":"screening","title":"Dental check-up","scheduled_for":"2027-01-01","status":"scheduled"},
         {"id":"e3","member_id":"m1","event_type":"screening","title":"Eye test (sight check)","scheduled_for":"2027-02-01","status":"scheduled"}]
        """#.utf8))
        for p in screeningPlan(member, events, [], "2026-09-22") {
            let dental = p.def.key == "dental_check"
            XCTAssertEqual(p.state, dental ? .PAST : .NOT_APPLICABLE, p.def.key)
            XCTAssertEqual(p.lastDone, dental ? "2019-05-01" : nil, p.def.key)
            XCTAssertNil(p.nextDue, p.def.key)
            XCTAssertNil(p.scheduledFor, p.def.key)
        }
    }
}
