import XCTest
@testable import DossierMD

// TWIN: shared vectors tests/fixtures/onboarding_goals_v1.json ↔ web onboardingGoals.test.ts
// ↔ Android OnboardingGoalsTest.kt.
final class OnboardingGoalsTests: XCTestCase {
    private func fixture() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: OnboardingGoalsTests.self)
            .url(forResource: "onboarding_goals_v1", withExtension: "json"))
        let object = try JSONSerialization.jsonObject(with: Data(contentsOf: url), options: [.fragmentsAllowed])
        return try XCTUnwrap(object as? [String: Any])
    }

    private func rows(_ fixture: [String: Any], _ key: String) throws -> [[String: Any]] {
        try XCTUnwrap(fixture[key] as? [[String: Any]])
    }

    private func strings(_ value: Any?) throws -> [String] {
        try XCTUnwrap(value as? [String])
    }

    private func context(_ value: Any?) throws -> StepContext {
        let o = try XCTUnwrap(value as? [String: Any])
        return StepContext(
            canManage: try XCTUnwrap(o["canManage"] as? Bool),
            soloMembers: try XCTUnwrap(o["soloMembers"] as? Bool),
            medicationsEnabled: try XCTUnwrap(o["medicationsEnabled"] as? Bool),
            labsEnabled: try XCTUnwrap(o["labsEnabled"] as? Bool),
            documentsEnabled: try XCTUnwrap(o["documentsEnabled"] as? Bool))
    }

    func testIdsCopyAndStepTableMatchTheFixture() throws {
        let f = try fixture()
        XCTAssertEqual(GOAL_IDS, try strings(f["goal_ids"]))
        for (key, ours) in [("copy", GOAL_COPY), ("step_copy", FIRST_STEP_COPY)] {
            let copy = try XCTUnwrap(f[key] as? [String: [String: String]])
            XCTAssertEqual(Set(copy.keys), Set(ours.keys))
            for (id, c) in ours {
                XCTAssertEqual(copy[id]?["title"], c.title, id)
                XCTAssertEqual(copy[id]?["blurb"], c.blurb, id)
            }
        }
        XCTAssertEqual(try XCTUnwrap(f["goal_steps"] as? [String: [String]]), GOAL_STEPS)
    }

    func testNormalizeGoalsVectors() throws {
        for row in try rows(try fixture(), "normalize") {
            let id = row["id"] as? String ?? ""
            // NSNull stands for JSON null; a non-array input must come back empty.
            let input: Any? = row["input"] is NSNull ? nil : row["input"]
            XCTAssertEqual(normalizeGoals(input), try strings(row["expected"]), id)
        }
    }

    func testAvailableGoalsVectors() throws {
        for row in try rows(try fixture(), "available") {
            XCTAssertEqual(availableGoals(soloMembers: try XCTUnwrap(row["soloMembers"] as? Bool)), try strings(row["expected"]),
                           row["id"] as? String ?? "")
        }
    }

    func testFirstStepVectors() throws {
        for row in try rows(try fixture(), "first_steps") {
            XCTAssertEqual(firstStepKeys(try strings(row["goals"]), try context(row["ctx"])),
                           try strings(row["expected"]), row["id"] as? String ?? "")
        }
    }
}
