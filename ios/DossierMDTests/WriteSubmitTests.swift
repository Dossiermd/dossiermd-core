import XCTest
@testable import DossierMD

/// The ONE iOS form write (`runFormWrite`, UI/WriteSubmit.swift): bounded at
/// `OfflinePolicy.formWriteDeadline`, keyed, and settled as the line the form shows.
///
/// The failures these pin: an Add person / Add record / Add relationship sheet whose request
/// trickled bytes held "Saving…" for as long as the link stayed up (URLSession's timeout is
/// per-read inactivity), and a write the client gave up on read as "that failed", inviting a
/// retry of something that may have landed. Twin of Android `FormWriteStateTest`.
final class WriteSubmitTests: XCTestCase {
    func testUploadPartsAreValuesAndRetryRetainsTheOriginal() async throws {
        let clock = MutableRetryClock()
        var bytes = Data([1, 2, 3])
        let original = WriteSnapshot(owner: snapshot(clock).owner, bodyJson: #"{"password":"fictional"}"#,
            key: "upload-key-0001", capturedAtEpochMs: clock.wall,
            upload: WriteUpload(parts: [WriteUploadPart(fieldName: "file", filename: "fictional.bin", contentType: "application/octet-stream", bytes: bytes)]))
        bytes[0] = 99
        var submit = CreateSubmit()
        let first = try XCTUnwrap(submit.begin(snapshot: original, clock: clock.clock))
        XCTAssertNil(submit.begin(snapshot: original, clock: clock.clock))
        submit.end(outcome: nil, error: URLError(.networkConnectionLost))
        XCTAssertTrue(submit.editsLocked); XCTAssertEqual(submit.failureRevision, 1)
        let retry = try XCTUnwrap(submit.begin(snapshot: original, clock: clock.clock))
        XCTAssertEqual(first, retry)
        XCTAssertEqual(retry.upload?.parts.first?.bytes, Data([1, 2, 3]))
        XCTAssertEqual(retry.upload?.parts.first?.filename, "fictional.bin")
        submit.end(outcome: .SYNCED, error: nil)
        // A later refresh failure is not a second write result.
        submit.end(outcome: nil, error: URLError(.networkConnectionLost))
        XCTAssertEqual(submit.phase, .CONFIRMED); XCTAssertNil(submit.snapshot); XCTAssertFalse(submit.canRetry)
    }

    func testCanonicalRunnerCarriesFrozenBodyAndScope() async throws {
        let original = snapshot(MutableRetryClock())
        let result = await runFormWrite(snapshot: original) { attempt in
            XCTAssertEqual(CaptureIdentity.frozenBodyJson, attempt.bodyJson)
            XCTAssertEqual(CaptureIdentity.idempotencyKey, attempt.key)
            XCTAssertEqual(CaptureIdentity.familyId, attempt.owner.familyId)
            XCTAssertEqual(CaptureIdentity.endpoint, attempt.owner.endpoint)
            XCTAssertEqual(CaptureIdentity.userId, attempt.owner.userId)
            XCTAssertEqual(CaptureIdentity.ownerGeneration, attempt.owner.epoch)
            return .CAPTURED
        }
        XCTAssertEqual(result.outcome, .CAPTURED); XCTAssertNil(result.error)
    }

    func testUploadAgeParkingAndClearRetainCanonicalSemantics() throws {
        for age: Int64 in [0, -2 * 86_400_000, 6 * 86_400_000] {
            let clock = MutableRetryClock()
            let original = WriteSnapshot(owner: snapshot(clock).owner, bodyJson: "{}", key: "upload-key-0001",
                capturedAtEpochMs: age == 0 ? 0 : clock.wall,
                upload: WriteUpload(parts: [WriteUploadPart(fieldName: "file", filename: "fictional.bin", contentType: "image/png", bytes: Data([1, 2, 3]))]))
            var submit = CreateSubmit()
            if age == 0 { XCTAssertNil(submit.begin(snapshot: original, clock: clock.clock)) }
            else {
                XCTAssertNotNil(submit.begin(snapshot: original, clock: clock.clock))
                submit.end(outcome: nil, error: URLError(.networkConnectionLost))
                clock.wall += age
                XCTAssertNil(submit.begin(snapshot: original, clock: clock.clock))
            }
            XCTAssertEqual(submit.phase, .PARKED); XCTAssertFalse(submit.canRetry)
            submit.clear(); submit.end(outcome: .SYNCED, error: nil)
            XCTAssertNil(submit.snapshot); XCTAssertEqual(submit.phase, .EDITING)
        }
    }

