import XCTest
@testable import DossierMD

/// One condition, once, per person. Twin of web `conditionIdentity.test.ts`, Android
/// `ConditionIdentityTest.kt` and backend `tests/test_condition_duplicates.py` (same vectors).
final class ConditionIdentityTests: XCTestCase {
    private func row(_ id: String = "1", type: String = "condition", ended: String? = nil) -> RecordOut {
        RecordOut(id: id, member_id: "m1", record_type: type, ended_on: ended, title: "Asthma")
    }

    func testNormalisesTheName() {
        XCTAssertEqual(normaliseConditionName("  Type\u{00A0} 1   DIABETES "), "type 1 diabetes")
    }

    func testASharedCodeDecidesElseTheName() {
        let a = conditionKey("Type 1 diabetes", codeSystem: "icd10", code: "E10")
        XCTAssertTrue(sameCondition(a, conditionKey("Diabetes, type 1", codeSystem: "icd10", code: "e10")))
        XCTAssertFalse(sameCondition(a, conditionKey("Type 1 diabetes", codeSystem: "icd10", code: "E11")))
        XCTAssertTrue(sameCondition(a, conditionKey(" type 1  DIABETES", codeSystem: nil, code: nil)))
        XCTAssertFalse(sameCondition(conditionKey("", codeSystem: nil, code: nil), conditionKey("", codeSystem: nil, code: nil)))
    }

    func testMatchesOnlyAnActiveCondition() {
        XCTAssertEqual(activeConditionMatch([row()], title: "asthma", codeSystem: nil, code: nil)?.id, "1")
        XCTAssertNil(activeConditionMatch([row(ended: "2020-01-01")], title: "asthma", codeSystem: nil, code: nil))
        XCTAssertNil(activeConditionMatch([row(type: "allergy")], title: "asthma", codeSystem: nil, code: nil))
    }

    func testCanonicallyEquivalentNamesMatch() {
        XCTAssertEqual(normaliseConditionName("Cafe\u{0301}"), normaliseConditionName("Caf\u{00E9}"))
    }

    func testAnEndDateInTheFutureIsStillActiveAndAResolvedNewRecordDuplicatesNothing() {
        let today = "2026-11-04"
        XCTAssertEqual(activeConditionMatch([row(ended: "2026-12-01")], title: "asthma", codeSystem: nil, code: nil, newEndedOn: nil, today: today)?.id, "1")
        XCTAssertNil(activeConditionMatch([row(ended: "2026-11-04")], title: "asthma", codeSystem: nil, code: nil, newEndedOn: nil, today: today))
        XCTAssertNil(activeConditionMatch([row()], title: "asthma", codeSystem: nil, code: nil, newEndedOn: "2015-06-01", today: today))
        XCTAssertEqual(activeConditionMatch([row()], title: "asthma", codeSystem: nil, code: nil, newEndedOn: "2027-01-01", today: today)?.id, "1")
    }

    func testPicksTheOldestCopyByDiagnosisDate() {
        func dated(_ id: String, _ on: String?) -> RecordOut {
            RecordOut(id: id, member_id: "m1", record_type: "condition", occurred_on: on, title: "Asthma")
        }
        let list = [dated("new", "2024-01-01"), dated("undated", nil), dated("old", "2010-05-05")]
        XCTAssertEqual(activeConditionMatch(list, title: "Asthma", codeSystem: nil, code: nil)?.id, "old")
        XCTAssertEqual(activeConditionMatch([dated("a", nil), dated("b", nil)], title: "Asthma", codeSystem: nil, code: nil)?.id, "b")
    }

    func testCopyIsByteIdenticalAcrossClients() {
        XCTAssertEqual(conditionExistsCopy("Alex"), "Alex already has this condition on their record.")
        XCTAssertEqual(ALREADY_ADDED_LABEL, "Already added")
        XCTAssertEqual(CONDITION_EXISTS_MESSAGE, "That condition is already on this person's record.")
    }
}
