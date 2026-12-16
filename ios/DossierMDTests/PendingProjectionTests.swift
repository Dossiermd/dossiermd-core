import XCTest
@testable import DossierMD

// Twin: Android PendingProjectionTest.kt. No native toolchain in the Linux workspace.
final class PendingProjectionTests: XCTestCase {
    func testHydrationCapturesUseTheCapturedKathmanduWindow() {
        let window = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-10", end: "2026-10-16"), zone: TimeZone(identifier: "Asia/Kathmandu")!)
        let stamps = ["2026-10-09T18:14:59.999999Z", "2026-10-09T18:15:00Z", "2026-10-15T20:00:00Z", "2026-10-16T18:15:00Z"]
        let writes = stamps.enumerated().map { i, at in
            OfflineQueue.PendingWrite(idempotencyKey: "cup-\(i)", kind: "measurement", familyId: "family", pathSuffix: "measurements", bodyJson: "{\"member_id\":\"member\",\"metric_type\":\"other\",\"custom_metric\":\"hydration\",\"unit\":\"ml\",\"value\":250,\"measured_at\":\"\(at)\"}", capturedAtEpochMs: 0)
        }
        XCTAssertEqual(projectHydration([], writes, "family", "member", nil, window: window).map(\.id), ["pending:cup-1", "pending:cup-2"])
    }

