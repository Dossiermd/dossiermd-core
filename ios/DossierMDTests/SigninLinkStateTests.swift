import XCTest
import SwiftUI
@testable import DossierMD

// TWIN: Android SigninLinkStateTest.
@MainActor final class SigninLinkStateTests: XCTestCase {
    // TWIN: Android SigninCodeFlowTest.ownerMailActionUsesItsActionLabelAndExplainsCodeEntry.
    func testOwnerMailButtonHasActionLabelAndKeepsExplanationSeparate() async throws {
        let tokens = TokenStore(); tokens.clear()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration),
                             baseURL: { URL(string: "https://example.test/")! })
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let state = SigninLinkState()
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { _ in .init(status: 202, contentType: "application/json", body: "") }
        let host = DecimalFormHost(SigninCodeEntry(repo: repo, state: state, email: "person@example.test", stage: "primary"))
        defer { host.close() }
        try await host.activate("Email me a sign-in link")
        try await host.waitFor { state.message == EMAIL_LINK_REQUESTED }
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/signin-link/request"), 1)
        XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == EMAIL_ALTERNATIVE && !$0.accessibilityTraits.contains(.button) })
        XCTAssertFalse(tokens.hasSession())
    }

    // TWIN: Android SignInDeadlineTest's reset timeout copy and retained draft.
    func testResetTimeoutKeepsDraftAndExplainsTheDeadline() async throws {
        let tokens = TokenStore(); tokens.clear()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration),
                             baseURL: { URL(string: "https://example.test/")! })
        let repo = DossierMDRepository(api: api, tokens: tokens)
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { _ in .init(status: 0, contentType: nil, body: "", error: URLError(.timedOut)) }
        let host = DecimalFormHost(LoginScreen().environmentObject(vm))
        defer { host.close() }
        try await host.waitFor { !host.fields.isEmpty }
        try await host.paste("person@example.test", into: host.field("Email"))
        try await host.activate("Forgot password?")
        // The step keeps the address typed on the form.
        try await host.waitFor { host.fields.contains { $0.text == "person@example.test" } }
        try await host.activate("Send reset link")
        try await host.waitFor {
            host.accessibleObjects.contains { $0.accessibilityLabel == "DossierMD didn't answer in time. Try again." }
        }
        XCTAssertEqual(try host.field("Email").text, "person@example.test")
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/request-reset"), 1)
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel?.hasPrefix("If that email has an account") == true })
        XCTAssertFalse(tokens.hasSession())
    }

    // TWIN: Android LoginRecoveryParityTest + AuthRedesignTest: every way in is reachable, and Back returns.
    func testEveryOtherWayInHasItsOwnStep() async throws {
        let tokens = TokenStore(); tokens.clear()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration),
                             baseURL: { URL(string: "https://example.test/")! })
        let vm = MainViewModel(repo: DossierMDRepository(api: api, tokens: tokens), startBackgroundWork: false)
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { _ in .init(status: 202, contentType: "application/json", body: "") }
        let host = DecimalFormHost(LoginScreen().environmentObject(vm))
        defer { host.close() }
        func shows(_ label: String) -> Bool { host.accessibleObjects.contains { $0.accessibilityLabel == label } }

        try await host.waitFor { shows("Your health. In one record.") }
        add(host.picture("sign-in"))
        try await host.paste("person@example.test", into: host.field("Email"))
        try await host.activate(OTHER_WAYS_TO_SIGN_IN)
        try await host.waitFor { shows(GET_SIGNIN_CODE) }
        add(host.picture("other-ways"))
        try await host.activate(GET_SIGNIN_CODE)
        try await host.activate("Send code")
        try await host.waitFor { shows(SIGNIN_CODE_SENT) }
        add(host.picture("email-code"))
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/signin-link/request"), 1)
        // Correcting the address keeps the typed code.
        try await host.paste("ABCDE", into: host.field("Sign-in code"))
        try await host.paste("person2@example.test", into: host.field("Email"))
        XCTAssertEqual(try host.field("Sign-in code").text, "ABCDE")
        try await host.activate("Back")

        try await host.activate(OTHER_WAYS_TO_SIGN_IN)
        try await host.activate(USE_RECOVERY_PHRASE)
        try await host.waitFor { shows("Continue in browser") }
        try await host.activate("Back")

        try await host.activate(OTHER_WAYS_TO_SIGN_IN)
        try await host.activate(USE_SECRET_KEY)
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Secret Key (strict mode)" || $0.placeholder == "Secret Key (strict mode)" } }

        try await host.activate("Forgot password?")
        try await host.waitFor { shows(PASTE_RESET_LINK) }
        add(host.picture("forgot-password"))
        try await host.activate(PASTE_RESET_LINK)
        try await host.waitFor { shows(RESET_USE_LINK) }
        try await host.activate("Back")
        try await host.activate("Back")
        try await host.waitFor { shows("Your health. In one record.") }
        XCTAssertEqual(try host.field("Email").text, "person2@example.test")
        try await host.activate("Server: \(vm.apiEnv.label). Change")
        try await host.waitFor { shows("Choose your server") }
        add(host.picture("server"))
        XCTAssertFalse(tokens.hasSession())
    }

    // In a container, as AppRoot shows it: there a step change used to run the whole flow's clean-up.
    // TWIN: Android SigninCodeFlowTest.copiedCodeBypassesOnlyPrimaryWaitAndStillRequiresEnrolledFactor.
    func testAnAcceptedCodeAndTheTypedPasswordSurviveTheStepChange() async throws {
        let tokens = TokenStore(); tokens.clear()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration),
                             baseURL: { URL(string: "https://example.test/")! })
        let vm = MainViewModel(repo: DossierMDRepository(api: api, tokens: tokens), startBackgroundWork: false)
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json", body: #"{"attempt_grant":"grant","expires_in":300}"#)
        }
        let host = DecimalFormHost(ZStack { LoginScreen() }.environmentObject(vm))
        defer { host.close() }
        try await host.waitFor { !host.fields.isEmpty }
        try await host.paste("person@example.test", into: host.field("Email"))
        try await host.paste("a long enough password", into: host.field("Password"))
        try await host.activate(OTHER_WAYS_TO_SIGN_IN)
        try await host.activate(GET_SIGNIN_CODE)
        try await host.activate("I already have a code")
        try await host.waitFor { host.fields.count == 2 }
        try await host.paste("00000-00000-00000-00000-000001", into: host.field("Sign-in code"))
        try await host.activate("Continue")
        // Back on the form, which still holds the accepted code and the password.
        try await host.waitFor {
            host.accessibleObjects.contains { $0.accessibilityLabel == "Sign-in code accepted. Enter your password to continue." }
        }
        XCTAssertEqual(try host.field("Password").text, "a long enough password")
    }

    func testCopiedCodeUsesReceivingDeviceNonceAndOneUseGrant() throws {
        let state = SigninLinkState()
        let owner = SigninLinkOwner(email: "person@example.test", stage: "primary", generation: 1, origin: "https://example.test")
        state.bind(owner)
        state.code = "00000-00000-00000-00000-000001"
        let request = try XCTUnwrap(state.beginExchange())
        XCTAssertEqual(request.body.stage, "primary")
        XCTAssertEqual(request.body.code, "00000000000000000000000001")
        XCTAssertEqual(request.body.preauth_nonce.count, 43)
        let sent = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request.body)) as? [String: Any])
        XCTAssertNil(sent["token"], "the exchange sends the code, never a link token")
        XCTAssertNil(state.beginExchange(), "duplicate tap must not start another exchange")
        XCTAssertTrue(state.accept(AttemptGrantOut(attempt_grant: "grant", expires_in: 300), request: request, currentOwner: owner))
        XCTAssertEqual(state.code, "")
        XCTAssertEqual(state.message, "Sign-in code accepted. Enter your password to continue.")
        XCTAssertFalse(state.accept(AttemptGrantOut(attempt_grant: "duplicate", expires_in: 300), request: request, currentOwner: owner))
        let proof = try XCTUnwrap(state.takeProof(currentOwner: owner))
        XCTAssertEqual(proof.preauth_nonce, request.body.preauth_nonce)
        XCTAssertEqual(proof.attempt_grant, "grant")
        XCTAssertNil(state.takeProof(currentOwner: owner))
        XCTAssertEqual(state.factorNonce, proof.preauth_nonce)
        state.clear()
        XCTAssertNil(state.factorNonce)
        XCTAssertFalse(state.hasGrant)
    }

    func testCancelledWrongAccountStageSessionAndExpiredResponsesNeverPublish() throws {
        let owner = SigninLinkOwner(email: "a@example.test", stage: "reauth", generation: 4, origin: "https://example.test")
        for changed in [
            SigninLinkOwner(email: "b@example.test", stage: "reauth", generation: 4, origin: owner.origin),
            SigninLinkOwner(email: owner.email, stage: "primary", generation: 4, origin: owner.origin),
            SigninLinkOwner(email: owner.email, stage: owner.stage, generation: 5, origin: owner.origin),
            SigninLinkOwner(email: owner.email, stage: owner.stage, generation: 4, origin: "https://other.test")
        ] {
            let state = SigninLinkState(); state.bind(owner); state.code = "00000000000000000000000001"
            let request = try XCTUnwrap(state.beginExchange())
            XCTAssertFalse(state.accept(AttemptGrantOut(attempt_grant: "late", expires_in: 300), request: request, currentOwner: changed))
            XCTAssertFalse(state.hasGrant)
        }
        let state = SigninLinkState(); state.bind(owner); state.code = "00000000000000000000000001"
        let request = try XCTUnwrap(state.beginExchange())
        state.clear()
        XCTAssertFalse(state.accept(AttemptGrantOut(attempt_grant: "late", expires_in: 300), request: request, currentOwner: owner))
        state.code = "00000000000000000000000001"
        let fresh = try XCTUnwrap(state.beginExchange())
        XCTAssertNotEqual(request.body.preauth_nonce, fresh.body.preauth_nonce)
        XCTAssertTrue(state.accept(AttemptGrantOut(attempt_grant: "grant", expires_in: 1), request: fresh, currentOwner: owner, now: 100))
        XCTAssertNil(state.takeProof(currentOwner: owner, now: 102))
    }

    func testValidOwnerAttemptBypassesWaitButExpiryNeverSubmits() throws {
        let state = SigninLinkState(), retries = AuthRetryState()
        let now = Date().timeIntervalSince1970
        retries.record("password", ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120)
            .retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: now + 120, afterDate: false)))
        XCTAssertFalse(state.canSubmit(retries, "password"))
        let owner = SigninLinkOwner(email: "owner@example.test", stage: "reauth", generation: 1, origin: "https://example.test")
        state.bind(owner); state.code = "00000000000000000000000001"
        let request = try XCTUnwrap(state.beginExchange())
        XCTAssertTrue(state.accept(AttemptGrantOut(attempt_grant: "grant", expires_in: 300), request: request, currentOwner: owner))
        XCTAssertTrue(state.canSubmit(retries, "password"))
        XCTAssertNotNil(state.takeProof(currentOwner: owner))
        XCTAssertFalse(state.canSubmit(retries, "password"), "a consumed owner attempt never clears the ordinary wait")
        XCTAssertNil(state.factorNonce, "reauth proof cannot become primary factor continuation")
        XCTAssertTrue(retries.canRetry("password", now + 121))
        XCTAssertNotNil(retries.retry("password"), "clock expiry must not settle or replay an operation")
    }

    func testCredentialCallSerializesAndDiscardsCancelledOrChangedSessionReply() async throws {
        for changeSession in [false, true] {
            let tokens = TokenStore(); tokens.clear()
            defer { tokens.clear() }
            let repo = DossierMDRepository(api: ApiService(tokens: tokens), tokens: tokens)
            let state = SigninLinkState()
            var reply: CheckedContinuation<String, Never>?
            let started = expectation(description: "credential call started")
            let request = ChangePasswordRequest(current_password: "current", new_password: "new draft")
            let pending = Task {
                try await state.perform(repo, request) { _ in
                    await withCheckedContinuation { reply = $0; started.fulfill() }
                }
            }
            await fulfillment(of: [started], timeout: 1)
            do {
                _ = try await state.perform(repo, request) { _ in "duplicate" }
                XCTFail("duplicate credential write must be refused")
            } catch is CancellationError {} catch { XCTFail("\(error)") }
            if changeSession { tokens.clear() } else { state.clear() }
            reply?.resume(returning: "late")
            do { _ = try await pending.value; XCTFail("late response must be discarded") }
            catch is CancellationError {} catch { XCTFail("\(error)") }
            XCTAssertFalse(state.hasGrant)
            XCTAssertEqual(request.new_password, "new draft")
        }
    }

    func testOwnerExchangeRefusalsRetainInputAndNeverReplayAutomatically() async throws {
        for status in [429, 503] {
            let tokens = TokenStore(); tokens.clear()
            defer { tokens.clear(); AuthStubURLProtocol.reset() }
            let configuration = URLSessionConfiguration.ephemeral
            configuration.protocolClasses = [AuthStubURLProtocol.self]
            let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration),
                                 baseURL: { URL(string: "https://example.test/")! })
            let repo = DossierMDRepository(api: api, tokens: tokens)
            let state = SigninLinkState()
            state.code = "00000-00000-00000-00000-000001"
            AuthStubURLProtocol.reset()
            AuthStubURLProtocol.respond { _ in
                .init(status: status, contentType: "application/json",
                      body: status == 503 ? #"{"detail":{"code":"security_store_unavailable"}}"# : #"{"detail":{"code":"rate_limited"}}"#,
                      headers: ["Retry-After": "120"])
            }
            await state.request(repo, email: "person@example.test", stage: "primary", exchange: true)
            XCTAssertFalse(state.busy)
            XCTAssertEqual(state.code, "00000-00000-00000-00000-000001")
            XCTAssertFalse(state.hasGrant)
            XCTAssertFalse(state.retries.canRetry("exchange"))
            await state.request(repo, email: "person@example.test", stage: "primary", exchange: true)
            XCTAssertEqual(AuthStubURLProtocol.requests.count, 1, "a retry refusal never replays credentials")
            XCTAssertFalse(tokens.hasSession())
        }
    }

    func testClosureChoiceTransitionPreservesProofUntilParentDismissal() throws {
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let helper = try String(contentsOf: app.appendingPathComponent("UI/SigninLinkState.swift"), encoding: .utf8)
        let entryStart = try XCTUnwrap(helper.range(of: "struct SigninCodeEntry: View"))
        let entryEnd = try XCTUnwrap(helper.range(of: "struct SigninLinkScope", range: entryStart.upperBound..<helper.endIndex))
        let entry = String(helper[entryStart.lowerBound..<entryEnd.lowerBound])
        XCTAssertFalse(entry.contains(".onDisappear"), "Code entry may be recreated between closure steps; only its parent owns dismissal cleanup")
        XCTAssertTrue(entry.contains("TokenStore.sessionBoundaryChanged"), "Session boundaries must still retire authority")
        XCTAssertTrue(entry.contains("Button(\"Cancel sign-in code\") { state.clear() }"))

        let dialogs = try String(contentsOf: app.appendingPathComponent("Screens/AccountDialogs.swift"), encoding: .utf8)
        let dialogStart = try XCTUnwrap(dialogs.range(of: "struct CloseAccountDialog: View"))
        let dialogEnd = try XCTUnwrap(dialogs.range(of: "func deleteFamilyBodyCopy", range: dialogStart.upperBound..<dialogs.endIndex))
        let dialog = String(dialogs[dialogStart.lowerBound..<dialogEnd.lowerBound])
        XCTAssertTrue(dialog.contains("if let mode = state.selectedMode"))
        XCTAssertTrue(dialog.components(separatedBy: "\n").contains { line in
            line.contains(".onDisappear") && line.contains("ownerCode.clear()")
        }, "Dismissal, unlike a choice transition, must discard proof")
        XCTAssertTrue(dialog.contains("Button(\"Cancel\") { ownerCode.clear(); onDismiss() }"))

        for mode in ["keep", "revoke"] {
            let ownerCode = SigninLinkState(), retries = AuthRetryState()
            let now = Date().timeIntervalSince1970
            retries.record("close", ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120)
                .retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: now + 120, afterDate: false)))
            XCTAssertFalse(ownerCode.canSubmit(retries, "close"))
            let owner = SigninLinkOwner(email: "owner@example.test", stage: "reauth", generation: 1, origin: "https://example.test")
            ownerCode.bind(owner); ownerCode.code = "00000000000000000000000001"
            let exchange = try XCTUnwrap(ownerCode.beginExchange())
            XCTAssertTrue(ownerCode.accept(AttemptGrantOut(attempt_grant: "grant", expires_in: 300), request: exchange, currentOwner: owner))
            var choices = CloseAccountChoices()
            choices.selectMode(mode)
            XCTAssertEqual(choices.selectedMode, mode)
            XCTAssertTrue(ownerCode.hasGrant, "Choice transition must preserve the accepted owner attempt")
            XCTAssertTrue(ownerCode.canSubmit(retries, "close"), "Final confirmation retains the protected attempt while the ordinary lane waits")
            let body = try XCTUnwrap(choices.begin(ClosePreviewOut(erase: [], shared: []), mode: mode, password: "current", totpCode: "123456"))
            let proof = try XCTUnwrap(ownerCode.takeProof(currentOwner: owner))
            let request = proof.applying(to: body)
            XCTAssertEqual(request.shared_data, mode)
            XCTAssertEqual(request.attempt_grant, "grant")
            XCTAssertEqual(request.totp_code, "123456")
            ownerCode.clear()
            XCTAssertFalse(ownerCode.hasGrant)
        }
    }

    func testExplicitProofDoesNotCrossRequestOrFactorKinds() {
        let proof = SigninAttemptProof(preauth_nonce: "nonce", attempt_grant: "grant")
        let request = proof.applying(to: ChangePasswordRequest(current_password: "password", new_password: "next", totp_code: "123456"))
        XCTAssertEqual(request.preauth_nonce, "nonce")
        XCTAssertEqual(request.attempt_grant, "grant")
        XCTAssertEqual(request.totp_code, "123456")
        XCTAssertNil(ChangePasswordRequest(current_password: "password", new_password: "next").attempt_grant)
        XCTAssertNil(RequestResetRequest(email: "person@example.test", prior_signin_code: "code").prior_mail_token)
    }
}

