import CryptoKit
import XCTest
@testable import DossierMD

/// Each vault-sweep dataset is bounded at LONG (`OfflinePolicy.longRequestDeadline`), so one read
/// the server never answers cannot hold the whole sweep for URLSession's 600 s resource timeout.
/// Twin of Android VaultSync.refresh's per-dataset LONG_REQUEST_DEADLINE_MS.
final class VaultSyncTests: XCTestCase {
    private var tmp: URL!
    private let key = SymmetricKey(data: Data((0 ..< 32).map { UInt8($0) }))
    private var savedDeadline: TimeInterval = 0

    override func setUpWithError() throws {
        savedDeadline = VaultSync.fetchDeadline
        tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("vault-sync-test-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        VaultSync.fetchDeadline = savedDeadline
        try? FileManager.default.removeItem(at: tmp)
    }

    /// `records` never answers. The sweep gives up on it at the deadline, keeps the copy it already
    /// had, and goes on to write the datasets after it.
    func testAStalledDatasetDoesNotHoldTheSweep() async throws {
        VaultSync.fetchDeadline = 0.2
        let v = OfflineVault(baseDir: tmp) { [key] in key }
        v.setActiveScope("user-1", "family-1")
        XCTAssertTrue(v.write("user-1", "family-1", VaultDatasets.RECORDS, "[\"seeded\"]"))

        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StallRecordsURLProtocol.self]
        let api = ApiService(tokens: TokenStore(), session: URLSession(configuration: configuration))
        let me = try JSONDecoder().decode(Me.self, from: Data(StallRecordsURLProtocol.me.utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: nil, flagResolution: .resolved)

        let start = Date()
        await VaultSync.refresh(api: api, vault: v, session: session)
        XCTAssertLessThan(Date().timeIntervalSince(start), 15, "the stalled read held the sweep")
        XCTAssertEqual(v.read("user-1", "family-1", VaultDatasets.RECORDS)?.json, "[\"seeded\"]",
                       "an expired read replaced the previous copy")
        XCTAssertEqual(v.read("user-1", "family-1", VaultDatasets.SUPPLEMENTS)?.json, "[]",
                       "the sweep stopped at the stalled dataset")
    }
}

/// Answers every sweep GET from memory except `records`, which it never answers.
private final class StallRecordsURLProtocol: URLProtocol {
    static let me = #"{"id":"user-1","email":"test@example.com","display_name":"Person","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let path = request.url?.path ?? ""
        if path.hasSuffix("/records") { return }
        let body = path.hasSuffix("/me") ? Self.me : path.hasSuffix("/feature-flags") ? "{}" : "[]"
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
