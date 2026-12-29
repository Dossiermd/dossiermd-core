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
            let today: String
            let months: Int?
        }
        struct Record: Decodable { let code: String; let given_on: String?; let dose: Int; let brand: String? }
        struct Summary: Decodable { let recorded: Int; let given: Int; let due: Int; let overdue: Int }
        struct Row: Decodable { let code: String; let dose: Int; let status: String; let given_on: String?; let label: String }
        struct Wait: Decodable {
            let weeks: Int?
            let months: Int?
            let overdue_after: Int?
            var wait: DoseWait { DoseWait(weeks: weeks ?? 0, months: months ?? 0, overdueAfter: overdue_after) }
        }
        struct Late: Decodable {
            let from_months: Int?
            let weeks: Int?
            let months: Int?
            let overdue_after: Int?
            let previous_from_months: Int?
            let first_from_months: Int?
        }
        struct Interval: Decodable {
            let code: String
            let dose: Int
            let weeks: Int?
            let months: Int?
            let overdue_after: Int?
            let min_months: Int?
            let late: Late?
            let after_first: Wait?
        }
        struct Through: Decodable, Equatable { let code: String; let dose: Int; let months: Int }
        struct NotAfter: Decodable, Equatable { let dose: Int; let brand: String }
        struct Brands: Decodable, Equatable { let code: String; let brands: [String]; let not_after: NotAfter }
        struct Complete: Decodable {
            let code: String
            let count: Int
            let from_months: Int?
            let gap_weeks: Int?
            let gap_months: Int?
            let first_from_months: Int?
            let first_before_months: Int?
        }
        struct Schedule: Decodable {
            let name: String
            let birth_date: String
            let today: String
            let records: [Record]
            let summary: Summary
            let expect: [Row]
        }
        struct HasDied: Decodable { let name: String; let line: String }
        let adult_age_months: Int
        let labels: [String: String]
        let had_it_date_unknown: String
        let has_died: HasDied
        struct DueDate: Decodable {
            let name: String
            let birth_date: String?
            let today: String
            let records: [Record]
            let code: String
            let dose: Int
            let status: String
            let due_on: String?
        }
        struct Dose: Decodable, Equatable { let code: String; let dose: Int }
        struct Next: Decodable { let name: String; let birth_date: String?; let today: String; let records: [Record]; let next: Dose? }
        struct Line: Decodable { let code: String; let dose: Int; let timing: String; let line: String }
        struct NextLine: Decodable { let birth_date: String; let today: String; let series: Line; let single: Line; let undated: Line }
        struct Details: Decodable { let brand: String?; let provider: String?; let lot: String?; let site: String?; let text: String }
        let ages: [Age]
        let intervals: [Interval]
        let through_months: [Through]
        let complete_when: [Complete]
        let brands: [Brands]
        let no_brand: String
        let schedules: [Schedule]
        let due_dates: [DueDate]
        let next_doses: [Next]
        let next_line: NextLine
        let dose_details: [Details]
    }

    private func fixture() throws -> Fixture {
        let url = try XCTUnwrap(Bundle(for: ImmunizationScheduleTests.self)
            .url(forResource: "immunization_schedule_v1", withExtension: "json"))
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
    }

    private func name(_ s: DoseStatus) -> String { String(describing: s).lowercased() }

    private func doses(_ records: [Fixture.Record]) -> [ImmunizationOut] {
        records.enumerated().map { i, r in
            ImmunizationOut(id: "r\(i)", member_id: "m1", vaccine_code: r.code, dose_number: r.dose, given_on: r.given_on, brand: r.brand)
        }
    }

    func testAgesInMonthsMatchTheSharedVectors() throws {
        for row in try fixture().ages {
            let today = try XCTUnwrap(LocalDate.parse(row.today))
            XCTAssertEqual(ageInMonths(row.birth_date, today), row.months, row.name)
        }
    }

    func testTheWaitsAfterTheDoseBeforeMatchTheSharedFixture() throws {
        let want = try fixture().intervals.map { row in
            (row.code, VaccineDose(row.dose, 0, "", after: DoseWait(weeks: row.weeks ?? 0, months: row.months ?? 0, overdueAfter: row.overdue_after),
                late: row.late.map {
                    LateWait(after: DoseWait(weeks: $0.weeks ?? 0, months: $0.months ?? 0, overdueAfter: $0.overdue_after),
                             fromMonths: $0.from_months, previousFromMonths: $0.previous_from_months, firstFromMonths: $0.first_from_months)
                },
                minMonths: row.min_months, afterFirst: row.after_first?.wait))
        }
        let have = VACCINES.flatMap { v in
            v.doses.filter { $0.after != nil }.map { (v.code, VaccineDose($0.dose, 0, "", after: $0.after, late: $0.late, minMonths: $0.minMonths, afterFirst: $0.afterFirst)) }
        }
        XCTAssertEqual(have.map { $0.0 }, want.map { $0.0 })
        XCTAssertEqual(have.map { $0.1 }, want.map { $0.1 })
    }

    func testTheLastMonthOfEachUsualAgeRangeMatchesTheSharedFixture() throws {
        let have = VACCINES.flatMap { v in
            v.doses.compactMap { d in d.throughMonths.map { Fixture.Through(code: v.code, dose: d.dose, months: $0) } }
        }
        XCTAssertEqual(have, try fixture().through_months)
    }

    func testTheBrandsAndTheDoseOneOfThemMakesUnnecessaryMatchTheSharedFixture() throws {
        let have = VACCINES.filter { !$0.brands.isEmpty }.flatMap { v in
            v.doses.compactMap { d in
                d.notAfterBrand.map { Fixture.Brands(code: v.code, brands: v.brands, not_after: .init(dose: d.dose, brand: $0)) }
            }
        }
        XCTAssertEqual(have, try fixture().brands)
        XCTAssertEqual(NO_BRAND, try fixture().no_brand)
    }

    func testWhatFinishesASeriesMatchesTheSharedFixture() throws {
        let want = try fixture().complete_when
        let have = VACCINES.flatMap { v in v.completeWhen.map { (v.code, $0) } }
        XCTAssertEqual(have.map { $0.0 }, want.map { $0.code })
        XCTAssertEqual(have.map { $0.1 }, want.map {
            CompletingDose(count: $0.count, gap: DoseWait(weeks: $0.gap_weeks ?? 0, months: $0.gap_months ?? 0),
                           fromMonths: $0.from_months, firstFromMonths: $0.first_from_months, firstBeforeMonths: $0.first_before_months)
        })
    }

    func testSchedulesMatchTheSharedVectors() throws {
        for row in try fixture().schedules {
            let records = doses(row.records)
            let schedule = scheduleStatus(records, row.birth_date, try XCTUnwrap(LocalDate.parse(row.today)))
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

    func testDueDatesMatchTheSharedVectors() throws {
        for row in try fixture().due_dates {
            let s = try XCTUnwrap(scheduleStatus(doses(row.records), row.birth_date, try XCTUnwrap(LocalDate.parse(row.today)))
                .first { $0.vaccine.code == row.code && $0.dose.dose == row.dose })
            XCTAssertEqual([name(s.status), doseDueOn(s, row.birth_date)], [row.status, row.due_on], row.name)
        }
    }

    func testTheNextDoseMatchesTheSharedVectors() throws {
        for row in try fixture().next_doses {
            let today = try XCTUnwrap(LocalDate.parse(row.today))
            let next = nextDose(scheduleStatus(doses(row.records), row.birth_date, today), row.birth_date)
            XCTAssertEqual(next.map { Fixture.Dose(code: $0.vaccine.code, dose: $0.dose.dose) }, row.next, row.name)
        }
    }

    func testTheDueDateAndDoseDetailCopyMatchesTheSharedFixture() throws {
        let f = try fixture()
        // A line holds at most one {ISO date}, shown in the account's format.
        func shown(_ text: String) -> String {
            let parts = text.components(separatedBy: CharacterSet(charactersIn: "{}"))
            return parts.count == 3 ? parts[0] + fmtDate(parts[1]) + parts[2] : text
        }
        let today = try XCTUnwrap(LocalDate.parse(f.next_line.today))
        for want in [f.next_line.series, f.next_line.single, f.next_line.undated] {
            let s = scheduleStatus([], f.next_line.birth_date, today).filter { $0.vaccine.code == want.code && $0.dose.dose == want.dose }
            XCTAssertEqual(doseTiming(try XCTUnwrap(s.first), f.next_line.birth_date), shown(want.timing))
            XCTAssertEqual(nextDoseLine(s, f.next_line.birth_date), shown(want.line))
        }
        XCTAssertNil(nextDoseLine([], f.next_line.birth_date))
        for row in f.dose_details {
            var im = ImmunizationOut(id: "d", member_id: "m1", vaccine_code: "mmr")
            im.brand = row.brand; im.provider = row.provider; im.lot = row.lot; im.site = row.site
            XCTAssertEqual(doseDetails(im), row.text)
        }
    }

    func testTheAdultAgeAndTheCopyMatchTheSharedFixture() throws {
        let f = try fixture()
        XCTAssertEqual(ADULT_AGE_MONTHS, f.adult_age_months)
        XCTAssertEqual(Dictionary(uniqueKeysWithValues: STATUS_LABEL.map { (name($0.key), $0.value) }), f.labels)
        XCTAssertEqual(HAD_IT_DATE_UNKNOWN, f.had_it_date_unknown)
        XCTAssertEqual(hasDiedLine(f.has_died.name), f.has_died.line)
    }

    func testOnlyTheScreeningChosenOnAnEventCountsNeverItsTitle() throws {
        struct Fixture: Decodable {
            struct Row: Decodable { let event_type, title: String; let screening_key: String?; let counts_for: [String] }
            struct Done: Decodable { let scheduled_for: String; let completed_on: String?; let last_done: String }
            let events: [Row]
            let last_done: [Done]
        }
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "screening_events_v1", withExtension: "json"))
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        let rows = fixture.events
        XCTAssertFalse(rows.isEmpty)
        XCTAssertFalse(fixture.last_done.isEmpty)
        let member = try JSONDecoder().decode(MemberDto.self, from: Data(#"""
        {"id":"m1","display_name":"Sam","sex":"female","birth_date":"1966-01-01","journal_visibility":"private"}
        """#.utf8))
        for row in rows {
            var event = try JSONDecoder().decode(EventOut.self, from: Data(#"""
            {"id":"e1","member_id":"m1","event_type":"screening","title":"","scheduled_for":"2026-01-05","completed_on":"2026-01-05","status":"completed"}
            """#.utf8))
            event.event_type = row.event_type; event.title = row.title; event.screening_key = row.screening_key
            let counted = screeningPlan(member, [event], [], "2026-09-22").filter { $0.lastDone != nil }.map(\.def.key)
            XCTAssertEqual(counted, row.counts_for, row.title)
        }
        for row in fixture.last_done {
            var event = try JSONDecoder().decode(EventOut.self, from: Data(#"""
            {"id":"e1","member_id":"m1","event_type":"screening","title":"","screening_key":"eye_test","scheduled_for":"2026-01-05","status":"completed"}
            """#.utf8))
            event.scheduled_for = row.scheduled_for; event.completed_on = row.completed_on
            XCTAssertEqual(screeningPlan(member, [event], [], "2026-09-22").first { $0.def.key == "eye_test" }?.lastDone, row.last_done)
        }
    }

    func testSomeoneWhoHasDiedKeepsPastScreeningsAndGetsNoPlan() throws {
        let member = try JSONDecoder().decode(MemberDto.self, from: Data(#"""
        {"id":"m1","display_name":"Sam","sex":"female","birth_date":"1986-01-01","is_deceased":true,"deceased_on":"2025-01-01","journal_visibility":"private"}
        """#.utf8))
        let events = try JSONDecoder().decode([EventOut].self, from: Data(#"""
        [{"id":"e1","member_id":"m1","event_type":"screening","title":"Dental check-up","screening_key":"dental_check","scheduled_for":"2019-05-01","completed_on":"2019-05-01","status":"completed"},
         {"id":"e2","member_id":"m1","event_type":"screening","title":"Dental check-up","screening_key":"dental_check","scheduled_for":"2027-01-01","status":"scheduled"},
         {"id":"e3","member_id":"m1","event_type":"screening","title":"Eye test (sight check)","screening_key":"eye_test","scheduled_for":"2027-02-01","status":"scheduled"}]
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
