import XCTest
@testable import DossierMD

/// Intake admission: the IntakeMessages twin and the native SendIntakeLinkDialog wiring.
/// TWIN: web `src/lib/intakeMessages.test.ts` + `src/components/IntakeLinkDialog.test.tsx` ↔ Android
/// `IntakeAdmissionTest.kt` — the message vectors below are byte-identical on all three.
@MainActor
final class IntakeAdmissionTests: XCTestCase {
    private func detail(_ json: String) throws -> JSONValue {
        try JSONDecoder().decode(JSONValue.self, from: Data(json.utf8))
    }

    // MARK: - The twin's copy and helpers

    func testTheCopyIsExact() {
        XCTAssertEqual(INTAKE_PENDING_LIMIT_MESSAGE, "This questionnaire cannot be submitted yet. Ask the sender to review pending questionnaires, then try again.")
        XCTAssertEqual(INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE, "This saved questionnaire cannot be applied. Review it and add its details manually.")
        XCTAssertEqual(INTAKE_MAX_USES_INVALID_MESSAGE, "Choose a use limit from 1 to 100.")
        XCTAssertEqual(INTAKE_CODE_SYSTEM_INVALID_MESSAGE, "Choose a listed code system or leave the item uncoded.")
        XCTAssertEqual(INTAKE_INVALID_SUBMISSION_MESSAGE, "We couldn't accept these answers. Check the form and try again.")
        XCTAssertEqual(INTAKE_ALREADY_REVIEWED_MESSAGE, "This questionnaire has already been reviewed. Refresh the list.")
        XCTAssertEqual(INTAKE_LINK_UNAVAILABLE_MESSAGE,
                       "This intake link is unavailable. It may have expired, been revoked or reached its submission limit. Ask the sender for a new link.")
        XCTAssertEqual(INTAKE_LINK_EXHAUSTED_MESSAGE, "This link has reached its submission limit. Create a new link to accept more questionnaires.")
        XCTAssertEqual(INTAKE_DETAIL_UNAVAILABLE_MESSAGE, "We couldn't load these answers. Try again.")
        XCTAssertEqual(INTAKE_MAX_USES_DEFAULT, 10)
        XCTAssertEqual(INTAKE_MAX_USES_MIN, 1)
        XCTAssertEqual(INTAKE_MAX_USES_MAX, 100)
    }

