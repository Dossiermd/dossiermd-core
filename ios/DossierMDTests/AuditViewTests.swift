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
            "f1", limit: 8, cursor: "older", action: "record_create", actor: "system",
            q: "Action recorded.", start: "2026-10-16T09:00:00Z", end: "2026-10-16T10:00:00Z",
            view: "recent_changes"
        )
        XCTAssertTrue(rows.items.isEmpty)
        XCTAssertNil(rows.nextCursor)
        XCTAssertEqual(try lastQuery(), [
            "limit": "8", "cursor": "older", "action": "record_create", "actor": "system",
            "q": "Action recorded.", "start": "2026-10-16T09:00:00Z", "end": "2026-10-16T10:00:00Z",
            "view": "recent_changes",
        ])
    }

    func testOldLedgerCallOmitsViewAndExplicitAllIsSupported() async throws {
        _ = try await api.auditLog("f1", limit: 100, cursor: nil, action: nil, actor: "people", q: "record", start: nil, end: nil)
        XCTAssertNil(try lastQuery()["view"])
        _ = try await api.auditLog("f1", view: "all")
        XCTAssertEqual(try lastQuery()["view"], "all")
    }

    private func entry(_ index: Int, resource: String? = nil) -> AuditEntryOut {
        AuditEntryOut(id: "e\(index)", created_at: "2026-10-16T09:00:00Z", actor_type: "user", actor_label: "Alex",
                      action: "record_create", resource: resource, reason: nil)
    }

    func testALogPast500EntriesReadsToItsEndWithTheSameFilters() async throws {
        AuthStubURLProtocol.respond { request in
            let query = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems ?? []
            let page = Int(query.first { $0.name == "cursor" }?.value ?? "0")!
            let rows = (0..<(page == 5 ? 1 : 100)).map {
                #"{"id":"e\#(page * 100 + $0)","created_at":"2026-10-16T09:00:00Z","actor_type":"user","actor_label":"Alex","action":"record_create"}"#
            }
            return .init(status: 200, contentType: "application/json", body: "[\(rows.joined(separator: ","))]",
                         headers: page == 5 ? [:] : [nextCursorHeader: "\(page + 1)"])
        }
        let filter = AuditFilter(actor: "people", start: "2026-10-01T00:00:00Z", end: "2026-10-16T10:00:00.000Z")
        var window = try await api.auditHistory("f1", filter: filter)
        XCTAssertEqual(window.items.count, 100)
        while let cursor = window.nextCursor {
            window = window.merging(try await api.auditHistory("f1", filter: filter, cursor: cursor)) { $0.id }
        }
        XCTAssertTrue(window.complete)
        XCTAssertEqual(window.items.map(\.id), (0..<501).map { "e\($0)" })
        XCTAssertEqual(try lastQuery(), [
            "limit": "100", "cursor": "5", "actor": "people",
            "start": "2026-10-01T00:00:00Z", "end": "2026-10-16T10:00:00.000Z",
        ])
    }

    func testTheExportHoldsEveryPageAndItsFilters() async throws {
        var asked: [String?] = []
        let data = try await readAuditExport(
            familyId: "f1", filter: AuditFilter(actor: "system", query: "lab", end: "2026-10-16T10:00:00.000Z")
        ) { cursor, limit in
            XCTAssertEqual(limit, 500)
            asked.append(cursor)
            return cursor == nil
                ? HistoryPage(items: (0..<500).map { self.entry($0) }, nextCursor: "older")
                : HistoryPage(items: [self.entry(500, resource: "records/a")], nextCursor: nil)
        }
        XCTAssertEqual(asked, [nil, "older"])
        let file = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(Set(file.keys), ["family_id", "filters", "entries"])
        XCTAssertEqual(file["family_id"] as? String, "f1")
        XCTAssertEqual(file["filters"] as? [String: String], ["actor": "system", "query": "lab", "end": "2026-10-16T10:00:00.000Z"])
        let entries = try XCTUnwrap(file["entries"] as? [[String: String]])
        XCTAssertEqual(entries.count, 501)
        XCTAssertNil(entries[0]["resource"])
        XCTAssertEqual(entries[500]["resource"], "records/a")
    }

    func testAnExportThatCannotFinishMakesNoFile() async {
        let page = (0..<500).map { entry($0) }
        do {
            _ = try await readAuditExport(familyId: "f1", filter: AuditFilter()) { _, _ in HistoryPage(items: page, nextCursor: "older") }
            XCTFail("an export past the limit must fail")
        } catch { XCTAssertTrue(error is AuditExportTooLarge) }
        do {
            _ = try await readAuditExport(familyId: "f1", filter: AuditFilter()) { cursor, _ in
                guard cursor == nil else { throw URLError(.networkConnectionLost) }
                return HistoryPage(items: page, nextCursor: "older")
            }
            XCTFail("an export missing a page must fail")
        } catch { XCTAssertTrue(error is URLError) }
        // TWIN copy: web auditExport.ts ↔ Android AuditScreen.kt.
        XCTAssertEqual(AUDIT_EXPORT_TOO_LARGE, "Narrow the date range for this export.")
        XCTAssertEqual(AUDIT_EXPORT_FAILED, "Export couldn't finish. Narrow the date range or try again.")
    }

    func testTheRangeIsReadInTheAccountZoneAndEndsNow() {
        let zone = TimeZone(identifier: "America/Los_Angeles")!
        let now = ISO8601DateFormatter().date(from: "2026-01-08T00:30:00Z")!
        XCTAssertEqual(auditFilter(actor: "all", query: "", range: TimeRangeSel(preset: "all"), zone: zone, now: now), AuditFilter())
        XCTAssertEqual(auditFilter(actor: "people", query: "lab", range: TimeRangeSel(preset: "7d"), zone: zone, now: now),
                       AuditFilter(actor: "people", query: "lab", start: "2025-12-31T08:00:00Z", end: "2026-01-08T00:30:00.000Z"))
        XCTAssertEqual(
            auditFilter(actor: "all", query: "", range: TimeRangeSel(preset: "custom", start: "2026-01-01", end: "2026-01-02"), zone: zone, now: now),
            AuditFilter(start: "2026-01-01T08:00:00Z", end: "2026-01-03T08:00:00Z")
        )
    }
}