    func testStartNewAfterReviewOnlyRetiresParkedAttempts() throws {
        for status in [404, 409, 422, 503] {
            let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
            var submit = CreateSubmit()
            _ = submit.begin(snapshot: original, clock: clock.clock)
            submit.startNewAfterReview()
            XCTAssertEqual(submit.snapshot, original, "An in-flight attempt cannot be discarded")
            submit.end(outcome: nil, error: ApiError.http(status: status, body: "{}", contentType: "application/json"))
            submit.startNewAfterReview()
            if [404, 409].contains(status) {
                XCTAssertNil(submit.snapshot); XCTAssertNil(submit.error)
                XCTAssertNotEqual(submit.key, original.key)
                XCTAssertEqual(submit.phase, .EDITING); XCTAssertFalse(submit.editsLocked)
            } else { XCTAssertEqual(submit.snapshot, original) }
        }
        let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
        var expired = CreateSubmit()
        _ = expired.begin(snapshot: original, clock: clock.clock)
        expired.end(outcome: nil, error: URLError(.networkConnectionLost))
        clock.wall += 6 * 86_400_000; clock.mono += 6 * 86_400_000
        XCTAssertNil(expired.begin(snapshot: original, clock: clock.clock))
        expired.startNewAfterReview()
        XCTAssertNil(expired.snapshot); XCTAssertNotEqual(expired.key, original.key)
    }

    func testRetainedFormSessionObserversAreScopedAndDeliveredOnMain() throws {
        let screens = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().appendingPathComponent("DossierMD/Screens")
        for name in ["PeopleDialogs", "WriteDialogs", "AssessmentsScreen", "CalendarScreen",
                     "ExerciseScreen", "InsuranceScreen", "IntakeWizard", "PersonScreen",
                     "ScreeningScreen", "SleepScreen", "TreeScreen", "UsersScreen", "VoiceAssistant"] {
            let source = try String(contentsOf: screens.appendingPathComponent(name + ".swift"), encoding: .utf8)
            let observers = source.components(separatedBy: "\n").filter { $0.contains("publisher(for: TokenStore.formBoundaryChanged") }
            XCTAssertFalse(observers.isEmpty, name)
            for observer in observers {
                XCTAssertTrue(observer.contains("object:"), "\(name) must not clear another token store's form")
                if observer.contains(".receive(on: DispatchQueue.main)") { continue }
                // Handled as posted, so the handler itself must move to main when it isn't there.
                let handler = source.components(separatedBy: observer)[1].components(separatedBy: "\n        }")[0]
                XCTAssertTrue(handler.contains("if Thread.isMainThread { close() } else { DispatchQueue.main.async(execute: close) }"),
                              "\(name) mutates SwiftUI state")
            }
        }
        // The cycle forms keep nothing of their own: their attempts live in the session's store,
        // which erases them at the same boundary, on main.
        let cycle = try String(contentsOf: screens.appendingPathComponent("CycleScreen.swift"), encoding: .utf8)
        XCTAssertTrue(cycle.contains("CreateSubmitStore.shared"))
        XCTAssertTrue(cycle.contains(".retainsCreateSubmit("))
        let store = try String(contentsOf: screens.deletingLastPathComponent()
            .appendingPathComponent("UI/CreateSubmitStore.swift"), encoding: .utf8)
        // `addObserver(queue: .main)` would make the poster wait for main while it holds the token lock.
        XCTAssertTrue(store.contains("TokenStore.onFormBoundary {"))
        XCTAssertTrue(store.contains("self?.clearAll()"))
    }

