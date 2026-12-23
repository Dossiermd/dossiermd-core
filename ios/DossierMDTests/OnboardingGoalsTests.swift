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

    private func context(_ value: Any?) throws -> GoalContext {
        let o = try XCTUnwrap(value as? [String: Any])
        return GoalContext(
            canManage: try XCTUnwrap(o["canManage"] as? Bool),
            soloMembers: try XCTUnwrap(o["soloMembers"] as? Bool),
            soloUsers: try XCTUnwrap(o["soloUsers"] as? Bool),
            emailInEnabled: try XCTUnwrap(o["emailInEnabled"] as? Bool),
            medicationsEnabled: try XCTUnwrap(o["medicationsEnabled"] as? Bool),
            labsEnabled: try XCTUnwrap(o["labsEnabled"] as? Bool),
            documentsEnabled: try XCTUnwrap(o["documentsEnabled"] as? Bool))
    }

    func testIdsCopyAndFollowUpTableMatchTheFixture() throws {
        let f = try fixture()
        XCTAssertEqual(GOAL_IDS, try strings(f["goal_ids"]))
        let copy = try XCTUnwrap(f["copy"] as? [String: [String: String]])
        XCTAssertEqual(Set(copy.keys), Set(GOAL_COPY.keys))
        for (id, c) in GOAL_COPY {
            XCTAssertEqual(copy[id]?["title"], c.title, id)
            XCTAssertEqual(copy[id]?["blurb"], c.blurb, id)
        }
        let table = try XCTUnwrap(f["follow_ups"] as? [String: [String]])
        XCTAssertEqual(table, GOAL_FOLLOW_UPS)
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
            XCTAssertEqual(availableGoals(try context(row["ctx"])), try strings(row["expected"]),
                           row["id"] as? String ?? "")
        }
    }

    func testFollowUpKeysVectors() throws {
        for row in try rows(try fixture(), "follow_up_keys") {
            XCTAssertEqual(followUpKeys(try strings(row["goals"]), try context(row["ctx"])),
                           try strings(row["expected"]), row["id"] as? String ?? "")
        }
    }
}
