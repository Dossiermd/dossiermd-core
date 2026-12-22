import CryptoKit
import SwiftUI
import XCTest
@testable import DossierMD

// Cold-vault reads. The vault is filled only by the actual `VaultSync` sweep (current
// + previous 14 account days, all series at 12/0, glucose at 12/48) — no screen visited a window
// first. The app then goes offline over a REOPENED vault: a saved summary answers exactly its own
// scope, anything else is honestly unavailable, and capture stays usable.
// TWIN: Android ui/ColdVaultSummaryScreensTest.kt (Home steps, metric screen, table, capture).
// The Android twin hosts the
// Today, Measurements and table screens; here the repository read path every one of those screens
// calls (`measurementSummaryState`) and the hosted capture comparison are exercised.
final class ColdVaultSummaryScreensTests: XCTestCase {
    private var tmp: URL!
    private let key = SymmetricKey(data: Data((0 ..< 32).map { UInt8($0) }))
    private let utc = TimeZone(identifier: "UTC")!

    override func setUpWithError() throws {
        tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("cold-vault-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        ColdSweepURLProtocol.summariesDown = false
        ColdSweepURLProtocol.summaryRequests = []
        // An earlier test may have left the shared state offline.
        await MainActor.run { OfflineState.shared.markOnline() }
    }

    override func tearDown() async throws {
        try? FileManager.default.removeItem(at: tmp)
        ColdSweepURLProtocol.summariesDown = false
        let state = OfflineState.shared
        await MainActor.run { state.markOnline() }
    }

    private func transport() -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ColdSweepURLProtocol.self]
        return URLSession(configuration: configuration)
    }

    private func session() throws -> Session {
        let me = try JSONDecoder().decode(Me.self, from: Data(ColdSweepURLProtocol.me.utf8))
        return Session(me: me, activeFamilyId: "family-1", selfMemberId: "mem-1", flagResolution: .resolved)
    }

    private func vault() -> OfflineVault {
        let v = OfflineVault(baseDir: tmp) { [key] in key }
        v.setActiveScope("user-1", "family-1")
        return v
    }

    /// A repository over a freshly opened vault and the offline fallback client.
    private func coldRepository() -> DossierMDRepository {
        let v = vault()
        let tokens = TokenStore()
        return DossierMDRepository(api: OfflineFallbackApi(tokens: tokens, session: transport(), vault: v), tokens: tokens, vault: v)
    }

    private func goOffline() async {
        ColdSweepURLProtocol.summariesDown = true
        let state = OfflineState.shared
        await MainActor.run { state.markOffline(nil) }
    }

    private func scope(_ metric: String, _ window: MeasurementWindow, agp: Int = 0) -> SummaryScope {
        summaryScope("mem-1", metric, nil, nil, window, histBins: 12, agpSlots: agp)
    }

    func testSweepThenColdOfflineReadServesUnvisitedCallerOptions() async throws {
        await VaultSync.refresh(api: ApiService(tokens: TokenStore(), session: transport()), vault: vault(), session: try session())
        XCTAssertGreaterThanOrEqual(ColdSweepURLProtocol.summaryRequests.count, 4, "two windows × two option sets")
        XCTAssertTrue(ColdSweepURLProtocol.summaryRequests.contains { $0.contains("agp_slots=48") && $0.contains("metric_type=blood_glucose") })
        await goOffline()
        let repo = coldRepository()
        let windows = VaultSync.summarySweepWindows(zone: utc)
        for window in windows {
            // Blood pressure at the label options: the saved server policy, never a local band.
            guard case .ready(let bp) = await repo.measurementSummaryState("family-1", scope("blood_pressure", window)) else {
                return XCTFail("the swept BP window did not answer offline")
            }
            XCTAssertEqual(bp.resolved_range?.low, 90)
            XCTAssertEqual(bp.resolved_range?.value2_high, 80)
            // Steps: the saved daily totals (Home's "usually" figure).
            guard case .ready(let steps) = await repo.measurementSummaryState("family-1", scope("steps", window)) else {
                return XCTFail("the swept steps window did not answer offline")
            }
            XCTAssertEqual(steps.daily_totals?.days_logged, 3)
            // Never re-keyed: BP was never asked at 48 slots.
            if case .ready = await repo.measurementSummaryState("family-1", scope("blood_pressure", window, agp: 48)) {
                XCTFail("a 0-slot answer was re-keyed as a 48-slot one")
            }
        }
        // A window nobody saved (the default 90 days; one capture day) is the exact offline copy.
        let ninety = measurementFetchBounds(TimeRangeSel(preset: "90d", start: nil, end: nil), zone: utc)
        let unsaved = await repo.measurementSummaryState("family-1", scope("blood_pressure", ninety))
        XCTAssertEqual(unsaved, .unavailable(SUMMARY_UNAVAILABLE_OFFLINE))
    }

    private func draft(_ day: String) -> CaptureDraft {
        CaptureDraft(memberId: "mem-1", metric: "blood_pressure", customMetric: nil, unit: "mmHg",
                     measuredAt: "\(day)T00:30:00Z", value: 150, value2: 95)
    }

    private func labels(_ view: UIView) -> [String] {
        var out: [String] = []
        func collect(_ object: NSObject) {
            if let label = object.accessibilityLabel, !label.isEmpty { out.append(label) }
            if let view = object as? UIView { view.subviews.forEach(collect) }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for i in 0..<count { if let child = object.accessibilityElement(at: i) as? NSObject { collect(child) } }
            }
        }
        collect(view)
        return out
    }

    @MainActor private func rendered<V: View>(_ view: V, awaiting text: String) async -> [String] {
        let host = UIHostingController(rootView: view)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1200))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        for _ in 0..<100 {
            host.view.layoutIfNeeded()
            let found = labels(host.view)
            if found.contains(where: { $0.contains(text) }) { return found }
            try? await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("Actual view never rendered \(text)")
        return labels(host.view)
    }

    /// The capture day's own scope, saved by a real online read of that draft's day (write-through);
    /// offline only that day compares, another day says so, and neither blocks the entry.
    func testColdCaptureComparesOnlyWithASavedDay() async throws {
        let today = LocalDate.now(in: utc).description
        let yesterday = LocalDate.now(in: utc).minusDays(1).description
        let warm = coldRepository()
        let saved = try XCTUnwrap(captureScope(draft(today), utc))
        guard case .ready = await warm.measurementSummaryState("family-1", saved) else { return XCTFail("online read failed") }
        await goOffline()
        let repo = coldRepository()
        let savedPolicy = await repo.measurementSummaryState("family-1", saved)
        XCTAssertEqual(captureComparison(draft(today), savedPolicy).status, "high")
        let other = try XCTUnwrap(captureScope(draft(yesterday), utc))
        let otherPolicy = await repo.measurementSummaryState("family-1", other)
        XCTAssertEqual(otherPolicy, .unavailable(SUMMARY_UNAVAILABLE_OFFLINE))
        let unsavedLabels = await rendered(CaptureRangeContext(repo: repo, familyId: "family-1", draft: draft(yesterday)),
                                           awaiting: CAPTURE_UNAVAILABLE)
        XCTAssertFalse(unsavedLabels.contains { $0.contains(RangeCopy.ABOVE) })
    }
}