// URLSession contract regressions: these tests are written for the Mac XCTest gate.
final class SigninLinkApiTests: XCTestCase {
    func testRequestAndExchangeKeepAuthorityInPostBodyWithoutPublishingSession() async throws {
        let tokens = TokenStore(); tokens.clear()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration),
                             baseURL: { URL(string: "https://example.test/")! })
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("signin-link/request") == true {
                return .init(status: 202, contentType: "application/json", body: "")
            }
            return .init(status: 200, contentType: "application/json", body: #"{"attempt_grant":"grant","expires_in":300}"#)
        }
        try await api.requestSigninLink("person@example.test")
        let grant = try await api.exchangeSigninLink(SigninLinkExchangeRequest(preauth_nonce: "nonce", stage: "primary", email: "person@example.test", code: "00000000000000000000000001"))
        XCTAssertEqual(grant.attempt_grant, "grant")
        XCTAssertFalse(tokens.hasSession())
        XCTAssertEqual(AuthStubURLProtocol.requests.count, 2)
        for request in AuthStubURLProtocol.requests {
            XCTAssertEqual(request.httpMethod, "POST")
            XCTAssertNil(request.url?.query)
            XCTAssertNil(request.url?.fragment)
            XCTAssertNil(request.value(forHTTPHeaderField: "X-Attempt-Grant"))
        }
    }

    func testOwnerPrimaryStillRequiresPasswordAndSignedFactorAndResetUsesOnlyEvidence() async throws {
        let tokens = TokenStore(); tokens.clear()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration),
                             baseURL: { URL(string: "https://example.test/")! })
        let repo = DossierMDRepository(api: api, tokens: tokens)
        AuthStubURLProtocol.reset()
        AuthStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("opaque/login/start") == true {
                return .init(status: 200, contentType: "application/json", body: OpaqueLoginStub.loginStartBody)
            }
            if request.url?.path.hasSuffix("opaque/login/finish") == true {
                return .init(status: 200, contentType: "application/json", body: #"{"totp_required":true,"challenge":"signed-owner-challenge"}"#)
            }
            if request.url?.path.hasSuffix("2fa/verify") == true {
                return .init(status: 200, contentType: "application/json", body: #"{"access_token":"access","refresh_token":"refresh","token_type":"bearer"}"#)
            }
            return .init(status: 204, contentType: nil, body: "")
        }
        try OpaqueLoginStub.arm()
        defer { OpaqueLoginStub.disarm() }
        let outcome = try await repo.login(email: OpaqueLoginStub.email, password: OpaqueLoginStub.password,
            proof: SigninAttemptProof(preauth_nonce: "receiving-device", attempt_grant: "once"), secretKey: OpaqueLoginStub.secretKey)
        guard case .totp(let challenge) = outcome else { XCTFail("owner proof must not replace enrolled factor"); return }
        XCTAssertEqual(challenge, "signed-owner-challenge")
        XCTAssertFalse(tokens.hasSession())
        // The owner proof goes with the first step only (as Android SigninCodeFlowTest checks), and the
        // password never crosses the wire.
        let signIn = AuthStubURLProtocol.requests
        XCTAssertEqual(signIn.compactMap { $0.url?.path }, ["/auth/opaque/login/start", "/auth/opaque/login/finish"])
        let sent = try signIn.map { try XCTUnwrap(JSONSerialization.jsonObject(with: bodyData($0)) as? [String: Any]) }
        XCTAssertEqual(sent.map { Set($0.keys) }, [["email", "ke1", "preauth_nonce", "attempt_grant"], ["ceremony_id", "ke3"]])
        XCTAssertEqual(sent[0]["preauth_nonce"] as? String, "receiving-device")
        XCTAssertEqual(sent[0]["attempt_grant"] as? String, "once")
        XCTAssertFalse(sent.contains { $0.values.contains { ($0 as? String)?.contains(OpaqueLoginStub.password) == true } })
        _ = try await api.twofaVerify(TwoFAVerifyRequest(challenge: challenge, code: "123456"))
        let factor = try JSONDecoder().decode(TwoFAVerifyRequest.self, from: bodyData(XCTUnwrap(AuthStubURLProtocol.requests.last)))
        XCTAssertEqual(factor.code, "123456")
        XCTAssertNil(factor.attempt_grant)
        try await api.requestReset(RequestResetRequest(email: "person@example.test", prior_signin_code: "00000000000000000000000001"))
        let reset = try JSONDecoder().decode(RequestResetRequest.self, from: bodyData(XCTUnwrap(AuthStubURLProtocol.requests.last)))
        XCTAssertEqual(reset.prior_signin_code, "00000000000000000000000001")
        XCTAssertNil(reset.prior_mail_token)
    }

    private func bodyData(_ request: URLRequest) throws -> Data {
        if let data = request.httpBody { return data }
        let stream = try XCTUnwrap(request.httpBodyStream)
        stream.open(); defer { stream.close() }
        var result = Data(), buffer = [UInt8](repeating: 0, count: 1024)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            if count <= 0 { break }
            result.append(contentsOf: buffer.prefix(count))
        }
        return result
    }

    func testSignedFactorContinuationNeverResubmitsConsumedPrimaryProof() throws {
        let request = TwoFAVerifyRequest(challenge: "signed-owner-challenge", code: "123456")
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        XCTAssertNil(body["preauth_nonce"])
        XCTAssertNil(body["attempt_grant"])
        XCTAssertEqual(body["code"] as? String, "123456")
    }
}

