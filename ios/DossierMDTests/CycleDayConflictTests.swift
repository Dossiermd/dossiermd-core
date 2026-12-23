import XCTest
@testable import DossierMD

// TWIN: Android ui/CycleDayConflictTest.kt ↔ web src/pages/CyclePage.test.tsx; the copy is
// pinned against the server's message by tests/test_cycle_day_conflict.py.
final class CycleDayConflictTests: XCTestCase {
    private let conflict = #"{"detail":{"code":"cycle_day_conflict","message":"x"}}"#

    private func http(_ status: Int, _ body: String, contentType: String = "application/json") -> ApiError {
        .http(status: status, body: body, contentType: contentType, requestId: nil, retryAfterSeconds: nil)
    }

    func testOnlyDossierMDsOwnCycleDayConflictIsOne() {
        XCTAssertTrue(isCycleDayConflict(http(409, conflict)))
        XCTAssertFalse(isCycleDayConflict(http(409, conflict, contentType: "text/html")))
        XCTAssertFalse(isCycleDayConflict(http(422, conflict)))
        XCTAssertFalse(isCycleDayConflict(http(409, #"{"detail":"idempotency key reused"}"#)))
        XCTAssertFalse(isCycleDayConflict(URLError(.notConnectedToInternet)))
    }

    func testTheCopyIsByteIdentical() {
        XCTAssertEqual(CYCLE_DAY_CONFLICT, "This day changed on another device. Review it before saving.")
        XCTAssertEqual(CYCLE_DAY_DELETE_CONFLICT, "This day changed on another device. Review it before deleting.")
        XCTAssertEqual(CYCLE_DAY_SENDING, "Your last save of this day hasn't sent yet.")
    }
}
