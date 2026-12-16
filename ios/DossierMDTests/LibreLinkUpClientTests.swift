import CryptoKit
import XCTest
@testable import DossierMD

/// Wire-level tests for the on-device LibreLinkUp client, driving the REAL URLSession
/// stack against a URLProtocol mock standing in for api.libreview.io (the iOS analogue
/// of Android's MockWebServer — no third-party dependency). Covers the full handshake
/// the backend Python connector implements — login, version-920 retry, regional
/// redirect, account-id header, connections shape variants, empty-follower guidance,
/// graph parse. Twin of android LibreLinkUpClientTest.kt.
final class LibreLinkUpClientTests: XCTestCase {
    private var regionsSeen: [String?] = []

    override func setUp() {
        super.setUp()
        MockURLProtocol.reset()
        regionsSeen = []
    }

    // Point every region at the mock, recording which regions were requested.
    private func client() -> LibreLinkUpClient {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let session = URLSession(configuration: config)
        return LibreLinkUpClient(http: session, baseUrlFor: { region in
            self.regionsSeen.append(region)
            return URL(string: "https://mock.libreview.test/")!
        })
    }

    // SHA-256 lowercase hex — mirrors the client's account-id derivation.
    private func sha256Hex(_ s: String) -> String {
        SHA256.hash(data: Data(s.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    private let loginOk =
        #"{"data":{"authTicket":{"token":"tok-abc"},"user":{"id":"user-123"}}}"#
    private let connectionsList = #"{"data":[{"patientId":"pat-1"}]}"#
    private let graphBody = """
        {"data":{"graphData":[
          {"FactoryTimestamp":"3/1/2024 9:00:00 AM","ValueInMgPerDl":90},
          {"FactoryTimestamp":"3/1/2024 9:15:00 AM","ValueInMgPerDl":95}
        ],"connection":{"glucoseMeasurement":
          {"FactoryTimestamp":"3/1/2024 9:30:00 AM","ValueInMgPerDl":100}}}}
        """

    private func isoDate(_ s: String) -> Date { ISO8601DateFormatter().date(from: s)! }

    func testFullHappyPathParsesReadingsAndSetsHeaders() async throws {
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(connectionsList)
        MockURLProtocol.enqueue(graphBody)

        let pull = try await client().fetchGlucose(email: "cgm@example.com", password: "s3cret", region: nil)

        // graphData (2) + current (1) — all three parsed, in mg/dL.
        XCTAssertEqual(3, pull.readings.count)
        XCTAssertEqual([90.0, 95.0, 100.0], pull.readings.map(\.valueMgdl))
        XCTAssertEqual(isoDate("2024-03-01T09:00:00Z"), pull.readings[0].measuredAt)
        XCTAssertNil(pull.region) // no redirect, input region was nil

        let login = MockURLProtocol.requests[0]
        XCTAssertEqual("/llu/auth/login", login.url?.path)
        XCTAssertEqual("POST", login.httpMethod)
        XCTAssertEqual("llu.android", login.value(forHTTPHeaderField: "product"))
        // Login carries NO bearer / account-id (those come after auth).
        XCTAssertNil(login.value(forHTTPHeaderField: "authorization"))
        XCTAssertNil(login.value(forHTTPHeaderField: "account-id"))

        let connections = MockURLProtocol.requests[1]
        XCTAssertEqual("/llu/connections", connections.url?.path)
        XCTAssertEqual("Bearer tok-abc", connections.value(forHTTPHeaderField: "authorization"))
        // account-id = sha256 of the RAW user-id string, lowercase hex.
        XCTAssertEqual(sha256Hex("user-123"), connections.value(forHTTPHeaderField: "account-id"))

        let graph = MockURLProtocol.requests[2]
        XCTAssertEqual("/llu/connections/pat-1/graph", graph.url?.path)
    }

    func testRegionalRedirectIsFollowedOnce() async throws {
        MockURLProtocol.enqueue(#"{"data":{"redirect":true,"region":"eu"}}"#)
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(connectionsList)
        MockURLProtocol.enqueue(graphBody)

        let pull = try await client().fetchGlucose(email: "cgm@example.com", password: "s3cret", region: nil)

        XCTAssertEqual(3, pull.readings.count)
        XCTAssertEqual("eu", pull.region)
        XCTAssertEqual(4, MockURLProtocol.requests.count) // login, login(eu), connections, graph
        XCTAssertEqual([nil, "eu"], regionsSeen) // re-resolved the host for the new region
    }

    func testVersion920RetryOnLogin() async throws {
        MockURLProtocol.enqueue(#"{"status":920,"data":{"minimumVersion":"4.99.0"}}"#)
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(connectionsList)
        MockURLProtocol.enqueue(graphBody)

        let pull = try await client().fetchGlucose(email: "cgm@example.com", password: "s3cret", region: nil)
        XCTAssertEqual(3, pull.readings.count)

        // requests[0] = first login (rejected as too old)
        let retry = MockURLProtocol.requests[1]
        XCTAssertEqual("/llu/auth/login", retry.url?.path)
        XCTAssertEqual("4.99.0", retry.value(forHTTPHeaderField: "version"))
    }

    func testVersion920RetryOnConnections() async throws {
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(#"{"status":920,"data":{"minimumVersion":"4.99.0"}}"#)
        MockURLProtocol.enqueue(connectionsList)
        MockURLProtocol.enqueue(graphBody)

        let pull = try await client().fetchGlucose(email: "cgm@example.com", password: "s3cret", region: nil)
        XCTAssertEqual(3, pull.readings.count)

        // requests[0] = login, requests[1] = connections (rejected)
        let retry = MockURLProtocol.requests[2]
        XCTAssertEqual("/llu/connections", retry.url?.path)
        XCTAssertEqual("4.99.0", retry.value(forHTTPHeaderField: "version"))
    }

    func testEmptyConnectionsRaisesFollowerGuidance() async {
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(#"{"data":[]}"#)

        do {
            _ = try await client().fetchGlucose(email: "cgm@example.com", password: "s3cret", region: nil)
            XCTFail("expected LibreLinkUpException")
        } catch let e as LibreLinkUpException {
            XCTAssertTrue(e.message.contains("isn't following any Libre patient"))
        } catch {
            XCTFail("unexpected error \(error)")
        }
    }

    func testSingleObjectConnectionsIsAccepted() async throws {
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(#"{"data":{"patientId":"pat-9"}}"#)
        MockURLProtocol.enqueue(graphBody)

        let pull = try await client().fetchGlucose(email: "cgm@example.com", password: "s3cret", region: nil)
        XCTAssertEqual(3, pull.readings.count)

        // requests[0] = login, requests[1] = connections
        XCTAssertEqual("/llu/connections/pat-9/graph", MockURLProtocol.requests[2].url?.path)
    }

    func testNullGlucoseValuesAreSkipped() async throws {
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(connectionsList)
        MockURLProtocol.enqueue("""
            {"data":{"graphData":[
              {"FactoryTimestamp":"3/1/2024 9:00:00 AM","ValueInMgPerDl":90},
              {"FactoryTimestamp":"3/1/2024 9:15:00 AM","ValueInMgPerDl":null}
            ],"connection":{"glucoseMeasurement":
              {"FactoryTimestamp":"3/1/2024 9:30:00 AM","ValueInMgPerDl":100}}}}
            """)
        let pull = try await client().fetchGlucose(email: "cgm@example.com", password: "s3cret", region: nil)
        // The null-value point (a sensor gap) is dropped, not fatal — 90 and 100 survive.
        XCTAssertEqual([90.0, 100.0], pull.readings.map(\.valueMgdl))
    }

    func testBadLoginRaises() async {
        MockURLProtocol.enqueue(#"{"data":{}}"#) // no authTicket / user
        do {
            _ = try await client().fetchGlucose(email: "cgm@example.com", password: "wrong", region: nil)
            XCTFail("expected LibreLinkUpException")
        } catch let e as LibreLinkUpException {
            XCTAssertTrue(e.message.contains("login failed"))
        } catch {
            XCTFail("unexpected error \(error)")
        }
    }

    func testServerErrorRaisesUnavailable() async {
        MockURLProtocol.enqueue("", status: 503)
        do {
            _ = try await client().fetchGlucose(email: "cgm@example.com", password: "s3cret", region: nil)
            XCTFail("expected LibreLinkUpException")
        } catch let e as LibreLinkUpException {
            XCTAssertTrue(e.message.contains("unavailable"))
        } catch {
            XCTFail("unexpected error \(error)")
        }
    }

    func testRegionIsUrlGuardedBeforeAnyRequest() async {
        // A bad region must be refused locally (SSRF guard) — the client is constructed
        // with the production resolver so hostForRegion runs; no request may be sent.
        do {
            _ = try await LibreLinkUpClient().fetchGlucose(email: "a@example.com", password: "p", region: "eu.attacker.com")
            XCTFail("expected LibreLinkUpException")
        } catch is LibreLinkUpException {
            // expected
        } catch {
            XCTFail("unexpected error \(error)")
        }
        XCTAssertEqual(0, MockURLProtocol.requests.count)
    }

    // --- Which followed patient a connection imports --------------------------------------------
    // A LibreLinkUp account lists EVERY patient it follows; taking the first one filed one
    // child's glucose under the other child. Twins: tests/test_integrations_libreview.py and
    // android LibreLinkUpClientTest.kt.

    private let twoPatients = #"{"data":[{"patientId":"pat-b"},{"patientId":"pat-a"}]}"#

    func testTheOnlyFollowedPatientIsImportedAndReportedForPinning() async throws {
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(connectionsList)
        MockURLProtocol.enqueue(graphBody)

        let pull = try await client().fetchGlucose(email: "cgm@example.com", password: "s3cret", region: nil)
        XCTAssertEqual("pat-1", pull.patientId)
    }

    func testAnAccountFollowingTwoPatientsIsRefusedWithoutAPin() async {
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(twoPatients)

        do {
            _ = try await client().fetchGlucose(email: "parent@example.com", password: "s3cret", region: nil)
            XCTFail("expected LibreLinkUpException")
        } catch let e as LibreLinkUpException {
            XCTAssertEqual(PATIENT_AMBIGUOUS, e.message)
        } catch {
            XCTFail("unexpected error \(error)")
        }
        // Login + connections only: no patient's graph was read.
        XCTAssertEqual(2, MockURLProtocol.requests.count)
    }

    func testThePinnedPatientIsImportedWhateverTheListOrder() async throws {
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(twoPatients)
        MockURLProtocol.enqueue(graphBody)

        let pull = try await client().fetchGlucose(
            email: "parent@example.com", password: "s3cret", region: nil, patientId: "pat-a"
        )
        XCTAssertEqual("pat-a", pull.patientId)
        XCTAssertEqual("/llu/connections/pat-a/graph", MockURLProtocol.requests[2].url?.path)
    }

    func testAPinnedPatientNoLongerFollowedIsRefused() async {
        MockURLProtocol.enqueue(loginOk)
        MockURLProtocol.enqueue(#"{"data":[{"patientId":"pat-b"}]}"#)

        do {
            _ = try await client().fetchGlucose(
                email: "parent@example.com", password: "s3cret", region: nil, patientId: "pat-a"
            )
            XCTFail("expected LibreLinkUpException")
        } catch let e as LibreLinkUpException {
            XCTAssertEqual(PATIENT_GONE, e.message)
        } catch {
            XCTFail("unexpected error \(error)")
        }
        XCTAssertEqual(2, MockURLProtocol.requests.count)
    }

    func testSelectPatientMatchesTheServerRule() throws {
        XCTAssertEqual("pat-1", try selectPatient(["pat-1"], pinned: nil))
        XCTAssertEqual("pat-b", try selectPatient(["pat-a", "pat-b"], pinned: "pat-b"))
        let refusals: [([String], String?, String)] = [
            (["pat-a", "pat-b"], nil, PATIENT_AMBIGUOUS),
            (["pat-other"], "pat-1", PATIENT_GONE),
            (["", " "], nil, NOT_FOLLOWING),
        ]
        for (ids, pinned, message) in refusals {
            XCTAssertThrowsError(try selectPatient(ids, pinned: pinned)) { error in
                XCTAssertEqual(message, (error as? LibreLinkUpException)?.message)
            }
        }
    }
}

// MARK: - URLProtocol mock (the no-dependency MockWebServer stand-in)

final class MockURLProtocol: URLProtocol {
    struct Stub {
        let status: Int
        let body: String
    }

    private static let lock = NSLock()
    private static var queue: [Stub] = []
    private(set) static var requests: [URLRequest] = []

    static func reset() {
        lock.lock()
        defer { lock.unlock() }
        queue = []
        requests = []
    }

    static func enqueue(_ body: String, status: Int = 200) {
        lock.lock()
        defer { lock.unlock() }
        queue.append(Stub(status: status, body: body))
    }

    private static func next(recording request: URLRequest) -> Stub {
        lock.lock()
        defer { lock.unlock() }
        requests.append(request)
        return queue.isEmpty ? Stub(status: 404, body: "") : queue.removeFirst()
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let stub = Self.next(recording: request)
        let response = HTTPURLResponse(
            url: request.url!,
            statusCode: stub.status,
            httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "application/json"]
        )!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(stub.body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
