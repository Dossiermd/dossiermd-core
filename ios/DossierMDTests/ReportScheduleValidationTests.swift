import XCTest
@testable import DossierMD

// TWIN: Android ui/ReportRecipientsTest.kt + ReportsFinalDialogTest.kt ↔ web
// lib/reportRecipients.test.ts + ReportsPage.password.test.tsx. Vectors come from ONE fixture,
// tests/fixtures/report_recipients_v1.json (registered in project.yml).
final class ReportScheduleValidationTests: XCTestCase {
    private var fixture: VMFixture!
    private var vm: MainViewModel!
    private let recipient422 = #"{"detail":[{"loc":["body","recipient_email"],"msg":"RAW_SENTINEL","input":"SECRET_SENTINEL","type":"value_error"}]}"#

    private func vectors() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "report_recipients_v1", withExtension: "json"))
        return try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    }

    // MARK: pure twin vectors

    func testCopyAndEveryLocalVectorMatchTheFixture() throws {
        let f = try vectors()
        XCTAssertEqual(f["error"] as? String, REPORT_RECIPIENT_ERROR)
        let local = try XCTUnwrap(f["local"] as? [[String: Any]])
        XCTAssertGreaterThanOrEqual(local.count, 30)
        for v in local {
            let value = try XCTUnwrap(v["value"] as? String)
            let required = try XCTUnwrap(v["required"] as? Bool)
            XCTAssertEqual(reportRecipientError(value, required: required), v["error"] as? String,
                "value=\(value.unicodeScalars.map(\.value)) required=\(required)")
        }
    }

    func testTrimAndInnerChecksUseOnlyTheFixtureWhitespaceScalars() throws {
        let set = try XCTUnwrap(try vectors()["whitespace"] as? [Int])
        for cp in set {
            let ws = String(Unicode.Scalar(UInt32(cp))!)
            XCTAssertEqual(trimRecipient(ws + "a@b.c" + ws), "a@b.c", "U+\(String(cp, radix: 16))")
            XCTAssertEqual(reportRecipientError("a" + ws + "x@b.c", required: true), REPORT_RECIPIENT_ERROR)
        }
        // Not in the set: `.whitespacesAndNewlines` would trim U+0085; the twin must not.
        XCTAssertEqual(trimRecipient("\u{85}a@b.c"), "\u{85}a@b.c")
        // "\r\n" is ONE Character; the scalar walk still sees the control characters.
        XCTAssertEqual(reportRecipientError("a@b.c\r\n", required: true), REPORT_RECIPIENT_ERROR)
    }

    func testEveryServerVectorMatchesBothReaders() throws {
        let server = try XCTUnwrap(try vectors()["server"] as? [[String: Any]])
        for v in server {
            let name = v["name"] as? String ?? "?"
            let status = try XCTUnwrap(v["status"] as? Int)
            let json = try XCTUnwrap(v["json"] as? Bool)
            let detail: Any? = v["detail"] is NSNull ? nil : v["detail"]
            let expected = v["error"] as? String
            XCTAssertEqual(recipientValidationError(status: status, json: json, detail: detail), expected, name)
            let body: String
            if json {
                let data = try JSONSerialization.data(withJSONObject: ["detail": detail ?? NSNull()])
                body = String(decoding: data, as: UTF8.self)
            } else { body = "<html>Portal</html>" }
            let error = ApiError.http(status: status, body: body, contentType: json ? "application/json" : "text/html")
            XCTAssertEqual(recipientValidationError(error), expected, name)
        }
        XCTAssertNil(recipientValidationError(URLError(.timedOut)))
    }

    /// Fixed fixtures: London's DST edges and repeated hour, plus Kathmandu's +05:45, as days in
    /// the ACCOUNT zone; the server's next_run_at itself is never rewritten.
    func testNextRunLabelUsesTheAccountZoneAcrossDstAndKathmandu() throws {
        let cases: [(String, String, String)] = [
            ("Europe/London", "2026-03-29T00:30:00Z", "2026-03-29"),
            ("Europe/London", "2026-03-29T01:30:00Z", "2026-03-29"),
            ("Europe/London", "2026-10-25T00:30:00Z", "2026-10-25"),
            ("Europe/London", "2026-10-25T01:30:00Z", "2026-10-25"),
            ("Europe/London", "2026-10-24T23:30:00Z", "2026-10-25"),
            ("Asia/Kathmandu", "2026-03-29T00:30:00Z", "2026-03-29"),
            ("Asia/Kathmandu", "2026-10-20T18:30:00Z", "2026-10-21"),
        ]
        for (zone, at, day) in cases {
            let json = #"{"id":"s1","template_id":"t1","member_id":"mem-1","template_name":"GP visit pack","recipient_email":"robert@example.test","cadence":"weekly","active":true,"password_set":true,"next_run_at":"\#(at)","created_at":"2026-08-24"}"#
            let schedule = try JSONDecoder().decode(ReportScheduleOut.self, from: Data(json.utf8))
            let context = resolveFormatContext(AccountFormatPreferences(date_style: "ymd", timezone: zone),
                DisplayRuntime(locale: "en-GB", timezone: "UTC"))
            XCTAssertEqual(reportScheduleSubtitle(schedule, context: context), "robert@example.test · weekly · next \(day)", "\(zone) \(at)")
            XCTAssertEqual(schedule.next_run_at, at)
        }
    }

    // MARK: ReportScheduleWrites.create over the real repository

    @MainActor
    override func setUp() async throws {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
    }

    override func tearDown() async throws {
        await MainActor.run {
            vm?.onAppBackgrounded()
            vm?.cancelSignIn()
            fixture?.tearDown()
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
        clearTestFamilyKeys()
    }

    @MainActor private func writes() throws -> (ReportScheduleWrites, Session) {
        guard case .LoggedIn(let session) = vm.auth else { throw URLError(.userAuthenticationRequired) }
        let state = vm.reportScheduleWrites(session)
        // The password is made on this device; its keys go on the update.
        try storeTestFamilyKeys(session.activeFamilyId)
        RecoveryURLProtocol.route("/report-schedules/s1", .init(body: created("recipient@example.test")))
        state.open(ReportTemplateOut(id: "t1", member_id: "member-1", name: "Report", created_at: "2026-10-01"))
        return (state, session)
    }

    private func created(_ email: String) -> String {
        #"{"id":"s1","template_id":"t1","member_id":"member-1","template_name":"Report","recipient_email":"\#(email)","cadence":"weekly","active":true,"password_set":true,"next_run_at":"2026-10-11T00:30:00Z","created_at":"2026-10-01"}"#
    }

    private func sent() -> [URLRequest] {
        RecoveryURLProtocol.requests().filter { $0.httpMethod == "POST" && $0.url!.path.hasSuffix("/report-schedules") }
    }

    private func bodyOf(_ r: URLRequest) -> String {
        if let body = r.httpBody { return String(decoding: body, as: UTF8.self) }
        guard let stream = r.httpBodyStream else { return "" }
        stream.open(); defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable { let n = stream.read(&buffer, maxLength: buffer.count); if n <= 0 { break }; data.append(buffer, count: n) }
        return String(decoding: data, as: UTF8.self)
    }

    private func recipient(_ r: URLRequest) -> String? {
        (try? JSONSerialization.jsonObject(with: Data(bodyOf(r).utf8)) as? [String: Any])?["recipient_email"] as? String
    }

    @MainActor func testDirectCreatePreflightsBeforeBeginKeyOrRequest() async throws {
        let (state, session) = try writes()
        let required = try XCTUnwrap(try vectors()["local"] as? [[String: Any]]).filter { $0["required"] as? Bool == true }
        for v in required {
            guard let expected = v["error"] as? String, let value = v["value"] as? String else { continue }
            let key = state.createAttemptKey
            state.email = value
            state.cadence = "fortnightly"
            let focus = state.recipientFocus
            state.create(fixture.repository, session.activeFamilyId)
            XCTAssertEqual(state.recipientError, expected, value)
            XCTAssertEqual(state.recipientFocus, focus + 1)
            XCTAssertFalse(state.submit.saving)
            XCTAssertNil(state.writeTask)
            XCTAssertEqual(state.email, value)
            XCTAssertEqual(state.cadence, "fortnightly")
            XCTAssertEqual(state.createAttemptKey, key)
        }
        XCTAssertTrue(sent().isEmpty)
        // Any edit clears it; a plausible value sends the fixture-trimmed text, never a rewrite.
        state.email = "\u{FEFF} Dr Example <Doctor@Example.test> "
        XCTAssertNil(state.recipientError)
        RecoveryURLProtocol.route("/report-schedules", .init(status: 201, body: created("doctor@example.test")))
        state.create(fixture.repository, session.activeFamilyId)
        try await waitUntil { state.password != nil }
        XCTAssertEqual(sent().map(recipient), ["Dr Example <Doctor@Example.test>"])
    }

    @MainActor func testDoubleSubmitSendsOneRequestAndAHeldPasswordBlocksTheNext() async throws {
        let (state, session) = try writes()
        state.email = "recipient@example.test"
        RecoveryURLProtocol.route("/report-schedules", .init(status: 201, body: created("recipient@example.test"), delay: 1))
        state.create(fixture.repository, session.activeFamilyId)
        state.create(fixture.repository, session.activeFamilyId)
        try await waitUntil { state.password != nil }
        XCTAssertEqual(sent().count, 1)
        state.create(fixture.repository, session.activeFamilyId)
        XCTAssertEqual(sent().count, 1, "a held password blocks every other schedule write until Done")
        state.done()
        XCTAssertNil(state.password)
    }

    @MainActor func testServerRecipient422KeepsDraftAndFocus() async throws {
        let (state, session) = try writes()
        state.email = "doctor@example.test"
        state.cadence = "weekly"
        RecoveryURLProtocol.route("/report-schedules", .init(status: 422, body: recipient422))
        let focus = state.recipientFocus
        state.create(fixture.repository, session.activeFamilyId)
        try await waitUntil { state.recipientError != nil }
        XCTAssertEqual(state.recipientError, REPORT_RECIPIENT_ERROR)
        XCTAssertEqual(state.recipientFocus, focus + 1)
        XCTAssertNil(state.createError, "the recipient refusal is the field's error, not the form's")
        XCTAssertFalse(state.createFieldsReadOnly)
        XCTAssertEqual(state.email, "doctor@example.test")
        XCTAssertEqual(state.cadence, "weekly")
        state.email = "gp@example.test"
        RecoveryURLProtocol.route("/report-schedules", .init(status: 201, body: created("gp@example.test")))
        state.create(fixture.repository, session.activeFamilyId)
        try await waitUntil { state.password != nil }
        XCTAssertEqual(sent().map(recipient), ["doctor@example.test", "gp@example.test"])
        XCTAssertEqual(Set(sent().compactMap { $0.value(forHTTPHeaderField: "Idempotency-Key") }).count, 1)
    }

    @MainActor func testUnrelated422RemainsFormError() async throws {
        let (state, session) = try writes()
        state.email = "doctor@example.test"
        RecoveryURLProtocol.route("/report-schedules", .init(status: 422,
            body: #"{"detail":[{"loc":["body","cadence"],"msg":"bad"},{"loc":["body","recipient_email","x"],"msg":"bad"}]}"#))
        state.create(fixture.repository, session.activeFamilyId)
        try await waitUntil { state.createError != nil }
        XCTAssertEqual(state.createError, SCHEDULE_CREATE_FAILED)
        XCTAssertNil(state.recipientError)
    }

    @MainActor func testUnknownReplayBypassesNewPreflightAndUsesFrozenBody() async throws {
        let (state, session) = try writes()
        state.email = "not-an-email"
        state.cadence = "weekly"
        // The body an older build already sent (it had no preflight), whose answer was lost.
        let preflight = state.recipientPreflight
        state.recipientPreflight = { _ in nil }
        RecoveryURLProtocol.route("/report-schedules", .init(status: 503, body: "{}"))
        state.create(fixture.repository, session.activeFamilyId)
        try await waitUntil { state.createOutcomeUnknown && !state.submit.saving }
        state.recipientPreflight = preflight
        XCTAssertTrue(state.createFieldsReadOnly)
        // A proxy's HTML 422 is not DossierMD's answer: still locked, no inline error.
        RecoveryURLProtocol.route("/report-schedules", .init(status: 422, contentType: "text/html", body: "<html>Portal</html>"))
        state.create(fixture.repository, session.activeFamilyId)
        try await waitUntil { self.sent().count == 2 && !state.submit.saving }
        XCTAssertTrue(state.createOutcomeUnknown)
        XCTAssertNil(state.recipientError)
        // DossierMD's recipient 422 refuses the FROZEN replay: only that draft unlocks.
        RecoveryURLProtocol.route("/report-schedules", .init(status: 422, body: recipient422))
        state.create(fixture.repository, session.activeFamilyId)
        try await waitUntil { state.recipientError != nil }
        XCTAssertFalse(state.createOutcomeUnknown)
        XCTAssertFalse(state.createFieldsReadOnly)
        XCTAssertEqual(state.email, "not-an-email")
        XCTAssertEqual(state.cadence, "weekly")
        let bodies = sent().map(bodyOf)
        XCTAssertEqual(bodies.count, 3)
        XCTAssertEqual(Set(bodies).count, 1, "every replay is the frozen body")
        // A NEW attempt: the preflight applies again; the correction creates one schedule.
        state.create(fixture.repository, session.activeFamilyId)
        XCTAssertEqual(sent().count, 3)
        state.email = "gp@example.test"
        RecoveryURLProtocol.route("/report-schedules", .init(status: 201, body: created("gp@example.test")))
        state.create(fixture.repository, session.activeFamilyId)
        try await waitUntil { state.password != nil }
        XCTAssertEqual(sent().count, 4)
        XCTAssertEqual(recipient(sent()[3]), "gp@example.test")
        XCTAssertEqual(Set(sent().compactMap { $0.value(forHTTPHeaderField: "Idempotency-Key") }).count, 1)
    }

    @MainActor func testRetiredOwnerTakesNeitherErrorNorSecretFromALateAnswer() async throws {
        let (old, session) = try writes()
        old.email = "doctor@example.test"
        RecoveryURLProtocol.route("/report-schedules", .init(status: 422, body: recipient422, delay: 1))
        old.create(fixture.repository, session.activeFamilyId)
        let late = try XCTUnwrap(old.writeTask)
        _ = vm.reportScheduleWrites(Session(me: session.me, activeFamilyId: "other-family", selfMemberId: session.selfMemberId))
        let current = vm.reportScheduleWrites(session)
        await late.value
        XCTAssertNil(old.recipientError)
        XCTAssertNil(old.password)
        XCTAssertNil(current.recipientError)
        XCTAssertFalse(current === old)
    }
}
