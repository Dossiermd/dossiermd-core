import XCTest
@testable import DossierMD

// TWIN: Android ui/PersonErasureTest.kt.
final class PersonErasureTests: XCTestCase {
    func testAnotherLoginsPersonHasNoDeleteOrMoveOutAffordance() throws {
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("DossierMD/Screens/PersonScreen.swift")
        let source = try String(contentsOf: file, encoding: .utf8)
        XCTAssertTrue(source.contains("m.user_id == session.me.id && m.linked_unit_name == nil"))
        XCTAssertTrue(source.contains("m.user_id != nil || !canManage(session)"))
    }

    func testPersonDeleteDecodesTheAcceptedRequestId() async throws {
        let tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        AuthStubURLProtocol.reset()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration), baseURL: { URL(string: "http://localhost/")! })
        AuthStubURLProtocol.respond { _ in .init(status: 202, contentType: "application/json", body: #"{"request_id":"person-request"}"#) }
        let result = try await api.provingPasswords().deleteMember("family-1", "member-1", MemberDeleteRequest(password: "pw"))
        XCTAssertEqual(result?.request_id, "person-request")
        XCTAssertEqual(AuthStubURLProtocol.requests.last?.httpMethod, "DELETE")
        XCTAssertEqual(AuthStubURLProtocol.requests.last?.url?.path, "/families/family-1/members/member-1")
    }

    func testOlderServer204DeletesWithoutAReceipt() async throws {
        let tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        AuthStubURLProtocol.reset()
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: configuration), baseURL: { URL(string: "http://localhost/")! })
        AuthStubURLProtocol.respond { _ in .init(status: 204, contentType: "application/json", body: "") }
        let result = try await api.provingPasswords().deleteMember("family-1", "member-1", MemberDeleteRequest(password: "pw"))
        XCTAssertNil(result)
    }

    func testPersonResultSurvivesTheMissingMemberAndOnlyCompletionSaysDone() throws {
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/PersonScreen.swift")
        let source = try String(contentsOf: file, encoding: .utf8)
        XCTAssertTrue(source.contains("if let requestId = deletionRequestId"))
        XCTAssertTrue(source.contains("else if let m = member.value"))
        XCTAssertTrue(source.contains("deletionRequestId = response?.request_id"))
        XCTAssertTrue(source.contains("MembersRefresh.shared.bump()"))
        XCTAssertTrue(source.contains("ErasureStatusDialog(requestId: requestId"))
        let canonical = try String(contentsOf: file.deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("UI/ErasureStatus.swift"), encoding: .utf8)
        XCTAssertTrue(canonical.contains("Button(completed ? \"Done\" : \"Close\""))
        XCTAssertFalse(source.contains("Person deleted"))
    }
}
