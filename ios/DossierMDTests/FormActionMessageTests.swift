import XCTest
@testable import DossierMD

/// Twin of EventSaveFeedbackTest: offline gates network submission, never local proposal edits.
final class FormActionMessageTests: XCTestCase {
    func testKnownOfflineNetworkFormExplainsWhySaveIsUnavailable() {
        XCTAssertEqual(networkFormBlockReason(offline: true), "Saving needs a connection. Your draft stays here.")
        XCTAssertNil(networkFormBlockReason(offline: false))
    }

    func testLocalDraftEditingDoesNotRequireAConnection() {
        XCTAssertNil(networkFormBlockReason(offline: true, localOnly: true))
    }
}
