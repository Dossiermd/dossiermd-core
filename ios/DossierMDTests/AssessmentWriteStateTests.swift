import XCTest
@testable import DossierMD

final class AssessmentWriteStateTests: XCTestCase {
    private actor HeldWrite {
        var key: String?
        var settled = false
        private var release: CheckedContinuation<Void, Error>?

        func wait(_ key: String) async throws {
            self.key = key
            defer { settled = true }
            try await withCheckedThrowingContinuation { release = $0 }
        }

        func fail(_ error: Error = URLError(.cannotConnectToHost)) { release?.resume(throwing: error); release = nil }
    }

    @MainActor
    func testHeldWriteKeepsTheInputsLockedUntilFailureThenKeepsTheRetryKey() async throws {
        var submit = CreateSubmit()
        let key = try XCTUnwrap(submit.begin())
        let held = HeldWrite()
        let task = Task {
            await runFormWrite(key: key, failure: "Synthetic failure") { key in try await held.wait(key) }
        }
        while await held.key == nil { await Task.yield() }
        let sentKey = await held.key
        XCTAssertEqual(sentKey, key)
        XCTAssertTrue(submit.saving, "Every mutable input uses this busy state")
        XCTAssertNil(submit.begin())
        await held.fail()
        submit.end(await task.value)
        XCTAssertFalse(submit.saving, "A failed write re-enables the same draft")
        XCTAssertEqual(submit.error, OFFLINE_WRITE_MESSAGE)
        XCTAssertEqual(submit.begin(), key)
        XCTAssertNotEqual(CreateSubmit().key, key, "A new take must get a new key")
    }

    func testOnlyAConfirmedWriteClosesTheSheet() {
        XCTAssertTrue(assessmentSheetWriteConfirmed(nil))
        for failure in ["Synthetic refusal", OFFLINE_WRITE_MESSAGE, UNCONFIRMED_WRITE_MESSAGE, ""] {
            XCTAssertFalse(assessmentSheetWriteConfirmed(failure), "Even an empty error is not acknowledgement")
        }
    }

    func testFailureKeepsTheErrorAndSameKeyForRetry() throws {
        var submit = CreateSubmit()
        let first = try XCTUnwrap(submit.begin())
        XCTAssertTrue(submit.saving)
        XCTAssertNil(submit.begin(), "A second save must not race the first")

        submit.end("Synthetic refusal")
        XCTAssertFalse(assessmentSheetWriteConfirmed(submit.error))
        XCTAssertFalse(submit.saving)
        XCTAssertEqual(submit.error, "Synthetic refusal")
        XCTAssertEqual(submit.key, first)
        XCTAssertEqual(submit.begin(), first)
        XCTAssertNil(submit.error, "Retry clears the old error, while keeping the key")

        submit.end(nil)
        XCTAssertTrue(assessmentSheetWriteConfirmed(submit.error))
        XCTAssertFalse(submit.saving)
    }

    func testAnUnconfirmedWriteKeepsItsRetryKey() throws {
        var submit = CreateSubmit()
        let key = try XCTUnwrap(submit.begin())
        submit.end(UNCONFIRMED_WRITE_MESSAGE)
        XCTAssertFalse(assessmentSheetWriteConfirmed(submit.error))
        XCTAssertEqual(submit.error, UNCONFIRMED_WRITE_MESSAGE)
        XCTAssertEqual(submit.begin(), key)
    }

    private actor ReceiptStore {
        var rows: [String: String] = [:]

        func create(_ questionnaire: String, key: String, loseResponse: Bool = false) throws -> String {
            let result = rows[key] ?? questionnaire
            rows[key] = result
            if loseResponse { throw URLError(.networkConnectionLost) }
            return result
        }
    }

