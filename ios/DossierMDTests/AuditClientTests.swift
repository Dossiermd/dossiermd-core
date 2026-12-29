import XCTest
@testable import DossierMD

/// Client-side account-security checks. TWIN: android AuditClientTest.kt.
final class AuditClientTests: XCTestCase {
    private func http(_ status: Int, _ body: String) -> ApiError {
        .http(status: status, body: body, contentType: "application/json")
    }

    // --- The one passkey re-auth helper ----------------------------------------------------------

    @MainActor func testAPasskeyOnlyAccountIsAskedOnceThenSendsThePasskeyWithThePassword() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        try fixture.tokens.save(TokenPair(access_token: "access-1", refresh_token: "refresh-1", token_type: "bearer"))
        RecoveryURLProtocol.route("/auth/step-up/passkey/begin", .init(body: #"{"handle":"h-1","options":{"challenge":"c"}}"#))
        let state = ReauthPasskeyState(passkeys: StepUpPasskeys(provider: { _ in ["id": "credential", "type": "public-key"] }))
        var sent: [ReauthPasskeyProof?] = []
        do {
            try await state.send(fixture.repository.api, familyId: "family-1") { proof in
                sent.append(proof)
                throw self.http(400, #"{"detail":{"code":"passkey_required","message":"x"}}"#)
            }
            XCTFail("the refusal surfaces")
        } catch {
            XCTAssertEqual(reauthFactorMessage(error), PASSKEY_REQUIRED)
        }
        XCTAssertTrue(state.needed)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/step-up/passkey/begin"), 0, "no ceremony before the server asked")
        try await state.send(fixture.repository.api, familyId: "family-1") { proof in sent.append(proof) }
        XCTAssertEqual(sent.count, 2)
        XCTAssertNil(sent[0])
        XCTAssertEqual(sent[1]?.handle, "h-1")
        XCTAssertEqual(sent[1]?.assertion["id"], .string("credential"))
        XCTAssertEqual(sent[1]?.description, "ReauthPasskeyProof([redacted])")
        let begin = try XCTUnwrap(RecoveryURLProtocol.requests().last { $0.url?.path.hasSuffix("/auth/step-up/passkey/begin") == true })
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: bodyData(begin)) as? [String: Any])
        XCTAssertEqual(body["purpose"] as? String, "reauth")
        XCTAssertEqual(body["family_id"] as? String, "family-1")
    }

