import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// The iPhone half of the Trends page. Twins: Android `TwinLogicTest.kt`,
/// `NutritionTrendsRedesignTest.kt`, `NutritionTrendWindowTest.kt`; web `lib/nutrition.test.ts`,
/// `lib/chartAxis.test.ts`, `pages/NutritionTrendsPage.stories.tsx`.
@MainActor final class NutritionTrendsTests: XCTestCase {
    private var tokens: TokenStore!
    private var context: CreateRetryFixtures.Context!

    override func setUp() async throws {
        executionTimeAllowance = 300
        RepoStubURLProtocol.reset(); tokens = TokenStore(); OfflineState.shared.markOnline()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        context = CreateRetryFixtures.Context(repo: DossierMDRepository(api: api, tokens: tokens))
        DateFormatPrefs.timeZone = "UTC"
    }

    override func tearDown() async throws {
        RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); ActivePerson.shared.memberId = nil
        DateFormatPrefs.timeZone = nil
        context = nil; tokens = nil
    }

    func testNutrientAmountsFollowTheFoodUnitsForProteinCarbsAndFatOnly() {
        XCTAssertEqual(nutrientAmount("calories", 2008.4, true), "2,008 kcal")
        XCTAssertEqual(nutrientAmount("protein_g", 92.4, false), "92 g")
        XCTAssertEqual(nutrientAmount("protein_g", 92.4, true), "3.3 oz")
        XCTAssertEqual(nutrientAmount("iron_mg", 2.44, true), "2.4 mg")
        XCTAssertEqual(nutrientAmount("sodium_mg", 1499.6, false), "1,500 mg")
        XCTAssertEqual(trendTargetLabel("sodium_mg", 2300, false), "Limit 2,300 mg")
        XCTAssertEqual(trendTargetLabel("fiber_g", 28, false), "Target 28 g")
        XCTAssertEqual(formatWaterSummary(1640, false), "1.64 L")
        XCTAssertEqual(formatWaterSummary(300, false), "300 ml")
        XCTAssertEqual(noFoodTitle(7, false), "No food logged in these 7 days")
        XCTAssertEqual(noFoodTitle(7, true), "No food logged in this period")
        XCTAssertEqual(trendPeriodLabel("2026-10-01", "2026-10-15", 15, true), "15 days")
        XCTAssertEqual(trendPeriodLabel("2026-10-01", "2026-10-01", 1, true), "1 day")
    }

    func testAWeekOfDayBarsNamesEachAccountDay() {
        func at(_ iso: String) -> Int64 { Int64(ISO8601DateFormatter().date(from: iso)!.timeIntervalSince1970 * 1000) }
        let utc = TimeZone(identifier: "UTC")!
        // London's clocks go back on 25 October 2026.
        let days = weekOfDayNames(at("2026-10-21T23:00:00Z"), at("2026-10-28T23:59:59Z"), TimeZone(identifier: "Europe/London")!)
        XCTAssertEqual(days.map(\.name), ["T 22", "F 23", "S 24", "S 25", "M 26", "T 27", "W 28"])
        XCTAssertEqual(days.last?.noon, at("2026-10-28T12:00:00Z"))
        XCTAssertTrue(weekOfDayNames(at("2026-10-01T00:00:00Z"), at("2026-10-09T23:59:59Z"), utc).isEmpty)
        XCTAssertEqual(weekOfDayNames(at("2026-10-01T13:00:00Z"), at("2026-10-03T13:00:00Z"), utc).map(\.name), ["F 2", "S 3"])
    }

    func testADayBarAxisPrintsRoundNumbers() {
        XCTAssertEqual([67.6281, 3.5274, 2000, 2008.4, 950, 0.31, 0].map { dayBarsTop($0) }, [80, 4, 2000, 2400, 1000, 0.4, 1])
    }

    func testSearchNamesTheHubAPageBelongsTo() {
        let trends = searchJumpTargets(context.session).first { $0.route == "nutrition/trends" }
        XCTAssertEqual(trends?.parentLabel, "Nutrition")
    }

    func testThePeriodIsTheChosenDays() {
        func window(_ sel: TimeRangeSel) -> [String] {
            let w = nutritionTrendWindow(sel, "2026-10-20")
            return [w.start, w.end]
        }
        XCTAssertEqual(window(TimeRangeSel(preset: "7d")), ["2026-10-14", "2026-10-20"])
        XCTAssertEqual(window(TimeRangeSel(preset: "custom", start: "2026-10-09", end: "2026-10-02")), ["2026-10-02", "2026-10-09"])
        // A date still being typed is not a period.
        XCTAssertEqual(window(TimeRangeSel(preset: "custom", start: "2026-02-30", end: "2026-10-02"))[1], "2026-10-20")
    }

    func testTheTrendsPageIsItsOwnDestinationNotAPerson() {
        XCTAssertEqual(navigationOwnerRoute("nutrition/trends"), "nutrition/trends")
        XCTAssertNil(explicitMemberId(in: "nutrition/trends"))
        XCTAssertNil(routeReplacingMember("nutrition/trends", with: "mem-1"))
        XCTAssertEqual(explicitMemberId(in: "nutrition/mem-1"), "mem-1")
        XCTAssertEqual(routeGateFlag("nutrition/trends"), "nutrition")
        XCTAssertTrue(Dest.NutritionHub.ownsRoute("nutrition/trends"))
    }

    private func stub(food: String, foodStatus: Int = 200) {
        let today = today()
        let water = #"[{"id":"w1","member_id":"m","metric_type":"other","custom_metric":"hydration","unit":"ml","measured_at":"\#(civilNoonIso(today))","value":1640,"original_unit":"ml","canonical_value":1640,"canonical_unit":"ml","normalization_status":"canonical"}]"#
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            if path.hasSuffix("/food-entries") { return .init(status: foodStatus, contentType: "application/json", body: food) }
            let body: String
            if path.hasSuffix("/nutrition-goal") || path.contains("/nutrition-goals/") {
                body = #"{"member_id":"m","calorie_target":2000,"protein_g":100,"carbs_g":250,"fat_g":70,"water_target_ml":2000,"dri_preset":"eu","nutrient_targets":{}}"#
            } else if path.hasSuffix("/measurements") { body = water }
            else if path.hasSuffix("/usage") { body = #"{"members_used":1,"member_seats":10,"storage_used_bytes":0,"storage_quota_bytes":1000000,"preferred_taxonomy":"none"}"# }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }

    private func host(_ onLogFood: @escaping () -> Void = {}) -> DecimalFormHost<AnyView> {
        let context = self.context!
        return DecimalFormHost(AnyView(NutritionTrendsScreen(vm: context.vm, session: context.session, onLogFood: onLogFood)
            .environment(\.currentFeatureSession, { context.session })))
    }

    private func labels(_ host: DecimalFormHost<AnyView>) -> [String] {
        host.accessibleObjects.compactMap(\.accessibilityLabel)
    }

    func testLoggedFoodShowsARowPerNutrientAndOneOpenChart() async throws {
        let today = today(), before = addDays(today, -1)
        func entry(_ id: String, _ day: String, _ kcal: Int, _ protein: Int) -> String {
            #"{"id":"\#(id)","member_id":"m","logged_on":"\#(day)","meal":"lunch","name":"Fixture","quantity":1,"serving_unit":"g","nutrients":{"calories":\#(kcal),"protein_g":\#(protein),"carbs_g":240,"fat_g":66}}"#
        }
        stub(food: "[\(entry("a", today, 1980, 92)),\(entry("b", before, 1200, 40))]")
        let host = host()
        defer { host.close() }
        try await host.waitFor { self.labels(host).contains { $0.hasPrefix("Calories (kcal). ") } }
        add(host.picture("trends-logged"))
        let chart = try XCTUnwrap(labels(host).first { $0.hasPrefix("Calories (kcal). ") })
        XCTAssertTrue(chart.contains("1,980 kcal, on target"), chart)
        XCTAssertTrue(chart.contains("1,200 kcal"), chart)
        XCTAssertFalse(chart.contains("1,200 kcal, on target"), chart)
        XCTAssertTrue(labels(host).contains { $0.contains("2 of 7") && $0.contains("days logged") })
        XCTAssertTrue(labels(host).contains { $0.contains("1 of 2") && $0.contains("within calorie target") })
        XCTAssertTrue(labels(host).contains { $0.contains("Calories") && $0.contains("1,590 kcal") })

        // One chart at a time: opening a row closes the last one.
        let protein = try XCTUnwrap(labels(host).first { $0.hasPrefix("Protein") })
        try await host.activate(protein)
        try await host.waitFor { self.labels(host).contains { $0.hasPrefix("Protein (g). ") } }
        XCTAssertFalse(labels(host).contains { $0.hasPrefix("Calories (kcal). ") })
        add(host.picture("trends-protein"))
    }

    func testAnEmptyPeriodOffersToLogFoodAndKeepsWater() async throws {
        stub(food: "[]")
        var opened = false
        let host = host { opened = true }
        defer { host.close() }
        try await host.waitFor { self.labels(host).contains("No food logged in these 7 days") }
        XCTAssertFalse(labels(host).contains { $0.contains("average") && !$0.contains("on average") })
        XCTAssertTrue(labels(host).contains("1.64 L on average"))
        add(host.picture("trends-empty"))
        try await host.activate("Log food")
        XCTAssertTrue(opened)
    }

    func testSwitchingPersonNeverShowsTheLastPersonsWater() async throws {
        let noon = civilNoonIso(today())
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            guard path.hasSuffix("/measurements") else {
                let goal = #"{"member_id":"m","calorie_target":2000,"protein_g":100,"carbs_g":250,"fat_g":70,"water_target_ml":2000,"dri_preset":"eu","nutrient_targets":{}}"#
                return .init(status: 200, contentType: "application/json", body: path.contains("/nutrition-goal") ? goal : "[]")
            }
            let other = request.url!.query?.contains("member_id=m2") == true
            let ml = other ? 500 : 1640
            let row = #"[{"id":"w\#(ml)","member_id":"\#(other ? "m2" : "m")","metric_type":"other","custom_metric":"hydration","unit":"ml","measured_at":"\#(noon)","value":\#(ml),"original_unit":"ml","canonical_value":\#(ml),"canonical_unit":"ml","normalization_status":"canonical"}]"#
            return .init(status: 200, contentType: "application/json", body: row, delay: other ? 3 : 0)
        }
        ActivePerson.shared.memberId = "m"
        let host = host()
        defer { host.close() }
        try await host.waitFor { self.labels(host).contains("1.64 L on average") }
        ActivePerson.shared.memberId = "m2"
        try await Task.sleep(for: .milliseconds(500))
        for _ in 0..<10 {
            XCTAssertFalse(labels(host).contains("1.64 L on average"))
            try await Task.sleep(for: .milliseconds(100))
        }
        try await host.waitFor { self.labels(host).contains("500 ml on average") }
    }

    func testAFailedFoodReadIsNotAnEmptyDiary() async throws {
        stub(food: #"{"detail":"nope"}"#, foodStatus: 400)
        let host = host()
        defer { host.close() }
        try await host.waitFor { self.labels(host).contains { $0.hasPrefix("Couldn't load your nutrition history") } }
        XCTAssertFalse(labels(host).contains { $0.hasPrefix("No food logged") })
    }
}
