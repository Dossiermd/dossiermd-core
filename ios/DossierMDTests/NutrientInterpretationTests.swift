import XCTest
@testable import DossierMD

/// The single shared fixture also drives Python, web and Kotlin.
final class NutrientInterpretationTests: XCTestCase {
    private struct Expected: Decodable {
        let status: String
        let amount: Double?
        let reason: String
        let reference_amount: Double?
        let reference_scope: String?
    }
    private struct Case: Decodable {
        let id: String
        let key: String
        let context: ReferenceContext
        let evidence: IntakeEvidence
        let basis: String
        let age_band: String?
        let expected: Expected
    }
    private struct Vectors: Decodable {
        let version: String
        let references: [NutrientUpperLimitReference]
        let upper_cases: [Case]
    }
    private func vectors() throws -> Vectors {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(
            forResource: "nutrient_interpretation", withExtension: "json"
        ))
        return try JSONDecoder().decode(Vectors.self, from: Data(contentsOf: url))
    }

    func testReferenceDescriptorMatchesReviewableLiterals() throws {
        let fixture = try vectors()
        XCTAssertEqual(UPPER_LIMIT_VERSION, fixture.version)
        XCTAssertEqual(NUTRIENT_UPPER_LIMITS, fixture.references)
    }

    func testUpperLimitLiteralVectors() throws {
        for c in try vectors().upper_cases {
            XCTAssertEqual(ageBand(c.context), c.age_band, c.id)
            let result = nutrientUpperLimit(c.key, c.context, c.evidence, c.basis)
            XCTAssertEqual(result.basis, c.basis, c.id)
            XCTAssertEqual(result.status, c.expected.status, c.id)
            XCTAssertEqual(result.amount, c.expected.amount, c.id)
            XCTAssertEqual(result.reason, c.expected.reason, c.id)
            XCTAssertEqual(result.reference?.amount, c.expected.reference_amount, c.id)
            XCTAssertEqual(result.reference?.scope, c.expected.reference_scope, c.id)
        }
    }

    func testExplicitFrozenReferencesDoNotSelectBundledRows() throws {
        let c = try XCTUnwrap(vectors().upper_cases.first)
        let result = nutrientUpperLimit(c.key, c.context, c.evidence, c.basis, references: [])
        XCTAssertEqual(result.status, "not_established")
        XCTAssertEqual(result.reason, "no_reference")
        XCTAssertNil(result.reference)
        XCTAssertEqual(effectiveTargets(nil, "US")["vitamin_d_iu"], 800)
        XCTAssertEqual(effectiveTargets(nil, "GB")["vitamin_d_iu"], 200)
        XCTAssertEqual(effectiveTargets(nil, "NP")["vitamin_d_iu"], 600)
        let goal = NutritionGoalOut(member_id: "m", nutrient_targets: ["vitamin_d_iu": 10000])
        XCTAssertEqual(effectiveTargets(goal, "US")["vitamin_d_iu"], 10000)
        XCTAssertEqual(nutrientUpperLimit(c.key, c.context, c.evidence, c.basis).reference?.amount, 4000)
        XCTAssertEqual(ReferenceContext(as_of: "2026-10-16").population, "unknown")
    }

    // Existing web nutrition.test.ts / Android TwinLogicTest goal vectors, verbatim.
    func testNutrientStatusAndGapMatchGoalTwins() {
        XCTAssertEqual(nutrientStatus("sodium_mg", 2000, 2300, true), "met")
        XCTAssertEqual(nutrientStatus("sodium_mg", 2300, 2300, true), "met")
        XCTAssertEqual(nutrientStatus("sodium_mg", 2400, 2300, true), "over")
        XCTAssertEqual(nutrientStatus("cholesterol_mg", 0, 300, false), "untracked")
        XCTAssertEqual(nutrientStatus("cholesterol_mg", 0, 300, true), "met")
        XCTAssertEqual(nutrientStatus("calcium_mg", 800, 800, true), "met")
        XCTAssertEqual(nutrientStatus("calcium_mg", 720, 800, true), "met")
        XCTAssertEqual(nutrientStatus("calcium_mg", 600, 800, true), "partial")
        XCTAssertEqual(nutrientStatus("calcium_mg", 400, 800, true), "partial")
        XCTAssertEqual(nutrientStatus("calcium_mg", 100, 800, true), "low")
        XCTAssertEqual(nutrientStatus("calcium_mg", 0, 800, false), "untracked")
        XCTAssertEqual(nutrientStatus("zinc_mg", 5, nil, true), "met")
        XCTAssertEqual(nutrientStatus("zinc_mg", 5, 0, true), "met")
        XCTAssertEqual(nutrientGap("calcium_mg", 600, 800), 200)
        XCTAssertEqual(nutrientGap("calcium_mg", 900, 800), 0)
        XCTAssertEqual(nutrientGap("sodium_mg", 2500, 2300), 200)
        XCTAssertEqual(nutrientGap("sodium_mg", 1000, 2300), 0)
        XCTAssertEqual(nutrientGap("iron_mg", 5, nil), 0)
    }

    func testLowNutrientsExcludeLimitsAndUndeclaredAndSortWorstFirst() {
        XCTAssertEqual(lowNutrients(
            ["calcium_mg": 200, "magnesium_mg": 300, "zinc_mg": 9],
            ["calcium_mg": 800, "magnesium_mg": 375, "zinc_mg": 10], { _ in true }
        ), ["calcium_mg", "magnesium_mg"])
        XCTAssertEqual(lowNutrients(
            ["sodium_mg": 0, "calcium_mg": 0], ["sodium_mg": 2300, "calcium_mg": 800], { _ in false }
        ), [])
        XCTAssertEqual(lowNutrients(
            ["calcium_mg": 100, "magnesium_mg": 250, "sodium_mg": 3000, "zinc_mg": 0],
            ["calcium_mg": 800, "magnesium_mg": 400, "sodium_mg": 2300, "zinc_mg": 11], { $0 != "zinc_mg" }
        ), ["calcium_mg", "magnesium_mg"])
    }

    private func entry(_ day: String, _ calories: Double) -> FoodEntryOut {
        FoodEntryOut(id: "e", member_id: "m", logged_on: day, meal: "lunch", name: "Food",
                     nutrients: Nutrients(calories: calories))
    }

    func testDailyTotalsZeroFillUnloggedDaysAndSumBeforeDisplayRounding() {
        let days = dailyTotals([entry("2026-08-03", 500)], "2026-08-01", "2026-08-03")
        XCTAssertEqual(days.map(\.day), ["2026-08-01", "2026-08-02", "2026-08-03"])
        XCTAssertEqual(days.map(\.logged), [false, false, true])
        XCTAssertEqual(days[0].nutrients, Nutrients().byKey())
        XCTAssertEqual(days[2].nutrients["calories"], 500)
        XCTAssertEqual(dailyTotals([entry("2026-08-01", 300), entry("2026-08-01", 250)],
                                  "2026-08-01", "2026-08-01")[0].nutrients["calories"], 550)
        XCTAssertEqual(dailyTotals([entry("2026-08-01", 100.05), entry("2026-08-01", 100.02)],
                                  "2026-08-01", "2026-08-01")[0].nutrients["calories"], 200.1)
        XCTAssertEqual(dailyTotals([], "2026-08-30", "2026-09-01").map(\.day),
                       ["2026-08-30", "2026-08-31", "2026-09-01"])
    }

    func testDayWithinTargetAndConsistencyMatchGoalTwins() {
        for value in [2000.0, 1800, 2200] {
            XCTAssertTrue(dayWithinTarget(["calories": value], ["calories": 2000], "calories"))
        }
        for value in [1700.0, 2400] {
            XCTAssertFalse(dayWithinTarget(["calories": value], ["calories": 2000], "calories"))
        }
        XCTAssertTrue(dayWithinTarget(["sodium_mg": 2300], ["sodium_mg": 2300], "sodium_mg"))
        XCTAssertFalse(dayWithinTarget(["sodium_mg": 2500], ["sodium_mg": 2300], "sodium_mg"))
        XCTAssertTrue(dayWithinTarget(["fiber_g": 27], ["fiber_g": 28], "fiber_g"))
        XCTAssertFalse(dayWithinTarget(["fiber_g": 10], ["fiber_g": 28], "fiber_g"))
        XCTAssertFalse(dayWithinTarget(["calories": 2000], [:], "calories"))
        let days = dailyTotals([entry("2026-08-01", 2000), entry("2026-08-02", 3000)],
                               "2026-08-01", "2026-08-03")
        XCTAssertEqual(consistency(days, ["calories": 2000], "calories"),
                       Consistency(totalDays: 3, loggedDays: 2, withinTarget: 1))
    }

    // The same dose_cases / day_cases / planned_cases as web and Kotlin.
    private struct DoseCase: Decodable {
        let id: String
        let override: String?
        let dose: Double?
        let dose_unit: String?
        let expected: Double?
    }
    private struct DayCase: Decodable {
        let id: String
        let day: String
        let zone: String
        let foods: [FoodEvidence]
        let supplements: [SupplementOut]
        let intakes: [IntakeEvidenceRow]
        let complete: Bool
        let expected: IntakeEvidence
    }
    private struct PlannedCase: Decodable {
        let id: String
        let row: SupplementOut
        let day: String
        let zone: String
        let expected: Int?
    }
    private struct EvidenceVectors: Decodable {
        let dose_cases: [DoseCase]
        let day_cases: [DayCase]
        let planned_cases: [PlannedCase]
    }
    private func evidenceVectors() throws -> EvidenceVectors {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(
            forResource: "nutrient_interpretation", withExtension: "json"
        ))
        return try JSONDecoder().decode(EvidenceVectors.self, from: Data(contentsOf: url))
    }

    func testDoseRatioLiteralVectors() throws {
        for c in try evidenceVectors().dose_cases {
            XCTAssertEqual(nutrientDoseRatio(c.override, c.dose, c.dose_unit), c.expected, c.id)
        }
    }

    func testDatedEvidenceLiteralVectors() throws {
        for c in try evidenceVectors().day_cases {
            XCTAssertEqual(nutrientIntake(c.day, c.zone, c.foods, c.supplements, c.intakes, c.complete),
                           c.expected, c.id)
        }
    }

    func testPlannedDoseLiteralVectors() throws {
        for c in try evidenceVectors().planned_cases {
            XCTAssertEqual(plannedDoses(c.row, c.day, c.zone), c.expected, c.id)
        }
    }
}