/// Answers the sweep from memory: the roster, the readings, and each summary request with complete
/// rows for EXACTLY the requested window (steps daily totals; BP with a 90–120/60–80 target). The
/// glucose-only profile request proves glucose absent. Once `summariesDown`, summaries are 503.
private final class ColdSweepURLProtocol: URLProtocol {
    static let me = #"{"id":"user-1","email":"test@example.com","display_name":"Robert Ellison","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#
    static var summariesDown = false
    static var summaryRequests: [String] = []

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    private static func summaryRows(_ url: URL) -> String {
        let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
        func q(_ name: String) -> String? { query.first { $0.name == name }?.value }
        let metric = q("metric_type")
        let bundleURL = Bundle(for: ColdSweepURLProtocol.self).url(forResource: "measurement_summary_contract_v1", withExtension: "json")!
        let wire = (try? JSONSerialization.jsonObject(with: Data(contentsOf: bundleURL))) as? [String: Any] ?? [:]
        let complete = (wire["cases"] as? [String: Any])?["complete"] as? [String: Any] ?? [:]
        func row(_ m: String, _ unit: String, _ edit: (inout [String: Any]) -> Void) -> [String: Any] {
            var json = complete
            for key in ["profile", "verdicts", "bands"] { json[key] = [] }
            for key in ["latest", "trend", "daily_totals", "urgency", "custom_metric", "resolved_range"] { json.removeValue(forKey: key) }
            json["metric_type"] = m; json["unit"] = unit; json["member_id"] = q("member_id")
            json["window_start"] = q("start"); json["window_end_exclusive"] = q("end"); json["tz"] = q("tz") ?? "UTC"
            edit(&json)
            return json
        }
        var rows: [[String: Any]] = []
        if metric == nil || metric == "steps" {
            rows.append(row("steps", "steps") { $0["daily_totals"] = ["basis": "daily_total", "days_logged": 3, "total": 16204.0,
                "mean": 16204.0 / 3, "min": 3904.0, "max": 6200.0, "first": 6200.0, "last": 3904.0, "by_weekday": [], "histogram": []] })
        }
        if metric == nil || metric == "blood_pressure" {
            rows.append(row("blood_pressure", "mmHg") {
                let range = testDelivered("mmHg", 90, 120, 60, 80, label: "Shared target")
                $0["resolved_range"] = (try? JSONSerialization.jsonObject(with: JSONEncoder().encode(range))) ?? [:]
            })
        }
        let data = (try? JSONSerialization.data(withJSONObject: rows)) ?? Data("[]".utf8)
        return String(data: data, encoding: .utf8) ?? "[]"
    }

    override func startLoading() {
        guard let url = request.url else { return }
        let path = url.path
        var status = 200
        let body: String
        if path.hasSuffix("/measurements/summary") {
            Self.summaryRequests.append(url.absoluteString)
            if Self.summariesDown { status = 503; body = "{}" } else { body = Self.summaryRows(url) }
        } else if path.hasSuffix("/me") {
            body = Self.me
        } else if path.hasSuffix("/feature-flags") {
            body = "{}"
        } else if path.hasSuffix("/members") {
            body = #"[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"journal_visibility":"private"}]"#
        } else {
            body = "[]"
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