    @MainActor
    func testAnUnknownAssessmentCannotChangeItsFrozenQuestionnaire() throws {
        var submit = CreateSubmit()
        let owner = WriteOwner(epoch: nil, userId: "u", familyId: "f", subjectId: "m", endpoint: "assessments")
        let body = AssessmentCreate(member_id: "m", questionnaire_key: "fixture_a", taken_on: "2026-10-16", answers: ["q": 3], notes: nil)
        let first = try XCTUnwrap(submit.begin(snapshot: formWriteSnapshot(body, owner: owner, submit: submit)))
        submit.end(outcome: nil, error: URLError(.networkConnectionLost))
        XCTAssertTrue(submit.editsLocked)
        var changed = body; changed.questionnaire_key = "fixture_b"
        let retry = try XCTUnwrap(submit.begin(snapshot: formWriteSnapshot(changed, owner: owner, submit: submit)))
        XCTAssertEqual(retry, first)
        let take = try block("struct TakeAssessmentDialog: View", in: source())
        XCTAssertTrue(take.contains("submit.snapshot != nil { close() }"))
    }

    @MainActor
    func testSpentAssessmentRequiresReviewBeforeANewKey() throws {
        for status in [404, 409] {
            var submit = CreateSubmit()
            let owner = WriteOwner(epoch: nil, userId: "u", familyId: "f", subjectId: "m", endpoint: "assessments")
            let body = AssessmentCreate(member_id: "m", questionnaire_key: "fixture_a", taken_on: "2026-10-16", answers: ["q": 3], notes: nil)
            let first = try XCTUnwrap(submit.begin(snapshot: formWriteSnapshot(body, owner: owner, submit: submit)))
            submit.end(outcome: nil, error: ApiError.http(status: status, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
            XCTAssertEqual(submit.phase, .PARKED); XCTAssertEqual(submit.snapshot, first)
            XCTAssertNil(submit.begin(snapshot: first))
            submit.startNewAfterReview()
            XCTAssertNil(submit.snapshot)
            let next = try XCTUnwrap(submit.begin(snapshot: formWriteSnapshot(body, owner: owner, submit: submit)))
            XCTAssertNotEqual(next.key, first.key); XCTAssertEqual(next.bodyJson, first.bodyJson)
        }
    }

    @MainActor
    func testALateRefusalAfterTheDeadlineCannotDropTheRetryKey() async throws {
        let held = HeldWrite()
        var submit = CreateSubmit()
        let key = try XCTUnwrap(submit.begin())
        var refusals = 0
        let task = Task {
            await runFormWrite(key: key, failure: "Synthetic refusal", deadline: 0.05, onFailure: { error in
                refusals += 1
                if OfflinePolicy.isApiRejection(error, statusCodes: [404, 409]) { submit.dropKey() }
            }) { key in try await held.wait(key) }
        }
        while await held.key == nil { await Task.yield() }
        submit.end(await task.value)
        XCTAssertEqual(submit.error, UNCONFIRMED_WRITE_MESSAGE)
        XCTAssertEqual(submit.key, key)
        await held.fail(ApiError.http(status: 404, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
        while !(await held.settled) { await Task.yield() }
        XCTAssertEqual(refusals, 1, "Only the bounded result can classify a failure")
        XCTAssertEqual(submit.begin(), key, "An abandoned worker cannot spend the retry key")
    }

    func testReminderRetryUsesItsQuestionnairesKey() throws {
        var writes: [String: CreateSubmit] = [:]
        var first = CreateSubmit()
        let firstKey = try XCTUnwrap(first.begin())
        first.end("Synthetic refusal")
        writes["fixture_a"] = first
        writes["fixture_b"] = CreateSubmit()
        XCTAssertEqual(writes["fixture_a"]?.begin(), firstKey)
        XCTAssertNotEqual(writes["fixture_b"]?.begin(), firstKey)
    }

    private static let screenURL = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("DossierMD/Screens/AssessmentsScreen.swift")

    private func source() throws -> String {
        try String(contentsOf: Self.screenURL, encoding: .utf8)
    }

    // Scope each tripwire to its actual closure; another sheet's success cannot satisfy it.
    private func block(_ marker: String, in source: String) throws -> String {
        let start = try XCTUnwrap(source.range(of: marker), "Missing \(marker)")
        let opening = try XCTUnwrap(source[start.lowerBound...].firstIndex(of: "{"))
        var depth = 0
        for index in source[opening...].indices {
            if source[index] == "{" { depth += 1 }
            if source[index] == "}" { depth -= 1 }
            if depth == 0 { return String(source[opening...index]) }
        }
        throw NSError(domain: "AssessmentWriteStateTests", code: 1)
    }

    private func assertTakeClosesOnlyOnSuccess(_ scope: String) throws {
        let write = try block("onSave:", in: scope)
        XCTAssertTrue(write.contains("try await repo.api.createAssessment("))
        XCTAssertFalse(write.contains("try?"), "A failed create must reach the sheet's error line")
        XCTAssertFalse(write.contains("showTake = false"), "The take closes before acknowledgement")
        XCTAssertFalse(write.contains("Task {"), "The form must await the create")
        let saved = try block("onSaved:", in: scope)
        XCTAssertTrue(saved.contains("showTake = false"))
        XCTAssertTrue(saved.contains("pendingRetake = RetakePrompt("))
        XCTAssertFalse(saved.contains("scheduleRetake ="), "Wait for the take sheet to dismiss before presenting the retake")
        let dismissed = try block(".onChange(of: showTake)", in: scope)
        XCTAssertTrue(dismissed.contains("scheduleRetake = pendingRetake"))
        XCTAssertTrue(dismissed.contains("pendingRetake = nil"))
        XCTAssertTrue(saved.contains("refresh += 1"))
    }

    func testRetakeOwnershipAndDeclineKeepTheRetainedAttemptDistinct() throws {
        let screen = try source()
        let prompt = try block("private struct RetakePrompt:", in: screen)
        XCTAssertTrue(prompt.contains("let memberId: String"))
        for name in ["struct AssessmentsScreen: View", "private struct ScopedAssessmentsPersonSection: View"] {
            let parent = try block(name, in: screen)
            let dismissed = try block(".onChange(of: showTake)", in: parent)
            XCTAssertTrue(dismissed.contains("scheduleRetake == nil"), "\(name) overwrites unresolved reminder")
            XCTAssertTrue(dismissed.contains("currentPromptGeneration == promptGeneration"))
            XCTAssertTrue(parent.contains("prompt.memberId == memberId"))
            XCTAssertTrue(parent.contains("if !unresolved { scheduleRetake = nil }"))
            XCTAssertTrue(parent.contains("generation == promptGeneration"), "Old take responses cannot create a new person's prompt")
        }
        let dialog = try block("private struct ScheduleRetakeDialog: View", in: screen)
        XCTAssertTrue(dialog.contains("else { onDismiss(false) }"))
        XCTAssertTrue(dialog.contains("{ onDismiss(true) }"))
    }

    func testRetakePromptKeepsItsKeyAndBlocksDismissalWhileSaving() throws {
        let prompt = try block("private struct ScheduleRetakeDialog: View", in: source())
        let toolbar = try block(".toolbar", in: prompt)
        XCTAssertTrue(toolbar.contains("Button(\"No thanks\")"))
        XCTAssertTrue(toolbar.contains(".disabled(submit.saving)"))
        XCTAssertTrue(prompt.contains(".interactiveDismissDisabled(submit.editsLocked)"))
        XCTAssertTrue(prompt.contains(".confirmationDialog(\"This save hasn't been confirmed. Leave this form?\""))
        let write = try block("private func schedule(", in: prompt)
        XCTAssertTrue(write.contains("formWriteSnapshot(body, owner: writeOwner, submit: submit)"))
        let dispatch = try block("private func dispatch(", in: prompt)
        XCTAssertTrue(dispatch.contains("submit.begin(snapshot: proposal)"))
        XCTAssertTrue(dispatch.contains("runFormWrite(snapshot: frozen)"))
        XCTAssertTrue(dispatch.contains("try await onSchedule(snapshot)"))
        XCTAssertTrue(dispatch.contains("formWriteCurrent(frozen, repo: repo)"))
        XCTAssertTrue(dispatch.contains("submitStore.settle(frozen, row: submitRow, attempt: attempt, result)"))
        XCTAssertFalse(dispatch.contains("submit = CreateSubmit()"), "A failed reminder keeps its frozen attempt")
        var submit = CreateSubmit()
        let key = try XCTUnwrap(submit.begin())
        XCTAssertTrue(submit.saving)
        XCTAssertNil(submit.begin())
        submit.end(OFFLINE_WRITE_MESSAGE)
        XCTAssertFalse(submit.saving, "Failure restores both dismissal controls")
        XCTAssertEqual(submit.begin(), key)
    }

    func testTrackTakeClosesOnlyOnSuccess() throws {
        try assertTakeClosesOnlyOnSuccess(block("struct AssessmentsScreen: View", in: source()))
    }

    func testPersonTakeClosesOnlyOnSuccess() throws {
        try assertTakeClosesOnlyOnSuccess(block("private struct ScopedAssessmentsPersonSection: View", in: source()))
    }

    func testTheRetainedTakeKeyReachesBothApiCallsAndTheHeader() throws {
        let screen = try source()
        for marker in ["struct AssessmentsScreen: View", "private struct ScopedAssessmentsPersonSection: View"] {
            let caller = try block("onSave:", in: block(marker, in: screen))
            XCTAssertTrue(caller.contains("onSave: { create, createKey in") || caller.contains("create, createKey in"))
            XCTAssertTrue(caller.contains("repo.api.createAssessment(fid, idempotencyKey: createKey, bodyJson: formWriteBody(body))"))
        }
        let take = try block("struct TakeAssessmentDialog: View", in: screen)
        XCTAssertTrue(try block("private func dispatch(", in: take).contains("try await onSave(body, snapshot.key)"))
        let apiURL = Self.screenURL.deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("Data/ApiService.swift")
        let api = try String(contentsOf: apiURL, encoding: .utf8)
        XCTAssertTrue(try block("func createAssessment(_ familyId: String, idempotencyKey: String? = nil, bodyJson: String)", in: api).contains("headers: idempotency(idempotencyKey)"))
    }

    func testWorkoutReadinessAwaitsTheKeyedCreateAndClosesOnlyOnSuccess() throws {
        let workoutURL = Self.screenURL.deletingLastPathComponent().appendingPathComponent("WorkoutEditor.swift")
        let workout = try String(contentsOf: workoutURL, encoding: .utf8)
        let take = String(workout[try XCTUnwrap(workout.range(of: "TakeAssessmentDialog(")).lowerBound...])
        let write = try block("onSave:", in: take)
        XCTAssertTrue(write.contains("create, createKey in"))
        XCTAssertTrue(write.contains("try await repo.api.createAssessment(familyId, idempotencyKey: createKey, bodyJson: formWriteBody(body))"))
        XCTAssertFalse(write.contains("try?"))
        XCTAssertFalse(write.contains("Task {"))
        XCTAssertFalse(write.contains("takeReadiness = false"))
        XCTAssertFalse(write.contains("readinessRefresh += 1"))
        let saved = try block("onSaved:", in: take)
        XCTAssertTrue(saved.contains("takeReadiness = false"))
        XCTAssertTrue(saved.contains("readinessRefresh += 1"))
    }

    func testOnlyMutableQuestionnaireInputsLockWhileSaving() throws {
        let take = try block("struct TakeAssessmentDialog: View", in: source())
        let form = try block("private func questionForm(", in: take)
        XCTAssertEqual(form.components(separatedBy: ".disabled(submit.editsLocked)").count - 1, 3,
                       "Count fields, date and notes must lock without disabling the whole form")
        XCTAssertTrue(try block("private func optionRow(", in: take).contains(".disabled(submit.editsLocked)"))
        XCTAssertTrue(form.contains("AssessmentFlagCallout("), "Crisis links remain outside the disabled inputs")
    }

    func testKeyedTakeAndRetakeUseTheAndroidSentenceForEveryFailure() {
        for fallback in ["Could not save assessment. Your answers are still here. Try again.",
                         "Could not confirm the reminder. Your schedule is still here. Try again."] {
            XCTAssertNil(assessmentSheetFailureMessage(nil, fallback))
            for result in [VIEW_ONLY_MESSAGE, UNCONFIRMED_WRITE_MESSAGE, OFFLINE_WRITE_MESSAGE,
                           "assessment not found", "Synthetic refusal", ""] {
                XCTAssertEqual(assessmentSheetFailureMessage(result, fallback), fallback)
            }
        }
    }

    func testDialogsMapFailuresToTheAndroidCopy() throws {
        let screen = try source()
        // The take's refusal reaches its retained attempt, whose one message line offers Retry.
        let take = try block("struct TakeAssessmentDialog: View", in: screen)
        XCTAssertTrue(try block("private func save(", in: take).contains("Could not prepare this assessment."))
        XCTAssertTrue(try block("private func dispatch(", in: take).contains("submitStore.settle(frozen, row: submitRow, attempt: attempt, result)"))
        XCTAssertTrue(try block("private var recovery:", in: take).contains("FormActionMessage(error: submit.error"))
        let write = try block("private func write(", in: block("private struct AssessmentReminderDialog: View", in: screen))
        XCTAssertTrue(write.contains("assessmentReminderFailureMessage(result, failure)"))
        for copy in ["Could not save reminder. Your schedule is still here. Try again.", "Could not remove reminder. Try again."] {
            XCTAssertTrue(screen.contains(copy))
        }
    }

    func testStandaloneReminderStillKeepsItsTwoSpecialMessages() {
        let fallback = "Could not save reminder. Your schedule is still here. Try again."
        XCTAssertNil(assessmentReminderFailureMessage(nil, fallback))
        for result in [VIEW_ONLY_MESSAGE, UNCONFIRMED_WRITE_MESSAGE] {
            XCTAssertEqual(assessmentReminderFailureMessage(result, fallback), result)
        }
        XCTAssertEqual(assessmentReminderFailureMessage(OFFLINE_WRITE_MESSAGE, fallback), fallback)
    }

    func testHelperViewsCallingMainActorMembersHaveExplicitIsolation() throws {
        let take = try block("struct TakeAssessmentDialog: View", in: source())
        XCTAssertTrue(take.contains("@MainActor\n    private func chooseQuestionnaire("))
        XCTAssertTrue(try block("private var pickerList:", in: take).contains("chooseQuestionnaire(d.key)"))
        XCTAssertTrue(take.contains("@MainActor\n    private var pickerList:"),
                      "Xcode 15 isolates body, so helpers calling actor members need their own annotation")
    }

    func testSessionSetupPollingMainActorStateIsIsolated() throws {
        let sessionTestsURL = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appendingPathComponent("ReportScheduleSessionTests.swift")
        let sessionTests = try String(contentsOf: sessionTestsURL, encoding: .utf8)
        XCTAssertTrue(try block("override func setUp()", in: sessionTests).contains("self.vm.auth"))
        XCTAssertTrue(sessionTests.contains("@MainActor\n    override func setUp() async throws"),
                      "A synchronous polling closure inherits its creator's actor, not the awaited callee's")
    }

    func testReminderUpdateClosesOnlyOnSuccess() throws {
        let screen = try block("struct AssessmentsScreen: View", in: source())
        let write = try block("onUpdate:", in: screen)
        XCTAssertTrue(write.contains("try await repo.api.updateEvent("))
        XCTAssertFalse(write.contains("try?"))
        XCTAssertFalse(write.contains("showReminder = false"))
        XCTAssertFalse(write.contains("Task {"))
        let reminder = String(screen[try XCTUnwrap(screen.range(of: "AssessmentReminderDialog(")).lowerBound...])
        XCTAssertTrue(try block("onSaved:", in: reminder).contains("showReminder = false"))
    }

    func testReminderRemoveClosesOnlyOnSuccess() throws {
        let screen = try block("struct AssessmentsScreen: View", in: source())
        let write = try block("onRemove:", in: screen)
        XCTAssertTrue(write.contains("try await repo.api.deleteEvent("))
        XCTAssertFalse(write.contains("try?"))
        XCTAssertFalse(write.contains("showReminder = false"))
        XCTAssertFalse(write.contains("Task {"))
        let reminder = String(screen[try XCTUnwrap(screen.range(of: "AssessmentReminderDialog(")).lowerBound...])
        XCTAssertTrue(try block("onSaved:", in: reminder).contains("showReminder = false"))
    }

    func testBothDialogsCallSavedOnlyAfterTheBoundedWriteConfirms() throws {
        let source = try source()
        let take = try block("struct TakeAssessmentDialog: View", in: source)
        let save = try block("private func save(", in: take)
        XCTAssertTrue(save.contains("dispatch(try formWriteSnapshot(create, owner: writeOwner, submit: submit))"))
        XCTAssertFalse(save.contains("onSaved("))
        let dispatch = try block("private func dispatch(", in: take)
        XCTAssertTrue(dispatch.contains("submit.begin(snapshot: proposal)"))
        XCTAssertTrue(dispatch.contains("runFormWrite(snapshot: frozen)"))
        XCTAssertTrue(dispatch.contains("submitStore.settle(frozen, row: submitRow, attempt: attempt, result) else { return }"))
        // The draft is reset only after the acknowledged save has been handed on.
        let saved = try XCTUnwrap(dispatch.range(of: "if result.outcome == .SYNCED, let body ="))
        XCTAssertTrue(dispatch[saved.upperBound...].contains("{ onSaved(body); chooseQuestionnaire(defaultKey) }"))
        for reset in ["onSaved(", "chooseQuestionnaire("] {
            XCTAssertEqual(dispatch.components(separatedBy: reset).count - 1, 1)
        }
        for field in ["answers =", "rawCounts =", "takenOn =", "notes =", "key =", "submit = CreateSubmit()"] {
            XCTAssertFalse(save.contains(field), "A save must not replace the draft or retry key: \(field)")
        }
        let form = try block("private func questionForm(", in: take)
        XCTAssertTrue(try block(".safeAreaInset(edge: .bottom)", in: take).contains("recovery"))
        XCTAssertFalse(try block("VStack(alignment: .leading, spacing: 10)", in: form).contains("submit.error"),
                       "Errors must stay visible when the questions are scrolled")
        XCTAssertTrue(take.contains(".disabled(submit.editsLocked || offline.offline || !allAnswered(def, answers))"))
        XCTAssertTrue(take.contains(".interactiveDismissDisabled(submit.editsLocked)"))
        XCTAssertEqual(take.components(separatedBy: ".disabled(submit.saving)").count - 1, 2,
                       "Back and Cancel stay disabled in flight, then ask before leaving")
        XCTAssertEqual(take.components(separatedBy: ".disabled(submit.editsLocked)").count - 1, 4,
                       "Count, date, notes and options stay as sent until the save is settled")

        let reminder = try block("private struct AssessmentReminderDialog: View", in: source)
        let write = try block("private func write(", in: reminder)
        XCTAssertTrue(write.contains("guard !saving else { return }"))
        XCTAssertTrue(write.contains("submitStore[owner, row: Self.row(qkey)]"))
        XCTAssertTrue(write.contains("selectedCadence = cadence"))
        XCTAssertTrue(write.contains("runFormWrite(key: createKey, failure: failure)"))
        XCTAssertTrue(write.contains("submitStore.settle(owner, row: Self.row(qkey), attempt: attempt,"))
        XCTAssertTrue(write.contains("if assessmentSheetWriteConfirmed(result) { onSaved() }"))
        XCTAssertEqual(write.components(separatedBy: "onSaved(").count - 1, 1)
        XCTAssertTrue(reminder.contains("try await onUpdate(editing, def.short_name, c)"))
        XCTAssertTrue(reminder.contains("try await onRemove(editing)"))
        XCTAssertTrue(reminder.contains("try await onSchedule(snapshot)"))
        XCTAssertTrue(reminder.contains("FormActionMessage(error: write.error"))
        XCTAssertTrue(reminder.contains(".interactiveDismissDisabled(locked)"))
        XCTAssertEqual(reminder.components(separatedBy: ".disabled(locked || offline.offline)").count - 1, 5,
                       "Cadences, remove, choose, edit and pick stay locked; Cancel can confirm leaving after a lost answer")
    }
}