    func testUploadsKeepTheLongTransferBudget() async throws {
        let base = snapshot(MutableRetryClock())
        let upload = WriteSnapshot(owner: base.owner, bodyJson: base.bodyJson, key: base.key, capturedAtEpochMs: base.capturedAtEpochMs,
            upload: WriteUpload(parts: [WriteUploadPart(fieldName: "file", filename: "fictional.bin", contentType: "application/octet-stream", bytes: Data([1, 2, 3]))]))
        let result = await runFormWrite(snapshot: upload) { _ in
            try await Task.sleep(nanoseconds: UInt64((OfflinePolicy.formWriteDeadline + 0.1) * 1_000_000_000))
            return .SYNCED
        }
        XCTAssertEqual(result.outcome, .SYNCED); XCTAssertNil(result.error)
    }

    private func snapshot(_ clock: MutableRetryClock) -> WriteSnapshot {
        WriteSnapshot(owner: WriteOwner(epoch: 1, userId: "user-1", familyId: "family-1", subjectId: "mem-1", endpoint: "measurements"),
            bodyJson: #"{"member_id":"mem-1","value":72.5,"measured_at":"2026-10-16T08:15:00Z","notes":"Fictional note"}"#,
            key: "reading-key-0001", capturedAtEpochMs: clock.wall)
    }

    func testKeyedUnknownRetainsFrozenAttemptAndExcludesDoubleTaps() async throws {
        let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
        var submit = CreateSubmit()
        let first = try XCTUnwrap(submit.begin(snapshot: original, clock: clock.clock))
        XCTAssertNil(submit.begin(snapshot: original, clock: clock.clock))
        let failure = await runFormWrite(snapshot: first) { _ in throw URLError(.networkConnectionLost) }
        submit.end(outcome: failure.outcome, error: failure.error)
        XCTAssertEqual(submit.snapshot, original)
        XCTAssertTrue(submit.editsLocked)
        XCTAssertEqual(submit.error, KEYED_WRITE_UNKNOWN)
        let retry = try XCTUnwrap(submit.begin(snapshot: original, clock: clock.clock))
        XCTAssertEqual(first, retry)
        XCTAssertNil(submit.begin(snapshot: original, clock: clock.clock))
        let success = await runFormWrite(snapshot: retry) { _ in .SYNCED }
        submit.end(outcome: success.outcome, error: success.error)
        XCTAssertEqual(submit.phase, .CONFIRMED)
        XCTAssertNil(submit.snapshot)
        XCTAssertNotEqual(submit.key, original.key)
    }