    func testTheErrorMapperMapsOnlyTheFixedCodesAndLocations() throws {
        let mapped: [(Int, String, String)] = [
            (409, #"{"code":"intake_pending_limit","message":"server text"}"#, INTAKE_PENDING_LIMIT_MESSAGE),
            (422, #"{"code":"intake_answers_unprocessable","message":"server text"}"#, INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE),
            (422, #"[{"type":"less_than_equal","loc":["body","max_uses"],"msg":"Input should be less than or equal to 100","input":101,"ctx":{"le":100}}]"#, INTAKE_MAX_USES_INVALID_MESSAGE),
            (422, #"[{"type":"enum","loc":["body","answers","conditions",0,"code_system"],"msg":"Input should be 'icd10', 'snomed', 'loinc' or 'none'","input":"old-system"}]"#, INTAKE_CODE_SYSTEM_INVALID_MESSAGE),
            (422, #"[{"loc":["body","expires_in_days"],"msg":"x"},{"loc":["body","max_uses"],"msg":"y"}]"#, INTAKE_MAX_USES_INVALID_MESSAGE),
            (400, #""invalid submission""#, INTAKE_INVALID_SUBMISSION_MESSAGE),
            (409, #""submission already processed""#, INTAKE_ALREADY_REVIEWED_MESSAGE),
        ]
        for (status, json, copy) in mapped {
            XCTAssertEqual(intakeErrorMessage(status, try detail(json)), copy, json)
        }
        let unmapped: [(Int, String)] = [
            (422, #"{"code":"intake_pending_limit","message":"server text"}"#),
            (409, #"{"code":"intake_answers_unprocessable","message":"server text"}"#),
            (409, #"{"code":"something_else","message":"server text"}"#),
            (422, #"{"code":"history_page_too_large","message":"Choose fewer items per page."}"#),
            (422, #"[{"loc":["body","expires_in_days"],"msg":"Input should be greater than or equal to 1","input":0}]"#),
            (422, #"[{"loc":["body","max_uses_extra"],"msg":"x"}]"#),
            (422, #"[{"loc":"max_uses","msg":"x"}]"#),
            (400, #"[{"loc":["body","max_uses"],"msg":"x"}]"#),
            (400, #""Invalid submission""#),
            (409, #""invalid submission""#),
            (404, #""submission not found""#),
            (500, "null"),
        ]
        for (status, json) in unmapped {
            XCTAssertNil(intakeErrorMessage(status, try detail(json)), "\(status) \(json)")
        }
        XCTAssertNil(intakeErrorMessage(500, nil))
        XCTAssertNil(intakeErrorMessage(URLError(.notConnectedToInternet)))
        // Through a thrown error: the body's `detail`, never its text.
        XCTAssertEqual(intakeErrorMessage(ApiError.http(status: 409, body: #"{"detail":{"code":"intake_pending_limit","message":"x"}}"#, contentType: "application/json")),
                       INTAKE_PENDING_LIMIT_MESSAGE)
        XCTAssertNil(intakeErrorMessage(ApiError.http(status: 409, body: "<html>proxy</html>", contentType: "text/html")))
    }

    func testTheLinkHelpersAreExact() {
        XCTAssertFalse(intakeLinkExhausted(9, 10))
        XCTAssertTrue(intakeLinkExhausted(10, 10))
        XCTAssertTrue(intakeLinkExhausted(150, 150))
        XCTAssertTrue(intakeLinkExhausted(151, 150))
        XCTAssertEqual(maxUsesHint(1), "This link can accept up to 1 submission.")
        XCTAssertEqual(maxUsesHint(10), "This link can accept up to 10 submissions.")
        XCTAssertEqual(maxUsesHint(100), "This link can accept up to 100 submissions.")
        XCTAssertEqual(usageLine(3, 10), "Used 3 of 10")
        XCTAssertEqual(usageLine(150, 150), "Used 150 of 150")
        XCTAssertEqual(loadedCountLabel(1), "Loaded 1 questionnaire")
        XCTAssertEqual(loadedCountLabel(2), "Loaded 2 questionnaires")
    }

    // MARK: - The mint body

    private func encoded(_ body: IntakeLinkCreate) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
    }

    func testTheCreateBodyCarriesTheUseLimit() throws {
        XCTAssertEqual(try encoded(IntakeLinkCreate())["max_uses"] as? Int, 10)
        let normal = try encoded(intakeLinkCreate(expiryDays: "14", passwordProtect: true, recipientEmail: " relative@example.test ", maxUses: 10))
        XCTAssertEqual(normal["max_uses"] as? Int, 10)
        XCTAssertEqual(normal["expires_in_days"] as? Int, 14)
        XCTAssertEqual(normal["password_protect"] as? Bool, true)
        XCTAssertEqual(normal["recipient_email"] as? String, "relative@example.test")
        XCTAssertNil(try encoded(intakeLinkCreate(expiryDays: "14", passwordProtect: true, recipientEmail: "", maxUses: 25))["recipient_email"])
    }

    // TWIN: web IntakeLinkDialog `parseMaxUses` ↔ Android IntakeAdmissionTest (same vectors).
    func testTheUseLimitIsAWholeNumberFromOneToOneHundred() {
        let vectors: [(String, Int?)] = [
            ("1", 1), ("10", 10), ("100", 100), (" 7 ", 7), ("007", 7),
            ("0", nil), ("101", nil), ("", nil), ("  ", nil), ("1.5", nil), ("-1", nil),
            ("1e2", nil), ("1000", nil), ("\u{0663}", nil), ("+5", nil),
        ]
        for (typed, parsed) in vectors { XCTAssertEqual(parseMaxUses(typed), parsed, typed) }
    }

    // MARK: - Real transport: a refused mint keeps the session and maps to the fixed sentence

    func testARefusedMintMapsToTheLimitSentenceAndLeavesTheSessionAlone() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        let generation = fixture.tokens.displayGeneration()
        RecoveryURLProtocol.route("/intake-links", .init(status: 422, body:
            #"{"detail":[{"type":"less_than_equal","loc":["body","max_uses"],"msg":"Input should be less than or equal to 100","input":101,"ctx":{"le":100}}]}"#))
        // The dialog refuses 101 before sending; the server's own refusal still maps.
        let body = IntakeLinkCreate(max_uses: 101)
        do {
            _ = try await fixture.repository.createIntakeLink("family-1", "mem-1", body)
            XCTFail("a refused mint must not produce a link")
        } catch {
            XCTAssertEqual(intakeErrorMessage(error), INTAKE_MAX_USES_INVALID_MESSAGE)
            XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        }
        let posts = RecoveryURLProtocol.requests().filter { $0.httpMethod == "POST" && $0.url!.path.hasSuffix("/intake-links") }
        XCTAssertEqual(posts.count, 1, "no automatic retry")
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/refresh"), 0)
        XCTAssertEqual(fixture.tokens.displayGeneration(), generation)
    }

    func testThePendingLimitAndInvalidSubmissionMapThroughTheTransport() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/intake-submissions/sub-1/apply", .init(status: 409, body: #"{"detail":"submission already processed"}"#))
        do { _ = try await fixture.repository.applyIntakeSubmission("family-1", "sub-1"); XCTFail("409 must throw") }
        catch { XCTAssertEqual(intakeErrorMessage(error), INTAKE_ALREADY_REVIEWED_MESSAGE) }
        RecoveryURLProtocol.route("/intake-submissions/sub-1/apply", .init(status: 422, body: #"{"detail":{"code":"intake_answers_unprocessable","message":"x"}}"#))
        do { _ = try await fixture.repository.applyIntakeSubmission("family-1", "sub-1"); XCTFail("422 must throw") }
        catch { XCTAssertEqual(intakeErrorMessage(error), INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE) }
    }

    // MARK: - The dialog's wiring (SwiftUI has no view-test harness here; pin the source)

    func testTheDialogMapsItsFailuresAndNoLongerSwallowsARevoke() throws {
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let source = try String(contentsOf: app.appendingPathComponent("Screens/IntakeWizard.swift"), encoding: .utf8)
        let dialog = try XCTUnwrap(source.components(separatedBy: "struct SendIntakeLinkDialog: View").dropFirst().first?
            .components(separatedBy: "// MARK: - Pending review").first)
        XCTAssertFalse(dialog.contains("try? await repo.deleteIntakeLink"))
        XCTAssertTrue(dialog.contains("createError = intakeErrorMessage(error) ?? friendlyWriteError(error, \"Couldn't create the link.\")"))
        XCTAssertTrue(dialog.contains("createError = intakeErrorMessage(error) ?? friendlyWriteError(error, INTAKE_REVOKE_FAILED)"))
        XCTAssertTrue(dialog.contains("Field(\"Maximum submissions\""))
        XCTAssertTrue(dialog.contains("if advanced {"), "the limit is an advanced option, not a step on the normal path")
        XCTAssertTrue(dialog.contains("usageLine(link.use_count, link.max_uses)"))
        XCTAssertTrue(dialog.contains("if intakeLinkExhausted(link.use_count, link.max_uses) {"))
        XCTAssertTrue(dialog.contains("Button(\"Create new link\") { create() }"))
        XCTAssertTrue(dialog.contains("guard !busy, let uses = parseMaxUses(maxUses) else { return }"))
        XCTAssertTrue(dialog.contains(".disabled(busy || parseMaxUses(maxUses) == nil)"))
        XCTAssertTrue(dialog.contains("if parseMaxUses(maxUses) == nil { WriteErrorText(message: INTAKE_MAX_USES_INVALID_MESSAGE) }"))
        // A refresh is published only after the mint answered.
        let create = try XCTUnwrap(dialog.components(separatedBy: "private func create()").dropFirst().first?
            .components(separatedBy: "private func revoke").first)
        XCTAssertTrue(create.contains("created = try await sharing.runSharing(repo)"))
        XCTAssertTrue(create.contains("refresh += 1\n            } catch is CancellationError {"))
    }
}
