import XCTest
@testable import DossierMD

/// The erasure-choices contract at the real ApiService/URLSession boundary. All fixtures are synthetic.
final class ErasureChoicesApiTests: XCTestCase {
    private let tokens = TokenStore()
    private var api: ApiService!
    private var repo: DossierMDRepository!

    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        api = ApiService(tokens: tokens, session: URLSession(configuration: configuration), baseURL: { URL(string: "http://localhost/")! })
        api.provingPasswords()
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
    }

    override func tearDown() {
        tokens.clear()
        AuthStubURLProtocol.reset()
    }

    func testClaimAndGrantUseOnlyJSONBodiesAndCancellationNeedsNoSecret() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: #"{"id":"grant","token":"one-use","expires_at":"2026-10-19T00:00:00Z"}"#) }
        _ = try await api.createClaimGrant("family", "person", ClaimGrantCreate(claimant_user_id: "other", current_password: "secret", totp_code: "123456"))
        let created = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertNil(created.url?.query)
        XCTAssertEqual(try JSONSerialization.jsonObject(with: bodyData(created)) as? [String: String], ["claimant_user_id": "other", "current_password": "", "opaque_ceremony_id": "reauth-1", "opaque_ke3": "AA", "totp_code": "123456"])
        AuthStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: #"{"id":"person","display_name":"Alex","journal_visibility":"private"}"#) }
        _ = try await api.claimSelf("family", "person", ClaimSelfRequest(grant_token: "one-use"))
        let claimed = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(try JSONSerialization.jsonObject(with: bodyData(claimed)) as? [String: String], ["grant_token": "one-use"])
        AuthStubURLProtocol.respond { _ in .init(status: 204, contentType: "application/json", body: "") }
        try await api.revokeClaimGrants("family", "person")
        XCTAssertEqual(AuthStubURLProtocol.requests.last?.httpMethod, "DELETE")
    }

    func testFactorStatusFailureIsNotDisabledFactorStatus() async {
        AuthStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: "{}") }
        do { _ = try await api.twofaStatus(); XCTFail("A failed status must remain a failure") } catch {}
        XCTAssertFalse(AuthStubURLProtocol.requests.contains { $0.url?.path == "/auth/close-account" })
    }

    func testPreviewDecodesFlatCountsAndSuccessorCandidates() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body:
            #"{"erase":[{"family_id":"sole","name":"Personal","members":1,"records":2,"documents":3}],"shared":[{"family_id":"shared","name":"Family","is_last_owner":true,"candidates":[{"user_id":"user-2","display_name":"Successor"}]}]}"#) }
        let preview = try await api.closeAccountPreview()
        XCTAssertEqual(preview.erase[0].members, 1)
        XCTAssertEqual(preview.erase[0].records, 2)
        XCTAssertEqual(preview.erase[0].documents, 3)
        XCTAssertEqual(preview.shared[0].candidates[0].user_id, "user-2")
        XCTAssertTrue(preview.shared[0].is_last_owner)
        XCTAssertEqual(AuthStubURLProtocol.requests.last?.url?.path, "/auth/close-account/preview")
    }

    func testLeaveAccepts202AndSendsAllExplicitChoices() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 202, contentType: "application/json", body:
            #"{"request_id":"request-1","copy_family_id":"copy-1","recovery_code":"SYNTHETIC PHRASE"}"#) }
        var body = LeaveFamilyRequest(stays: "placeholder_hereditary", take_copy: true, new_owner_user_id: "user-2", password: "secret", totp_code: "123456")
        let result = try await api.leaveFamily("family-1", body)
        XCTAssertEqual(result.request_id, "request-1")
        XCTAssertEqual(result.copy_family_id, "copy-1")
        XCTAssertEqual(result.recovery_code, "SYNTHETIC PHRASE")
        let request = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/families/family-1/leave")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer access")
        body.password = "" // the proof takes its place on the wire
        XCTAssertEqual(try JSONDecoder().decode(LeaveFamilyRequest.self, from: bodyData(request)), body)
    }

    func testUnclaimedLoginLeaveDecodesWithoutRequestOrCopy() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 202, contentType: "application/json", body:
            #"{"request_id":null,"copy_family_id":null,"recovery_code":null}"#) }
        let result = try await api.leaveFamily("shared", LeaveFamilyRequest(stays: "nothing", take_copy: false, new_owner_user_id: nil, password: "secret", totp_code: nil))
        XCTAssertNil(result.request_id)
        XCTAssertNil(result.recovery_code)
    }

    func testUnknownCloseOutcomeRetriesTheIdenticalHttpPayload() async throws {
        var state = CloseAccountChoices()
        let preview = ClosePreviewOut(erase: [], shared: [ClosePreviewShared(family_id: "shared", name: "Family", is_last_owner: false, candidates: [])])
        state.choices["shared"] = SharedFamilyChoice(family_id: "shared", stays: "nothing", new_owner_user_id: nil)
        let submitted = try XCTUnwrap(state.begin(preview, mode: "revoke", password: "secret", totpCode: "123456"))
        AuthStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: #"{"detail":"unavailable"}"#) }
        do { _ = try await api.closeAccount(submitted); XCTFail("503 must surface") }
        catch { XCTAssertFalse(state.failed(error)) }
        let first = try bodyData(XCTUnwrap(AuthStubURLProtocol.requests.last))
        state.choices.removeAll()
        let retry = try XCTUnwrap(state.begin(preview, mode: "keep", password: "edited", totpCode: "654321"))
        AuthStubURLProtocol.respond { _ in .init(status: 202, contentType: "application/json", body: #"{"closed":true,"request_id":"close-1"}"#) }
        let response = try await api.closeAccount(retry)
        XCTAssertTrue(response.closed)
        let second = try bodyData(XCTUnwrap(AuthStubURLProtocol.requests.last))
        XCTAssertEqual(try JSONDecoder().decode(CloseAccountRequest.self, from: first),
                       try JSONDecoder().decode(CloseAccountRequest.self, from: second))
        XCTAssertEqual(retry.shared_families?.first?.stays, "nothing")
        XCTAssertEqual(retry.password, "secret")
    }

    func testMoveOutRepositoryForwardsEachSupportedRetention() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body:
            #"{"new_family_id":"personal","recovery_phrase":"SYNTHETIC PHRASE"}"#) }
        for option in RETENTION_OPTIONS {
            _ = try await repo.moveOutMember(familyId: "family-1", memberId: "member-1",
                                             body: MoveOutRequest(create_connection: false, retention: option.value, password: "pw"))
            let request = try XCTUnwrap(AuthStubURLProtocol.requests.last)
            let body = try JSONDecoder().decode(MoveOutRequest.self, from: bodyData(request))
            XCTAssertEqual(body.retention, option.value)
            XCTAssertEqual(body.create_connection, false)
            XCTAssertEqual(body.password, "") // the proof takes its place on the wire
            XCTAssertNil(body.passkey_handle)
            XCTAssertEqual(request.url?.path, "/families/family-1/members/member-1/move-out")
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
