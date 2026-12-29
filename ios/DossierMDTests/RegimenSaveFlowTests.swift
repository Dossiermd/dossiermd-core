import SwiftUI
import XCTest
@testable import DossierMD

/// A typed `422 schedule_label_time_conflict` on the production regimen submit path
/// (`RegimenSubmitState.submit` over a real `DossierMDRepository` / `ApiService`, the wire stubbed
/// by `AuthStubURLProtocol`), plus the hosted EditSupplementDialog driving its own Save. The wire
/// body is byte-identical to Android RegimenSaveFlowTest and web AddSupplementDialog.test.tsx.
/// A refusal keeps the form, every draft field and the session; nothing is resent until the person
/// chooses; one Save after the choice succeeds once.
@MainActor
final class RegimenSaveFlowTests: XCTestCase {
    private static let wire = #"{"detail":{"code":"schedule_label_time_conflict","message":"Check timing: ‘At night’ is saved with 08:00.","slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}}"#
    private static let schedule = #"{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-08-01","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"tz":"Europe/London"}"#
    private static let saved = #"{"id":"med-1","member_id":"mem-1","kind":"medication","active":true,"name":"Test medicine","dose":2.5,"dose_unit":"mg","notes":"Keep this draft","exclude_from_processing":true,"schedule":"# + RegimenSaveFlowTests.schedule + "}"
    private let familyId = "fam-1"
    private let itemId = "med-1"
    private let tokens = TokenStore(apiBase: { "http://localhost/" })
    private var repo: DossierMDRepository!

    override func setUp() async throws {
        AuthStubURLProtocol.reset()
        CreateSubmitStore.shared.clearAll()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
    }

    override func tearDown() async throws {
        tokens.clear()
        AuthStubURLProtocol.reset()
    }

    private var draftSchedule: DoseScheduleDto {
        DoseScheduleDto(pattern: "daily", anchor_date: "2026-08-01",
                        slots: [DoseSlotDto(time: "08:00", label: nil), DoseSlotDto(time: "12:00", label: nil)],
                        tz: "Europe/London")
    }

    private var createDraft: SupplementCreate {
        var draft = SupplementCreate(member_id: "mem-1", name: "Test medicine")
        draft.kind = "medication"
        draft.dose = 2.5
        draft.dose_unit = "mg"
        draft.exclude_from_processing = true
        draft.schedule = draftSchedule
        return draft
    }

    private var editDraft: SupplementUpdate {
        var draft = SupplementUpdate()
        draft.name = "Test medicine"
        draft.dose = 2.5
        draft.dose_unit = "mg"
        draft.notes = "Keep this draft"
        draft.exclude_from_processing = true
        draft.schedule = draftSchedule
        return draft
    }

    private func refuse(_ method: String, success: String, status: Int) {
        var refused = false
        AuthStubURLProtocol.respond { request in
            guard request.httpMethod == method, !refused else {
                return .init(status: status, contentType: "application/json", body: success)
            }
            refused = true
            return .init(status: 422, contentType: "application/json", body: Self.wire)
        }
    }

    private func writes(_ method: String) -> Int {
        AuthStubURLProtocol.requests.filter { $0.httpMethod == method && $0.url?.path.contains("/supplements") == true }.count
    }

