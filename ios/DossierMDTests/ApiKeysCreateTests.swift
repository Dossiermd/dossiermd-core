import XCTest
@testable import DossierMD

/// PAT step-up twin of Android ApiKeysCreateTest / web DeveloperPage.test.tsx.
@MainActor
final class ApiKeysCreateTests: XCTestCase {
    func testRevokeWaitExpiryAndDeferredRefreshUseTheSameActionDeadline() {
        let retry = parseAuthRetry("120", nil, 1000)
        let errors: [Error] = [
            ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120).retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: 1120, afterDate: false)),
            URLError(.notConnectedToInternet, userInfo: ["AuthRetry": retry]),
        ]
        for error in errors {
            let state = AuthRetryState()
            state.record("revokeKey", error, now: 1000)
            XCTAssertEqual(state.message("revokeKey", now: 1000), "Too many attempts. Try again in 2 minutes.")
            XCTAssertFalse(state.canRetry("revokeKey", 1119.99))
            XCTAssertTrue(state.canRetry("createKey", 1000))
            XCTAssertTrue(state.canRetry("revokeKey", 1120))
            XCTAssertEqual(state.label("revokeKey", "Revoke key", now: 1120), "Retry")
            XCTAssertEqual(state.retry("revokeKey"), retry, "expiry never submits or clears the refusal")
            state.record("revokeKey", ApiError.http(status: 400, body: "{}", contentType: nil, requestId: nil, retryAfterSeconds: nil), now: 1121)
            XCTAssertFalse(state.showsRetry("revokeKey"), "an ordinary retry failure keeps its own error")
        }
    }

    func testRevokeConfirmationRetainsAndAnnouncesItsWait() throws {
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let source = try String(contentsOf: app.appendingPathComponent("Screens/ApiKeysScreen.swift"), encoding: .utf8)
        let row = try XCTUnwrap(source.components(separatedBy: "private struct ApiKeyRow: View").dropFirst().first)
        XCTAssertTrue(row.contains("@StateObject private var retries = AuthRetryState()"))
        XCTAssertTrue(row.contains("AuthRetryNotice(state: retries, action: \"revokeKey\")"))
        XCTAssertTrue(row.contains("confirmEnabled: !busy && retries.canRetry(\"revokeKey\")"))
        XCTAssertTrue(row.contains("guard !busy, retries.canRetry(\"revokeKey\") else { return }"))
        XCTAssertTrue(row.contains("retries.record(\"revokeKey\", error)"))
        XCTAssertTrue(row.contains("retries.clear(\"revokeKey\")"))
        let common = try String(contentsOf: app.appendingPathComponent("UI/Common.swift"), encoding: .utf8)
        XCTAssertTrue(common.contains(".disabled(!confirmEnabled)"), "the shared alert must enforce the action wait")
    }

    func testManagementMenuIsUngatedAndCreationNeedsLiveFamilyPolicy() throws {
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        let navigation = try String(contentsOf: app.appendingPathComponent("App/Navigation.swift"), encoding: .utf8)
        let entry = try XCTUnwrap(navigation.split(separator: "\n").first { $0.contains("static let ApiKeys =") })
        XCTAssertFalse(entry.contains("flag:"))
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Policy").utf8))
        XCTAssertFalse(Session(me: me, activeFamilyId: "family-1", selfMemberId: nil,
                               featureFlags: ["public_api": false], flagResolution: .resolved).canCreateApiKey)
        XCTAssertTrue(Session(me: me, activeFamilyId: "family-1", selfMemberId: nil,
                              featureFlags: ["public_api": true], flagResolution: .resolved).canCreateApiKey)
        XCTAssertFalse(Session(me: me, activeFamilyId: "family-1", selfMemberId: nil,
                               featureFlags: ["public_api": true], featureFlagsLive: false, flagResolution: .resolved).canCreateApiKey)
    }

    func testDisabledPolicyKeepsOwnTokenListAndRevokeAvailable() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"public_api":false}"#))
        RecoveryURLProtocol.route("/api-tokens", .init(body: "[]"))
        RecoveryURLProtocol.route("/api-tokens/key-1", .init(status: 204, body: ""))
        let flags = try await fixture.repository.rawApi.featureFlags("family-1")
        XCTAssertFalse(operatorFlagValue(flags, "public_api"))
        let keys = try await fixture.repository.rawApi.apiTokens()
        XCTAssertTrue(keys.isEmpty)
        try await fixture.repository.rawApi.revokeApiToken("key-1")
        XCTAssertFalse(RecoveryURLProtocol.requests().contains { $0.httpMethod == "POST" })
    }

    private func filled() -> ApiKeyCreateState {
        let form = ApiKeyCreateState()
        form.password = " current-password "
        form.code = "  abcd-1234  "
        return form
    }

    func testCapturesUnchangedPasswordTrimmedRecoveryCodeAndGuardsDuplicateSubmit() throws {
        let form = filled()
        let request = try XCTUnwrap(form.begin(name: "Home dashboard", scopes: ["read"],
                                              readOnly: true, expiresIn: "90d", familyId: "active-family", twofaEnabled: true))
        XCTAssertEqual(" current-password ", request.current_password)
        XCTAssertEqual("abcd-1234", request.totp_code)
        XCTAssertEqual(["read"], request.scopes)
        XCTAssertTrue(request.read_only)
        XCTAssertEqual("90d", request.expires_in)
        XCTAssertEqual("active-family", request.family_id)
        XCTAssertNil(form.begin(name: "Home dashboard", scopes: ["read"],
                                readOnly: true, expiresIn: "90d", familyId: "active-family", twofaEnabled: true))
    }

    func testTwoFactorOffOmitsCodeAndUnconfirmedStatusBlocksCreation() throws {
        let form = filled()
        XCTAssertNil(form.begin(name: "Home dashboard", scopes: ["read"],
                                readOnly: true, expiresIn: "90d", familyId: "active-family", twofaEnabled: nil))
        let request = try XCTUnwrap(form.begin(name: "Home dashboard", scopes: ["read"],
                                              readOnly: true, expiresIn: "90d", familyId: "active-family", twofaEnabled: false))
        XCTAssertNil(request.totp_code)
    }

    func testSuccessClearsCredentialsBeforeTheOneTimeKeyIsShown() throws {
        let form = filled()
        _ = form.begin(name: "Home dashboard", scopes: ["read"], readOnly: true, expiresIn: "90d", familyId: "active-family", twofaEnabled: true)
        form.succeeded("dmk_shown_once_1234")
        XCTAssertEqual("", form.password)
        XCTAssertEqual("", form.code)
        XCTAssertFalse(form.busy)
        XCTAssertEqual("dmk_shown_once_1234", form.token)
    }

    func testStepUpRefusalsUseTheSameCopyAndClearCredentials() throws {
        let vectors: [(Int, String, String)] = [
            (400, "current password is incorrect", "That password didn't match."),
            (400, "two-factor code is required", "Enter the 6-digit code from your app or a recovery code."),
            (400, "invalid two-factor code", "Invalid code. Try again."),
            (404, "family not found", "family not found"),
            (422, "Field required", "Check the name and options, then try again."),
        ]
        for (status, detail, expected) in vectors {
            let form = filled()
            _ = form.begin(name: "Home dashboard", scopes: ["read"], readOnly: true, expiresIn: "90d", familyId: "active-family", twofaEnabled: true)
            form.failed(ApiError.http(status: status, body: "{\"detail\":\"\(detail)\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
            XCTAssertEqual(expected, form.error)
            XCTAssertEqual("", form.password)
            XCTAssertEqual("", form.code)
            XCTAssertFalse(form.busy)
            XCTAssertNil(form.token)
        }
    }

    func testTemporaryRefusalsRetainCredentialsAndBlockOnlyCreateUntilDeadline() {
        for error in [ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120).retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: Date().timeIntervalSince1970 + 120, afterDate: false)),
                      ApiError.http(status: 503, body: #"{"detail":{"code":"security_store_unavailable"}}"#,
                                   contentType: "application/json", requestId: nil, retryAfterSeconds: nil)] {
            let form = filled()
            _ = form.begin(name: "key", scopes: ["read"], readOnly: true, expiresIn: nil, familyId: "f", twofaEnabled: true)
            form.failed(error)
            XCTAssertEqual(form.password, " current-password ")
            XCTAssertEqual(form.code, "  abcd-1234  ")
            XCTAssertFalse(form.busy)
            XCTAssertFalse(form.canSubmit(name: "key", scopes: ["read"], twofaEnabled: true))
            XCTAssertNotNil(form.authRetries.retry("createKey"))
            XCTAssertNotNil(form.error)
            form.clear()
            XCTAssertNil(form.authRetries.retry("createKey"))
        }
    }

    func testOrdinaryPatRefusalAfterWaitExpiryReplacesTheOldWaitNotice() {
        let form = filled()
        form.failed(ApiError.http(status: 429, body: "", contentType: nil, requestId: nil, retryAfterSeconds: 120).retainingAuthRetry(AuthRetry(retryAfterSeconds: 120, deadlineEpochSeconds: Date().timeIntervalSince1970 - 1, afterDate: false)))
        let previous = form.authRetries.retry("createKey")
        form.failed(ApiError.http(status: 400, body: #"{"detail":"current password is incorrect"}"#,
            contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
        XCTAssertEqual(form.error, "That password didn't match.")
        XCTAssertFalse(form.authRetries.showsRetry("createKey"))
        XCTAssertNil(form.authRetries.message("createKey"))
        XCTAssertEqual(form.authRetries.retry("createKey"), previous)
        XCTAssertTrue(form.authRetries.canRetry("createKey"))
    }

    func testAStaleOffStatusRefusalRequiresTheFactorAndAFreshPassword() {
        let form = filled()
        _ = form.begin(name: "Home dashboard", scopes: ["read"], readOnly: true, expiresIn: "90d", familyId: "active-family", twofaEnabled: false)
        form.failed(ApiError.http(status: 400, body: #"{"detail":"two-factor code is required"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
        XCTAssertTrue(form.factorRequired)
        XCTAssertNil(form.begin(name: "Home dashboard", scopes: ["read"], readOnly: true, expiresIn: "90d", familyId: "active-family", twofaEnabled: false))
        form.password = "fresh-password"
        XCTAssertNil(form.begin(name: "Home dashboard", scopes: ["read"], readOnly: true, expiresIn: "90d", familyId: "active-family", twofaEnabled: false))
        form.code = "recovery-code"
        XCTAssertEqual("recovery-code", form.begin(name: "Home dashboard", scopes: ["read"], readOnly: true,
                                                  expiresIn: "90d", familyId: "active-family", twofaEnabled: false)?.totp_code)
    }

    func testBlankCreateDetailUsesFallbackAndClearsCredentials() {
        for detail in ["", "   ", "\\n\\t"] {
            let form = filled()
            _ = form.begin(name: "Home dashboard", scopes: ["read"], readOnly: true,
                           expiresIn: "90d", familyId: "active-family", twofaEnabled: true)
            form.failed(ApiError.http(status: 400, body: "{\"detail\":\"\(detail)\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
            XCTAssertEqual("Could not create the API key.", form.error)
            XCTAssertEqual("", form.password)
            XCTAssertEqual("", form.code)
            XCTAssertFalse(form.busy)
            XCTAssertNil(form.token)
        }
    }

    func testLostCreateAnswerUsesUnknownCopyAndClearsCredentials() {
        for failure in [URLError(.timedOut) as Error, URLError(.networkConnectionLost) as Error,
                        ApiError.http(status: 503, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil) as Error,
                        ApiError.http(status: 502, body: "<html>Proxy unavailable</html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil) as Error] {
            let form = filled()
            _ = form.begin(name: "Home dashboard", scopes: ["read"], readOnly: true, expiresIn: "90d", familyId: "active-family", twofaEnabled: true)
            form.failed(failure)
            XCTAssertEqual(UNCONFIRMED_WRITE_MESSAGE, form.error)
            XCTAssertEqual("", form.password)
            XCTAssertEqual("", form.code)
            XCTAssertFalse(form.busy)
        }
    }

    func testApiSendsStepUpFieldsAtTheFormDeadlineWithoutAnIdempotencyKey() async throws {
        AuthStubURLProtocol.reset()
        defer { AuthStubURLProtocol.reset() }
        let tokens = TokenStore()
        tokens.clear()
        defer { tokens.clear() }
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        AuthStubURLProtocol.respond { _ in
            .init(status: 201, contentType: "application/json", body: #"{"id":"key-1","name":"Home dashboard","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"1234","token":"dmk_shown_once_1234","expires_at":null,"revoked_at":null,"last_used_at":null,"created_at":"2026-10-12T09:00:00Z"}"#)
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        _ = try await api.provingPasswords().createApiToken(ApiTokenCreate(name: "Home dashboard", current_password: "current-password", family_id: "active-family", totp_code: "abcd-1234"))
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual("POST", sent.httpMethod)
        XCTAssertEqual("/me/api-tokens", sent.url?.path)
        XCTAssertNil(sent.value(forHTTPHeaderField: "Idempotency-Key"))
        XCTAssertEqual(OfflinePolicy.formWriteDeadline, sent.timeoutInterval)
        let data = try bodyData(sent)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual("", body["current_password"] as? String, "the password never leaves the device")
        XCTAssertEqual("reauth-1", body["opaque_ceremony_id"] as? String)
        XCTAssertEqual("abcd-1234", body["totp_code"] as? String)
        XCTAssertEqual("active-family", body["family_id"] as? String)
        XCTAssertEqual("90d", body["expires_in"] as? String)
        XCTAssertEqual(1, AuthStubURLProtocol.count(pathSuffix: "/me/api-tokens"))
    }

    func testNeverIsExplicitNullOnTheActualCreateApiWire() async throws {
        AuthStubURLProtocol.reset()
        let tokens = TokenStore()
        tokens.clear()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        AuthStubURLProtocol.respond { _ in
            .init(status: 201, contentType: "application/json", body: #"{"id":"key-1","name":"Dashboard","family_id":"active-family","scopes":[],"last_four":"1234","token":"one-time-key","created_at":"2026-10-12"}"#)
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        _ = try await api.provingPasswords().createApiToken(ApiTokenCreate(name: "Dashboard", current_password: "password", expires_in: nil))
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: bodyData(sent)) as? [String: Any])
        XCTAssertTrue(body.keys.contains("expires_in"))
        XCTAssertTrue(body["expires_in"] is NSNull)
        XCTAssertNil(body["family_id"])
        XCTAssertNil(body["totp_code"])
        XCTAssertNil(sent.value(forHTTPHeaderField: "Idempotency-Key"))
        AuthStubURLProtocol.respond { _ in .init(status: 204, contentType: "application/json", body: "") }
        try await api.revokeAllApiTokens()
        let revoke = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual("DELETE", revoke.httpMethod)
        XCTAssertEqual("/me/api-tokens", revoke.url?.path)
    }

    func testRevealAndPendingWriteRequireExplicitDone() throws {
        let form = filled()
        XCTAssertFalse(form.dismissBlocked)
        _ = form.begin(name: "Home dashboard", scopes: ["read"], readOnly: true,
                       expiresIn: "90d", familyId: "active-family", twofaEnabled: true)
        XCTAssertTrue(form.dismissBlocked)
        form.succeeded("dmk_shown_once_1234")
        XCTAssertTrue(form.dismissBlocked)
        XCTAssertEqual("", form.password)
        XCTAssertEqual("", form.code)
    }

    func testValidationArrayUsesReadableCreateFallback() {
        let form = filled()
        form.failed(ApiError.http(status: 422, body: #"{"detail":[{"loc":["body","name"],"msg":"Field required","type":"missing"}]}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil))
        XCTAssertEqual("Check the name and options, then try again.", form.error)
    }

    func testNonDossierMD422UsesTheSharedCreateFallback() {
        let form = filled()
        form.failed(ApiError.http(status: 422, body: "<html>Proxy refusal</html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil))
        XCTAssertEqual("Could not create the API key.", form.error)
    }

    func testNonDossierMDRefusalsIgnoreJsonLookingDetails() {
        for status in [400, 404, 422, 429] {
            for detail in ["current password is incorrect", "invalid two-factor code"] {
                let form = filled()
                form.failed(ApiError.http(status: status, body: "{\"detail\":\"\(detail)\"}", contentType: "text/html", requestId: nil, retryAfterSeconds: nil))
                // A 429 is a wait whoever answers it (the auth message rules); its text is still not read.
                XCTAssertEqual(status == 429 ? "Too many attempts. Try again in 1 minute." : "Could not create the API key.", form.error)
                XCTAssertFalse(form.factorRequired)
                XCTAssertEqual(0, form.statusRefresh)
            }
        }
    }

    func testActualCreateWiringRefreshesUnconfirmedListAndFactorStatus() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        let tokens = TokenStore()
        tokens.clear()
        defer { tokens.clear() }
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [RepoStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        let repo = DossierMDRepository(api: api.provingPasswords(), tokens: tokens)
        for (status, body, unknown, factor, success) in [
            (503, "{}", true, false, false),
            (201, #"{"id":"key-1","name":"Home dashboard","family_id":"active-family","scopes":[],"read_only":true,"last_four":"1234","created_at":"2026-10-12"}"#, true, false, false),
            (400, #"{"detail":"two-factor code is required"}"#, false, true, false),
            (400, #"{"detail":"invalid two-factor code"}"#, false, true, false),
            (201, #"{"id":"key-1","name":"Home dashboard","family_id":"active-family","scopes":[],"read_only":true,"last_four":"1234","token":"dmk_shown_once_1234","created_at":"2026-10-12"}"#, false, false, true),
        ] {
            RepoStubURLProtocol.respond { _ in .init(status: status, contentType: "application/json", body: body) }
            let form = filled()
            let request = try XCTUnwrap(form.begin(name: "Home dashboard", scopes: ["read"], readOnly: true,
                                                   expiresIn: "90d", familyId: "active-family", twofaEnabled: false))
            var created = 0, unconfirmed = 0
            await form.create(repo, request: request, onCreated: { created += 1 }, onUnconfirmed: { unconfirmed += 1 })
            XCTAssertEqual(success ? 1 : 0, created)
            XCTAssertEqual(unknown ? 1 : 0, unconfirmed)
            XCTAssertEqual(factor ? 1 : 0, form.statusRefresh)
            XCTAssertEqual(factor, form.factorRequired)
            XCTAssertEqual("", form.password)
            XCTAssertEqual("", form.code)
            XCTAssertEqual(success, form.dismissBlocked)
            XCTAssertEqual(success ? "dmk_shown_once_1234" : nil, form.token)
        }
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
