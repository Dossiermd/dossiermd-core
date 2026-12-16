import CryptoKit
import XCTest
@testable import DossierMD

// TWIN: Android data/IntakeCoverageTest.kt. An empty cache still has a bounded known range.
final class IntakeCoverageTests: XCTestCase {
    func testOutsideCoverageIsUnknownRatherThanMissed() {
        let answer = IntakeHistoryRead(rows: [], coverage: IntakeCoverage(start: "2026-09-09", end: "2026-10-08"))
        XCTAssertEqual(answer.rows.count, 0)
        XCTAssertEqual(answer.coverage?.contains("2026-09-08"), false)
        XCTAssertEqual(answer.coverage?.contains("2026-09-09"), true)
        XCTAssertEqual(answer.coverage?.contains("2026-10-08"), true)
        XCTAssertEqual(answer.coverage?.contains("2026-10-09"), false)
    }
    @MainActor func testCachedAndLiveEmptyAnswersCarryActualCoverage() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("intake-coverage-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { OfflineState.shared.markOnline(); try? FileManager.default.removeItem(at: dir) }
        let key = SymmetricKey(data: Data(repeating: 0, count: 32))
        let vault = OfflineVault(baseDir: dir) { key }
        vault.setActiveScope("user", "family")
        XCTAssertTrue(vault.write("user", "family", VaultDatasets.SUPPLEMENT_INTAKES, "[]"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [EmptyIntakesProtocol.self]
        let api = OfflineFallbackApi(tokens: TokenStore(), session: URLSession(configuration: config), vault: vault)
        OfflineState.shared.markOffline(nil)
        let cached = try await api.supplementIntakesCovered("family")
        XCTAssertTrue(cached.rows.isEmpty)
        XCTAssertNotNil(cached.coverage)
        XCTAssertEqual(cached.coverage?.contains(isoDate()), false)
        XCTAssertEqual(cached.coverage?.contains("2020-01-01"), false)
        OfflineState.shared.markOnline()
        let live = try await api.supplementIntakesCovered("family")
        XCTAssertNotNil(live.coverage)
    }
    @MainActor func testPersistedBoundsSurviveTravelMidnightAndDst() async throws {
        let oldZone = NSTimeZone.default
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: dir) { key }
        vault.setActiveScope("user", "family")
        let api = OfflineFallbackApi(tokens: TokenStore(), session: RepoStubURLProtocol.session(), vault: vault)
        defer { NSTimeZone.default = oldZone; OfflineState.shared.markOnline(); try? FileManager.default.removeItem(at: dir) }
        OfflineState.shared.markOffline(nil)
        for (start, end, partial) in [("2026-09-08", "2026-10-07", "2026-10-08"), ("2026-09-07", "2026-10-06", "2026-10-07"), ("2026-02-06", "2026-03-07", "2026-03-08")] {
            NSTimeZone.default = TimeZone(identifier: "America/Los_Angeles")!
            XCTAssertTrue(vault.write("user", "family", VaultDatasets.SUPPLEMENT_INTAKES, "{\"rows\":[],\"coverage\":{\"start\":\"\(start)\",\"end\":\"\(end)\"}}"))
            let la = try await api.supplementIntakesCovered("family")
            NSTimeZone.default = TimeZone(identifier: "Pacific/Kiritimati")!
            let traveled = try await api.supplementIntakesCovered("family")
            XCTAssertEqual(la.coverage, traveled.coverage)
            XCTAssertEqual(traveled.coverage?.contains(start), true)
            XCTAssertEqual(traveled.coverage?.contains(end), true)
            XCTAssertEqual(traveled.coverage?.contains(partial), false)
        }
    }

    func testLiveHistoryBeyondOneYearAndCustomBoundsUseTheExistingEndpoint() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        RepoStubURLProtocol.respond { request in
            let query = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems ?? []
            let start = query.first { $0.name == "start" }?.value ?? "2025-10-07"
            let end = query.first { $0.name == "end" }?.value ?? "2026-10-08"
            let body = start <= "2024-02-03" && end >= "2024-02-03"
                ? #"[{"id":"old-dose","supplement_id":"s","member_id":"m","taken_on":"2024-02-03","taken_at":null,"source":"manual"}]"# : "[]"
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        await MainActor.run { OfflineState.shared.markOnline() }
        let answer = try await repo.supplementIntakesCovered("family", "s", start: "2024-01-01", end: "2026-10-08")
        let query = URLComponents(url: try XCTUnwrap(RepoStubURLProtocol.requests.last?.request.url), resolvingAgainstBaseURL: false)?.queryItems ?? []
        XCTAssertTrue(query.contains { $0.name == "start" && $0.value == "2024-01-01" })
        XCTAssertEqual(answer.coverage?.contains("2024-02-03"), true)
        XCTAssertEqual(answer.rows.map(\.taken_on), ["2024-02-03"])
        let custom = try await repo.supplementIntakesCovered("family", "s", start: "2024-02-01", end: "2024-02-29")
        XCTAssertEqual(custom.coverage?.contains("2024-01-31"), false)
        XCTAssertEqual(custom.coverage?.contains("2024-02-29"), true)
        XCTAssertEqual(custom.coverage?.contains("2024-03-01"), false)
        XCTAssertEqual(custom.rows.map(\.taken_on), ["2024-02-03"])
    }

    func testFetchCalendarIsCapturedBeforeMidnightPublicationAndDst() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: "[]") }
        let api = ApiService(tokens: TokenStore(), session: RepoStubURLProtocol.session())
        for day in ["2026-10-08", "2026-03-08", "2026-11-01"] {
            let date = try XCTUnwrap(LocalDate.parse(day))
            let snapshot = try await VaultSync.fetchIntakeSnapshot(api, "family", day: date)
            XCTAssertEqual(snapshot.coverage.start, date.minusDays(30).description)
            XCTAssertEqual(snapshot.coverage.end, date.minusDays(1).description)
            XCTAssertFalse(snapshot.coverage.contains(day))
            // The sweep is explicitly taken_on and never sends a zone.
            XCTAssertEqual(snapshot.coverage.basis, INTAKE_BASIS_TAKEN_ON)
            XCTAssertNil(snapshot.coverage.day_timezone)
            let query = URLComponents(url: try XCTUnwrap(RepoStubURLProtocol.requests.last?.request.url),
                                      resolvingAgainstBaseURL: false)?.queryItems ?? []
            XCTAssertFalse(query.contains { $0.name == "day_timezone" })
        }
    }

    // --- Account-day (zoned) coverage. TWIN: Android IntakeCoverageTest.kt. ---

    @MainActor func testAccountDayUsesTimestampWithoutCertifyingLegacySnapshot() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: dir) { key }
        vault.setActiveScope("user", "family")
        defer { OfflineState.shared.markOnline(); try? FileManager.default.removeItem(at: dir) }
        XCTAssertTrue(vault.write("user", "family", VaultDatasets.SUPPLEMENT_INTAKES, """
            {"rows":[
              {"id":"timed","supplement_id":"s","member_id":"m","taken_on":"2026-01-01","taken_at":"2026-10-16T09:00:00Z","source":"manual"},
              {"id":"later","supplement_id":"s","member_id":"m","taken_on":"2026-10-16","taken_at":"2026-10-17T00:00:00Z","source":"manual"},
              {"id":"civil","supplement_id":"s","member_id":"m","taken_on":"2026-10-16","taken_at":null,"source":"manual"}
            ],"coverage":{"start":"2026-01-01","end":"2026-10-16"}}
            """))
        let api = OfflineFallbackApi(tokens: TokenStore(), session: RepoStubURLProtocol.session(), vault: vault)
        OfflineState.shared.markOffline(nil)
        let zoned = try await api.supplementIntakesCovered("family", memberId: "m",
            start: "2026-10-16", end: "2026-10-16", dayTimezone: "Europe/London")
        XCTAssertEqual(zoned.rows.map(\.id), ["timed", "civil"])
        XCTAssertNotEqual(zoned.coverage?.contains("2026-10-16", dayTimezone: "Europe/London"), true)
        let legacy = try await api.supplementIntakesCovered("family", memberId: "m",
            start: "2026-10-16", end: "2026-10-16")
        XCTAssertEqual(legacy.rows.map(\.id), ["later", "civil"])
        XCTAssertEqual(legacy.coverage?.contains("2026-10-16"), true)
    }

    func testAccountDayCoverageRequiresExactBasisAndZone() {
        let zoned = IntakeCoverage(start: "2026-10-16", end: "2026-10-16", basis: INTAKE_BASIS_ACCOUNT_DAY,
                                   day_timezone: "Europe/London")
        XCTAssertTrue(zoned.contains("2026-10-16", dayTimezone: "Europe/London"))
        XCTAssertFalse(zoned.contains("2026-10-16", dayTimezone: "Asia/Kathmandu"))
        XCTAssertFalse(zoned.contains("2026-10-16"))
        XCTAssertFalse(zoned.contains("2026-10-17", dayTimezone: "Europe/London"))
        XCTAssertFalse(IntakeCoverage(start: "2026-10-16", end: "2026-10-16").contains("2026-10-16", dayTimezone: "Europe/London"))
        XCTAssertFalse(IntakeCoverage(start: "2026-10-16", end: "2026-10-16", basis: INTAKE_BASIS_TAKEN_ON)
            .contains("2026-10-16", dayTimezone: "Europe/London"))
        XCTAssertFalse(IntakeCoverage(start: "2026-10-16", end: "2026-10-16", basis: "future_basis", day_timezone: "Europe/London")
            .contains("2026-10-16", dayTimezone: "Europe/London"))
        // Legacy metadata (no basis keys) decodes as taken_on coverage, never account-day.
        let decoded = savedIntakeCoverage(#"{"rows":[],"coverage":{"start":"2026-10-01","end":"2026-10-16"}}"#, 0)
        XCTAssertNil(decoded.basis)
        XCTAssertTrue(decoded.contains("2026-10-16"))
        XCTAssertFalse(decoded.contains("2026-10-16", dayTimezone: "Europe/London"))
    }

    func testLiveZonedAnswerCertifiesOnlyItsZoneAndACappedAnswerNothing() async throws {
        RepoStubURLProtocol.reset()
        defer { RepoStubURLProtocol.reset() }
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: "[]") }
        let tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        await MainActor.run { OfflineState.shared.markOnline() }
        let live = try await repo.supplementIntakesCovered("family", start: "2026-10-16", end: "2026-10-16",
                                                           memberId: "m", dayTimezone: "Europe/London")
        let query = URLComponents(url: try XCTUnwrap(RepoStubURLProtocol.requests.last?.request.url),
                                  resolvingAgainstBaseURL: false)?.queryItems ?? []
        XCTAssertTrue(query.contains { $0.name == "day_timezone" && $0.value == "Europe/London" })
        XCTAssertTrue(query.contains { $0.name == "member_id" && $0.value == "m" })
        XCTAssertEqual(live.coverage?.contains("2026-10-16", dayTimezone: "Europe/London"), true)
        XCTAssertEqual(live.coverage?.contains("2026-10-16"), false)
        XCTAssertNil(liveIntakeCoverage("2026-10-16", "2026-10-16", limit: 1, dayTimezone: "Europe/London"))
    }
}

private final class EmptyIntakesProtocol: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data("[]".utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
