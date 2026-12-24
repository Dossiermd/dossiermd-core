import XCTest
@testable import DossierMD

/// TWIN: Android ErasureStatusTest.kt and web/src/lib/erasure.test.ts.
final class ErasureStatusTests: XCTestCase {
    func testCopyMatchesTheSharedErasureContract() {
        XCTAssertEqual(ErasureCopy.deleting, "Deleting…")
        XCTAssertEqual(ErasureCopy.deleted, "Deleted")
        XCTAssertEqual(
            ErasureCopy.closed,
            "Your account is closed. Deletion finishes within minutes."
        )
        XCTAssertEqual(
            ErasureCopy.notReached,
            "Copies you downloaded, and emails already sent, aren't affected."
        )
        XCTAssertEqual(erasurePollSeconds, 3)
    }

    func testOnlyCompletedFinishesErasure() {
        XCTAssertTrue(erasureDone("completed"))
        for status in ["accepted", "running", "retrying", "stuck", "", "unknown"] {
            XCTAssertFalse(erasureDone(status), status)
        }
    }
}

/// Exercise the real ApiService at the transport boundary: 202 bodies must still decode,
/// and polling must use the authenticated requester-only endpoint.
final class ErasureApiTests: XCTestCase {
    private let tokens = TokenStore()
    private var api: ApiService!

    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        api = ApiService(
            tokens: tokens, session: URLSession(configuration: config),
            baseURL: { URL(string: "http://localhost/")! }
        )
    }

    override func tearDown() {
        tokens.clear()
        AuthStubURLProtocol.reset()
    }

    func testFamilyEraseAccepts202AndKeepsTheNewFamilyAndRequestIds() async throws {
        AuthStubURLProtocol.respond { _ in
            .init(
                status: 202, contentType: "application/json",
                body: #"{"erased":true,"new_family_id":"family-2","request_id":"erasure-1"}"#
            )
        }
        let response = try await api.provingPasswords().eraseFamily(
            "family-1", FamilyEraseRequest(password: "password", totp_code: nil, confirm: "DELETE")
        )

        XCTAssertTrue(response.erased)
        XCTAssertEqual(response.new_family_id, "family-2")
        XCTAssertEqual(response.request_id, "erasure-1")
        let request = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/families/family-1/erase")
    }

    func testCloseAccountAccepts202AndKeepsTheExistingResponseFields() async throws {
        AuthStubURLProtocol.respond { _ in
            .init(
                status: 202, contentType: "application/json",
                body: #"{"closed":true,"shared_data":"keep","shares_revoked":0,"families_erased":1,"request_id":"erasure-2"}"#
            )
        }
        let response = try await api.closeAccount(
            CloseAccountRequest(confirm: true, shared_data: "keep", password: nil, totp_code: nil)
        )

        XCTAssertTrue(response.closed)
        XCTAssertEqual(response.shared_data, "keep")
        XCTAssertEqual(response.shares_revoked, 0)
        XCTAssertEqual(response.families_erased, 1)
        XCTAssertEqual(response.request_id, "erasure-2")
        let request = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/auth/close-account")
    }

    func testPollingUsesTheAuthenticatedEndpointAndDecodesCompletion() async throws {
        AuthStubURLProtocol.respond { _ in
            .init(
                status: 200, contentType: "application/json",
                body: #"{"id":"erasure-1","scope":"family","status":"completed","accepted_at":"2026-10-04T12:00:00Z","completed_at":"2026-10-04T12:01:00Z"}"#
            )
        }
        let response = try await api.erasureRequest("erasure-1")

        XCTAssertEqual(response.id, "erasure-1")
        XCTAssertEqual(response.scope, "family")
        XCTAssertTrue(erasureDone(response.status))
        XCTAssertEqual(response.accepted_at, "2026-10-04T12:00:00Z")
        XCTAssertEqual(response.completed_at, "2026-10-04T12:01:00Z")
        let request = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.url?.path, "/erasure-requests/erasure-1")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer access")
    }

    func testOlderEraseResponsesWithoutARequestIdStillDecode() throws {
        let response = try JSONDecoder().decode(
            FamilyEraseOut.self, from: Data(#"{"erased":true,"new_family_id":"family-2"}"#.utf8)
        )
        XCTAssertTrue(response.erased)
        XCTAssertEqual(response.new_family_id, "family-2")
        XCTAssertNil(response.request_id)
    }
}

/// Account closure uses the existing sign-out and login-message channel, even though
/// the closed account can no longer authenticate a server-side logout.
final class ErasureSignOutTests: XCTestCase {
    private var fixture: VMFixture!
    private var vm: MainViewModel!

    override func setUp() async throws {
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
    }

    override func tearDown() async throws {
        await MainActor.run {
            vm?.onAppBackgrounded()
            fixture?.tearDown()
            OfflineState.shared.markOnline()
            RecoveryURLProtocol.reset()
        }
    }

    @MainActor func testClosureSignsOutWipesTheVaultAndShowsTheSharedMessage() async throws {
        fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        fixture.seedVault()
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil {
            if case .LoggedIn = self.vm.auth { return true }
            return false
        }
        RecoveryURLProtocol.route("/auth/logout", .init(status: 403, body: #"{"detail":"account closed"}"#))

        vm.logout(message: ErasureCopy.closed)

        try await waitUntil {
            if case .LoggedOut = self.vm.auth { return true }
            return false
        }
        XCTAssertEqual(
            vm.loginError,
            "Your account is closed. Deletion finishes within minutes."
        )
        XCTAssertFalse(fixture.repository.hasSession())
        XCTAssertNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
    }
}
