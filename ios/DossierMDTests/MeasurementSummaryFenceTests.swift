import CryptoKit
import XCTest
@testable import DossierMD

// The summary generation fence and the sweep's eviction priority.
// TWIN: Android data/offline/MeasurementSummarySnapshotTest.kt
// (aWriteThroughAnsweredBeforeAnInvalidationIsNeverSaved, aSweepAnsweredBeforeAnInvalidationSavesNothing,
// aSweepBeyondTheCapKeepsEveryCurrentWindowEnvelope).
final class MeasurementSummaryFenceTests: XCTestCase {
    private var tmp: URL!
    private let key = SymmetricKey(data: Data((0 ..< 32).map { UInt8($0) }))
    private let utc = TimeZone(identifier: "UTC")!

    override func setUpWithError() throws {
        tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("summary-fence-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        HeldSummaryURLProtocol.reset()
    }

    override func tearDownWithError() throws {
        HeldSummaryURLProtocol.release.signal()
        HeldSummaryURLProtocol.reset()
        try? FileManager.default.removeItem(at: tmp)
    }

    private func transport() -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [HeldSummaryURLProtocol.self]
        return URLSession(configuration: configuration)
    }

    private func vault() -> OfflineVault {
        let v = OfflineVault(baseDir: tmp) { [key] in key }
        v.setActiveScope("user-1", "family-1")
        return v
    }

    private func session() throws -> Session {
        let me = try JSONDecoder().decode(Me.self, from: Data(HeldSummaryURLProtocol.me.utf8))
        return Session(me: me, activeFamilyId: "family-1", selfMemberId: "mem-1", flagResolution: .resolved)
    }

    private func bpScope(_ window: MeasurementWindow, member: String = "mem-1", metric: String = "blood_pressure",
                         unit: String = "mmHg") -> SummaryScope {
        SummaryScope(memberId: member, metric: metric, customMetric: nil, unit: unit, window: window, histBins: 12, agpSlots: 0)
    }

    func testAWriteThroughAnsweredBeforeAnInvalidationIsNeverSaved() async throws {
        HeldSummaryURLProtocol.hold = true
        let v = vault()
        let tokens = TokenStore()
        let repo = DossierMDRepository(api: OfflineFallbackApi(tokens: tokens, session: transport(), vault: v), tokens: tokens, vault: v)
        let scope = bpScope(VaultSync.summarySweepWindows(zone: utc)[0])
        async let state = repo.measurementSummaryState("family-1", scope)
        XCTAssertEqual(HeldSummaryURLProtocol.arrived.wait(timeout: .now() + 10), .success)
        // A target write / acknowledgement lands while the request is on the wire.
        MeasurementSummaryVault.invalidate(v, "user-1", "family-1")
        HeldSummaryURLProtocol.release.signal()
        // The live answer still reaches its caller, but is never saved for offline use.
        guard case .ready = await state else { return XCTFail("the live answer did not arrive") }
        XCTAssertNil(MeasurementSummaryVault.read(v, "user-1", "family-1", scope))
        // A read that starts after the change saves normally.
        HeldSummaryURLProtocol.hold = false
        guard case .ready = await repo.measurementSummaryState("family-1", scope) else { return XCTFail("second read failed") }
        XCTAssertNotNil(MeasurementSummaryVault.read(v, "user-1", "family-1", scope))
    }

    func testASweepAnsweredBeforeAnInvalidationSavesNothing() async throws {
        HeldSummaryURLProtocol.hold = true
        let v = vault()
        let s = try session()
        async let sweep = VaultSync.refresh(api: ApiService(tokens: TokenStore(), session: transport()), vault: v, session: s)
        XCTAssertEqual(HeldSummaryURLProtocol.arrived.wait(timeout: .now() + 30), .success)
        MeasurementSummaryVault.invalidate(v, "user-1", "family-1")
        HeldSummaryURLProtocol.hold = false
        HeldSummaryURLProtocol.release.signal()
        _ = await sweep
        XCTAssertTrue(v.datasets(withPrefix: SUMMARY_SNAPSHOT_PREFIX, "user-1", "family-1").isEmpty)
    }

