import XCTest
@testable import DossierMD

final class WidgetSnapshotStoreTests: XCTestCase {
    override func setUp() { super.setUp(); WidgetSnapshotStore.clear() }
    override func tearDown() { WidgetSnapshotStore.clear(); super.tearDown() }

    func testASessionEndingDuringARefreshCannotRecreateTheSnapshot() {
        let generation = LocalPHI.generation
        var late = WidgetSnapshotStore.read()
        late.familyId = "old-session-fixture"
        LocalPHI.clearAll()
        WidgetSnapshotStore.clear()

        XCTAssertFalse(WidgetSnapshotStore.write(late, ifCurrent: { LocalPHI.generation == generation }))
        XCTAssertTrue(WidgetSnapshotStore.read().familyId.isEmpty)
    }

    func testLateContentWriteCannotUnlockOrExtendTheDeadline() {
        WidgetSnapshotStore.setLockState(lockArmed: true, hasSession: false, lockDueAtMs: 1_060_000)
        var late = WidgetSnapshotStore.read()
        late.familyId = "fixture-family"
        late.lockArmed = false
        late.lockIsPin = false
        late.hasSession = true
        late.lockDueAtMs = 9_000_000
        WidgetSnapshotStore.write(late)

        let stored = WidgetSnapshotStore.read()
        XCTAssertEqual(stored.familyId, "fixture-family")
        XCTAssertEqual(stored.lockArmed, true)
        XCTAssertEqual(stored.lockIsPin, true)
        XCTAssertEqual(stored.hasSession, false)
        XCTAssertEqual(stored.lockDueAtMs, 1_060_000)
        XCTAssertEqual(stored.mode(at: 1_000_000, onLockScreen: true), .LOCKED)
    }

    func testUnlockKeepsTheCachedContent() {
        var cached = WidgetSnapshotStore.read()
        cached.meds = [MedSnap(id: "fixture", time: "08:00", name: "Medication reminder", taken: false)]
        WidgetSnapshotStore.write(cached)
        WidgetSnapshotStore.setLockState(lockArmed: true, hasSession: false)
        XCTAssertEqual(WidgetSnapshotStore.read().mode(at: 1_000_000, onLockScreen: true), .LOCKED)

        WidgetSnapshotStore.setLockState(lockArmed: true, hasSession: true,
                                         foregroundLease: appLockDeadline(.now(), timeoutMinutes: 5))

        XCTAssertEqual(WidgetSnapshotStore.read().meds, cached.meds)
        XCTAssertEqual(WidgetSnapshotStore.read().mode(at: widgetEpochMs(Date()), onLockScreen: true), .FULL)
    }

    func testMigrationRemovesDefaultsBlobAndExcludesTheFileFromBackup() throws {
        var legacy = WidgetSnapshot()
        legacy.familyId = "legacy-family"
        legacy.meds = [MedSnap(id: "fixture", time: "08:00", name: "private legacy fixture", taken: false)]
        legacy.reminders = [WidgetItem(title: "private legacy fixture", sub: "supplement", tone: "plum")]
        legacy.agenda = [WidgetItem(title: "appointment fixture", sub: "appointment", tone: "primary")]
        legacy.nextTitle = "private legacy fixture"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: dossierAppGroup))
        defaults.set(try JSONEncoder().encode(legacy), forKey: "widget_snapshot_v1")

        let migrated = WidgetSnapshotStore.read()
        XCTAssertEqual(migrated.familyId, "legacy-family")
        XCTAssertTrue(migrated.meds.isEmpty)
        XCTAssertTrue(migrated.reminders.isEmpty)
        XCTAssertEqual(migrated.agenda.map(\.title), ["appointment fixture"])
        XCTAssertTrue(migrated.nextTitle.isEmpty)
        XCTAssertNil(defaults.data(forKey: "widget_snapshot_v1"))
        let group = try XCTUnwrap(FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: dossierAppGroup))
        let directory = group.appendingPathComponent("widget-cache", isDirectory: true)
        XCTAssertEqual(try directory.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup, true)
        XCTAssertTrue(FileManager.default.fileExists(atPath: directory.appendingPathComponent("snapshot.json").path))
        XCTAssertEqual(try directory.appendingPathComponent("snapshot.json")
            .resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup, true)
        WidgetSnapshotStore.clear()
        XCTAssertFalse(FileManager.default.fileExists(atPath: directory.appendingPathComponent("snapshot.json").path))
    }
    func testLateExtensionWriteAndQueuedActionAreRejectedAfterLogout() {
        var intentSnapshot = WidgetSnapshotStore.read()
        intentSnapshot.familyId = "old-account"
        let action = PendingWidgetAction(kind: .water, amountMl: 250, generation: intentSnapshot.sessionGeneration)
        WidgetSnapshotStore.clear()
        XCTAssertFalse(WidgetSnapshotStore.write(intentSnapshot))
        XCTAssertFalse(WidgetActionQueue.enqueue(action))
        XCTAssertFalse(WidgetActionQueue.enqueueDoseIfNotRepeat("s", nowMs: 1_000_000, generation: intentSnapshot.sessionGeneration))
        XCTAssertTrue(WidgetSnapshotStore.read().familyId.isEmpty)
        XCTAssertTrue(WidgetActionQueue.pending().isEmpty)
    }

    func testTokenStoreClearRetiresSharedWidgetGeneration() {
        var before = WidgetSnapshotStore.read()
        before.familyId = "old-account"
        TokenStore().clear()
        XCTAssertFalse(WidgetSnapshotStore.write(before))
        XCTAssertNotEqual(WidgetSnapshotStore.read().sessionGeneration, before.sessionGeneration)
    }

    func testContentWriteCannotExtendTheForegroundLease() {
        let clock = LockClock(wallMs: 1_000_000, monotonicMs: 10_000, bootId: "boot-1")
        let lease = appLockDeadline(clock, timeoutMinutes: 1)
        WidgetSnapshotStore.setLockState(lockArmed: true, hasSession: true, foregroundLease: lease)
        var late = WidgetSnapshotStore.read()
        late.foregroundLease = appLockDeadline(clock, timeoutMinutes: 15)
        XCTAssertTrue(WidgetSnapshotStore.write(late))
        XCTAssertEqual(WidgetSnapshotStore.read().foregroundLease, lease)
    }

}
