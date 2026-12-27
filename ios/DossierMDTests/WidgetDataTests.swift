import XCTest
@testable import DossierMD

/// Twin: android/app/src/test/java/com/dossiermd/WidgetDataTest.kt.
final class WidgetDataTests: XCTestCase {
    // TWIN: TwinLogicTest.widget_private_regimen_names_are_neutral.
    @MainActor func testPrivateNamedInputsAreNeutralAfterRealSliceSerialization() throws {
        let items = try JSONDecoder().decode([SupplementOut].self, from: Data(#"""
        [{"id":"m1","member_id":"member-1","kind":"medication","name":"SECRET-HRT","dose":7.5,"dose_unit":"mg","notes":"Zinnia private reason","frequency":"daily","active":true,"exclude_from_processing":true},
         {"id":"s1","member_id":"member-1","kind":"supplement","name":"SECRET-SUPPLEMENT","dose":7.5,"dose_unit":"mg","notes":"Zinnia private reason","frequency":"daily","active":true,"exclude_from_processing":true},
         {"id":"p1","member_id":"member-1","name":"Vitamin D3","frequency":"daily","active":true}]
        """#.utf8))
        let slices = WidgetRefresh.medsSlices(items, today: "2026-09-07")
        // Use the app module's types: this target also compiles the extension's DTOs.
        var snapshot = DossierMD.WidgetSnapshot()
        snapshot.meds = slices.meds; snapshot.doses = slices.doses
        let serialized = String(decoding: try JSONEncoder().encode(snapshot), as: UTF8.self)
        for sentinel in ["SECRET-HRT", "SECRET-SUPPLEMENT", "7.5", "Zinnia private reason"] {
            XCTAssertFalse(serialized.contains(sentinel))
        }
        for label in ["Medication reminder", "Supplement reminder", "Vitamin D3"] {
            XCTAssertTrue(serialized.contains(label))
        }
    }

    func testBackgroundTimeoutHidesLockScreenWidgetsAndRefusesTapsWithLiveTokens() {
        let backgrounded: Int64 = 1_000_000
        for minutes in [0, 1, 5, 15] {
            let due = appLockDueAt(backgroundedAtMs: backgrounded, timeoutMinutes: minutes)
            XCTAssertEqual(due, backgrounded + Int64(minutes) * 60_000)
            for now in [due, due + 1] {
                XCTAssertEqual(widgetMode(lockArmed: true, hasSession: true, onKeyguard: true,
                                          lockScreenDetail: true, lockDueAtMs: due, nowMs: now), .LOCKED)
                XCTAssertEqual(widgetMode(lockArmed: true, hasSession: true, onKeyguard: false,
                                          lockScreenDetail: true, lockDueAtMs: due, nowMs: now, pinLock: false), .FULL)
                XCTAssertFalse(canWriteFromWidget(lockArmed: true, hasSession: true, lockDueAtMs: due, nowMs: now))
            }
        }
    }

    func testAnArmedSessionInsideItsTimeoutRemainsUsable() {
        let due = appLockDueAt(backgroundedAtMs: 1_000_000, timeoutMinutes: 1)
        XCTAssertEqual(widgetMode(lockArmed: true, hasSession: true, onKeyguard: false,
                                  lockScreenDetail: true, lockDueAtMs: due, nowMs: due - 1), .FULL)
        XCTAssertTrue(canWriteFromWidget(lockArmed: true, hasSession: true, lockDueAtMs: due, nowMs: due - 1))
        XCTAssertEqual(widgetMode(lockArmed: false, hasSession: true, onKeyguard: false,
                                  lockScreenDetail: true, lockDueAtMs: due, nowMs: due), .FULL)
        XCTAssertTrue(canWriteFromWidget(lockArmed: false, hasSession: true, lockDueAtMs: due, nowMs: due))
    }

    func testLockedOutranksLockScreenDetailAndNoSessionRefusesWrites() {
        XCTAssertEqual(widgetMode(lockArmed: true, hasSession: false, onKeyguard: true, lockScreenDetail: true), .LOCKED)
        XCTAssertFalse(canWriteFromWidget(lockArmed: true, hasSession: false))
        XCTAssertFalse(canWriteFromWidget(lockArmed: false, hasSession: false))
        XCTAssertEqual(widgetMode(lockArmed: false, hasSession: true, onKeyguard: true, lockScreenDetail: false), .REDACTED)
    }

    func testLockDeadlineIsAWidgetTimelineEntry() {
        var snapshot = WidgetSnapshot()
        snapshot.lockArmed = true
        snapshot.hasSession = true
        snapshot.lockDueAtMs = 1_060_000
        XCTAssertEqual(widgetTimelineDeadlines(snapshot, nowMs: 1_000_000, zone: .current), [1_060_000])
        XCTAssertEqual(snapshot.mode(at: 1_060_000, onLockScreen: true), .LOCKED)
    }

    func testLegacySnapshotHasNoProofOfUnlock() {
        XCTAssertEqual(WidgetSnapshot().mode(at: 1_000_000, onLockScreen: true), .LOCKED)
        XCTAssertEqual(WidgetSnapshot().mode(at: 1_000_000, onLockScreen: false), .LOCKED)
    }

    /// The home screen keeps the last values while a biometric lock is shut; taps still log nothing.
    /// A PIN lock hides them: going blank only at the duress PIN would give the decoy away.
    /// Twin: Android WidgetDataTest `a shut app lock hides everything on the lock screen …`.
    func testAShutAppLockLeavesTheHomeScreenValuesButRefusesTaps() {
        var snapshot = WidgetSnapshot()
        snapshot.lockArmed = true
        snapshot.hasSession = false
        XCTAssertTrue(snapshot.isLockShut(at: 1_000_000))
        XCTAssertEqual(snapshot.mode(at: 1_000_000, onLockScreen: false), .LOCKED, "an unknown kind of lock")
        snapshot.lockIsPin = true
        XCTAssertEqual(snapshot.mode(at: 1_000_000, onLockScreen: false), .LOCKED)
        snapshot.lockIsPin = false
        XCTAssertEqual(snapshot.mode(at: 1_000_000, onLockScreen: false), .FULL)
        XCTAssertEqual(snapshot.mode(at: 1_000_000, onLockScreen: true), .LOCKED)
        XCTAssertFalse(snapshot.canWrite(at: 1_000_000))
    }

    func testArmedPersistedSessionWithoutARecordIsClosed() {
        var snapshot = WidgetSnapshot()
        snapshot.lockArmed = true
        snapshot.hasSession = true
        XCTAssertEqual(snapshot.mode(at: 1_010_000, onLockScreen: true), .LOCKED)
        XCTAssertFalse(snapshot.canWrite(at: 1_010_000))
    }

    private let foregroundClock = LockClock(wallMs: 1_000_000, monotonicMs: 10_000, bootId: "boot-1")

    private func foregroundSnapshot(timeout: Int = 1) -> WidgetSnapshot {
        var snapshot = WidgetSnapshot()
        snapshot.lockArmed = true; snapshot.hasSession = true
        snapshot.foregroundLease = appLockDeadline(foregroundClock, timeoutMinutes: timeout)
        return snapshot
    }

    func testForegroundCrashLeaseExpiresWithoutAnAppPublish() {
        let snapshot = foregroundSnapshot()
        let inside = LockClock(wallMs: 1_059_999, monotonicMs: 69_999, bootId: "boot-1")
        XCTAssertEqual(snapshot.mode(at: inside.wallMs, onLockScreen: true, clock: inside), .FULL)
        XCTAssertTrue(snapshot.canWrite(at: inside.wallMs, clock: inside))
        let expired = LockClock(wallMs: 1_060_000, monotonicMs: 70_000, bootId: "boot-1")
        XCTAssertEqual(snapshot.mode(at: expired.wallMs, onLockScreen: true, clock: expired), .LOCKED)
        XCTAssertFalse(snapshot.canWrite(at: expired.wallMs, clock: expired))
        XCTAssertEqual(widgetTimelineDeadlines(snapshot, nowMs: foregroundClock.wallMs, zone: .current), [1_060_000])
    }

    func testForegroundLeaseRequiresTheSameReadableBoot() {
        let snapshot = foregroundSnapshot()
        for boot in [String?.none, String?("boot-2")] {
            let clock = LockClock(wallMs: 1_010_000, monotonicMs: 20_000, bootId: boot)
            XCTAssertEqual(snapshot.mode(at: clock.wallMs, onLockScreen: true, clock: clock), .LOCKED)
            XCTAssertFalse(snapshot.canWrite(at: clock.wallMs, clock: clock))
        }
    }

    func testInstantLeaseLocksTheExtensionButAllowsForegroundAppWork() {
        var snapshot = foregroundSnapshot(timeout: 0)
        XCTAssertEqual(snapshot.mode(at: foregroundClock.wallMs, onLockScreen: true, clock: foregroundClock), .LOCKED)
        XCTAssertFalse(snapshot.canWrite(at: foregroundClock.wallMs, clock: foregroundClock))
        XCTAssertTrue(snapshot.appCanWrite(lockArmed: true, hasSession: true, clock: foregroundClock))
        snapshot.lockDeadline = appLockDeadline(foregroundClock, timeoutMinutes: 0)
        XCTAssertFalse(snapshot.appCanWrite(lockArmed: true, hasSession: true, clock: foregroundClock))
    }

    func testDisarmedSessionDoesNotNeedExtensionClockProof() {
        var snapshot = WidgetSnapshot()
        snapshot.lockArmed = false; snapshot.hasSession = true
        let clock = LockClock(wallMs: 0, monotonicMs: 0, bootId: nil)
        XCTAssertEqual(snapshot.mode(at: 0, onLockScreen: true, clock: clock), .FULL)
        XCTAssertTrue(snapshot.canWrite(at: 0, clock: clock))
    }

}
