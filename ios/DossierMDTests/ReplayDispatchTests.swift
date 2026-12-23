import XCTest
@testable import DossierMD

/// The replay's ONE dispatch decision and ONE verdict, twin of android
/// ReplayDispatchTest.kt. A queued write is sent verbatim with its `Idempotency-Key`, as a PUT when
/// the entry says so (the per-day journal upsert) and as a POST otherwise; and only DossierMD's own
/// answer says anything about the entry. `ReplayWorker.drain` needs the repository and
/// UserNotifications, so this pins the helpers it delegates to, over the real ApiService and the
/// `AuthStubURLProtocol` from ApiServiceAuthTests.
final class ReplayDispatchTests: XCTestCase {
    private let tokens = TokenStore()
    private var api: ApiService!

    private let putEntry: OfflineQueue.PendingWrite = {
        var entry = OfflineQueue.PendingWrite(
            idempotencyKey: "k-put-aaaaaaaa", kind: "journal_entry", familyId: "fam-1",
            pathSuffix: "journal-entries",
            bodyJson: #"{"member_id":"m1","entry_date":"2026-09-18","text":"Slept badly","mood":2}"#,
            capturedAtEpochMs: 1
        )
        entry.method = "PUT"
        return entry
    }()

    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        api = ApiService(tokens: tokens, session: URLSession(configuration: config))
    }

    override func tearDown() {
        tokens.clear()
        AuthStubURLProtocol.reset()
    }

    func testAPutEntryReplaysAsPutWithItsKeyAndBodyVerbatim() async throws {
        AuthStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json", body: #"{"id":"j1","idempotent_replay":true}"#)
        }

        let answer = try await sendReplay(api, putEntry)

        XCTAssertEqual(answer.status, 200)
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(sent.httpMethod, "PUT")
        XCTAssertTrue(sent.url?.absoluteString.hasSuffix("/families/fam-1/journal-entries") == true, "\(sent.url!)")
        XCTAssertEqual(sent.value(forHTTPHeaderField: "Idempotency-Key"), "k-put-aaaaaaaa")
        XCTAssertEqual(bodyOf(sent), putEntry.bodyJson)
    }

    func testACreateEntryReplaysAsPostAndKeepsItsEncodedPath() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: #"{"id":"i1"}"#) }
        let post = OfflineQueue.PendingWrite(
            idempotencyKey: "k-post-aaaaaaaa", kind: "supplement_intake", familyId: "fam-1",
            pathSuffix: "supplements/s1/log", bodyJson: putEntry.bodyJson, capturedAtEpochMs: 1
        )

        let answer = try await sendReplay(api, post)

        XCTAssertEqual(answer.status, 201)
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(sent.httpMethod, "POST")
        // The slash inside the suffix is a path separator, never %2F.
        XCTAssertTrue(sent.url?.absoluteString.hasSuffix("/families/fam-1/supplements/s1/log") == true, "\(sent.url!)")
        XCTAssertEqual(sent.value(forHTTPHeaderField: "Idempotency-Key"), "k-post-aaaaaaaa")
        XCTAssertEqual(bodyOf(sent), post.bodyJson)
    }

    /// The drain tells 2xx / 401 / 4xx / 5xx apart by status; a thrown error here would turn every
    /// refusal into "retry later" and never park anything.
    func testARejectionComesBackAsAStatusNotAnError() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 422, contentType: "application/json", body: #"{"detail":"bad"}"#) }

        let answer = try await sendReplay(api, putEntry)

        XCTAssertEqual(answer.status, 422)
        XCTAssertEqual(answer.contentType, "application/json")
    }

    /// Only DossierMD's own refusal says anything about the entry; an outage or an appliance in
    /// front of it must leave the entry live. Twin of android
    /// anOutageOrAnAppliancesAnswerIsUnreachableButTheApisOwnRefusalIsNot, plus the wider 2xx rule
    /// on iOS: ANY non-JSON 4xx is someone else's page (our API answers every error as JSON).
    func testAnOutageOrAnAppliancesAnswerIsUnreachableButTheApisOwnRefusalIsNot() {
        XCTAssertTrue(replayUnreachable(403, "text/html"))
        XCTAssertTrue(replayUnreachable(401, "text/html; charset=utf-8"))
        XCTAssertTrue(replayUnreachable(404, "text/html"))
        XCTAssertTrue(replayUnreachable(413, "text/html"))
        XCTAssertTrue(replayUnreachable(403, nil))
        XCTAssertTrue(replayUnreachable(502, "text/html"))
        XCTAssertTrue(replayUnreachable(503, "application/json"))
        XCTAssertFalse(replayUnreachable(403, "application/json"))
        XCTAssertFalse(replayUnreachable(401, "application/json"))
        XCTAssertFalse(replayUnreachable(422, "application/json"))
        XCTAssertFalse(replayUnreachable(200, "application/json"))
        XCTAssertFalse(replayUnreachable(201, "Application/JSON; charset=utf-8"))
    }

    /// A 2xx that is not DossierMD's JSON is the page a portal redirected the POST to
    /// (URLSession follows redirects). A 204 has no body to type and stays a success.
    func testASuccessThatIsNotTheApisJsonIsUnreachable() {
        XCTAssertTrue(replayUnreachable(200, "text/html"))
        XCTAssertTrue(replayUnreachable(200, nil))
        XCTAssertFalse(replayUnreachable(204, nil))
    }

    func testTheMethodDecisionIsCaseInsensitiveAndDefaultsToPost() {
        XCTAssertTrue(replayIsPut("PUT"))
        XCTAssertTrue(replayIsPut("put"))
        XCTAssertFalse(replayIsPut("POST"))
        XCTAssertFalse(replayIsPut(""))
        XCTAssertEqual(
            OfflineQueue.PendingWrite(idempotencyKey: "k-aaaaaaaa", kind: "measurement", familyId: "f",
                pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 0).method,
            "POST"
        )
    }

    /// Darwin hands a URLProtocol the body as a stream, not `httpBody`.
    private func bodyOf(_ request: URLRequest) -> String {
        if let body = request.httpBody { return String(decoding: body, as: UTF8.self) }
        guard let stream = request.httpBodyStream else { return "" }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let read = stream.read(&buffer, maxLength: buffer.count)
            if read <= 0 { break }
            data.append(buffer, count: read)
        }
        return String(decoding: data, as: UTF8.self)
    }
}
