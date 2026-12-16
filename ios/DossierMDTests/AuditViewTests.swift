import XCTest
@testable import DossierMD

/// TWIN: Android AuditViewTest / web api.test.ts. Requires Mac/Xcode execution.
final class AuditViewTests: XCTestCase {
    private let tokens = TokenStore()
    private var api: ApiService!

    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        AuthStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json", body: "[]")
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        api = ApiService(tokens: tokens, session: URLSession(configuration: config),
                         baseURL: { URL(string: "http://localhost/")! })
    }

    override func tearDown() {
        tokens.clear()
        AuthStubURLProtocol.reset()
    }

    private func lastQuery() throws -> [String: String] {
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(sent.httpMethod, "GET")
        XCTAssertEqual(sent.url?.path, "/families/f1/audit")
        let url = try XCTUnwrap(sent.url)
        return Dictionary(uniqueKeysWithValues:
            (URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []).map {
                ($0.name, $0.value ?? "")
            })
    }

    func testRecentActivityRequestsTheFilteredViewAndPreservesExistingFilters() async throws {
        let rows = try await api.auditLog(
            "f1", limit: 8, offset: 6, action: "record_create", actor: "system",
            q: "Action recorded.", start: "2026-10-16T09:00:00Z", end: "2026-10-16T10:00:00Z",
            view: "recent_changes"
        )
        XCTAssertTrue(rows.isEmpty)
        XCTAssertEqual(try lastQuery(), [
            "limit": "8", "offset": "6", "action": "record_create", "actor": "system",
            "q": "Action recorded.", "start": "2026-10-16T09:00:00Z", "end": "2026-10-16T10:00:00Z",
            "view": "recent_changes",
        ])
    }

    func testOldLedgerCallOmitsViewAndExplicitAllIsSupported() async throws {
        _ = try await api.auditLog("f1", limit: 100, offset: 0, action: nil, actor: "people", q: "record", start: nil, end: nil)
        XCTAssertNil(try lastQuery()["view"])
        _ = try await api.auditLog("f1", view: "all")
        XCTAssertEqual(try lastQuery()["view"], "all")
    }
}
