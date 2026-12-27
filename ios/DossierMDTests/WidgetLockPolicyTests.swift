import XCTest
@testable import DossierMD

/// Twin: Android WidgetLockPolicyTest.kt. The harness executes these same vectors on Linux.
final class WidgetLockPolicyTests: XCTestCase {
    func testBothClocksMustPermitDisclosure() throws {
        let background = LockClock(wallMs: 1_000_000, monotonicMs: 10_000, bootId: "boot-1")
        let deadline = appLockDeadline(background, timeoutMinutes: 1)
        let inside = LockClock(wallMs: 1_059_999, monotonicMs: 69_999, bootId: "boot-1")
        XCTAssertFalse(deadline.isDue(inside))
        XCTAssertEqual(widgetMode(lockArmed: true, hasSession: true, onKeyguard: true, lockScreenDetail: true,
                                  lockDeadline: deadline, clock: inside), .FULL)
        XCTAssertTrue(canWriteFromWidget(lockArmed: true, hasSession: true, lockDeadline: deadline, clock: inside))
        for clock in [
            LockClock(wallMs: 999_999, monotonicMs: 69_999, bootId: "boot-1"),
            LockClock(wallMs: 1_010_000, monotonicMs: 70_000, bootId: "boot-1"),
            LockClock(wallMs: 1_060_000, monotonicMs: 69_999, bootId: "boot-1"),
            LockClock(wallMs: 1_059_999, monotonicMs: 0, bootId: "boot-2"),
            LockClock(wallMs: 1_059_999, monotonicMs: 69_999, bootId: nil)
        ] {
            XCTAssertTrue(deadline.isDue(clock))
            XCTAssertEqual(widgetMode(lockArmed: true, hasSession: true, onKeyguard: true, lockScreenDetail: true,
                                      lockDeadline: deadline, clock: clock), .LOCKED)
            XCTAssertEqual(widgetMode(lockArmed: true, hasSession: true, onKeyguard: false, lockScreenDetail: true,
                                      lockDeadline: deadline, clock: clock, pinLock: false), .FULL)
            XCTAssertFalse(canWriteFromWidget(lockArmed: true, hasSession: true, lockDeadline: deadline, clock: clock))
        }
        XCTAssertTrue(appLockDeadline(LockClock(wallMs: 1_000_000, monotonicMs: 10_000, bootId: nil), timeoutMinutes: 1).isDue(inside))
        let restarted = try JSONDecoder().decode(AppLockDeadline.self, from: JSONEncoder().encode(deadline))
        XCTAssertEqual(restarted, deadline)
        XCTAssertTrue(restarted.isDue(LockClock(wallMs: 1_010_000, monotonicMs: 70_000, bootId: "boot-1")))
    }

    func testChangingTimeoutWhileBackgroundedUsesTheOriginalMoment() {
        let bg = LockClock(wallMs: 1_000_000, monotonicMs: 10_000, bootId: "boot-1")
        XCTAssertFalse(appLockDeadline(bg, timeoutMinutes: 5).isDue(bg))
        XCTAssertTrue(appLockDeadline(bg, timeoutMinutes: 0).isDue(bg))
    }

    func testEveryLockRetiresOlderUnlockAttempts() {
        var lifecycle = UnlockLifecycle()
        let attempt = lifecycle.epoch
        lifecycle.lock()
        XCTAssertFalse(lifecycle.isCurrent(attempt))
        let whileLocked = lifecycle.epoch
        lifecycle.lock()
        XCTAssertFalse(lifecycle.isCurrent(whileLocked))
        XCTAssertTrue(lifecycle.isCurrent(lifecycle.epoch))
    }

    func testGenerationRetiredByTeardownRejectsTheOldIntent() {
        XCTAssertFalse(widgetGenerationIsCurrent("before-logout", "after-logout"))
        XCTAssertFalse(widgetGenerationIsCurrent(nil, "after-logout"))
        XCTAssertTrue(widgetGenerationIsCurrent("after-logout", "after-logout"))
    }
    func testMonotonicGoingBackwardsMustFailClosed() {
        let deadline = appLockDeadline(LockClock(wallMs: 1_000_000, monotonicMs: 10_000, bootId: "boot-1"), timeoutMinutes: 1)
        let clock = LockClock(wallMs: 1_010_000, monotonicMs: 9_999, bootId: "boot-1")
        XCTAssertTrue(deadline.isDue(clock))
        XCTAssertEqual(widgetMode(lockArmed: true, hasSession: true, onKeyguard: true, lockScreenDetail: true,
                                  lockDeadline: deadline, clock: clock), .LOCKED)
        XCTAssertFalse(canWriteFromWidget(lockArmed: true, hasSession: true, lockDeadline: deadline, clock: clock))
    }

    func testRecordWithoutBackgroundMonotonicReadingDecodesClosed() throws {
        let json = #"{"backgroundedAtMs":1000000,"wallDueAtMs":1060000,"monotonicDueAtMs":70000,"bootId":"boot-1"}"#
        let record = try JSONDecoder().decode(AppLockDeadline.self, from: Data(json.utf8))
        XCTAssertTrue(record.isDue(LockClock(wallMs: 1_010_000, monotonicMs: 20_000, bootId: "boot-1")))
    }

}
