import CryptoKit
import XCTest
@testable import DossierMD

/// Twin: Android ui/HubPrivacyTest.kt. Real HTTP parsing, no queued shares or credential teardown.
final class HubPrivacyTests: XCTestCase {
    @MainActor func test_only_private_codes_block_and_refusals_preserve_local_state() async throws {
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmp) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: tmp, key: { key })
        vault.setActiveScope("u1", "f1")
        vault.write("u1", "f1", "hubs", "retained layout")
        let queue = vault.queue("u1")
        let capture = OfflineQueue.PendingWrite(idempotencyKey: "capture-key-aaaa", kind: "measurement", familyId: "f1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1)
        try await queue.enqueue(capture)
        let credential = try StoredCredentials(mode: "none", payload: NativeRefreshFixtures.record().encode(includeAccess: true)).encode()
        let tokens = TokenStore(apiBase: { NativeRefreshFixtures.BASE },
            credentialReader: { account in account == "native_credentials_v1" ? .present(Data(credential.utf8)) : .absent },
            credentialRemover: { _ in true })
        // Every session end runs this hook first. Removals are no signal: each credential read also
        // clears the retired storage slots.
        var sessionEndings = 0
        tokens.onSessionEnding = { sessionEndings += 1 }
        XCTAssertTrue(tokens.hasSession())
        let initialCredential = tokens.loadCredentials()
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [HubPrivacyProtocol.self]
        let transport = URLSession(configuration: configuration)
        defer { transport.invalidateAndCancel(); HubPrivacyProtocol.responses = []; HubPrivacyProtocol.paths = [] }
        let api = OfflineFallbackApi(tokens: tokens, session: transport, vault: vault)
        for (status, code) in [(409, "private_source"), (409, "hub_private_condition"), (409, "other_conflict"), (404, "unavailable"), (422, "invalid")] {
            HubPrivacyProtocol.responses = [(status, Data("{\"detail\":{\"code\":\"\(code)\",\"message\":\"Refused\"}}".utf8))]
            do {
                let result = try await mintHubShare(api, "f1", "m1", "h1", windowDays: nil, expiresInDays: 14, passwordProtect: true, recipientEmail: nil,
                    reviewToken: "fixture-review")
                // Only the private_source CODE (or the legacy STRING detail) is Blocked;
                // an object whose code is "hub_private_condition" is not a recognised code.
                XCTAssertEqual("private_source", code)
                XCTAssertEqual(.Blocked, result)
            } catch let error as ApiError {
                XCTAssertNotEqual("private_source", code)
                XCTAssertEqual(status, error.status)
            }
            XCTAssertEqual("retained layout", vault.read("u1", "f1", "hubs")?.json)
            let queued = await queue.snapshot()
            XCTAssertEqual([capture.idempotencyKey], queued.map(\.idempotencyKey))
            XCTAssertEqual(capture.bodyJson, queued.first?.bodyJson)
            XCTAssertEqual(0, sessionEndings)
            XCTAssertTrue(tokens.hasSession())
            XCTAssertEqual(initialCredential, tokens.loadCredentials())
        }
        XCTAssertEqual(5, HubPrivacyProtocol.paths.count)
        XCTAssertTrue(HubPrivacyProtocol.paths.allSatisfy { $0.hasSuffix("/families/f1/members/m1/report-links") })
    }
}

private final class HubPrivacyProtocol: URLProtocol {
    static var responses: [(Int, Data)] = []
    static var paths: [String] = []
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        Self.paths.append(request.url!.path)
        guard !Self.responses.isEmpty else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse)); return
        }
        let (status, body) = Self.responses.removeFirst()
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: body)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