    func testAFormsOwnFailureMessageReadsADefiniteRefusalOnly() async throws {
        let refusal = ApiError.http(status: 422, body: #"{"detail":"Fictional field refusal"}"#,
            contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        for (error, expected) in [(refusal as Error, "Fictional fallback read by the form"), (URLError(.networkConnectionLost), KEYED_WRITE_UNKNOWN)] {
            var submit = CreateSubmit()
            let frozen = try XCTUnwrap(submit.begin(snapshot: snapshot(MutableRetryClock()), clock: MutableRetryClock().clock))
            let result = await runFormWrite(snapshot: frozen, failure: "Fictional fallback",
                failureMessage: { _, fallback in "\(fallback) read by the form" }) { _ in throw error }
            XCTAssertTrue(submit.settle(frozen: frozen, attempt: submit.attempt, result: result))
            XCTAssertEqual(submit.error, expected)
        }
    }

    func testOnlyPreDispatchOfflineSentinelAllowsCorrection() throws {
        // TWIN: Android FormWriteDeadlineTest; transport errors never prove non-dispatch.
        let failures: [Error] = [KnownOfflineError(), URLError(.notConnectedToInternet)]
        for failure in failures {
            let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
            var submit = CreateSubmit()
            _ = submit.begin(snapshot: original, clock: clock.clock)
            submit.end(outcome: nil, error: failure)
            let preDispatch = failure is KnownOfflineError
            XCTAssertEqual(submit.editsLocked, !preDispatch)
            XCTAssertEqual(submit.phase, preDispatch ? .FAILED : .UNKNOWN)
            let changed = WriteSnapshot(owner: original.owner, bodyJson: #"{"value":99}"#,
                key: original.key, capturedAtEpochMs: original.capturedAtEpochMs)
            let retry = try XCTUnwrap(submit.begin(snapshot: changed, clock: clock.clock))
            XCTAssertEqual(retry.bodyJson, preDispatch ? changed.bodyJson : original.bodyJson)
            XCTAssertEqual(retry.key, original.key)
        }
    }

    /// TWIN: Android aKeyedRetrySurvivesSmallClockCorrections.
    func testAKeyedRetrySurvivesSmallClockCorrections() {
        let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
        var submit = CreateSubmit()
        XCTAssertNotNil(submit.begin(snapshot: original, clock: clock.clock))
        submit.end(outcome: nil, error: URLError(.networkConnectionLost))
        for _ in 0..<3 {
            clock.wall -= 1_000; clock.mono += 5_000
            XCTAssertEqual(submit.begin(snapshot: original, clock: clock.clock), original)
            submit.end(outcome: nil, error: URLError(.networkConnectionLost))
        }
        XCTAssertTrue(submit.canRetry)
    }

    func testKeyedDurableHandoffAndAgeParking() throws {
        let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
        for outcome in [QuickLogOutcome.CAPTURED, .SAVED_OFFLINE] {
            var submit = CreateSubmit()
            _ = submit.begin(snapshot: original, clock: clock.clock)
            submit.end(outcome: outcome, error: nil)
            XCTAssertEqual(submit.phase, .QUEUED)
            XCTAssertNil(submit.snapshot)
        }
        for rollback in [false, true] {
            let clock = MutableRetryClock()
            var submit = CreateSubmit()
            _ = submit.begin(snapshot: original, clock: clock.clock)
            submit.end(outcome: nil, error: URLError(.networkConnectionLost))
            if rollback { clock.wall -= 2 * 86_400_000 } else { clock.wall += 6 * 86_400_000; clock.mono += 6 * 86_400_000 }
            XCTAssertNil(submit.begin(snapshot: original, clock: clock.clock))
            XCTAssertEqual(submit.phase, .PARKED)
            XCTAssertFalse(submit.canRetry)
            XCTAssertEqual(submit.snapshot, original)
        }
    }

    func testTypedRefusalAndStorageFailureKeepTheKeyWithoutClaimingCapture() async {
        let errors: [Error] = [ApiError.http(status: 422, body: #"{"detail":"Check value"}"#, contentType: "application/json"), CaptureStorageError()]
        for error in errors {
            let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
            var submit = CreateSubmit()
            _ = submit.begin(snapshot: original, clock: clock.clock)
            let result = await runFormWrite(snapshot: original) { _ in throw error }
            submit.end(outcome: result.outcome, error: result.error)
            XCTAssertEqual(submit.phase, .FAILED)
            XCTAssertFalse(submit.editsLocked)
            XCTAssertEqual(submit.snapshot?.key, original.key)
        }
    }

    /// (TWIN: Android FormWriteDeadlineTest.aGatewayNotFoundOrConflictIsAnUnknownOutcome):
    /// only DossierMD's own JSON 404/409 spends the key; a gateway page leaves the outcome unknown.
    func testAGatewayNotFoundOrConflictIsAnUnknownOutcome() {
        for status in [404, 409] {
            let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
            var submit = CreateSubmit()
            _ = submit.begin(snapshot: original, clock: clock.clock)
            submit.end(outcome: nil, error: ApiError.http(status: status, body: "<html>Gateway</html>", contentType: "text/html"))
            XCTAssertEqual(submit.phase, .UNKNOWN)
            XCTAssertEqual(submit.error, KEYED_WRITE_UNKNOWN)
            XCTAssertTrue(submit.canRetry); XCTAssertTrue(submit.editsLocked)
            XCTAssertEqual(submit.begin(snapshot: original, clock: clock.clock), original)
        }
    }

    /// (TWIN: web AddWorkoutDialog.test "a refused routine cleanup keeps
    /// the editor locked…", Android FormWriteDeadlineTest.aPartialRefusalStaysLockedWithRetry): part
    /// of the attempt is stored (a routine copy whose cleanup was refused). It fails, stays locked —
    /// a changed body never rides the same key — and Retry resends the frozen attempt.
    func testAPartialRefusalStaysLockedWithRetry() {
        let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
        var submit = CreateSubmit()
        _ = submit.begin(snapshot: original, clock: clock.clock)
        submit.end(outcome: nil, error: PartialWriteRefusal(message: routineCleanupRefused))
        XCTAssertEqual(submit.phase, .FAILED)
        XCTAssertEqual(submit.error, routineCleanupRefused)
        XCTAssertTrue(submit.editsLocked); XCTAssertTrue(submit.canRetry); XCTAssertTrue(submit.unconfirmed)
        let changed = WriteSnapshot(owner: original.owner, bodyJson: #"{"value":99}"#,
            key: original.key, capturedAtEpochMs: original.capturedAtEpochMs)
        XCTAssertEqual(submit.begin(snapshot: changed, clock: clock.clock), original)
        submit.end(outcome: nil, error: ApiError.http(status: 429, body: "{}", contentType: "application/json"))
        XCTAssertTrue(submit.unconfirmed, "the stored part is still there after its Retry is refused")
    }

    /// What leaving the form asks about (TWIN: Android
    /// FormWriteDeadlineTest.onlyAnAttemptThatMayBeStoredIsUnconfirmed, web useFormWrite.test): a send
    /// under way or without an answer, never a refusal alone.
    func testOnlyAnAttemptThatMayBeStoredIsUnconfirmed() {
        for status in [403, 409, 422] {
            let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
            let refused = ApiError.http(status: status, body: "{}", contentType: "application/json")
            var submit = CreateSubmit()
            XCTAssertFalse(submit.unconfirmed)
            _ = submit.begin(snapshot: original, clock: clock.clock)
            XCTAssertTrue(submit.unconfirmed, "\(status) under way")
            submit.end(outcome: nil, error: refused)
            XCTAssertFalse(submit.unconfirmed, "\(status)")
            if status == 409 { continue } // a spent key is never sent again
            _ = submit.begin(snapshot: original, clock: clock.clock)
            submit.end(outcome: nil, error: URLError(.timedOut))
            XCTAssertTrue(submit.unconfirmed, "\(status), then lost")
            _ = submit.begin(snapshot: original, clock: clock.clock)
            submit.end(outcome: nil, error: refused)
            XCTAssertTrue(submit.unconfirmed, "\(status) after a lost answer")
        }
    }

    /// The definite refusals that store nothing (TWIN: Android
    /// FormWriteDeadlineTest.definiteRefusalsAreDossierMDsOwnJsonFourHundreds).
    func testDefiniteRefusalsAreDossierMDsOwnJsonFourHundreds() {
        for status in [400, 403, 413, 415, 422, 429] {
            XCTAssertTrue(isDefiniteRefusal(ApiError.http(status: status, body: "{}", contentType: "application/json")), "\(status)")
        }
        for status in [401, 404, 409, 500, 503] {
            XCTAssertFalse(isDefiniteRefusal(ApiError.http(status: status, body: "{}", contentType: "application/json")), "\(status)")
        }
        XCTAssertFalse(isDefiniteRefusal(ApiError.http(status: 400, body: "<html/>", contentType: "text/html")))
        XCTAssertFalse(isDefiniteRefusal(URLError(.networkConnectionLost)))
    }

    func testKeyedHttpPolicyAndEarlierUnknownKeepTheOriginalIdentity() {
        for status in [403, 404, 409, 422, 429, 500, 503] {
            let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
            var submit = CreateSubmit()
            _ = submit.begin(snapshot: original, clock: clock.clock)
            submit.end(outcome: nil, error: ApiError.http(status: status, body: #"{"detail":"Check value"}"#, contentType: "application/json"))
            XCTAssertEqual(submit.snapshot, original)
            // A correctable refusal offers no Retry: the form's own button sends what it shows.
            XCTAssertEqual(submit.canRetry, ![404, 409, 422].contains(status))
            XCTAssertEqual(submit.canReplay, ![404, 409].contains(status))
            XCTAssertEqual(!submit.editsLocked, status == 422)
            XCTAssertEqual(submit.phase, status >= 500 ? .UNKNOWN : [404, 409].contains(status) ? .PARKED : .FAILED)
        }
        let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
        var submit = CreateSubmit()
        _ = submit.begin(snapshot: original, clock: clock.clock)
        submit.end(outcome: nil, error: URLError(.networkConnectionLost))
        _ = submit.begin(snapshot: original, clock: clock.clock)
        submit.end(outcome: nil, error: ApiError.http(status: 422, body: #"{"detail":"Check value"}"#, contentType: "application/json"))
        XCTAssertTrue(submit.editsLocked); XCTAssertEqual(submit.phase, .UNKNOWN)
        XCTAssertEqual(submit.snapshot, original)
    }

    func testClearedOwnerCannotAcceptAnOldResult() {
        let clock = MutableRetryClock(), original = snapshot(MutableRetryClock())
        var submit = CreateSubmit()
        _ = submit.begin(snapshot: original, clock: clock.clock)
        submit.clear()
        submit.end(outcome: .SYNCED, error: nil)
        XCTAssertEqual(submit.phase, .EDITING)
        XCTAssertNil(submit.snapshot); XCTAssertNil(submit.error)
    }

    func testMeasurementReceiptAcceptsFullAndReplayButRejectsUnverifiedIds() throws {
        for body in [#"{"id":"saved-1","idempotent_replay":true}"#,
                     #"{"id":"saved-1","member_id":"mem-1","metric_type":"weight","value":72.5,"measured_at":"2026-10-16T08:15:00Z"}"#] {
            let receipt = try JSONDecoder().decode(MeasurementCreateReceipt.self, from: Data(body.utf8))
            XCTAssertEqual(try receipt.verifiedId(), "saved-1")
            XCTAssertEqual(receipt.idempotent_replay, body.contains("idempotent_replay"))
        }
        for body in ["{}", #"{"id":null}"#, #"{"id":4}"#, #"{"id":true}"#, #"{"id":""}"#, #"{"id":"  "}"#, "[]", ""] {
            XCTAssertThrowsError(try JSONDecoder().decode(MeasurementCreateReceipt.self, from: Data(body.utf8)).verifiedId())
        }
    }
    private actor Sent {
        var keys: [String] = []
        func add(_ key: String) { keys.append(key) }
    }

    func testALandedWriteReturnsNilAndSendsTheKey() async {
        let sent = Sent()
        let result = await runFormWrite(key: "key-1", failure: "Couldn't save.") { key in
            await sent.add(key)
        }
        XCTAssertNil(result, "a write that landed has nothing to show")
        let keys = await sent.keys
        XCTAssertEqual(keys, ["key-1"])
    }

    func testAWriteThatOutlivesItsDeadlineIsUnconfirmed() async {
        let started = Date()
        let result = await runFormWrite(key: "key-1", failure: "Couldn't save.", deadline: 0.2) { _ in
            try await Task.sleep(nanoseconds: 30_000_000_000)
        }
        XCTAssertEqual(result, UNCONFIRMED_WRITE_MESSAGE, "a write the client gave up on is not known to have failed")
        XCTAssertLessThan(Date().timeIntervalSince(started), 15, "the deadline did not bound the form")
    }

    func testARefusalShowsDossierMDsDetail() async {
        let result = await runFormWrite(key: "key-1", failure: "Couldn't save.") { _ in
            throw ApiError.http(status: 422, body: #"{"detail":"x"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        }
        XCTAssertEqual(result, "x")
    }

    func testAnHtml503ShowsTheFallbackNotAStatusLine() async {
        let result = await runFormWrite(key: "key-1", failure: "Couldn't save.") { _ in
            throw ApiError.http(status: 503, body: "<html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil)
        }
        XCTAssertEqual(result, "Couldn't save.")
    }

    func testAnOfflineWriteSaysOffline() async {
        let result = await runFormWrite(key: "key-1", failure: "Couldn't save.") { _ in
            throw URLError(.notConnectedToInternet)
        }
        XCTAssertEqual(result, OFFLINE_WRITE_MESSAGE)
    }

    func testTheDefaultMapperStillKeepsOtherFormsFailureDescriptions() async {
        let result = await runFormWrite(key: "synthetic-key", failure: "Synthetic fallback") { _ in
            throw NSError(domain: "SyntheticOtherForm", code: 1,
                userInfo: [NSLocalizedDescriptionKey: "Synthetic non-lab failure"])
        }
        XCTAssertEqual(result, "Synthetic non-lab failure")
    }

    func testTheLabMapperCatchesEncodingFailureAndKeepsTheRetryKey() async throws {
        var submit = CreateSubmit()
        let key = try XCTUnwrap(submit.begin())
        let update = LabPanelUpdate(results: [LabResultIn(analyte: "synthetic", value: .nan)])
        let result = await runFormWrite(key: key, failure: "Could not save results. Try again.",
            failureMessage: { labPanelWriteError($0, $1) }) { _ in
                _ = try JSONEncoder().encode(update)
            }
        submit.end(result)
        XCTAssertEqual(submit.error, "Could not save results. Try again.")
        XCTAssertFalse(submit.saving)
        XCTAssertEqual(submit.begin(), key)
    }

    func testTheLabMapperKeepsTheBoundedWritesUnconfirmedMessage() async {
        let result = await runFormWrite(key: "synthetic-key", failure: "Could not save results. Try again.",
            deadline: 0.05, failureMessage: { labPanelWriteError($0, $1) }) { _ in
                try await Task.sleep(nanoseconds: 2_000_000_000)
            }
        XCTAssertEqual(result, UNCONFIRMED_WRITE_MESSAGE)
    }

    // MARK: - editAttemptKey (twin of Android TwinLogicTest editAttemptKey* / web idempotency.test.ts)

    private let editBody = #"{"name":"Fictional medicine","supply":{"on_hand":30}}"#

    func testEditAttemptKeyMintsAFreshKeyWithNothingPending() {
        XCTAssertEqual(editAttemptKey(nil, editBody, mint: { "minted-1" }), EditAttempt(key: "minted-1", body: editBody))
        // The default mint is inside the server's key grammar (an invalid key is silently ignored).
        let key = editAttemptKey(nil, editBody).key
        XCTAssertNotNil(key.range(of: "^[A-Za-z0-9_-]{8,64}$", options: .regularExpression))
    }

    func testEditAttemptKeyReusesThePendingKeyForAnIdenticalBody() {
        let pending = EditAttempt(key: "pending-1", body: editBody)
        XCTAssertEqual(editAttemptKey(pending, String(editBody), mint: { "minted-1" }), pending)
    }

    func testEditAttemptKeyMintsAFreshKeyForADifferentBody() {
        let pending = EditAttempt(key: "pending-1", body: editBody)
        let changed = editBody.replacingOccurrences(of: "30", with: "29")
        XCTAssertEqual(editAttemptKey(pending, changed, mint: { "minted-1" }), EditAttempt(key: "minted-1", body: changed))
        XCTAssertNotEqual(editAttemptKey(pending, changed).key, pending.key)
        // Canonically equivalent text is still a different body (byte comparison, as on web/Android).
        let composed = EditAttempt(key: "pending-1", body: #"{"notes":"caf\#u{E9}"}"#)
        XCTAssertNotEqual(editAttemptKey(composed, #"{"notes":"cafe\#u{301}"}"#, mint: { "minted-1" }).key, "pending-1")
    }

    func testKeepPrivateAfterSeed() {
        // A failed or abandoned read changes nothing: the toggle keeps what it shows.
        XCTAssertTrue(keepPrivateAfterSeed(.failed(URLError(.timedOut)), current: true, touched: false))
        XCTAssertFalse(keepPrivateAfterSeed(.failed(URLError(.timedOut)), current: false, touched: false))
        XCTAssertTrue(keepPrivateAfterSeed(.cancelled, current: true, touched: false))
        // A late answer never overwrites the user's own choice.
        XCTAssertTrue(keepPrivateAfterSeed(.loaded(false), current: true, touched: true))
        XCTAssertFalse(keepPrivateAfterSeed(.loaded(true), current: false, touched: true))
        // An answer before any touch applies the unit's default.
        XCTAssertTrue(keepPrivateAfterSeed(.loaded(true), current: false, touched: false))
        XCTAssertFalse(keepPrivateAfterSeed(.loaded(false), current: true, touched: false))
    }
}
