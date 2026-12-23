import XCTest
@testable import DossierMD

/// An archive import is answered only after the server has merged the whole archive, so it must
/// wait the long-request budget rather than the session's 10 s inactivity timer — otherwise a big
/// import fails on the phone while the server completes it, and the retry's 409 "Import anyway"
/// makes a second copy. Twin of android Network.kt `LongDownloadTimeoutInterceptor` (archiveImport).
/// Captures the outgoing request through `AuthStubURLProtocol` from ApiServiceAuthTests.
final class ApiServiceTimeoutTests: XCTestCase {
    private let tokens = TokenStore()
    private var api: ApiService!

    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        api = ApiService(tokens: tokens, session: URLSession(configuration: config),
                         baseURL: { URL(string: "http://localhost/")! })
    }

    override func tearDown() {
        tokens.clear()
        AuthStubURLProtocol.reset()
    }

    private let file = MultipartPart(name: "file", filename: "a.zip", contentType: "application/zip", data: Data("zip".utf8))

    func testAnArchiveImportWaitsTheLongRequestBudget() async throws {
        // The reply body need not decode: only the request that went out matters here.
        _ = try? await api.importArchive("f", file)

        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(sent.httpMethod, "POST")
        XCTAssertTrue(sent.url?.path.hasSuffix("/families/f/archive/import") == true, "\(sent.url!)")
        XCTAssertEqual(sent.timeoutInterval, OfflinePolicy.longRequestDeadline)
    }

    /// The batch is answered only after up to 2,000 readings are encrypted and committed.
    func testBothMeasurementBatchesWaitTheLongRequestBudget() async throws {
        let body = MeasurementBatch(source_id: "s", measurements: [])
        _ = try? await api.batch("f", body)
        _ = try? await api.batchDevice("f", body)

        let sent = AuthStubURLProtocol.requests.filter { $0.url?.path == "/families/f/measurements/batch" }
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(sent.map(\.timeoutInterval), [OfflinePolicy.longRequestDeadline, OfflinePolicy.longRequestDeadline])
    }

    // TWIN: Android LongDownloadReadTimeoutTest ↔ web api.test.ts.
    func testInboxFilingWaitsTheLongRequestBudget() async throws {
        _ = try? await api.fileInboxItem("f", "i", InboxFileRequest(member_id: "m"))
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(sent.httpMethod, "POST")
        XCTAssertEqual(sent.url?.path, "/families/f/inbox/i/file")
        XCTAssertEqual(sent.timeoutInterval, OfflinePolicy.longRequestDeadline)
    }

    func testPrivateInboxPreviewWaitsTheLongRequestBudget() async throws {
        _ = try? await api.inboxPart("f", "i", "p")
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(sent.httpMethod, "GET")
        XCTAssertEqual(sent.url?.path, "/families/f/inbox/i/parts/p")
        XCTAssertEqual(sent.timeoutInterval, OfflinePolicy.longRequestDeadline)
    }

    func testOrdinaryInboxReadsKeepTheNormalBudget() async throws {
        _ = try? await api.inboxItem("f", "i")
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(sent.url?.path, "/families/f/inbox/i")
        XCTAssertNotEqual(sent.timeoutInterval, OfflinePolicy.longRequestDeadline)
    }

    /// Creating an explanation and asking whether one can be made wait for the AI provider; every other
    /// explanation route stays ordinary. TWIN: Android LongDownloadReadTimeoutTest.
    func testOnlyTheExplanationProviderRoutesWaitTheFormWriteBudget() async throws {
        _ = try? await api.explanationCapability("f")
        _ = try? await api.createExplanation("f", ExplanationCreate(block_ids: [], mode: .auto, refresh: false, related_sources: [], source: SourceRef(id: "r", kind: .record)))
        XCTAssertEqual(AuthStubURLProtocol.requests.map(\.timeoutInterval), [OfflinePolicy.formWriteDeadline, OfflinePolicy.formWriteDeadline])
        _ = try? await api.explanation("f", "e")
        XCTAssertNotEqual(AuthStubURLProtocol.requests.last?.timeoutInterval, OfflinePolicy.formWriteDeadline)
    }

    func testAnOrdinaryUploadKeepsTheSessionTimeout() async throws {
        _ = try? await api.uploadDocument("f", "m1", "other", nil, nil, file)

        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertTrue(sent.url?.path.hasSuffix("/families/f/documents") == true, "\(sent.url!)")
        XCTAssertNotEqual(sent.timeoutInterval, OfflinePolicy.longRequestDeadline)
    }
}
