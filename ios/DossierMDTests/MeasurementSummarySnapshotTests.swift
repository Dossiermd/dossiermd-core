import CryptoKit
import XCTest
@testable import DossierMD

// Complete summaries in the encrypted vault, one envelope per exact scope.
// TWIN: Android data/offline/MeasurementSummarySnapshotTest.kt (same fixtures and cases).
final class MeasurementSummarySnapshotTests: XCTestCase {
    private struct Wire: Decodable { let cases: [String: SeriesSummaryOut] }
    private struct KeyCase: Decodable {
        let name: String
        let family_id: String
        let member_id: String
        let metric_type: String
        let custom_metric: String?
        let unit: String?
        let window_start: String
        let window_end_exclusive: String
        let tz: String
        let hist_bins: Int
        let agp_slots: Int
        let preimage: String
        let dataset: String
    }
    private struct KeyVectors: Decodable { let cases: [KeyCase] }

    private var directory: URL!
    private let key = SymmetricKey(size: .bits256)

    override func setUp() {
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    }

    override func tearDown() {
        try? FileManager.default.removeItem(at: directory)
    }

    private func resource(_ name: String) throws -> Data {
        let url = try XCTUnwrap(Bundle(for: type(of: self)).url(forResource: name, withExtension: "json"))
        return try Data(contentsOf: url)
    }

    private func complete() throws -> SeriesSummaryOut {
        try XCTUnwrap(JSONDecoder().decode(Wire.self, from: resource("measurement_summary_contract_v1")).cases["complete"])
    }

    private func window(_ start: String, _ end: String, _ tz: String) throws -> MeasurementWindow {
        let s = try XCTUnwrap(isoMillis(start)), e = try XCTUnwrap(isoMillis(end))
        return MeasurementWindow(start: start, end: end, tz: tz, startDate: "", endDate: "", calendarDays: nil,
                                 startInstant: Date(timeIntervalSince1970: TimeInterval(s) / 1000),
                                 endExclusiveInstant: Date(timeIntervalSince1970: TimeInterval(e) / 1000))
    }

    /// The complete case's own scope: its person and series, 3–16 October in London, 12 bins, 48 slots.
    private func scopeFor(_ s: SeriesSummaryOut, histBins: Int = 12, agpSlots: Int = 48, tz: String? = nil) throws -> SummaryScope {
        let w = measurementFetchBounds(TimeRangeSel(preset: "custom", start: "2026-10-03", end: "2026-10-16"),
                                       zone: try XCTUnwrap(TimeZone(identifier: tz ?? "Europe/London")))
        return SummaryScope(memberId: try XCTUnwrap(s.member_id), metric: s.metric_type, customMetric: s.custom_metric,
                            unit: s.unit, window: w, histBins: histBins, agpSlots: agpSlots)
    }

    private func vault() -> OfflineVault {
        let v = OfflineVault(baseDir: directory) { [key] in key }
        v.setActiveScope("user-1", "fam-1")
        return v
    }

    func testKeyVectorsMatchTheSharedFixture() throws {
        for c in try JSONDecoder().decode(KeyVectors.self, from: resource("measurement_summary_snapshot_v1")).cases {
            let scope = SummaryScope(memberId: c.member_id, metric: c.metric_type, customMetric: c.custom_metric, unit: c.unit,
                                     window: try window(c.window_start, c.window_end_exclusive, c.tz),
                                     histBins: c.hist_bins, agpSlots: c.agp_slots)
            XCTAssertEqual(c.preimage, summaryKeyPreimage(c.family_id, scope), c.name)
            XCTAssertEqual(c.dataset, summaryDatasetName(c.family_id, scope), c.name)
        }
    }

    func testSummarySnapshotsNeedAnExactWindowAndCurrentVersions() throws {
        let summary = try complete()
        let scope = try scopeFor(summary)
        let snapshot = summarySnapshotFor("fam-1", scope, [summary])
        XCTAssertTrue(summarySnapshotMatches(snapshot, "fam-1", scope))
        var future = snapshot; future.snapshot_version = 99
        XCTAssertFalse(summarySnapshotMatches(future, "fam-1", scope))
        var absent = snapshot; absent.snapshot_version = nil
        XCTAssertFalse(summarySnapshotMatches(absent, "fam-1", scope))
        XCTAssertFalse(summarySnapshotMatches(snapshot, "fam-1", try scopeFor(summary, tz: "Asia/Kathmandu")))
        XCTAssertFalse(summarySnapshotMatches(snapshot, "fam-1", try scopeFor(summary, agpSlots: 0)))
        XCTAssertFalse(summarySnapshotMatches(snapshot, "other-family", scope))
        var incomplete = summary; incomplete.complete = false
        XCTAssertFalse(summarySnapshotMatches(summarySnapshotFor("fam-1", scope, [incomplete]), "fam-1", scope))
        XCTAssertEqual(75, snapshot.summaries?.first?.percentages?.within ?? 0, accuracy: 1e-9)
    }