    func testASweepBeyondTheCapKeepsEveryCurrentWindowEnvelope() async throws {
        HeldSummaryURLProtocol.members = ["mem-1", "mem-2", "mem-3"]
        let v = vault()
        _ = await VaultSync.refresh(api: ApiService(tokens: TokenStore(), session: transport()), vault: v, session: try session())
        // 3 people × 3 series × 2 windows = 18 envelopes for a cap of 16.
        XCTAssertEqual(v.datasets(withPrefix: SUMMARY_SNAPSHOT_PREFIX, "user-1", "family-1").count, SUMMARY_SNAPSHOT_CAP)
        let windows = VaultSync.summarySweepWindows(zone: utc)
        func saved(_ member: String, _ window: MeasurementWindow) -> Int {
            HeldSummaryURLProtocol.series.filter { metric, unit in
                MeasurementSummaryVault.read(v, "user-1", "family-1", bpScope(window, member: member, metric: metric, unit: unit)) != nil
            }.count
        }
        // Every person keeps every current-window envelope; only the lowest-priority previous window
        // (the last roster member's) gives up the two entries over the cap.
        for member in ["mem-1", "mem-2", "mem-3"] { XCTAssertEqual(saved(member, windows[0]), 3, member) }
        XCTAssertEqual(saved("mem-1", windows[1]), 3)
        XCTAssertEqual(saved("mem-2", windows[1]), 3)
        XCTAssertEqual(saved("mem-3", windows[1]), 1)
    }
}

/// Answers the sweep from memory: the roster, and each summary request with complete rows for
/// EXACTLY the requested window (steps, blood pressure, weight). While `hold` is set, a summary
/// answer waits for `release` (and signals `arrived` once).
private final class HeldSummaryURLProtocol: URLProtocol {
    static let me = #"{"id":"user-1","email":"test@example.com","display_name":"Robert Ellison","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#
    static let series: [(String, String)] = [("steps", "steps"), ("blood_pressure", "mmHg"), ("weight", "kg")]
    static var hold = false
    static var members = ["mem-1"]
    static var arrived = DispatchSemaphore(value: 0)
    static var release = DispatchSemaphore(value: 0)
    private static var signalled = false
    private static let queue = DispatchQueue(label: "held-summary", attributes: .concurrent)

    static func reset() {
        hold = false; members = ["mem-1"]; signalled = false
        arrived = DispatchSemaphore(value: 0); release = DispatchSemaphore(value: 0)
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    private static func rows(_ url: URL) -> String {
        let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
        func q(_ name: String) -> String? { query.first { $0.name == name }?.value }
        let bundleURL = Bundle(for: HeldSummaryURLProtocol.self).url(forResource: "measurement_summary_contract_v1", withExtension: "json")!
        let wire = (try? JSONSerialization.jsonObject(with: Data(contentsOf: bundleURL))) as? [String: Any] ?? [:]
        let complete = (wire["cases"] as? [String: Any])?["complete"] as? [String: Any] ?? [:]
        let metric = q("metric_type")
        let out: [[String: Any]] = series.filter { metric == nil || $0.0 == metric }.map { m, unit in
            var json = complete
            for key in ["profile", "verdicts", "bands"] { json[key] = [] }
            for key in ["latest", "trend", "daily_totals", "urgency", "custom_metric", "resolved_range"] { json.removeValue(forKey: key) }
            json["metric_type"] = m; json["unit"] = unit; json["member_id"] = q("member_id")
            json["window_start"] = q("start"); json["window_end_exclusive"] = q("end"); json["tz"] = q("tz") ?? "UTC"
            if m == "blood_pressure" {
                json["resolved_range"] = (try? JSONSerialization.jsonObject(with: JSONEncoder().encode(
                    testDelivered("mmHg", 90, 120, 60, 80)))) ?? [:]
            }
            return json
        }
        let data = (try? JSONSerialization.data(withJSONObject: out)) ?? Data("[]".utf8)
        return String(data: data, encoding: .utf8) ?? "[]"
    }

    private func respond(_ url: URL, _ body: String) {
        let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func startLoading() {
        guard let url = request.url else { return }
        let path = url.path
        if path.hasSuffix("/measurements/summary") {
            let body = Self.rows(url)
            guard Self.hold else { return respond(url, body) }
            if !Self.signalled { Self.signalled = true; Self.arrived.signal() }
            let release = Self.release
            Self.queue.async { [self] in
                _ = release.wait(timeout: .now() + 10)
                release.signal() // let any other held answer through as well
                respond(url, body)
            }
            return
        }
        let body: String
        if path.hasSuffix("/me") { body = Self.me }
        else if path.hasSuffix("/feature-flags") { body = "{}" }
        else if path.hasSuffix("/members") {
            body = "[" + Self.members.map { #"{"id":"\#($0)","display_name":"Person \#($0)","is_self":\#($0 == "mem-1"),"journal_visibility":"private"}"# }
                .joined(separator: ",") + "]"
        } else { body = "[]" }
        respond(url, body)
    }
    override func stopLoading() {}
}
