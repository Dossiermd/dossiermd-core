import CryptoKit
import XCTest
@testable import DossierMD

/// Twins: Android ui/PrivateDocumentProcessingTest.kt ↔ web pages/PrivateDocumentProcessing.test.tsx.
/// Real HTTP parsing, no queued shares or credential teardown.
final class PrivateDocumentProcessingTests: XCTestCase {
    @MainActor func test_both_processing_routes_refuse_without_touching_session_vault_or_queue() async throws {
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
        configuration.protocolClasses = [PrivateDocumentProcessingProtocol.self]
        let transport = URLSession(configuration: configuration)
        defer { transport.invalidateAndCancel(); PrivateDocumentProcessingProtocol.responses = []; PrivateDocumentProcessingProtocol.paths = [] }
        let api = OfflineFallbackApi(tokens: tokens, session: transport, vault: vault)
        for route in ["extract", "lab-extract"] {
        for (status, code) in [(409, "private_source"), (422, "private_source"), (409, "other_conflict"), (404, "unavailable"), (422, "invalid"), (404, "feature not available")] {
            var review = populatedReview()
            let request = review.requestID
            let body = code == "feature not available" ? "{\"detail\":\"feature not available\"}"
                : "{\"detail\":{\"code\":\"\(code)\",\"message\":\"Refused\"}}"
            PrivateDocumentProcessingProtocol.responses = [(status, Data(body.utf8))]
            do {
                if route == "extract" { _ = try await api.extractDocument("f1", "d1", dateFormat: "dmy") }
                else { _ = try await api.labExtractDocument("f1", "d1", dateFormat: "dmy") }
                XCTFail("A refused extraction must not succeed")
            } catch let error as ApiError {
                XCTAssertEqual(status, error.status)
                XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
                let denial = review.refuse(error, request: request)
                if status == 409 && code == "private_source" {
                    XCTAssertEqual("This document contains private information and cannot be processed.", denial)
                    XCTAssertNil(review.extract)
                    XCTAssertNil(review.labResults)
                    XCTAssertNil(review.labSeed)
                    XCTAssertTrue(review.rows.isEmpty)
                    XCTAssertFalse(review.showText)
                    XCTAssertEqual("", review.focusContext)
                    XCTAssertFalse(review.accepts(request))
                } else {
                    XCTAssertNil(denial)
                    XCTAssertNotNil(review.extract)
                    XCTAssertNotNil(review.labResults)
                    XCTAssertNotNil(review.labSeed)
                    XCTAssertTrue(review.accepts(request))
                }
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
        }
        XCTAssertEqual(12, PrivateDocumentProcessingProtocol.paths.count)
        XCTAssertTrue(PrivateDocumentProcessingProtocol.paths.allSatisfy { $0.hasSuffix("/families/f1/documents/d1/extract") || $0.hasSuffix("/families/f1/documents/d1/lab-extract") })
    }
    func test_allowed_review_accepts_its_request_and_departed_review_rejects_late_results() {
        var review = populatedReview()
        let request = review.requestID
        XCTAssertTrue(review.accepts(request))
        XCTAssertEqual(1, review.rows.count)
        XCTAssertNotNil(review.labSeed)
        review.invalidate()
        XCTAssertFalse(review.accepts(request))
        XCTAssertFalse(DocumentProcessingReview().accepts(request))
    }

    func test_lab_extraction_retires_busy_state_when_review_leaves_or_restarts() throws {
        var review = populatedReview()
        let departed = try XCTUnwrap(review.beginLabExtraction())
        XCTAssertTrue(review.labExtracting)
        XCTAssertNil(review.beginLabExtraction())
        review.invalidate()
        XCTAssertFalse(review.labExtracting)
        XCTAssertNil(review.beginLabExtraction())

        _ = review.begin()
        let refreshed = try XCTUnwrap(review.beginLabExtraction())
        review.finishLabExtraction(departed)
        XCTAssertTrue(review.labExtracting, "A retired response cannot clear a newer extraction")
        XCTAssertFalse(review.accepts(departed))
        review.finishLabExtraction(refreshed)
        XCTAssertFalse(review.labExtracting)

        let beforeRefresh = try XCTUnwrap(review.beginLabExtraction())
        _ = review.begin()
        XCTAssertFalse(review.labExtracting)
        XCTAssertFalse(review.accepts(beforeRefresh))
    }

    func test_lab_extraction_completion_and_private_refusal_release_busy_state() throws {
        var review = populatedReview()
        let finished = try XCTUnwrap(review.beginLabExtraction())
        review.finishLabExtraction(finished)
        XCTAssertFalse(review.labExtracting)
        let refused = try XCTUnwrap(review.beginLabExtraction())
        let error = ApiError.http(status: 409, body: #"{"detail":{"code":"private_source","message":"Refused"}}"#, contentType: "application/json")
        XCTAssertNotNil(review.refuse(error, request: refused))
        XCTAssertFalse(review.labExtracting)
        XCTAssertNil(review.beginLabExtraction())
        XCTAssertNil(review.labSeed)
    }

    private func populatedReview() -> DocumentProcessingReview {
        var review = DocumentProcessingReview()
        let extraction = #"{"member_id":"m1","text_preview":"Previous private text","candidates":[]}"#
        let labs = #"{"member_id":"m1","panel_type_guess":"custom","collected_on":null,"candidates":[]}"#
        review.extract = try! JSONDecoder().decode(DocumentExtract.self, from: Data(extraction.utf8))
        review.labResults = try! JSONDecoder().decode(DocumentLabExtract.self, from: Data(labs.utf8))
        review.rows = [ExtractRow(metricType: "weight", value: "71", value2: nil, unit: "kg", label: "Weight", context: "Previous context")]
        review.labSeed = LabPanelSeed(panelType: "custom", panelName: nil, collectedOn: nil, documentId: "d1", results: [])
        review.showText = true
        review.focusContext = "Previous context"
        return review
    }
}

private final class PrivateDocumentProcessingProtocol: URLProtocol {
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