    func testTheWholeSummarySurvivesTheRealVaultAndOnlyThatScopeReadsIt() throws {
        var summary = try complete()
        // The product's suggestion (user-owned ranges) rides in the snapshot beside the person's own range.
        var suggestion = try XCTUnwrap(summary.resolved_range)
        suggestion.label = "General reference"
        summary.suggested_range = suggestion
        let scope = try scopeFor(summary)
        MeasurementSummaryVault.save(vault(), "user-1", "fam-1", [(scope, summarySnapshotFor("fam-1", scope, [summary]))])
        // A fresh vault object over the same files: a restart.
        let saved = try XCTUnwrap(MeasurementSummaryVault.read(vault(), "user-1", "fam-1", scope)).0
        let back = try XCTUnwrap(saved.summaries?.first)
        XCTAssertEqual(back, summary)
        XCTAssertEqual(back.resolved_range, summary.resolved_range)
        XCTAssertEqual(back.suggested_range, suggestion)
        XCTAssertEqual(back.mean ?? 0, 7.58, accuracy: 1e-12)
        XCTAssertNil(MeasurementSummaryVault.read(vault(), "user-1", "fam-1", try scopeFor(summary, histBins: 6)))
    }

    func testCorruptAbsentVersionAndEmptyEnvelopes() throws {
        let summary = try complete()
        let scope = try scopeFor(summary)
        let v = vault()
        let name = summaryDatasetName("fam-1", scope)
        v.write("user-1", "fam-1", name, "{not json")
        XCTAssertNil(MeasurementSummaryVault.read(v, "user-1", "fam-1", scope))
        var noVersion = summarySnapshotFor("fam-1", scope, [summary]); noVersion.snapshot_version = nil
        v.write("user-1", "fam-1", name, String(data: try JSONEncoder().encode(noVersion), encoding: .utf8)!)
        XCTAssertNil(MeasurementSummaryVault.read(v, "user-1", "fam-1", scope))
        // An exact successful EMPTY answer is distinct from no saved answer, and carries no policy.
        MeasurementSummaryVault.save(v, "user-1", "fam-1", [(scope, summarySnapshotFor("fam-1", scope, []))])
        XCTAssertEqual(try XCTUnwrap(MeasurementSummaryVault.read(v, "user-1", "fam-1", scope)).0.summaries, [])
    }

    func testTheSeventeenthEntryEvictsTheOldestSummaryOnly() throws {
        let summary = try complete()
        let v = vault()
        v.write("user-1", "fam-1", VaultDatasets.MEASUREMENTS, "[]")
        let scopes = try (0..<17).map { try scopeFor(summary, histBins: $0 + 1) }
        for scope in scopes {
            MeasurementSummaryVault.save(v, "user-1", "fam-1", [(scope, summarySnapshotFor("fam-1", scope, []))])
            Thread.sleep(forTimeInterval: 0.002)
        }
        XCTAssertEqual(SUMMARY_SNAPSHOT_CAP, v.datasets(withPrefix: SUMMARY_SNAPSHOT_PREFIX, "user-1", "fam-1").count)
        XCTAssertNil(MeasurementSummaryVault.read(v, "user-1", "fam-1", scopes[0]))
        XCTAssertNotNil(MeasurementSummaryVault.read(v, "user-1", "fam-1", scopes[16]))
        XCTAssertNotNil(v.read("user-1", "fam-1", VaultDatasets.MEASUREMENTS))
        MeasurementSummaryVault.invalidate(v, "user-1", "fam-1")
        XCTAssertEqual(0, v.datasets(withPrefix: SUMMARY_SNAPSHOT_PREFIX, "user-1", "fam-1").count)
        XCTAssertNotNil(v.read("user-1", "fam-1", VaultDatasets.MEASUREMENTS))
    }

    func testASeriesSeenInOneWindowIsProvenAbsentInTheOtherOnlyByASuccessfulSameOptionBatch() throws {
        let windows = VaultSync.summarySweepWindows(zone: try XCTUnwrap(TimeZone(identifier: "UTC")))
        var row = try complete()
        row.member_id = "mem-1"; row.window_start = windows[0].start; row.window_end_exclusive = windows[0].end; row.tz = windows[0].tz
        let id = row.seriesId
        XCTAssertEqual(summaryEnvelopes("fam-1", "mem-1", windows[0], 12, 48, [row], absent: [id]).first?.1.summaries?.count, 1)
        XCTAssertEqual(summaryEnvelopes("fam-1", "mem-1", windows[1], 12, 48, [], absent: [id]).first?.1.summaries, [])
        // A batch with any row outside its own request supplies nothing at all.
        XCTAssertTrue(summaryEnvelopes("fam-1", "mem-1", windows[1], 12, 48, [row], absent: [id]).isEmpty)
    }
}
