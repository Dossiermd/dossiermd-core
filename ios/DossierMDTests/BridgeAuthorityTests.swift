import XCTest
@testable import DossierMD

// ↔ web MoveOutDialog/ConnectionLinks tests / Android BridgeAuthorityTest.kt.
final class BridgeAuthorityTests: XCTestCase {
    func testPendingCopyRequiresBothRealConfirmations() {
        XCTAssertEqual(BRIDGE_REQUEST_LABEL, "Send a connection request")
        XCTAssertEqual(BRIDGE_REQUEST_HINT, "The other family must accept the request and confirm the person before sharing starts.")
        XCTAssertEqual(bridgeRequestMessage("c1"), "Connection request sent. Sharing starts after both confirmations.")
        XCTAssertNil(bridgeRequestMessage(nil))
    }
    func testSuggestionNeverLabelsItselfLinked() {
        XCTAssertEqual(bridgeLinkStatus("pending", "f1", "f1"), "Needs your confirmation")
        XCTAssertEqual(bridgeLinkStatus("pending", "f2", "f1"), "Waiting to confirm")
        XCTAssertEqual(bridgeLinkStatus("confirmed", "f1", "f1"), "Linked")
    }
    func testLocalBridgeRefusalsKeepTheSession() {
        for status in [404, 409] {
            for detail in ["Connection unavailable", "connection_unavailable", "measurement correction unavailable"] {
                let error = ApiError.http(status: status, body: "{\"detail\":\"\(detail)\"}", contentType: "application/json")
                XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
                XCTAssertFalse(OfflinePolicy.isApiRejection(error))
            }
        }
    }

}
