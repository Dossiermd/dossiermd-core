import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

/// The production NutrientsCard keeps food, recorded doses and planned
/// doses apart, and one NutrientAssessment owner feeds the rows and "Where to find it".
/// Real card over the stub transport; no helper-computed expectations. Twins: web
/// NutrientsCard.test.tsx, Android NutrientInterpretationUiTest.kt.
@MainActor
final class NutrientInterpretationUiTests: XCTestCase {
    private let fid = "fam"
    private var window: UIWindow?

    override func tearDown() {
        window?.isHidden = true
        window = nil
        RepoStubURLProtocol.reset()
        super.tearDown()
    }

    private func schedule(weekly: Bool) -> String {
        weekly
            ? #"{"pattern":"weekdays","every":1,"weekdays":[4],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-10-16","slots":[{"time":"08:00","label":null}],"remind":false,"tz":"Europe/London"}"#
            : #"{"pattern":"as_needed","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-10-16","slots":[],"remind":false,"tz":"Europe/London"}"#
    }

    private func mount(foodD: Double, plannedD: Double, weekly: Bool = true, intakes: String = "[]",
                       goalD: Double? = nil, memberId: String = "mem-1", editable: Bool = true) async throws {
        let supplement = """
            [{"id":"s1","member_id":"mem-1","name":"Vitamin D3","active":true,"frequency":"\(weekly ? "weekly" : "as_needed")",
              "schedule":\(schedule(weekly: weekly)),"started_on":"2026-10-16","ended_on":null,
              "spans":[{"started_on":"2026-10-16","ended_on":null}],"dose":1,"dose_unit":"tablet",
              "nutrients":{"vitamin_d_iu":\(plannedD)},"reminder_times":[],"exclude_from_processing":false}]
            """
        let foods = foodD > 0
            ? #"[{"id":"f1","member_id":"mem-1","logged_on":"2026-10-16","meal":"breakfast","name":"Fortified milk","quantity":1,"source":"manual","nutrients":{"vitamin_d_iu":"# + "\(foodD)}}]"
            : "[]"
        let goal = #"{"member_id":"mem-1","calorie_target":2000,"protein_g":50,"carbs_g":275,"fat_g":78,"water_target_ml":2000,"dri_preset":"us","nutrient_targets":"#
            + (goalD.map { #"{"vitamin_d_iu":"# + "\($0)}" } ?? "{}") + "}"
        RepoStubURLProtocol.reset()
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            let body: String
            if path.hasSuffix("/members/\(memberId)") {
                body = #"{"id":"\#(memberId)","display_name":"Maya","is_self":true,"birth_date":"1980-01-02","birth_year":1980}"#
            } else if path.hasSuffix("/food-entries") { body = foods }
            else if path.hasSuffix("/supplements") { body = supplement }
            else if path.hasSuffix("/supplement-intakes") { body = intakes }
            else if path.hasSuffix("/nutrition-goal") { body = goal }
            else if path.hasSuffix("/food-catalog/sources") { body = #"[{"name":"Salmon","per_100g":600}]"# }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        OfflineState.shared.markOnline()
        let host = UIHostingController(rootView: ScrollView {
            NutrientsCard(repo: repo, familyId: fid, memberId: memberId, country: "US", day: "2026-10-16",
                          zone: "Europe/London", imperial: false, editable: editable)
        })
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2400))
        window.rootViewController = host
        window.makeKeyAndVisible()
        self.window = window
        try await waitFor(NUTRIENT_COPY.recorded)
    }

    private func labels() -> [String] {
        var visited = Set<ObjectIdentifier>(), out: [String] = []
        func collect(_ object: NSObject) {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return }
            if let label = object.accessibilityLabel { out.append(label) }
            if let view = object as? UIView { view.subviews.forEach(collect) }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for index in 0..<count { if let child = object.accessibilityElement(at: index) as? NSObject { collect(child) } }
            }
        }
        if let window { collect(window) }
        return out
    }

    private func shows(_ text: String) -> Bool { labels().contains { $0.contains(text) } }

    private func waitFor(_ text: String, present: Bool = true) async throws {
        for _ in 0..<500 {
            if shows(text) == present { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("\(present ? "missing" : "still showing"): \(text)")
    }

    private func tap(_ text: String) async throws {
        try await waitFor(text)
        var visited = Set<ObjectIdentifier>()
        func find(_ object: NSObject) -> NSObject? {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return nil }
            if object.accessibilityLabel?.contains(text) == true && object.accessibilityTraits.contains(.button) { return object }
            if let view = object as? UIView { for sub in view.subviews { if let hit = find(sub) { return hit } } }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for index in 0..<count {
                    if let child = object.accessibilityElement(at: index) as? NSObject, let hit = find(child) { return hit }
                }
            }
            return nil
        }
        let control = try XCTUnwrap(window.flatMap { find($0) }, text)
        XCTAssertTrue(control.accessibilityActivate(), text)
        await Task.yield()
    }

    private func onlyGets() {
        XCTAssertTrue(RepoStubURLProtocol.requests.allSatisfy { $0.request.httpMethod == "GET" })
    }

    /// Targets opens an editor whose Save writes the goal, so a view-only login never sees it.
    func testOnlyAnEditorIsOfferedTargets() async throws {
        try await mount(foodD: 1000, plannedD: 4000)
        try await waitFor("Targets")
        window?.isHidden = true
        try await mount(foodD: 1000, plannedD: 4000, editable: false)
        XCTAssertFalse(shows("Targets"))
    }

    func testRecordedAndPlannedStaySeparateOnTheSelectedDay() async throws {
        try await mount(foodD: 1000, plannedD: 4000)
        try await waitFor(NUTRIENT_COPY.planned)
        XCTAssertTrue(shows(NUTRIENT_COPY.personUnknown))
        XCTAssertFalse(shows(NUTRIENT_COPY.recordedEstimate))
        // One account day, by member, in the account zone — never a 7/14/30-day average.
        let read = try XCTUnwrap(RepoStubURLProtocol.requests.first { $0.request.url?.path.hasSuffix("/supplement-intakes") == true })
        let query = URLComponents(url: try XCTUnwrap(read.request.url), resolvingAgainstBaseURL: false)?.queryItems ?? []
        XCTAssertTrue(query.contains { $0.name == "day_timezone" && $0.value == "Europe/London" })
        XCTAssertTrue(query.contains { $0.name == "member_id" && $0.value == "mem-1" })
        XCTAssertTrue(query.contains { $0.name == "start" && $0.value == "2026-10-16" })
        XCTAssertTrue(query.contains { $0.name == "end" && $0.value == "2026-10-16" })
        try await tap(NUTRIENT_COPY.referenceTitle)
        try await tap(NUTRIENT_COPY.adultChoice)
        try await tap(NUTRIENT_COPY.planned)
        try await waitFor(NUTRIENT_COPY.plannedAbove)
        XCTAssertFalse(shows("Above the reference upper limit —"))
        onlyGets()
    }

    func testAdultComparisonSuppressesSourceEncouragement() async throws {
        try await mount(foodD: 0, plannedD: 5000, weekly: false,
                        intakes: #"[{"id":"i1","supplement_id":"s1","member_id":"mem-1","taken_on":"2026-10-16","taken_at":"2026-10-16T08:05:00Z","source":"manual"}]"#,
                        goalD: 10000)
        try await waitFor(NUTRIENT_COPY.recordedEstimate)
        try await tap("Vitamin D ·")
        try await waitFor("Foods commonly high in vitamin d")
        try await tap(NUTRIENT_COPY.referenceTitle)
        try await tap(NUTRIENT_COPY.adultChoice)
        try await waitFor("Above the reference upper limit —")
        XCTAssertFalse(shows("to go"))
        XCTAssertFalse(shows("Foods commonly high in vitamin d"))
        XCTAssertFalse(shows("You're low on"))
        // Food scope: the combined recorded caution stays the authority.
        try await tap("Food")
        try await waitFor("Above the reference upper limit —")
        XCTAssertFalse(shows("to go"))
        onlyGets()
    }

    // Report/hub nutrition is recorded FOOD only; an old payload decodes with no
    // metadata (scope sentences only), and the report merges each day's own metadata in date order.
    func testReportFoodMetadataDecodesOldAndNewShapesAndMergesDays() throws {
        let old = try JSONDecoder().decode(ReportNutritionDay.self, from: Data(#"{"day":"2026-10-16"}"#.utf8))
        XCTAssertNil(old.nutrient_interpretation)
        XCTAssertNil(reportFoodInterpretation([old]))
        func day(_ d: String, _ vitaminD: Double) throws -> ReportNutritionDay {
            try JSONDecoder().decode(ReportNutritionDay.self, from: Data("""
                {"day":"\(d)","nutrient_interpretation":{"basis":"food_only","reference_version":"\(UPPER_LIMIT_VERSION)",
                 "days":[{"day":"\(d)","nutrients":{"vitamin_d_iu":\(vitaminD)},"assessments":{}}]}}
                """.utf8))
        }
        let merged = try XCTUnwrap(reportFoodInterpretation([try day("2026-10-16", 5000), try day("2026-10-15", 4000)]))
        XCTAssertEqual(merged.days.map(\.day), ["2026-10-15", "2026-10-16"])
        XCTAssertTrue(merged.complete)
        // Only the 5000 day is above once an adult comparison is made (never the window mean).
        let adult = ReferenceContext(as_of: "2026-10-16", birth_date: "1980-01-02", population: "general_adult")
        let above = merged.days.filter { d in
            nutrientUpperLimit("vitamin_d_iu", adult, IntakeEvidence(food: d.nutrients, complete: true, planned_complete: true),
                               "food_only").status == "above"
        }
        XCTAssertEqual(above.map(\.day), ["2026-10-16"])
        let withOld = reportFoodInterpretation([try day("2026-10-16", 5000), old])
        XCTAssertEqual(withOld?.complete, false)
        // Merge rule (twins: web/Android): one incomplete day makes the whole view incomplete.
        var incomplete = try day("2026-10-14", 1000)
        incomplete.nutrient_interpretation?.complete = false
        XCTAssertEqual(reportFoodInterpretation([try day("2026-10-16", 5000), incomplete])?.complete, false)
    }

    func testOldIntakeRowsWithoutStatusOrBasisStillDecode() throws {
        let row = try JSONDecoder().decode(IntakeEvidenceRow.self, from: Data(
            #"{"id":"i","supplement_id":"s","member_id":"m","taken_on":"2026-10-16"}"#.utf8))
        XCTAssertNil(row.status)
        XCTAssertNil(row.taken_at)
        let coverage = try JSONDecoder().decode(IntakeCoverage.self, from: Data(#"{"start":"2026-10-01","end":"2026-10-16"}"#.utf8))
        XCTAssertNil(coverage.basis)
        XCTAssertTrue(coverage.contains("2026-10-16"))
        XCTAssertFalse(coverage.contains("2026-10-16", dayTimezone: "Europe/London"))
    }
}