private final class CoverFlag: ObservableObject {
    @Published var shown = true
    var scheme: ColorScheme?
}

private struct CoverThemeProbe: View {
    @ObservedObject var cover: CoverFlag

    var body: some View {
        // As AppRoot does: dark while the sign-in cover shows, then the person's own choice.
        Inner(cover: cover).dossierMDTheme(mode: cover.shown ? .DARK : .SYSTEM)
    }

    private struct Inner: View {
        let cover: CoverFlag
        @Environment(\.colorScheme) private var scheme

        var body: some View {
            Color.brandBackground
                .onAppear { cover.scheme = scheme }
                .onChange(of: scheme) { _, now in cover.scheme = now }
        }
    }
}

/// The sign-in cover is dark on every phone; the app behind it must follow the phone again.
@MainActor final class SignInCoverThemeTests: XCTestCase {
    func testTheAppFollowsThePhoneAgainWhenTheCoverLeaves() async throws {
        let phone: ColorScheme = UIScreen.main.traitCollection.userInterfaceStyle == .dark ? .dark : .light
        try XCTSkipIf(phone == .dark, "The simulator is dark, so the change can't be seen.")
        let cover = CoverFlag()
        let host = DecimalFormHost(CoverThemeProbe(cover: cover), inScene: true)
        defer { host.close() }
        for _ in 0..<100 where cover.scheme != .dark { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertEqual(cover.scheme, .dark)
        cover.shown = false
        for _ in 0..<100 where cover.scheme != .light { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertEqual(cover.scheme, .light)
    }
}
