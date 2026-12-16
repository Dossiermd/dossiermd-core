import XCTest
@testable import DossierMD

// TWIN vectors: web lib/twoFactorRecovery.test.ts ↔ Android ui/TwoFactorRecoveryTest.kt.
final class TwoFactorRecoveryTests: XCTestCase {
    private func cases() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "auth_messages_v1", withExtension: "json"))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        return try XCTUnwrap(object["twoFactorRecoveryCases"] as? [String: Any])
    }

    func testFinishNeedsTheShownGenerationAndTheCheckbox() throws {
        for row in try XCTUnwrap(try cases()["canFinish"] as? [[String: Any]]) {
            var step = recoveryStepFrom(["a"], row["generation"] as? String)
            step.saved = try XCTUnwrap(row["saved"] as? Bool)
            step.phase = try XCTUnwrap(RecoveryPhase(rawValue: try XCTUnwrap(row["phase"] as? String)))
            let expected = try XCTUnwrap(row["canFinish"] as? Bool)
            XCTAssertEqual(canFinish(step), expected, "\(row)")
            let body = acknowledgeBody(step)
            if expected {
                XCTAssertEqual(body?.recovery_generation, row["generation"] as? String)
                XCTAssertEqual(body?.saved, true)
            } else {
                XCTAssertNil(body)
            }
        }
    }

    func testAcknowledgementAnswersKeepOrDiscardTheCodes() throws {
        for row in try XCTUnwrap(try cases()["afterAcknowledge"] as? [[String: Any]]) {
            var step = recoveryStepFrom(["a", "b"], "g2")
            step.saved = true
            let next = afterAcknowledge(step, status: try XCTUnwrap(row["status"] as? Int))
            XCTAssertEqual(next.phase.rawValue, row["phase"] as? String, "\(row)")
            XCTAssertEqual(!next.codes.isEmpty, row["keepsCodes"] as? Bool, "\(row)")
            XCTAssertEqual(next.generation, "g2")
        }
    }

    func testStepIsRedactedAndStartsUnchecked() {
        let step = recoveryStepFrom(["secret-code"], nil)
        XCTAssertEqual(step.description, "RecoveryStep([redacted])")
        XCTAssertFalse(step.saved)
        XCTAssertNil(step.generation)
    }
}
