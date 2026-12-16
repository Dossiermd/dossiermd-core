import Foundation
import XCTest
@testable import DossierMD

// TWIN: Android RecoveryContractTest.kt.
final class RecoveryContractTests: XCTestCase {
    func testLegacyResponsesLeaveRecoveryStateUnknown() throws {
        let status = try JSONDecoder().decode(TwoFAStatus.self, from: Data(#"{"enabled":true}"#.utf8))
        XCTAssertNil(status.recovery_acknowledged)
        XCTAssertNil(status.recovery_codes_remaining)
        let enabled = try JSONDecoder().decode(TwoFAEnableResponse.self, from: Data(#"{"recovery_codes":["synthetic"]}"#.utf8))
        XCTAssertNil(enabled.recovery_generation)
        let device = try JSONDecoder().decode(DeviceOut.self, from: Data(#"{"id":"test","label":"Test","created_at":"2026-10-16T12:00:00Z","last_seen_at":"2026-10-18T12:00:00Z"}"#.utf8))
        XCTAssertNil(device.os_name)
        XCTAssertNil(device.browser_name)
    }

    func testNewResponsesAndAcknowledgementKeepSnakeCaseWireFields() throws {
        let generation = "00000000-0000-4000-8000-000000000001"
        let enabled = try JSONDecoder().decode(TwoFAEnableResponse.self, from: Data("{\"recovery_codes\":[],\"recovery_generation\":\"\(generation)\"}".utf8))
        XCTAssertEqual(enabled.recovery_generation, generation)
        let status = try JSONDecoder().decode(TwoFAStatus.self, from: Data(#"{"enabled":true,"recovery_acknowledged":false,"recovery_codes_remaining":10}"#.utf8))
        XCTAssertEqual(status.recovery_acknowledged, false)
        XCTAssertEqual(status.recovery_codes_remaining, 10)
        let request = TwoFARecoveryAcknowledgeRequest(recovery_generation: generation, saved: true)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        XCTAssertEqual(Set(object.keys), Set(["recovery_generation", "saved"]))
        XCTAssertEqual(object["recovery_generation"] as? String, generation)
        XCTAssertEqual(object["saved"] as? Bool, true)
    }
}
