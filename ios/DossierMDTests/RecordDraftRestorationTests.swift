import XCTest
@testable import DossierMD

/// Twin: Android RecordDraftRestorationTest's real restored-form regression.
final class RecordDraftRestorationTests: XCTestCase {
    func testRestoredPrivacyChoiceWinsOverAFreshDefaultRead() {
        XCTAssertTrue(keepPrivateAfterSeed(.loaded(false), current: true, touched: true))
    }
}
