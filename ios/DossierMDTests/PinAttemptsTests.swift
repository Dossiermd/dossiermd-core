import XCTest
@testable import DossierMD

// Twin: Android PinAttemptsTest.kt (same vectors).
final class PinAttemptsTests: XCTestCase {
    func testWrongPinsWaitLongerAfterTheFreeAttempts() {
        XCTAssertEqual((0...13).map(pinLockoutSeconds), [0, 0, 0, 0, 0, 30, 60, 120, 240, 480, 960, 1920, 3600, 3600])
        XCTAssertEqual(pinLockoutSeconds(1000), 3600)
    }

    func testTheWaitMessageRoundsMinutesUp() {
        XCTAssertEqual(pinWaitMessage(30), "Too many incorrect PINs. Try again in 30 seconds.")
        XCTAssertEqual(pinWaitMessage(60), "Too many incorrect PINs. Try again in 1 minute.")
        XCTAssertEqual(pinWaitMessage(61), "Too many incorrect PINs. Try again in 2 minutes.")
    }

    func testTheStoreCountsAndResets() throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "PinAttemptsTests"))
        defaults.removePersistentDomain(forName: "PinAttemptsTests")
        let store = PinAttemptStore(defaults: defaults)
        for _ in 0..<4 { XCTAssertEqual(store.recordFailure(nowMs: 1_000), 0) }
        XCTAssertEqual(store.recordFailure(nowMs: 1_000), 30)
        XCTAssertEqual(store.waitSeconds(nowMs: 1_000), 30)
        XCTAssertEqual(store.waitSeconds(nowMs: 31_000), 0)
        store.reset()
        XCTAssertEqual(store.recordFailure(nowMs: 1_000), 0)
    }
}
