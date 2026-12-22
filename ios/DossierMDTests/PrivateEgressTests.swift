import CryptoKit
import XCTest
@testable import DossierMD

/// Twins: Android ui/PrivateEgressTest.kt ↔ web components/PrivateEgress.test.tsx.
/// Real HTTP parsing, no queued shares or credential teardown.
final class PrivateEgressTests: XCTestCase {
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
        configuration.protocolClasses = [PrivateEgressProtocol.self]
        let transport = URLSession(configuration: configuration)
        defer { transport.invalidateAndCancel(); PrivateEgressProtocol.responses = []; PrivateEgressProtocol.paths = [] }
        let api = OfflineFallbackApi(tokens: tokens, session: transport, vault: vault)
        for (status, code) in [(409, "private_source"), (422, "private_source"), (409, "other_conflict"), (404, "unavailable"), (422, "invalid"), (404, "feature not available")] {
            let body = code == "feature not available" ? "{\"detail\":\"feature not available\"}"
                : "{\"detail\":{\"code\":\"\(code)\",\"message\":\"Refused\"}}"
            PrivateEgressProtocol.responses = [(status, Data(body.utf8))]
            do {
                _ = try await api.createShareLink("f1", "d1", ShareLinkCreate(expires_in_days: 14, password_protect: true, recipient_email: "doctor@example.com"))
                XCTFail("A refused share must not succeed")
            } catch let error as ApiError {
                XCTAssertEqual(status, error.status)
                XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
                XCTAssertEqual(status == 409 && code == "private_source"
                    ? "This item contains private information and cannot be shared."
                    : code == "feature not available" ? "This action is no longer available for this family." : "Refused",
                    friendlyWriteError(error, "Fallback"))
            }
            XCTAssertEqual("retained layout", vault.read("u1", "f1", "hubs")?.json)
            let queued = await queue.snapshot()
            XCTAssertEqual([capture.idempotencyKey], queued.map(\.idempotencyKey))
            XCTAssertEqual(capture.bodyJson, queued.first?.bodyJson)
            XCTAssertEqual(0, sessionEndings)
            XCTAssertTrue(tokens.hasSession())
            XCTAssertEqual(initialCredential, tokens.loadCredentials())
        }
        XCTAssertEqual(6, PrivateEgressProtocol.paths.count)
        XCTAssertTrue(PrivateEgressProtocol.paths.allSatisfy { $0.hasSuffix("/families/f1/documents/d1/share-links") })
    }
}

private final class PrivateEgressProtocol: URLProtocol {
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
