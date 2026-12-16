import XCTest
@testable import DossierMD

final class CycleNetworkGateTests: XCTestCase {
    func testNewDaysCanQueueButExistingDayEditsRequireAConnection() {
        XCTAssertTrue(cycleDaySubmitAllowed(false, true))
        XCTAssertTrue(cycleDaySubmitAllowed(false, false))
        XCTAssertTrue(cycleDaySubmitAllowed(true, false))
        XCTAssertFalse(cycleDaySubmitAllowed(true, true))
    }
}