    func testDoseChangeReceiptsFollowScopedCaptureStateRatherThanCallbackOrder() {
        let json = #"{"member_id":"member","kind":"dose_change","started_at":"2026-10-08T12:00:00Z"}"#
        let newer = OfflineQueue.PendingWrite(idempotencyKey: "newer", kind: "episode", familyId: "family", pathSuffix: "episodes", bodyJson: json, capturedAtEpochMs: 0)
        var older = OfflineQueue.PendingWrite(idempotencyKey: "older", kind: "episode", familyId: "family", pathSuffix: "episodes", bodyJson: json, capturedAtEpochMs: 0)
        older.confirmedId = "server-older"
        let unrelated = OfflineQueue.PendingWrite(idempotencyKey: "other", kind: "episode", familyId: "family", pathSuffix: "episodes", bodyJson: #"{"member_id":"other-member","kind":"dose_change"}"#, capturedAtEpochMs: 0)
        XCTAssertEqual(doseChangeCaptures([older, newer, unrelated], "family", "member").filter(\.willReplay).map(\.idempotencyKey), ["newer"])
        var ack = newer
        ack.confirmedId = "server-newer"
        XCTAssertFalse(doseChangeCaptures([ack], "family", "member").contains { $0.willReplay })
        var refused = newer
        refused.failureStatus = 422
        let review = doseChangeCaptures([refused], "family", "member").first
        XCTAssertEqual(review?.failureStatus, 422)
        XCTAssertEqual(review?.willReplay, false)
        XCTAssertTrue(doseChangeCaptures([newer], "other-family", "member").isEmpty)
    }

    func testAReadBeforeAcknowledgementKeepsThePreviousBaseline() {
        let model = PendingProjection<Int>()
        XCTAssertEqual(model.baseline([250], false), [250])
        XCTAssertEqual(model.baseline([250, 250], true), [250])
        XCTAssertEqual(model.baseline([250, 250], false), [250, 250])
        XCTAssertNil(PendingProjection<Int>().baseline([250], true))
    }

    func testRefreshKeepsTheConfirmedBaselineUntilItsAnswerLands() {
        let model = PendingProjection<Int>()
        XCTAssertEqual(model.baseline([250], false), [250])
        XCTAssertEqual(model.baseline(nil, false), [250])
        XCTAssertNil(model.baseline(nil, false, failed: true))
    }

    func testTwoCupsConfirmOnceWithoutSubtractingBeforeTheRead() throws {
        let body = MeasurementCreate(member_id: "member", metric_type: "other", value: 236.588,
            unit: "ml", measured_at: "2026-10-08T08:00:00Z", source: "manual", custom_metric: "hydration")
        let json = String(data: try JSONEncoder().encode(body), encoding: .utf8)!
        let a = OfflineQueue.PendingWrite(idempotencyKey: "capture-a", kind: "measurement", familyId: "family", pathSuffix: "measurements", bodyJson: json, capturedAtEpochMs: 0)
        var b = a
        b = OfflineQueue.PendingWrite(idempotencyKey: "capture-b", kind: b.kind, familyId: b.familyId, pathSuffix: b.pathSuffix, bodyJson: b.bodyJson, capturedAtEpochMs: 0)
        let projection = PendingProjection<MeasurementOut>()
        XCTAssertEqual(projectHydration([], projection.update([a, b], []), "family", "member", "2026-10-08").reduce(0) { $0 + $1.value }, 473.176, accuracy: 0.0001)
        var ack = a
        ack.confirmedId = "server-a"
        _ = projection.update([ack, b], [])
        XCTAssertEqual(projection.update([b], []).count, 2)
        XCTAssertEqual(projection.update([b], ["server-a"]).map(\.idempotencyKey), ["capture-b"])
    }

    func testBottleReadBeforePostAckCountsItsVolumeOnce() throws {
        let body = #"{"member_id":"member","kind":"bottle","started_at":"2026-10-08T08:00:00Z","ended_at":"2026-10-08T08:00:00Z","volume_ml":90}"#
        var capture = OfflineQueue.PendingWrite(idempotencyKey: "bottle-key", kind: "newborn_log", familyId: "family", pathSuffix: "newborn-logs", bodyJson: body, capturedAtEpochMs: 0)
        let row = try JSONDecoder().decode(NewbornLogOut.self, from: Data(#"{"id":"bottle-row","member_id":"member","kind":"bottle","started_at":"2026-10-08T08:00:00Z","ended_at":"2026-10-08T08:00:00Z","volume_ml":90}"#.utf8))
        let model = PendingProjection<NewbornLogOut>()
        _ = model.baseline([], false, scope: "family|member")
        let saved = model.baseline([row], true, scope: "family|member") ?? []
        let pending = model.update([capture], Set(saved.map(\.id)), scope: "family|member")
        XCTAssertEqual(projectCapturedRows(saved, pending, "family", "member", "newborn_log", NewbornLogOut.self).reduce(0) { $0 + ($1.volume_ml ?? 0) }, 90)
        capture.confirmedId = "bottle-row"
        let refreshed = model.baseline([row], false, scope: "family|member") ?? []
        XCTAssertEqual(projectCapturedRows(refreshed, model.update([capture], [row.id], scope: "family|member"), "family", "member", "newborn_log", NewbornLogOut.self).count, 1)
    }

    func testDoseReadBeforePostAckDisplaysOneDoseAndKeepsDistinctIdenticalDoses() throws {
        let body = #"{"member_id":"member","name":"Rescue inhaler","kind":"medication","taken_at":"2026-10-08T08:00:00Z","source":"manual"}"#
        let capture = OfflineQueue.PendingWrite(idempotencyKey: "dose-key", kind: "dose", familyId: "family", pathSuffix: "doses", bodyJson: body, capturedAtEpochMs: 0)
        let other = OfflineQueue.PendingWrite(idempotencyKey: "other-key", kind: "dose", familyId: "family", pathSuffix: "doses", bodyJson: body, capturedAtEpochMs: 1)
        let row = try JSONDecoder().decode(DoseLogOut.self, from: Data(#"{"id":"dose-row","member_id":"member","name":"Rescue inhaler","kind":"medication","taken_at":"2026-10-08T08:00:00Z","source":"manual"}"#.utf8))
        let model = PendingProjection<DoseLogOut>()
        _ = model.baseline([], false, scope: "family|member")
        let saved = model.baseline([row], true, scope: "family|member") ?? []
        let pending = model.update([capture], [], scope: "family|member")
        XCTAssertEqual(projectCapturedRows(saved, pending, "family", "member", "dose", DoseLogOut.self).count, 1)
        XCTAssertEqual(projectCapturedRows(saved, model.update([capture, other], [], scope: "family|member"), "family", "member", "dose", DoseLogOut.self).count, 2)
    }

    func testPendingNightKeepsEightHoursInBedSeparate() throws {
        let body = SleepEntryCreate(member_id: "member", night_of: "2026-10-08", sleep_start: "2026-10-07T23:00:00Z", sleep_end: "2026-10-08T07:00:00Z")
        let json = String(data: try JSONEncoder().encode(body), encoding: .utf8)!
        let row = OfflineQueue.PendingWrite(idempotencyKey: "capture-night", kind: "sleep", familyId: "family", pathSuffix: "sleep-entries", bodyJson: json, capturedAtEpochMs: 0)
        let projected=try XCTUnwrap(projectSleep([], [row], "family", "member").first)
        XCTAssertNil(projected.duration_min)
        XCTAssertEqual(projected.duration_basis,"unknown")
        XCTAssertEqual(projected.in_bed_min,480)
    }
    func testConfirmedGenericCaptureReconcilesAndCannotReturnAfterDeletion() throws {
        let json = #"{"member_id":"member","name":"Rescue inhaler","kind":"medication","taken_at":"2026-08-30T08:00:00Z","source":"manual"}"#
        var capture = OfflineQueue.PendingWrite(idempotencyKey: "dose-key", kind: "dose", familyId: "family", pathSuffix: "doses", bodyJson: json, capturedAtEpochMs: 0)
        capture.confirmedId = "server-dose"
        let projection = PendingProjection<DoseLogOut>()
        XCTAssertEqual(projectCapturedRows([], projection.update([capture], []), "family", "member", "dose", DoseLogOut.self).count, 1)
        let saved = try JSONDecoder().decode(DoseLogOut.self, from: Data(#"{"id":"server-dose","member_id":"member","name":"Rescue inhaler","kind":"medication","taken_at":"2026-08-30T08:00:00Z","source":"manual"}"#.utf8))
        XCTAssertTrue(projection.update([capture], [saved.id]).isEmpty)
        XCTAssertTrue(projectCapturedRows([], projection.update([capture], []), "family", "member", "dose", DoseLogOut.self).isEmpty)
    }

    func testJournalAcknowledgementCannotReconcileAgainstOldContentWithTheSameID() throws {
        var capture = OfflineQueue.PendingWrite(idempotencyKey: "journal-key", kind: "journal_entry", familyId: "family", pathSuffix: "journal-entries", bodyJson: #"{"member_id":"member","entry_date":"2026-09-07","text":"New words","mood":3,"tags":[],"record_ids":[]}"#, capturedAtEpochMs: 0)
        capture.confirmedId = "journal-id"
        let old = try JSONDecoder().decode(JournalEntryOut.self, from: Data(#"{"id":"journal-id","member_id":"member","entry_date":"2026-09-07","text":"Old words","mood":2,"tags":[],"record_ids":[]}"#.utf8))
        let new = try JSONDecoder().decode(JournalEntryOut.self, from: Data(#"{"id":"journal-id","member_id":"member","entry_date":"2026-09-07","text":"New words","mood":3,"tags":[],"record_ids":[]}"#.utf8))
        let projection = PendingProjection<JournalEntryOut>()
        let pending = projection.update([capture], [old.id], matchesRead: { journalCaptureMatchesRead($0, [old], [capture]) })
        XCTAssertEqual(projectJournal([old], pending, "family", "member").map(\.text), ["New words"])
        XCTAssertTrue(projection.update([capture], [new.id], matchesRead: { journalCaptureMatchesRead($0, [new], [capture]) }).isEmpty)
        XCTAssertTrue(projection.update([capture], [], matchesRead: { _ in false }).isEmpty)
    }

    func testNewbornSyntheticRowsCannotUseServerActions() {
        XCTAssertFalse(newbornServerActionsAllowed("pending:capture"))
        XCTAssertTrue(newbornServerActionsAllowed("server-log"))
    }

    func testReceiptOrderUsesTheExactCaptureKeyAndRefusalHidesSavedCopy() {
        var old = OfflineQueue.PendingWrite(idempotencyKey: "old", kind: "dose", familyId: "family", pathSuffix: "doses", bodyJson: "{}", capturedAtEpochMs: 0)
        old.confirmedId = "server-old"
        var new = OfflineQueue.PendingWrite(idempotencyKey: "new", kind: "dose", familyId: "family", pathSuffix: "doses", bodyJson: "{}", capturedAtEpochMs: 1)
        let receipt = CaptureReceipt(key: "new", outcome: .CAPTURED)
        XCTAssertEqual(receipt.text([old, new]), CAPTURE_RECEIPT)
        new.confirmedId = "server-new"
        XCTAssertEqual(receipt.text([old, new]), "Saved")
        new.confirmedId = nil; new.failureStatus = 422
        XCTAssertNil(receipt.text([old, new]))
    }

    func testDiscardingARefusedCaptureCannotRestorePendingCopy() {
        XCTAssertNil(CaptureReceipt(key: "discarded", outcome: .CAPTURED).text([]))
        XCTAssertNil(CaptureReceipt(key: "discarded", outcome: .SAVED_OFFLINE).text([]))
        XCTAssertEqual(CaptureReceipt(key: "direct", outcome: .SYNCED).text([]), "Saved")
    }

}
