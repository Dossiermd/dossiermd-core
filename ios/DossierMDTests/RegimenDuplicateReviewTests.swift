import SwiftUI
import XCTest
@testable import DossierMD

/// The review of an entry the person already has, before another is added or a stopped one starts
/// again. TWIN: Android ui/RegimenDuplicateReviewTest.kt ↔ web lib/regimenCreation.test.ts and
/// RegimenDuplicateReview.test.tsx, with the same bodies.
@MainActor final class RegimenDuplicateReviewTests: XCTestCase {
    private var tokens: TokenStore!
    private var host: DecimalFormHost<AnyView>?
    private var saved = 0
    private var opened: [String] = []

    override func setUp() async throws {
        tokens = TokenStore()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); CreateSubmitStore.shared.clearAll()
        saved = 0; opened = []
    }

    override func tearDown() async throws {
        host?.close(); host = nil
        tokens.clear(); RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); CreateSubmitStore.shared.clearAll()
    }

    private nonisolated static let ramipril = #"{"id":"s1","member_id":"m","kind":"medication","name":"Ramipril","dose":5.0,"dose_unit":"mg","is_course":false,"started_on":"2026-01-02","ended_on":null}"#
    private nonisolated static func refusal(_ code: String, candidates: String = "[\(ramipril)]", version: String? = "v1",
                                            member: String = "m", kind: String = "medication") -> String {
        #"{"detail":{"code":"\#(code)","message":"Review the current regimen entries before continuing.","member_id":"\#(member)","kind":"\#(kind)","candidates":\#(candidates),"review_version":\#(version.map { "\"\($0)\"" } ?? "null")}}"#
    }
    private nonisolated static let required = refusal("regimen_duplicate_review_required")
    private func http(_ body: String, status: Int = 409, media: String = "application/json") -> ApiError {
        .http(status: status, body: body, contentType: media, requestId: nil, retryAfterSeconds: nil)
    }

    // MARK: - the shared vectors

    func testReadsTheReviewOnlyFromDossierMDsOwnConflict() throws {
        let error = http(Self.required)
        XCTAssertEqual(duplicateReview(error, memberId: "m", kind: "medication")?.review_version, "v1")
        let others: [Error] = [
            http(Self.refusal("regimen_intent_changed")), http(Self.required, status: 422), http(Self.required, media: "text/html"),
            http(Self.refusal("regimen_duplicate_review_required", member: "m2")),
            http(Self.refusal("regimen_duplicate_review_required", kind: "supplement")),
            http(Self.refusal("regimen_duplicate_review_required", candidates: "[]", version: nil)),
            URLError(.notConnectedToInternet),
        ]
        for other in others { XCTAssertNil(duplicateReview(other, memberId: "m", kind: "medication"), "\(other)") }
        XCTAssertTrue(isDuplicateRefusal(http(Self.refusal("regimen_duplicate_review_required", version: nil))))
        XCTAssertFalse(isDuplicateRefusal(http(Self.refusal("regimen_intent_changed"))))
        let entry = try XCTUnwrap(savedRegimenEntry(http(#"{"detail":{"code":"regimen_intent_changed","resource_id":"s9","member_id":"m"}}"#)))
        XCTAssertEqual([entry.resource_id, entry.member_id], ["s9", "m"])
        XCTAssertNil(savedRegimenEntry(error))
    }

    func testAddsAndRemovesTheConfirmationAndNothingElse() throws {
        func json(_ body: SupplementUpdate) throws -> NSDictionary {
            try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? NSDictionary)
        }
        let plain = SupplementUpdate(active: true)
        let confirmed = confirmingDuplicate(plain, duplicateReview(http(Self.required), memberId: "m", kind: "medication"))
        XCTAssertEqual(try json(confirmed)["confirm_duplicate"] as? Bool, true)
        XCTAssertEqual(try json(confirmed)["review_version"] as? String, "v1")
        XCTAssertEqual(try withoutConfirmation(json(confirmed)), try json(plain))
        XCTAssertEqual(try json(confirmingDuplicate(confirmed, nil)), try json(plain))
    }
    private func withoutConfirmation(_ body: NSDictionary) -> NSDictionary {
        let rest = NSMutableDictionary(dictionary: body)
        rest.removeObjects(forKeys: ["confirm_duplicate", "review_version"])
        return rest
    }

    func testSendsOnceMoreOnlyWhenNoEntryIsLeftToReview() async throws {
        var bodies: [String] = []
        func send(_ error: ApiError) async throws -> String {
            try await sendRegimen("confirmed", unconfirmed: { "plain" }) { body in
                bodies.append(body)
                if bodies.count == 1 { throw error }
                return "saved"
            }
        }
        let answer = try await send(http(Self.refusal("regimen_duplicate_review_changed", candidates: "[]")))
        XCTAssertEqual(answer, "saved")
        XCTAssertEqual(bodies, ["confirmed", "plain"])
        bodies = []
        do {
            _ = try await send(http(Self.refusal("regimen_duplicate_review_changed")))
            XCTFail("A changed list must be reviewed again")
        } catch { XCTAssertTrue(isDuplicateRefusal(error)) }
        XCTAssertEqual(bodies, ["confirmed"])
    }

    func testDescribesAnEntryWithoutInventingAnAmount() throws {
        var c = try XCTUnwrap(duplicateReview(http(Self.required), memberId: "m", kind: "medication")?.candidates.first)
        XCTAssertEqual(candidateAmount(c), "5 mg")
        XCTAssertEqual(candidateTitle(c), "Ramipril 5 mg")
        let halves: [(Double?, String?)] = [(nil, nil), (0, "mg"), (5, nil), (nil, "mg")]
        for (dose, unit) in halves {
            c.dose = dose; c.dose_unit = unit
            XCTAssertEqual(candidateAmount(c), DOSE_NOT_KNOWN)
            XCTAssertEqual(candidateTitle(c), "Ramipril")
        }
        let f = { (iso: String) in "<\(iso)>" }
        XCTAssertNil(candidateCourse(c, f))
        c.is_course = true
        XCTAssertEqual(candidateCourse(c, f), "Course from <2026-01-02>")
        c.ended_on = "2026-01-08"
        XCTAssertEqual(candidateCourse(c, f), "Course, <2026-01-02> to <2026-01-08>")
        c.started_on = nil
        XCTAssertEqual(candidateCourse(c, f), "Course")
    }

    // MARK: - a filing from the Inbox

    // TWIN: web lib/inbox.test.ts "a filing's duplicate reviews" ↔ Android InboxFilingTest.kt, the same filing.
    private static func filingRefusal(_ medication: Int?, _ version: String, candidates: String = "[\(ramipril)]",
                                      code: String = "regimen_duplicate_review_required") -> String {
        let body = refusal(code, candidates: candidates, version: version)
        guard let medication else { return body }
        return body.replacingOccurrences(of: #""review_version":"#, with: #""medication":\#(medication),"review_version":"#)
    }

    func testARefusedFilingNamesTheMedicationToReviewAndNothingForAnotherRefusal() throws {
        let refused = try XCTUnwrap(reviewedMedication(http(Self.filingRefusal(1, "v1")), memberId: "m"))
        XCTAssertEqual(refused.position, 1)
        XCTAssertEqual(refused.review.review_version, "v1")
        XCTAssertNil(reviewedMedication(http(Self.filingRefusal(nil, "v1")), memberId: "m"))
        XCTAssertNil(reviewedMedication(http(Self.filingRefusal(1, "v1")), memberId: "m2"))
        XCTAssertNil(reviewedMedication(http(#"{"detail":"That medication no longer exists"}"#), memberId: "m"))
    }

    func testEachReviewedMedicationAloneIsConfirmedAndAConfirmationWithNoEntryLeftIsDropped() async throws {
        let change: [String: JSONValue] = ["ended_on": .string("2027-01-03"), "notes": .null]
        let req = InboxFileRequest(member_id: "m", medications: [
            InboxFileMedication(create: SupplementCreate(member_id: "m", name: "Ibuprofen")),
            InboxFileMedication(create: SupplementCreate(member_id: "m", name: "Amoxicillin")),
            InboxFileMedication(supplement_id: "s3", update: change),
        ])
        let first = try XCTUnwrap(reviewedMedication(http(Self.filingRefusal(1, "v1")), memberId: "m")).review
        let third = try XCTUnwrap(reviewedMedication(http(Self.filingRefusal(2, "v3")), memberId: "m")).review
        let gone = http(Self.filingRefusal(1, "v2", candidates: "[]", code: "regimen_duplicate_review_changed"))
        var sent: [[InboxFileMedication]] = []
        let answer = try await sendFiling(req, [1: first, 2: third]) { body -> String in
            sent.append(body.medications)
            if sent.count == 1 { throw gone }
            return "filed"
        }
        XCTAssertEqual(answer, "filed")
        XCTAssertEqual(sent.count, 2)
        var confirmed = change
        confirmed["confirm_duplicate"] = .bool(true); confirmed["review_version"] = .string("v3")
        for medications in sent {
            XCTAssertEqual(medications[0], req.medications[0])
            XCTAssertEqual(medications[2].update, confirmed)
        }
        XCTAssertEqual(sent[0][1].create?.confirm_duplicate, true)
        XCTAssertEqual(sent[0][1].create?.review_version, "v1")
        XCTAssertEqual(sent[1][1], req.medications[1])

        let changed = http(Self.filingRefusal(1, "v2", code: "regimen_duplicate_review_changed"))
        do {
            _ = try await sendFiling(req, [1: first]) { _ -> String in throw changed }
            XCTFail("A changed list must be reviewed again")
        } catch { XCTAssertEqual(reviewedMedication(error, memberId: "m")?.review.review_version, "v2") }
    }

    // MARK: - adding

    private let title = "You already have Ramipril 5 mg. Add another?"
    private nonisolated static let created = #"{"id":"s2","member_id":"m","kind":"medication","active":true,"name":"Ramipril","frequency":"daily","target_per_day":1}"#
    private nonisolated static func json(_ status: Int, _ body: String) -> RepoStubURLProtocol.Reply {
        .init(status: status, contentType: "application/json", body: body)
    }
    private nonisolated static var lostAnswer: RepoStubURLProtocol.Reply {
        .init(status: 200, contentType: "application/json", body: "", error: URLError(.networkConnectionLost))
    }

    /// `replies` answer the writes to `suffix` in order, the last one from then on.
    private func repository(_ method: String, _ suffix: String, _ replies: [RepoStubURLProtocol.Reply]) -> DossierMDRepository {
        var sent = 0
        let reads = CreateRetryFixtures.baseReads
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            if request.httpMethod == method, path.hasSuffix(suffix) {
                defer { sent += 1 }
                return replies[min(sent, replies.count - 1)]
            }
            return Self.json(200, reads[path] ?? reads[path.replacingOccurrences(of: "/api/v1", with: "")] ?? "[]")
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        return DossierMDRepository(api: api, rawApi: api, tokens: tokens, health: CreateRetryFixtures.Health())
    }
    private func writes(_ method: String, _ suffix: String) -> [RepoStubURLProtocol.Seen] {
        RepoStubURLProtocol.requests(pathSuffix: suffix, method: method)
    }
    private func body(_ seen: RepoStubURLProtocol.Seen) throws -> NSDictionary {
        try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(seen.body)) as? NSDictionary)
    }
    private func posts() throws -> [NSDictionary] { try writes("POST", "/supplements").map(body) }
    private func keys() -> Set<String?> {
        Set(writes("POST", "/supplements").map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") })
    }
    private func shows(_ text: String) -> Bool {
        host?.accessibleObjects.contains { $0.accessibilityLabel == text } ?? false
    }

    @discardableResult
    private func add(_ replies: RepoStubURLProtocol.Reply..., person: String? = "Sam Rivera") async throws -> DecimalFormHost<AnyView> {
        let form = DecimalFormHost(AnyView(AddSupplementDialog(
            repo: repository("POST", "/supplements", replies), familyId: "family-1", memberId: "m", kind: "medication",
            onDismiss: {}, onSaved: { [weak self] in self?.saved += 1 }, personName: person,
            onOpenItem: { [weak self] kind, member, id in self?.opened.append("\(kind)/\(member)/\(id)") })), inScene: true)
        host = form
        try await form.activate("Custom")
        try await form.waitFor { form.fields.contains { $0.accessibilityLabel == "Name" || $0.placeholder == "Name" } }
        try await form.paste("Ramipril", into: try form.field("Name"))
        try await form.toggle(DOSE_NOT_KNOWN)
        try await form.activate("Add medication")
        return form
    }

    func testAddsAnotherUnderTheSameKeyOnlyAfterATap() async throws {
        let form = try await add(Self.json(409, Self.required), Self.json(201, Self.created))
        try await form.waitFor { self.shows(self.title) && self.shows("For Sam Rivera") }
        XCTAssertEqual(try posts().count, 1, "nothing is confirmed by itself")
        XCTAssertNil(try posts()[0]["confirm_duplicate"])
        try await form.activate("Add another")
        try await form.waitFor { self.saved == 1 }
        let sent = try posts()
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(sent[1]["confirm_duplicate"] as? Bool, true)
        XCTAssertEqual(sent[1]["review_version"] as? String, "v1")
        XCTAssertEqual(withoutConfirmation(sent[1]), sent[0])
        XCTAssertEqual(keys().count, 1)
    }

    func testGoBackKeepsTheFormAndTheNextSaveIsNotConfirmed() async throws {
        let form = try await add(Self.json(409, Self.required), Self.json(201, Self.created))
        try await form.waitFor { self.shows(self.title) }
        try await form.activate("Go back")
        try await form.waitFor { !self.shows(self.title) }
        XCTAssertFalse(shows("Retry"), "no error or Retry is left behind")
        XCTAssertEqual(try form.field("Name").text, "Ramipril")
        XCTAssertEqual(try posts().count, 1)
        try await form.activate("Add medication")
        try await form.waitFor { self.saved == 1 }
        XCTAssertNil(try posts()[1]["confirm_duplicate"])
    }

    func testAChangedListAsksAgain() async throws {
        let other = Self.ramipril.replacingOccurrences(of: "\"s1\"", with: "\"s3\"").replacingOccurrences(of: "5.0", with: "10.0")
        let form = try await add(Self.json(409, Self.required),
                                 Self.json(409, Self.refusal("regimen_duplicate_review_changed", candidates: "[\(other)]", version: "v2")),
                                 Self.json(201, Self.created))
        try await form.waitFor { self.shows(self.title) }
        try await form.activate("Add another")
        try await form.waitFor { self.shows("You already have Ramipril 10 mg. Add another?") }
        XCTAssertEqual(try posts().count, 2)
        try await form.activate("Add another")
        try await form.waitFor { self.saved == 1 }
        XCTAssertEqual(try posts()[2]["review_version"] as? String, "v2")
    }

    func testALostConfirmationIsRetriedWithTheSameBodyAndKey() async throws {
        let form = try await add(Self.json(409, Self.required), Self.lostAnswer, Self.json(201, Self.created))
        try await form.waitFor { self.shows(self.title) }
        try await form.activate("Add another")
        try await form.waitFor { self.shows(KEYED_WRITE_UNKNOWN) && !self.shows(self.title) }
        try await form.activate("Retry")
        try await form.waitFor { self.saved == 1 }
        let sent = try posts()
        XCTAssertEqual(sent[1], sent[2])
        XCTAssertEqual(keys().count, 1)
    }

    func testViewExistingOpensTheExactEntryAndWritesNothing() async throws {
        let form = try await add(Self.json(409, Self.required))
        try await form.waitFor { self.shows(self.title) }
        try await form.activate("View existing: Ramipril 5 mg")
        XCTAssertEqual(opened, ["medication/m/s1"])
        XCTAssertEqual(try posts().count, 1)
    }

    func testAnUnnamedPersonHoldsTheConfirmation() async throws {
        let form = try await add(Self.json(409, Self.required), person: nil)
        try await form.waitFor { self.shows("Person unavailable. Try again.") }
        let confirm = form.accessibleObjects.filter { $0.accessibilityLabel == "Add another" && $0.accessibilityTraits.contains(.button) }
        XCTAssertFalse(confirm.isEmpty)
        XCTAssertTrue(confirm.allSatisfy { $0.accessibilityTraits.contains(.notEnabled) })
    }

    func testAnAttemptSavedWithOtherDetailsOffersTheSavedEntry() async throws {
        let form = try await add(Self.json(409, #"{"detail":{"code":"regimen_intent_changed","resource_id":"s9","member_id":"m"}}"#))
        try await form.waitFor { self.shows(REGIMEN_INTENT_CHANGED) }
        XCTAssertFalse(shows("Retry"))
        try await form.activate("View existing")
        XCTAssertEqual(opened, ["medication/m/s9"])
    }

    // MARK: - starting again

    func testARestartAsksBeforeASecondActiveEntry() async throws {
        let stopped = #"{"id":"s4","member_id":"m","kind":"medication","active":false,"name":"Ramipril","dose":2.5,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-01-01","ended_on":"2026-02-01"}"#
        let me = try JSONDecoder().decode(Me.self, from: Data(CreateRetryFixtures.Context.me.utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: "m", flagResolution: .resolved)
        let row = try JSONDecoder().decode(SupplementOut.self, from: Data(stopped.utf8))
        let repo = repository("PATCH", "/supplements/s4", [
            Self.json(409, Self.required), Self.json(409, Self.required),
            Self.json(200, stopped.replacingOccurrences(of: "false", with: "true")),
        ])
        let form = DecimalFormHost(AnyView(StoppedRegimensSection(
            repo: repo, session: session, familyId: "family-1", noun: "medication", editable: true, inactive: [row],
            onSaved: { [weak self] in self?.saved += 1 }, personOf: { $0 == "m" ? "Sam Rivera" : nil })), inScene: true)
        host = form
        let start = regimenVocabulary("medication").start
        func patches() throws -> [NSDictionary] { try writes("PATCH", "/supplements/s4").map(body) }

        try await form.activate(start)
        try await form.waitFor { self.shows("Start taking again?") && self.shows("For Sam Rivera") }
        XCTAssertEqual(try patches().count, 1)
        XCTAssertEqual(try patches()[0]["active"] as? Bool, true)
        XCTAssertNil(try patches()[0]["confirm_duplicate"])
        try await form.activate("Go back")
        try await form.waitFor { !self.shows("Start taking again?") }
        XCTAssertEqual(try patches().count, 1)
        XCTAssertEqual(saved, 0)

        try await form.activate(start)
        try await form.waitFor { self.shows("Start taking again?") }
        // The row's own button, under the sheet, reads the same: the sheet's comes last.
        let confirm = try XCTUnwrap(form.accessibleObjects.last {
            $0.accessibilityLabel == DuplicateReviewCopy.restart && $0.accessibilityTraits.contains(.button)
        })
        if let button = confirm as? UIButton { button.sendActions(for: .touchUpInside) } else { XCTAssertTrue(confirm.accessibilityActivate()) }
        try await form.waitFor { self.saved == 1 }
        let last = try XCTUnwrap(patches().last)
        XCTAssertEqual(last["confirm_duplicate"] as? Bool, true)
        XCTAssertEqual(last["review_version"] as? String, "v1")
        XCTAssertEqual(withoutConfirmation(last), try patches()[0])
        try await form.waitFor { !self.shows("Start taking again?") }
    }

    func testACourseStartedAgainAsksHowLongAndEndsOnThatDay() async throws {
        let course = #"{"id":"s4","member_id":"m","kind":"medication","active":true,"course_complete":true,"name":"Ramipril","dose":2.5,"dose_unit":"mg","frequency":"daily","target_per_day":1,"is_course":true,"started_on":"2026-01-01","ended_on":"2026-01-07"}"#
        let me = try JSONDecoder().decode(Me.self, from: Data(CreateRetryFixtures.Context.me.utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: "m", flagResolution: .resolved)
        let row = try JSONDecoder().decode(SupplementOut.self, from: Data(course.utf8))
        let repo = repository("PATCH", "/supplements/s4", [
            Self.json(422, #"{"detail":"Not now"}"#), Self.json(409, Self.required), Self.json(200, course),
        ])
        let form = DecimalFormHost(AnyView(StoppedRegimensSection(
            repo: repo, session: session, familyId: "family-1", noun: "medication", editable: true, inactive: [row],
            onSaved: { [weak self] in self?.saved += 1 }, personOf: { $0 == "m" ? "Sam Rivera" : nil })), inScene: true)
        host = form
        func patches() throws -> [NSDictionary] { try writes("PATCH", "/supplements/s4").map(body) }
        // Only the sheet's button: the row's own, under the sheet, reads the same, and after an answer it can
        // unlock while the sheet's still says "Saving…".
        func confirm() async throws {
            func sheetButton() -> NSObject? {
                guard let sheet = form.presentedController?.view else { return nil }
                return form.accessibleObjects(in: sheet).last {
                    $0.accessibilityLabel == DuplicateReviewCopy.restart && $0.accessibilityTraits.contains(.button)
                }
            }
            try await form.waitFor { sheetButton()?.accessibilityTraits.contains(.notEnabled) == false }
            let button = try XCTUnwrap(sheetButton())
            if let button = button as? UIButton { button.sendActions(for: .touchUpInside) } else { XCTAssertTrue(button.accessibilityActivate()) }
        }
        try await form.activate(regimenVocabulary("medication").start)
        let label = "Course length (days)"
        try await form.waitFor { form.fields.contains { $0.accessibilityLabel == label || $0.placeholder == label } }
        XCTAssertEqual(try form.field(label).text, "7")
        XCTAssertTrue(try patches().isEmpty, "nothing is sent before the length is confirmed")
        try await form.paste("10", into: try form.field(label))
        try await confirm()
        // A refusal is shown over the length as typed.
        try await form.waitFor { self.shows("Not now") }
        XCTAssertEqual(try form.field(label).text, "10")
        try await confirm()
        try await form.waitFor { self.shows("For Sam Rivera") }
        try await confirm()
        try await form.waitFor { self.saved == 1 }
        let sent = try patches()
        XCTAssertEqual(sent.count, 3)
        for body in sent {
            XCTAssertEqual(body["active"] as? Bool, true)
            XCTAssertEqual(body["ended_on"] as? String, suppAddDaysIso(today(), 9))
        }
        XCTAssertNil(sent[1]["confirm_duplicate"])
        XCTAssertEqual(sent[2]["review_version"] as? String, "v1")
        try await form.waitFor { !self.shows("Start taking again?") }
    }

    func testAnEditThatStartsACourseAgainAsksAndALostConfirmationKeepsItsKey() async throws {
        let ended = #"{"id":"s4","member_id":"m","kind":"medication","active":true,"name":"Ramipril","dose":2.5,"dose_unit":"mg","frequency":"daily","target_per_day":1,"is_course":true,"started_on":"2026-01-01","ended_on":"2026-01-07"}"#
        let row = try JSONDecoder().decode(SupplementOut.self, from: Data(ended.utf8))
        let repo = repository("PATCH", "/supplements/s4", [Self.json(409, Self.required), Self.lostAnswer, Self.json(200, ended)])
        let form = DecimalFormHost(AnyView(EditSupplementDialog(
            supplement: row, onDismiss: {},
            onSave: { update, key in _ = try await repo.api.updateSupplement("family-1", "s4", idempotencyKey: key, update) },
            onSaved: { [weak self] in self?.saved += 1 }, onDeactivate: {}, onDelete: {},
            personOf: { $0 == "m" ? "Sam Rivera" : nil })), inScene: true)
        host = form
        func sent() -> [RepoStubURLProtocol.Seen] { writes("PATCH", "/supplements/s4") }

        try await form.activate("Save")
        try await form.waitFor { self.shows("Start taking again?") && self.shows("For Sam Rivera") }
        XCTAssertNil(try body(sent()[0])["confirm_duplicate"])
        try await form.activate(DuplicateReviewCopy.restart)
        try await form.waitFor { sent().count == 2 && !self.shows("Start taking again?") }
        try await form.activate("Retry")
        try await form.waitFor { self.saved == 1 }
        let last = sent()
        XCTAssertEqual(try body(last[2]), try body(last[1]))
        XCTAssertEqual(try body(last[2])["review_version"] as? String, "v1")
        XCTAssertEqual(last[2].request.value(forHTTPHeaderField: "Idempotency-Key"), last[1].request.value(forHTTPHeaderField: "Idempotency-Key"))
    }
}