    private func assertRefusal(_ submit: RegimenSubmitState, _ intent: RegimenSubmitIntent, dismissals: Int,
                               file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertEqual(submit.submittedIntent, intent, file: file, line: line)
        XCTAssertFalse(submit.busy, file: file, line: line)
        XCTAssertEqual(submit.timingRefusal?.slot_index, 0, file: file, line: line)
        XCTAssertEqual(submit.focusedSlotIndex, 0, file: file, line: line)
        XCTAssertEqual(submit.error, "Check timing: ‘At night’ is saved with 08:00.", file: file, line: line)
        XCTAssertEqual(dismissals, 0, file: file, line: line)
        XCTAssertEqual(tokens.accessToken(), "old-access", file: file, line: line)
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 0, file: file, line: line)
    }

    func testCreate422RetainsDraftAndTargetsSlot() async throws {
        refuse("POST", success: Self.saved, status: 201)
        let submit = RegimenSubmitState()
        var dismissals = 0
        let key = UUID().uuidString
        let draft = createDraft
        await submit.submit(.create(draft), write: {
            _ = try await repo.api.addSupplement(familyId, idempotencyKey: key, draft)
        }, onSaved: { dismissals += 1 })
        assertRefusal(submit, .create(draft), dismissals: dismissals)
        XCTAssertEqual(writes("POST"), 1, "no automatic second request")
        XCTAssertEqual(refusalSlotIndex(draft.schedule!.slots, 0, "08:00"), 0)
    }

    func testEdit422RetainsDraftAndTargetsSlot() async throws {
        refuse("PATCH", success: Self.saved, status: 200)
        let submit = RegimenSubmitState()
        var dismissals = 0
        let draft = editDraft
        await submit.submit(.edit(draft), write: {
            _ = try await repo.api.updateSupplement(familyId, itemId, draft)
        }, onSaved: { dismissals += 1 })
        assertRefusal(submit, .edit(draft), dismissals: dismissals)
        XCTAssertEqual(writes("PATCH"), 1, "no automatic second request")
    }

    func testCreate422BothChoicesRetry() async throws {
        for (choice, expected) in [
            (true, [DoseSlotDto(time: "12:00", label: nil), DoseSlotDto(time: "21:00", label: "night")]),
            (false, [DoseSlotDto(time: "08:00", label: nil), DoseSlotDto(time: "12:00", label: nil)]),
        ] {
            AuthStubURLProtocol.reset()
            refuse("POST", success: Self.saved, status: 201)
            let submit = RegimenSubmitState()
            var dismissals = 0
            let key = UUID().uuidString
            var draft = createDraft
            await submit.submit(.create(draft), write: { [draft] in
                _ = try await repo.api.addSupplement(familyId, idempotencyKey: key, draft)
            }, onSaved: { dismissals += 1 })
            let refusal = try XCTUnwrap(submit.timingRefusal)
            let target = try XCTUnwrap(refusalSlotIndex(draft.schedule!.slots, refusal.slot_index, refusal.time))
            draft.schedule = normalizeForSave(choice
                ? timingUseLabelTime(draft.schedule!, target, refusal.label)
                : timingUseTimeOnly(draft.schedule!, target, refusal.time), "Europe/London")
            submit.resolveRefusal()
            await submit.submit(.create(draft), write: { [draft] in
                _ = try await repo.api.addSupplement(familyId, idempotencyKey: key, draft)
            }, onSaved: { dismissals += 1 })
            XCTAssertEqual(draft.schedule?.slots, expected)
            XCTAssertEqual(dismissals, 1)
            XCTAssertNil(submit.timingRefusal)
            XCTAssertEqual(writes("POST"), 2)
            let keys = AuthStubURLProtocol.requests.filter { $0.httpMethod == "POST" }.compactMap { $0.value(forHTTPHeaderField: "Idempotency-Key") }
            XCTAssertEqual(Set(keys), [key], "one create attempt, one key")
        }
    }

    /// The hosted EditSupplementDialog drives its OWN Save through the screen's real async write:
    /// the refusal keeps the sheet, the draft and the warning; each explicit choice then saves once.
    func testEdit422BothChoicesRetry() async throws {
        for (choice, expected) in [
            ("Use 21:00", [DoseSlotDto(time: "12:00", label: nil), DoseSlotDto(time: "21:00", label: "night")]),
            ("Keep 08:00 without a label", [DoseSlotDto(time: "08:00", label: nil), DoseSlotDto(time: "12:00", label: nil)]),
        ] {
            AuthStubURLProtocol.reset()
            refuse("PATCH", success: Self.saved, status: 200)
            let row = try JSONDecoder().decode(SupplementOut.self, from: Data(Self.saved.utf8))
            let submit = RegimenSubmitState()
            var sent: [SupplementUpdate] = []
            var saved = 0, dismissed = 0
            let dialog = EditSupplementDialog(
                supplement: row,
                onDismiss: { dismissed += 1 },
                onSave: { [repo = self.repo!, familyId = self.familyId, itemId = self.itemId] update, idempotencyKey in
                    sent.append(update)
                    _ = try await repo.api.updateSupplement(familyId, itemId, idempotencyKey: idempotencyKey, update)
                },
                onSaved: { saved += 1 },
                onDeactivate: {}, onDelete: {},
                submitState: submit
            )
            .environment(\.dynamicTypeSize, .accessibility5)
            let host = DecimalFormHost(dialog)
            defer { host.close() }
            try await host.activate("Save")
            try await host.waitFor { submit.timingRefusal != nil }
            XCTAssertEqual(submit.error, "Check timing: ‘At night’ is saved with 08:00.")
            XCTAssertEqual(saved, 0); XCTAssertEqual(dismissed, 0)
            XCTAssertEqual(tokens.accessToken(), "old-access")
            XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 0)
            XCTAssertEqual(try host.field("Name").text, "Test medicine")
            XCTAssertEqual(try host.field("Dose").text, "2.5")
            try await host.reveal("Use 21:00")
            try await host.reveal("Keep 08:00 without a label")
            XCTAssertEqual(writes("PATCH"), 1, "no automatic second request")

            try await host.activate(choice)
            try await host.waitFor { submit.timingRefusal == nil }
            try await host.activate("Save")
            try await host.waitFor { saved == 1 }
            XCTAssertEqual(sent.count, 2)
            XCTAssertEqual(sent.last?.schedule?.slots, expected)
            XCTAssertEqual(sent.last?.schedule?.tz, "Europe/London")
            XCTAssertEqual(sent.last?.name, "Test medicine")
            XCTAssertEqual(sent.last?.notes, "Keep this draft")
            XCTAssertEqual(sent.last?.exclude_from_processing, true)
            XCTAssertEqual(writes("PATCH"), 2)
        }
    }

    /// The hosted add form on its PRODUCTION path (CreateSubmit → send → the keyed
    /// write → `submitState.record`, slots decoded from the frozen snapshot body). The refusal
    /// targets slot 0, Retry is hidden, and removing the refused dose releases Save.
    func testHostedAdd422RecordsTargetsHidesRetryAndReleasesOnEdit() async throws {
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/usage") == true {
                return .init(status: 200, contentType: "application/json", body: #"{"default_private":false}"#)
            }
            if request.httpMethod == "POST", request.url?.path.hasSuffix("/supplements") == true {
                return .init(status: 422, contentType: "application/json", body: Self.wire)
            }
            return .init(status: 200, contentType: "application/json", body: "[]")
        }
        let submit = RegimenSubmitState()
        var saved = 0
        let host = DecimalFormHost(AddSupplementDialog(repo: repo, familyId: familyId, memberId: "mem-1",
            kind: "medication", onDismiss: {}, onSaved: { saved += 1 }, submitState: submit))
        defer { host.close() }
        try await host.activate("Custom")
        try await host.paste("Test medicine", into: host.field("Name"))
        try await host.toggle(DOSE_NOT_KNOWN)
        try await host.activate("Add a time") // 08:00 + 09:00, locally valid
        try await host.activate("Add medication")
        try await host.waitFor { submit.timingRefusal != nil }
        XCTAssertEqual(submit.timingRefusal?.slot_index, 0)
        XCTAssertEqual(submit.focusedSlotIndex, 0, "slots decoded from the frozen request body")
        XCTAssertTrue(submit.lastFailureWasRefusal)
        XCTAssertEqual(saved, 0)
        XCTAssertEqual(tokens.accessToken(), "old-access")
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Retry" }, "Retry would resend the refused bytes")
        try await host.reveal("Use 21:00")
        XCTAssertEqual(writes("POST"), 1, "no automatic second request")
        // Removing the refused dose: the refusal no longer names a slot, so Save is released.
        try await host.activate("Remove the 08:00 dose")
        try await host.waitFor { !host.accessibleObjects.contains { $0.accessibilityLabel == "Use 21:00" } }
        try await host.waitFor { host.accessibleObjects.contains {
            $0.accessibilityLabel == "Add medication" && $0.accessibilityTraits.contains(.button) && !$0.accessibilityTraits.contains(.notEnabled)
        } }
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == "Retry" })
    }

    func testUnknown422IsAGenericUntargetedFailure() async throws {
        AuthStubURLProtocol.respond { _ in
            .init(status: 422, contentType: "application/json", body: #"{"detail":{"code":"something_else","message":"Something else"}}"#)
        }
        let submit = RegimenSubmitState()
        var dismissals = 0
        await submit.submit(.edit(editDraft), write: {
            _ = try await repo.api.updateSupplement(familyId, itemId, editDraft)
        }, onSaved: { dismissals += 1 })
        XCTAssertNil(submit.timingRefusal)
        XCTAssertNil(submit.focusedSlotIndex)
        XCTAssertNotNil(submit.error)
        XCTAssertEqual(dismissals, 0)
        XCTAssertEqual(tokens.accessToken(), "old-access")
    }

    // MARK: - The edit Save carries an Idempotency-Key naming its exact body
    // An edit can carry a supply count; resent after a lost answer under a FRESH key, a dose logged in
    // between was cancelled by the second count. TWIN: Android RegimenSaveFlowTest (aLostEdit…,
    // aChangedEdit…, aRefusedEdit…) / web AddSupplementDialog.test.tsx.

    private func editKeys() -> [String] {
        AuthStubURLProtocol.requests.filter { $0.httpMethod == "PATCH" }.compactMap { $0.value(forHTTPHeaderField: "Idempotency-Key") }
    }

    /// The first PATCH reaches the server and its answer is lost (a gateway's 504); later ones land.
    private func loseFirstEdit() {
        var lost = false
        AuthStubURLProtocol.respond { request in
            guard request.httpMethod == "PATCH", !lost else {
                return .init(status: 200, contentType: "application/json", body: Self.saved)
            }
            lost = true
            return .init(status: 504, contentType: "text/html", body: "<html>Gateway Timeout</html>")
        }
    }

    private var sentNotes: [String?] = []

    /// The edit sheet's production Save (`submitEdit`) over the real API client.
    private func saveEdit(_ submit: RegimenSubmitState, _ draft: SupplementUpdate, onSaved: () -> Void = {}) async {
        await submit.submitEdit(draft, write: { body, key in
            sentNotes.append(body.notes)
            _ = try await repo.api.updateSupplement(familyId, itemId, idempotencyKey: key, body)
        }, onSaved: onSaved)
    }

    func testALostEditReplaysUnderItsKeyAndASuccessRetiresIt() async throws {
        loseFirstEdit()
        let submit = RegimenSubmitState()
        var saved = 0
        await saveEdit(submit, editDraft) { saved += 1 }
        XCTAssertEqual(saved, 0)
        XCTAssertNotNil(submit.lostEdit, "a lost answer keeps the attempt")
        // Whatever the form says by now, what goes out again is the edit as it was sent.
        var changed = editDraft
        changed.notes = "Changed since"
        await saveEdit(submit, changed) { saved += 1 }
        XCTAssertEqual(saved, 1)
        XCTAssertNil(submit.lostEdit, "a landed edit retires the attempt")
        let keys = editKeys()
        XCTAssertEqual(keys.count, 2, "every edit Save is keyed")
        XCTAssertEqual(keys[0], keys[1], "Retry after a lost answer reuses its key")
        XCTAssertEqual(sentNotes, ["Keep this draft", "Keep this draft"])
        await saveEdit(submit, editDraft) { saved += 1 }
        XCTAssertEqual(editKeys().count, 3)
        XCTAssertNotEqual(editKeys()[2], keys[0], "an edit after a confirmed one is a new attempt")
    }

    func testARefusedRetryKeepsTheLostEdit() async throws {
        var sent = 0
        AuthStubURLProtocol.respond { request in
            guard request.httpMethod == "PATCH" else { return .init(status: 200, contentType: "application/json", body: Self.saved) }
            sent += 1
            return sent == 1 ? .init(status: 409, contentType: "text/html", body: "<html>Conflict</html>")
                : .init(status: 403, contentType: "application/json", body: #"{"detail":"No"}"#)
        }
        let submit = RegimenSubmitState()
        await saveEdit(submit, editDraft)
        XCTAssertNotNil(submit.lostEdit, "a proxy's page leaves the outcome unknown")
        await saveEdit(submit, editDraft)
        XCTAssertNotNil(submit.lostEdit, "a later refusal says nothing about the first send")
        XCTAssertEqual(editKeys()[0], editKeys()[1])
        submit.retire()
        XCTAssertNil(submit.sentEdit, "leaving ends the attempt")
    }

    /// The first Save's answer is lost; Retry gets DossierMD's own refusal.
    private func loseThenRefuse(_ status: Int, _ body: String) async -> RegimenSubmitState {
        var sent = 0
        AuthStubURLProtocol.respond { request in
            guard request.httpMethod == "PATCH" else { return .init(status: 200, contentType: "application/json", body: Self.saved) }
            sent += 1
            return sent == 1 ? .init(status: 504, contentType: "text/html", body: "<html>Gateway Timeout</html>")
                : .init(status: status, contentType: "application/json", body: body)
        }
        let submit = RegimenSubmitState()
        await saveEdit(submit, editDraft)
        XCTAssertNotNil(submit.lostEdit)
        await saveEdit(submit, editDraft)
        return submit
    }

    func testARetryRefusedForTheEditItselfSaysWhyAndUnlocksTheForm() async throws {
        let submit = await loseThenRefuse(422, #"{"detail":{"code":"something_else","message":"Something else"}}"#)
        XCTAssertNil(submit.lostEdit)
        XCTAssertFalse(submit.editSpent)
        XCTAssertEqual(submit.error, "Something else")
    }

    func testARetryThatCanNotBeReplayedEndsRetry() async throws {
        let submit = await loseThenRefuse(409, #"{"detail":"Your family access changed. Please try again."}"#)
        XCTAssertNotNil(submit.lostEdit, "the first send may be stored")
        XCTAssertTrue(submit.editSpent)
    }

    func testARefusedEditStoredNothingSoItsResendIsANewAttempt() async throws {
        var refused = false
        AuthStubURLProtocol.respond { request in
            guard request.httpMethod == "PATCH", !refused else {
                return .init(status: 200, contentType: "application/json", body: Self.saved)
            }
            refused = true
            return .init(status: 422, contentType: "application/json", body: #"{"detail":{"code":"something_else","message":"Something else"}}"#)
        }
        let submit = RegimenSubmitState()
        await saveEdit(submit, editDraft)
        XCTAssertEqual(submit.error, "Something else")
        XCTAssertNil(submit.lostEdit, "DossierMD's own refusal retires the attempt")
        await saveEdit(submit, editDraft)
        let keys = editKeys()
        XCTAssertEqual(keys.count, 2)
        XCTAssertNotEqual(keys[0], keys[1], "the same body after a refusal is a new attempt")
    }

    func testRetiredContextSuppressesALateRefusal() async throws {
        AuthStubURLProtocol.respond { _ in
            .init(status: 422, contentType: "application/json", body: Self.wire, delay: 0.2)
        }
        let submit = RegimenSubmitState()
        let (repo, familyId, itemId, draft) = (self.repo!, self.familyId, self.itemId, editDraft)
        let flight = Task { await submit.submit(.edit(draft), write: {
            _ = try await repo.api.updateSupplement(familyId, itemId, draft)
        }, onSaved: {}) }
        try await Task.sleep(nanoseconds: 50_000_000)
        submit.retire()
        await flight.value
        XCTAssertNil(submit.timingRefusal)
        XCTAssertNil(submit.error)
        XCTAssertFalse(submit.busy)
    }
}