    @MainActor func testCancellingAnEmailChangeSendsOnlyTheDelete() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        try fixture.tokens.save(TokenPair(access_token: "access-1", refresh_token: "refresh-1", token_type: "bearer"))
        RecoveryURLProtocol.route("/auth/change-email", .init(status: 204, body: ""))
        try await fixture.repository.api.cancelEmailChange()
        let sent = RecoveryURLProtocol.requests().filter { $0.url?.path.hasSuffix("/auth/change-email") == true }
        XCTAssertEqual(sent.map(\.httpMethod), ["DELETE"])
        XCTAssertTrue(fixture.repository.hasSession())
    }

    @MainActor func testACancelledPasskeySendsNothing() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        try fixture.tokens.save(TokenPair(access_token: "access-1", refresh_token: "refresh-1", token_type: "bearer"))
        RecoveryURLProtocol.route("/auth/step-up/passkey/begin", .init(body: #"{"handle":"h","options":{}}"#))
        let state = ReauthPasskeyState(passkeys: StepUpPasskeys(provider: { _ in nil }))
        _ = try? await state.send(fixture.repository.api, familyId: "family-1") { _ in
            throw self.http(400, #"{"detail":{"code":"passkey_required"}}"#)
        }
        var called = false
        do {
            try await state.send(fixture.repository.api, familyId: "family-1") { _ in called = true }
            XCTFail("a cancelled ceremony refuses")
        } catch let refusal as ReauthPasskeyRefusal {
            XCTAssertEqual(refusal.message, PASSKEY_FACTOR_CANCELLED)
            XCTAssertEqual(reauthRefusalMessage(refusal), PASSKEY_FACTOR_CANCELLED)
        }
        XCTAssertFalse(called)
    }

    // The apps know up front, like web: `/me.mfa_enrolled` with the authenticator app off.
    @MainActor func testAPasskeyOnlyAccountIsKnownUpFrontAndSendsThePasskeyTheFirstTime() async throws {
        func me(_ extra: String) throws -> Me {
            try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"a@example.com","display_name":"A","units":[]\#(extra)}"#.utf8))
        }
        XCTAssertTrue(passkeyNeededUpFront(try me(#","mfa_enrolled":true"#), twoFactorEnabled: false))
        XCTAssertFalse(passkeyNeededUpFront(try me(#","mfa_enrolled":true"#), twoFactorEnabled: true), "an authenticator app answers instead")
        XCTAssertFalse(passkeyNeededUpFront(try me(#","mfa_enrolled":true"#), twoFactorEnabled: nil), "an unknown 2FA status says nothing")
        XCTAssertFalse(passkeyNeededUpFront(try me(#","mfa_enrolled":true,"is_demo":true"#), twoFactorEnabled: false))
        XCTAssertFalse(passkeyNeededUpFront(try me(""), twoFactorEnabled: false), "an older /me says nothing")
        XCTAssertFalse(passkeyNeededUpFront(nil, twoFactorEnabled: false))
        XCTAssertEqual(REAUTH_PASSKEY_NOTE, "You'll also confirm with your passkey.")
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        try fixture.tokens.save(TokenPair(access_token: "access-1", refresh_token: "refresh-1", token_type: "bearer"))
        RecoveryURLProtocol.route("/auth/step-up/passkey/begin", .init(body: #"{"handle":"h-first","options":{}}"#))
        let state = ReauthPasskeyState(passkeys: StepUpPasskeys(provider: { _ in ["id": "credential", "type": "public-key"] }))
        state.knownUpFront = true
        XCTAssertTrue(state.needed)
        let handle = try await state.send(fixture.repository.api, familyId: "family-1") { proof in proof?.handle }
        XCTAssertEqual(handle, "h-first")
    }

    // The reset-hold cancel carries the owner admission like every re-auth body, and
    // every request carrying a password or a passkey assertion prints redacted.
    func testResetHoldCancelCarriesTheOwnerAdmissionAndCredentialsPrintRedacted() throws {
        let proof: [String: JSONValue] = ["id": .string("credential")]
        let cancel = SigninAttemptProof(preauth_nonce: "nonce", attempt_grant: "grant")
            .applying(to: ResetHoldCancelRequest(current_password: "secret-pw"))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(cancel)) as? [String: Any])
        XCTAssertEqual(json["preauth_nonce"] as? String, "nonce")
        XCTAssertEqual(json["attempt_grant"] as? String, "grant")
        XCTAssertEqual(json["current_password"] as? String, "secret-pw")
        let printed: [(Any, String)] = [
            (cancel, "ResetHoldCancelRequest"),
            (MemberDeleteRequest(password: "secret-pw", passkey_handle: "h", passkey_assertion: proof), "MemberDeleteRequest"),
            (MoveOutRequest(create_connection: true, retention: "full_copy", password: "secret-pw"), "MoveOutRequest"),
            (LeaveFamilyRequest(stays: "everything", new_owner_user_id: nil, password: "secret-pw", totp_code: nil), "LeaveFamilyRequest"),
            (FamilyEraseRequest(password: "secret-pw", totp_code: nil, confirm: "DELETE"), "FamilyEraseRequest"),
            (ClaimGrantCreate(claimant_user_id: "login", current_password: "secret-pw"), "ClaimGrantCreate"),
            (RecoveryReissueRequest(password: "secret-pw"), "RecoveryReissueRequest"),
            (ApiTokenCreate(name: "k", current_password: "secret-pw"), "ApiTokenCreate"),
            (PasskeyRegisterBeginRequest(current_password: "secret-pw"), "PasskeyRegisterBeginRequest"),
        ]
        for (body, name) in printed {
            XCTAssertEqual(String(describing: body), "\(name)([redacted])")
            XCTAssertFalse(String(reflecting: body).contains("secret-pw"), name)
        }
    }

    func testReauthRefusalsReadLikeLeave() {
        XCTAssertEqual(reauthRefusalMessage(http(400, #"{"detail":"current password is required"}"#)), "That password didn't match.")
        XCTAssertEqual(reauthRefusalMessage(http(400, #"{"detail":"invalid two-factor code"}"#)), "Invalid code. Try again.")
        XCTAssertEqual(reauthRefusalMessage(http(409, #"{"detail":"Your sign-in settings changed. Please try again."}"#)), SIGN_IN_SETTINGS_CHANGED)
        XCTAssertNil(reauthRefusalMessage(http(409, #"{"detail":{"code":"person_has_login"}}"#)))
        XCTAssertTrue(isPasskeyRequired(http(400, #"{"detail":{"code":"passkey_required"}}"#)))
        XCTAssertFalse(isPasskeyRequired(http(409, #"{"detail":{"code":"passkey_required"}}"#)))
    }

    // --- Move-out, person delete and the security-review routes: the re-auth body on the wire ----

    func testTheReauthBodiesCarryThePasskeyPairOnlyWhenPresent() throws {
        let proof: [String: JSONValue] = ["id": .string("credential")]
        let bodies: [any Encodable] = [
            MemberDeleteRequest(password: "pw", passkey_handle: "h", passkey_assertion: proof),
            MoveOutRequest(create_connection: true, retention: "full_copy", password: "pw", passkey_handle: "h", passkey_assertion: proof),
            LeaveFamilyRequest(stays: "everything", new_owner_user_id: nil, password: "pw", totp_code: nil, passkey_handle: "h", passkey_assertion: proof),
            FamilyEraseRequest(password: "pw", totp_code: nil, confirm: "DELETE", passkey_handle: "h", passkey_assertion: proof),
            ClaimGrantCreate(claimant_user_id: "login", current_password: "pw", passkey_handle: "h", passkey_assertion: proof),
            RecoveryReissueRequest(password: "pw", passkey_handle: "h", passkey_assertion: proof),
            ApiTokenCreate(name: "k", current_password: "pw", passkey_handle: "h", passkey_assertion: proof),
        ]
        for body in bodies {
            let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
            XCTAssertEqual(json["passkey_handle"] as? String, "h", "\(type(of: body))")
            XCTAssertEqual((json["passkey_assertion"] as? [String: Any])?["id"] as? String, "credential", "\(type(of: body))")
        }
        let plain = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(MemberDeleteRequest(password: "pw"))) as? [String: Any])
        XCTAssertNil(plain["passkey_handle"])
        XCTAssertNil(plain["passkey_assertion"])
        XCTAssertEqual(MOVE_OUT_REAUTH_HINT, "Confirm it's you. Your new family gets its own recovery phrase.")
        XCTAssertEqual(PERSON_DELETE_REAUTH, "Deleting a person can't be undone. Enter your password to confirm.")
    }

    func testAClaimPermissionAsksForThePasskeyByCode() {
        XCTAssertEqual(claimPermissionError(http(400, #"{"detail":{"code":"passkey_required","message":"x"}}"#), mint: true), PASSKEY_REQUIRED)
        XCTAssertEqual(claimPermissionError(http(400, #"{"detail":{"code":"reauth_failed","message":"x"}}"#), mint: true), RECENT_AUTH_FAILED)
    }

    func testAReservedPersonIsNeverShownAsTheMachineCode() {
        XCTAssertEqual(friendlyWriteError(http(409, #"{"detail":"person_reserved: raw"}"#), "fallback"), PERSON_RESERVED_COPY)
    }

    // --- A paused-for-review schedule's 409 says the server's words ------------------------------

    func testAResumeRefusedForReviewShowsTheServerMessage() {
        let message = "The saved report's sections changed. Only the person who set up this schedule can resume it."
        XCTAssertEqual(friendlyWriteError(http(409, #"{"detail":{"code":"report_review_required","message":"\#(message)"}}"#), "fallback"), message)
    }

    // --- Private records and sharing scope -------------------------------------------------------

    func testAnAdminsRaiseIsSentForConfirmation() {
        XCTAssertEqual(roleChangeMessage("admin"), "Sent to an owner to confirm.")
        XCTAssertNil(roleChangeMessage(nil))
        XCTAssertEqual(pendingRoleError(409, #"{"detail":{"code":"email_unverified","message":"x"}}"#), PENDING_EMAIL_UNVERIFIED)
    }

    func testEmergencyAccessCopyAndSubjectRule() {
        XCTAssertEqual(BREAK_GLASS_OFF_MESSAGE, "Emergency access is turned off.")
        XCTAssertTrue(breakGlassOff(http(404, #"{"detail":"feature not available"}"#)))
        XCTAssertFalse(breakGlassOff(http(404, #"{"detail":"grant not found"}"#)))
        XCTAssertEqual(grantFailureMessage(http(404, #"{"detail":"feature not available"}"#)), BREAK_GLASS_OFF_MESSAGE)
        XCTAssertEqual(includePrivateSubjectOnly("Maya"), "Only Maya can include their private records.")
        XCTAssertEqual(BREAK_GLASS_ABOUT_YOU, "Emergency access about you")
        XCTAssertTrue(privateNeedsSubject(MemberDto(id: "m", display_name: "Maya", is_self: false, user_id: "other")))
        XCTAssertFalse(privateNeedsSubject(MemberDto(id: "m", display_name: "Me", is_self: true, user_id: "me")))
        XCTAssertFalse(privateNeedsSubject(MemberDto(id: "m", display_name: "Kid")))
    }

    // --- Automatic sharing notices ---------------------------------------------------------------

    @MainActor func testAWideningPolicyChangeSendsTheReceiptInItsHeader() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        try fixture.tokens.save(TokenPair(access_token: "access-1", refresh_token: "refresh-1", token_type: "bearer"))
        RecoveryURLProtocol.route("/families/family-1/sharing-policy",
            .init(body: #"{"id":"policy-1","family_id":"family-1","enabled":true,"max_degree":2,"only_hereditary":false,"receive_history_alerts":true}"#))
        _ = try await fixture.repository.api.updateSharingPolicy("family-1",
            SharingPolicyUpdate(enabled: true, max_degree: 2, only_hereditary: false, receive_history_alerts: true), stepUpToken: "receipt")
        let request = try XCTUnwrap(RecoveryURLProtocol.requests().last { $0.url?.path.hasSuffix("/sharing-policy") == true })
        XCTAssertEqual(request.value(forHTTPHeaderField: "X-Step-Up-Token"), "receipt")
    }

    /// Only the changed field is sent: echoing a stale read could undo another admin's narrowing.
    func testAPolicyUpdateEncodesOnlyWhatChanged() throws {
        let body = try JSONSerialization.jsonObject(with: JSONEncoder().encode(SharingPolicyUpdate(max_degree: 2))) as? [String: Int]
        XCTAssertEqual(body, ["max_degree": 2])
    }

    // --- Remaining client halves -----------------------------------------------------------------

    func testAnUploaderWhoHasNotAgreedIsNotTheCallersConsentPrompt() {
        XCTAssertEqual(estimateErrorMessage(http(409, #"{"detail":"ai_photo_uploader_consent_required"}"#)),
            "The person who added this photo hasn't agreed to send photos to the AI service. They can turn it on in their own settings, or describe the meal instead.")
    }

    func testAnAttachmentBudgetRefusalIsATryAgainInTheServersWords() {
        let tooMany = "Too many attempts. Please wait a moment and try again."
        XCTAssertEqual(readFailureMessage(http(429, #"{"detail":"\#(tooMany)"}"#), "fallback"), tooMany)
        let busy = "This is busy right now. Try again in 1 second."
        XCTAssertEqual(inboxPreviewFailureMessage(http(503, #"{"detail":{"code":"resource_busy","message":"\#(busy)"}}"#)), busy)
        XCTAssertNil(readRetryLaterMessage(http(404, #"{"detail":"not found"}"#)))
        XCTAssertNil(readRetryLaterMessage(http(503, #"{"detail":{"code":"other"}}"#)))
    }

    private func bodyData(_ request: URLRequest) throws -> Data {
        if let body = request.httpBody { return body }
        let stream = try XCTUnwrap(request.httpBodyStream)
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            guard count > 0 else { break }
            data.append(contentsOf: buffer.prefix(count))
        }
        return data
    }
}
