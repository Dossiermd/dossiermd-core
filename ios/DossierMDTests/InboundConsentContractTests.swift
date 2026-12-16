import XCTest
@testable import DossierMD

// TWIN: Android InboundConsentContractTest.kt.
final class InboundConsentContractTests: XCTestCase {
    func testConsentRequestPreservesFingerprintAndPreviousBinding() throws {
        let request = InboundAddressAction(action: "rotate", processor_consent:
            InboundProcessorConsent(accepted: true, version: "v1", fingerprint: String(repeating: "e", count: 64)),
            previous_address_id: "old")
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        XCTAssertEqual(json["previous_address_id"] as? String, "old")
        let consent = try XCTUnwrap(json["processor_consent"] as? [String: Any])
        XCTAssertEqual(consent["fingerprint"] as? String, String(repeating: "e", count: 64))
        XCTAssertEqual(consent["accepted"] as? Bool, true)
    }

    func testOldServerNeverSuppliesSetupAuthority() throws {
        let state = try JSONDecoder().decode(InboundAddressOut.self, from: Data(#"{"enabled":false,"attachments_scanned":false}"#.utf8))
        XCTAssertFalse(state.setup_available)
        XCTAssertFalse(state.consent_current)
        XCTAssertNil(state.processor_policy)
        XCTAssertEqual(try JSONDecoder().decode(InboxCountsOut.self, from: Data("{}".utf8)).paused, 0)
        XCTAssertEqual(try JSONDecoder().decode(InboxCountsOut.self, from: Data(#"{"paused":1,"processing":0}"#.utf8)).paused, 1)
    }
}
