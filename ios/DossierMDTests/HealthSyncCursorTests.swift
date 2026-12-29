import HealthKit
import XCTest
@testable import DossierMD

/// The health-store sync cursor only moves over a window DossierMD took in full.
/// Twin of Android `HealthSyncCursorTest.kt`.
///
/// - A night that never reached DossierMD holds the cursor: with only `BACKFILL_LOOKBACK_DAYS`
///   behind it, a night that failed a week ago was never re-read. A night DossierMD REFUSED is
///   reported but cannot hold it (it would re-read an ever-growing window for good).
/// - A failed dedup read is not "no nights on the server": sleep is skipped and the cursor held.
/// - A FIRST sync goes up with the family's keys and `keep_stored`: the server leaves out what it has.
/// - A health store that could not be read is not "no readings": the cursor stays.
/// - A failed read of the existing cycle days aborts the import instead of overwriting the user's
///   own symptoms, notes and "Keep private" flag.
/// - Re-import deletes nothing and sends the year with `overwrite` and the keys.
/// - A failed source lookup registers nothing.
/// - A cycle import that found days never reads as "no data": nothing saved throws, a partial save
///   reports found and imported.
final class HealthSyncCursorTests: XCTestCase {
    func testBatchReceiptDecodesBothResponseShapes() throws {
        let counted = try JSONDecoder().decode(
            MeasurementBatchOut.self, from: Data(#"{"measurements":[],"skipped_cloud":2,"skipped_stored":4}"#.utf8))
        XCTAssertEqual(counted.skipped_cloud, 2)
        XCTAssertEqual(counted.skipped_stored, 4)
        let legacy = try JSONDecoder().decode(MeasurementBatchOut.self, from: Data("[]".utf8))
        XCTAssertEqual(legacy.measurements.count, 0)
        XCTAssertEqual(legacy.skipped_cloud, 0)
        let uncounted = try JSONDecoder().decode(
            MeasurementBatchOut.self, from: Data(#"{"measurements":[]}"#.utf8))
        XCTAssertEqual(uncounted.skipped_cloud, 0)
        XCTAssertEqual(uncounted.skipped_stored, 0)
    }

    private var tokens: TokenStore!
    private var health: FakeHealthStore!
    private var repo: DossierMDRepository!

    override func setUp() {
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        // A registered Apple Health source, so the sync goes straight to the upload.
        tokens.setHealthSourceId("source-1")
        health = FakeHealthStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, health: health)
    }

    override func tearDown() {
        VaultUnlockPrompt.shared.clear()
        tokens?.clear()
        RepoStubURLProtocol.reset()
    }

    // MARK: - fixtures

    private func session() -> Session {
        let me = try! JSONDecoder().decode(Me.self, from: Data(
            #"{"id":"user-1","email":"ada@example.com","display_name":"Ada","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#.utf8
        ))
        return Session(me: me, activeFamilyId: "family-1", selfMemberId: "member-1", flagResolution: .resolved)
    }

    private static let reading = HcSample(
        metricType: "weight", value: 70, unit: "kg", measuredAt: Date().addingTimeInterval(-86_400)
    )

    private static let night = HcSleepSession(
        start: Date().addingTimeInterval(-2 * 86_400), end: Date().addingTimeInterval(-2 * 86_400 + 8 * 3_600), stages: []
    )

    /// The server: the batch takes every reading; the sleep list and the sleep POST answer as given.
    private static func server(
        batch: Int = 200, sleepList: Int = 200, sleepPost: Int = 201
    ) -> (URLRequest) -> RepoStubURLProtocol.Reply {
        { request in
            let path = request.url?.path ?? ""
            let json = "application/json"
            if path.hasSuffix("/measurements/batch") {
                if batch == 200 {
                    let counted = request.url?.query?.contains("report_skipped_cloud=true") == true
                    return .init(status: 200, contentType: json,
                                 body: counted ? #"{"measurements":[],"skipped_cloud":0}"# : "[]")
                }
                return .init(status: batch, contentType: "text/html", body: "<h1>Bad gateway</h1>")
            }
            if path.hasSuffix("/sleep-entries"), request.httpMethod == "GET" {
                return sleepList == 200 ? .init(status: 200, contentType: json, body: "[]")
                    : .init(status: sleepList, contentType: "text/html", body: "<h1>Unavailable</h1>")
            }
            if path.hasSuffix("/sleep-entries"), request.httpMethod == "POST" {
                switch sleepPost {
                case 201:
                    return .init(status: 201, contentType: json,
                                 body: #"{"id":"s-1","member_id":"member-1","night_of":"2026-09-22","source":"health_app"}"#)
                case 500...: return .init(status: sleepPost, contentType: "text/html", body: "<h1>Unavailable</h1>")
                default: return .init(status: sleepPost, contentType: json, body: #"{"detail":"no"}"#)
                }
            }
            return .init(status: 404, contentType: json, body: #"{"detail":"not stubbed"}"#)
        }
    }

    private func sleepPosts() -> Int { RepoStubURLProtocol.requests(pathSuffix: "/sleep-entries", method: "POST").count }

    func testSleepUploadUsesIndependentAsleepStages() async throws {
        let start=Self.night.start, end=Self.night.end
        health.sleep=[HcSleepSession(start:start,end:end,stages:[
            HcSleepStage(stage:"light",start:start,end:start.addingTimeInterval(7*3600)),
            HcSleepStage(stage:"awake",start:start.addingTimeInterval(7*3600),end:end)])]
        RepoStubURLProtocol.respond(Self.server())
        _ = try await repo.syncHealth(session())
        let req=try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix:"/sleep-entries",method:"POST").first)
        let body=try JSONDecoder().decode(SleepEntryCreate.self,from:try XCTUnwrap(req.body))
        XCTAssertEqual(420,try XCTUnwrap(body.duration_min),accuracy:1e-9)
        XCTAssertEqual("device",body.duration_basis)
        XCTAssertEqual(["light","awake"],body.stages!.map { $0.stage })
        XCTAssertEqual(ISO8601DateFormatter().string(from:start),body.sleep_start)
        XCTAssertEqual(ISO8601DateFormatter().string(from:end),body.sleep_end)
    }

    func testSleepUploadWithoutStagesIsUnknown() async throws {
        health.sleep=[Self.night]; RepoStubURLProtocol.respond(Self.server())
        _ = try await repo.syncHealth(session())
        let req=try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix:"/sleep-entries",method:"POST").first)
        let body=try JSONDecoder().decode(SleepEntryCreate.self,from:try XCTUnwrap(req.body))
        XCTAssertNil(body.duration_min); XCTAssertEqual("unknown",body.duration_basis)
    }

    // MARK: - sleep

    /// A night whose POST got no answer from DossierMD holds the cursor, and the next sync re-sends it.
    func testAFailedSleepImportDoesNotAdvanceTheCursor() async throws {
        health.samples = [Self.reading]
        health.sleep = [Self.night]
        RepoStubURLProtocol.respond(Self.server(sleepPost: 503))

        let failed = try await repo.syncHealth(session())

        XCTAssertEqual(failed.sleepFailed, 1)
        XCTAssertEqual(failed.sleepImported, 0)
        XCTAssertNil(tokens.lastSync(), "the cursor moved past a night that never reached DossierMD")

        RepoStubURLProtocol.respond(Self.server())
        let retried = try await repo.syncHealth(session())

        XCTAssertEqual(retried.sleepImported, 1)
        XCTAssertEqual(retried.sleepFailed, 0)
        XCTAssertNotNil(tokens.lastSync())
    }

    /// A phone that shares only sleep has no readings; its nights alone settle the window.
    func testAPhoneThatSharesOnlySleepStillSettlesTheCursor() async throws {
        health.samples = []
        health.sleep = [Self.night]
        RepoStubURLProtocol.respond(Self.server())

        let result = try await repo.syncHealth(session())

        XCTAssertEqual(result.count, 0)
        XCTAssertEqual(result.sleepImported, 1)
        XCTAssertNotNil(tokens.lastSync())
    }

    /// A short nap with stages must not take the place of a full night without them.
    func testANapWithStagesDoesNotReplaceANightWithout() async throws {
        let end = Calendar.current.startOfDay(for: Date().addingTimeInterval(-3 * 86_400)).addingTimeInterval(7 * 3_600)
        let start = end.addingTimeInterval(-8 * 3_600)
        let napEnd = end.addingTimeInterval(7 * 3_600), napStart = napEnd.addingTimeInterval(-1_500)
        health.sleep = [
            HcSleepSession(start: napStart, end: napEnd, stages: [HcSleepStage(stage: "light", start: napStart, end: napEnd)]),
            HcSleepSession(start: start, end: end, stages: []),
        ]
        RepoStubURLProtocol.respond(Self.server(sleepPost: 503))

        let result = try await repo.syncHealth(session())

        XCTAssertTrue(result.sleepFound)
        XCTAssertEqual(result.sleepFailed, 1, "the nap was tried in place of the night")
        let req = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/sleep-entries", method: "POST").first)
        let body = try JSONDecoder().decode(SleepEntryCreate.self, from: try XCTUnwrap(req.body))
        XCTAssertEqual(ISO8601DateFormatter().string(from: end), body.sleep_end)
    }

    /// One entry per night: the session with recorded sleep wins over a longer one without stages.
    /// The "last synced" bump failing does not fail a sync whose nights are stored.
    func testTheNightWithStagesIsSentFirstAndAFailedBumpDoesNotFailTheSync() async throws {
        let end = Self.night.end, start = Self.night.start
        health.samples = []
        health.sleep = [
            HcSleepSession(start: start.addingTimeInterval(-3_600), end: end, stages: []),
            HcSleepSession(start: start, end: end, stages: [HcSleepStage(stage: "light", start: start, end: end)]),
        ]
        RepoStubURLProtocol.respond(Self.server(batch: 503))

        let result = try await repo.syncHealth(session())

        XCTAssertEqual(result.sleepImported, 1)
        XCTAssertEqual(sleepPosts(), 1)
        XCTAssertNotNil(tokens.lastSync())
    }

    /// A background sync without the family's keys is answered 428: the next unlocked sync can send it.
    func testANightRefusedForWantOfKeysHoldsTheCursor() async throws {
        health.samples = []
        health.sleep = [Self.night]
        RepoStubURLProtocol.respond(Self.server(sleepPost: 428))

        let result = try await repo.syncHealth(session())

        XCTAssertEqual(result.sleepFailed, 1)
        XCTAssertNil(tokens.lastSync())

        RepoStubURLProtocol.respond(Self.server())
        let next = try await repo.syncHealth(session())
        XCTAssertEqual(next.sleepImported, 1, "the next sync with the keys files it")
        XCTAssertNotNil(tokens.lastSync())
    }

    private struct SentBatch {
        let marked: Bool
        let metrics: [String]
    }

    private func sentBatches() -> [SentBatch] {
        RepoStubURLProtocol.requests(pathSuffix: "/measurements/batch").compactMap { seen in
            guard let body = seen.body,
                  let json = try? JSONSerialization.jsonObject(with: body) as? [String: Any],
                  let rows = json["measurements"] as? [[String: Any]] else { return nil }
            return SentBatch(marked: seen.request.value(forHTTPHeaderField: ApiService.backgroundWriteHeader) == "1",
                             metrics: rows.compactMap { $0["metric_type"] as? String })
        }
    }

    /// The server refuses a whole keyless batch that holds an overwrite of a custom series, so those
    /// rows go up apart, with keys. Without keys only they wait, and they hold the cursor. The next
    /// sync that has the keys sends them. Twin: Android `HealthSyncCursorTest`.
    func testCustomSeriesGoUpApartAndWaitForTheKeys() async throws {
        let energy = HcSample(metricType: "other", value: 1800, unit: "kcal",
                              measuredAt: Date().addingTimeInterval(-86_400), customMetric: "dietary_energy")
        health.samples = [energy, Self.reading]
        let started = "2026-09-01T00:00:00Z"
        tokens.setLastSync(started)
        // A write that is not marked keyless is refused while the phone holds no keys.
        let server: (Bool) -> (URLRequest) -> RepoStubURLProtocol.Reply = { hasKeys in
            { request in
                guard request.url?.path.hasSuffix("/measurements/batch") == true else { return Self.server()(request) }
                if request.value(forHTTPHeaderField: ApiService.backgroundWriteHeader) != "1", !hasKeys {
                    return .init(status: 428, contentType: "application/json",
                                 body: #"{"detail":{"code":"vault_locked","family_id":"family-1"}}"#)
                }
                return .init(status: 201, contentType: "application/json", body: #"{"measurements":[],"skipped_stored":1}"#)
            }
        }
        RepoStubURLProtocol.respond(server(false))

        let locked = try await repo.syncHealth(session())

        XCTAssertEqual(sentBatches().map(\.marked), [true, false])
        XCTAssertEqual(sentBatches().map(\.metrics), [["weight"], ["other"]])
        XCTAssertEqual(locked.skippedStored, 1)
        XCTAssertEqual(locked.heldForKeys, 1)
        XCTAssertEqual(tokens.lastSync(), started, "held readings must stay in reach of the next sync")

        RepoStubURLProtocol.respond(server(true))
        let unlocked = try await repo.syncHealth(session())
        XCTAssertEqual(unlocked.heldForKeys, 0)
        XCTAssertNotEqual(tokens.lastSync(), started)
    }

    /// A step total grows until the day is over. Without keys the server keeps the partial one it has,
    /// so the fuller one waits on the phone and holds the cursor until a sync that has the keys.
    func testAFullerStepTotalWaitsForTheKeysAndThenReplaces() async throws {
        health.samples = [HcSample(metricType: "steps", value: 9000, unit: "steps",
                                   measuredAt: Date().addingTimeInterval(-86_400)), Self.reading]
        let started = "2026-09-01T00:00:00Z"
        tokens.setLastSync(started)
        let server: (Bool) -> (URLRequest) -> RepoStubURLProtocol.Reply = { hasKeys in
            { request in
                guard request.url?.path.hasSuffix("/measurements/batch") == true else { return Self.server()(request) }
                if request.value(forHTTPHeaderField: ApiService.backgroundWriteHeader) != "1", !hasKeys {
                    return .init(status: 428, contentType: "application/json",
                                 body: #"{"detail":{"code":"vault_locked","family_id":"family-1"}}"#)
                }
                return .init(status: 201, contentType: "application/json", body: #"{"measurements":[]}"#)
            }
        }
        RepoStubURLProtocol.respond(server(false))
        let locked = try await repo.syncHealth(session())
        XCTAssertEqual(sentBatches().map(\.marked), [true, false])
        XCTAssertEqual(sentBatches().map(\.metrics), [["weight"], ["steps"]])
        XCTAssertEqual(locked.heldForKeys, 1)
        XCTAssertEqual(tokens.lastSync(), started)

        RepoStubURLProtocol.respond(server(true))
        let unlocked = try await repo.syncHealth(session())
        XCTAssertEqual(unlocked.heldForKeys, 0)
        XCTAssertNotEqual(tokens.lastSync(), started)
    }

    /// A day's total goes up all day: stamped at the sync until local noon, then at noon, and named
    /// by its day, which is what keeps it to one row. Twin: Android `HealthSyncCursorTest`.
    func testADaysTotalIsStampedAtLocalNoonOrAtAnEarlierSync() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try XCTUnwrap(TimeZone(identifier: "Europe/Kyiv"))
        func at(_ iso: String) throws -> Date { try XCTUnwrap(ISO8601DateFormatter().date(from: iso)) }
        let day = try at("2026-06-03T21:00:00Z"), noon = try at("2026-06-04T09:00:00Z")
        XCTAssertEqual(dayTotalStamp(day, until: noon.addingTimeInterval(-1), calendar: calendar), noon.addingTimeInterval(-1))
        XCTAssertEqual(dayTotalStamp(day, until: noon, calendar: calendar), noon)
        XCTAssertEqual(dayTotalStamp(day, until: noon.addingTimeInterval(8 * 3_600), calendar: calendar), noon)
        // The day the clocks change still counts to 12:00 on the wall.
        XCTAssertEqual(dayTotalStamp(try at("2026-03-28T22:00:00Z"), until: noon, calendar: calendar),
                       try at("2026-03-29T09:00:00Z"))
        let drafts = DossierMDRepository.buildHealthDrafts(
            samples: [HcSample(metricType: "steps", value: 800, unit: "steps", measuredAt: noon, totalDay: "2026-06-04"), Self.reading],
            memberId: "mem-1", overwrite: true)
        XCTAssertEqual(drafts.map(\.total_day), ["2026-06-04", nil])
    }

    /// The family's keys changed and this phone still holds the old ones: held, like having none.
    func testCustomSeriesWaitWhenTheFamilysKeysChanged() async throws {
        health.samples = [HcSample(metricType: "other", value: 1800, unit: "kcal",
                                   measuredAt: Date().addingTimeInterval(-86_400), customMetric: "dietary_energy")]
        health.sleep = [Self.night]
        tokens.setLastSync("2026-09-01T00:00:00Z")
        RepoStubURLProtocol.respond { request in
            guard request.url?.path.hasSuffix("/measurements/batch") == true else { return Self.server()(request) }
            return .init(status: 428, contentType: "application/json",
                         body: #"{"detail":{"code":"vault_key_epoch_mismatch","family_id":"family-1"}}"#)
        }
        let result = try await repo.syncHealth(session())
        XCTAssertEqual(result.heldForKeys, 1)
        XCTAssertEqual(result.sleepImported, 1, "the rest of the sync goes on")
        XCTAssertEqual(tokens.lastSync(), "2026-09-01T00:00:00Z")
    }

    /// In a background run no write carries keys, so the custom series and step totals wait there
    /// too. Their batch goes without the marker: with it the server would leave a fuller total out
    /// and answer 201.
    func testABackgroundSyncHoldsCustomSeriesAndDayTotalsAndSendsTheRest() async throws {
        health.samples = [HcSample(metricType: "steps", value: 9000, unit: "steps", measuredAt: Date().addingTimeInterval(-86_400)),
                          HcSample(metricType: "other", value: 1800, unit: "kcal",
                                   measuredAt: Date().addingTimeInterval(-86_400), customMetric: "dietary_energy"), Self.reading]
        tokens.setLastSync("2026-09-01T00:00:00Z")
        var batches = 0
        RepoStubURLProtocol.respond { request in
            guard request.url?.path.hasSuffix("/measurements/batch") == true else { return Self.server()(request) }
            batches += 1
            XCTAssertNil(request.value(forHTTPHeaderField: "X-Vault-Grant"))
            return batches == 2
                ? .init(status: 428, contentType: "application/json", body: #"{"detail":{"code":"vault_locked","family_id":"family-1"}}"#)
                : .init(status: 201, contentType: "application/json", body: #"{"measurements":[]}"#)
        }
        let result = try await ApiService.$backgroundWrite.withValue(true) { try await repo.syncHealth(session()) }
        XCTAssertEqual(result.heldForKeys, 2)
        XCTAssertEqual(sentBatches().map(\.metrics), [["weight"], ["steps", "other"]])
        XCTAssertEqual(sentBatches().map(\.marked), [true, false])
        XCTAssertEqual(tokens.lastSync(), "2026-09-01T00:00:00Z")
    }

    /// A full year needs the keys, which a background run never sends: it leaves the first sync to the app.
    func testABackgroundRunLeavesTheFirstSyncToTheApp() async throws {
        health.samples = [Self.reading]
        RepoStubURLProtocol.respond(Self.server())

        let result = try await ApiService.$backgroundWrite.withValue(true) { try await repo.syncHealth(session()) }

        XCTAssertFalse(result.complete)
        XCTAssertEqual(health.partsRead, 0)
        XCTAssertTrue(sentBatches().isEmpty)
        XCTAssertNil(tokens.lastSync())
    }

    /// A night already on the record (the server's 409) is neither new nor failed.
    func testANightAlreadyOnTheRecordStillAdvancesTheCursor() async throws {
        health.samples = [Self.reading]
        health.sleep = [Self.night]
        RepoStubURLProtocol.respond(Self.server(sleepPost: 409))

        let result = try await repo.syncHealth(session())

        XCTAssertEqual(result.sleepImported, 0)
        XCTAssertEqual(result.sleepFailed, 0)
        XCTAssertNotNil(tokens.lastSync())
    }

    /// DossierMD refusing a night's content is reported, but cannot hold the cursor: the same body gets
    /// the same answer on every retry, and a held cursor would re-read a growing window for good.
    func testARefusedNightIsReportedButDoesNotHoldTheCursor() async throws {
        health.samples = [Self.reading]
        health.sleep = [Self.night]
        RepoStubURLProtocol.respond(Self.server(sleepPost: 422))

        let result = try await repo.syncHealth(session())

        XCTAssertEqual(result.sleepFailed, 1)
        XCTAssertNotNil(tokens.lastSync())
    }

    /// The nights already on the server could not be listed: that is not "none yet". No night is sent
    /// this time, the shortfall is reported, and the cursor stays for the next sync.
    func testAFailedDedupReadSkipsSleepAndKeepsTheCursor() async throws {
        health.samples = [Self.reading]
        health.sleep = [Self.night]
        RepoStubURLProtocol.respond(Self.server(sleepList: 503))

        let result = try await repo.syncHealth(session())

        XCTAssertEqual(sleepPosts(), 0, "nights were sent without knowing which are already on the server")
        XCTAssertEqual(result.sleepFailed, 1)
        XCTAssertNil(tokens.lastSync())
    }

    func testCloudSkippedSleepKeepsOtherOriginEligibleAndSettlesCursor() async throws {
        health.samples = [Self.reading]
        var a = Self.night
        a.originApp = "Polar"
        var b = Self.night
        b.originApp = "Samsung Health"
        health.sleep = [a, b]
        let fallback = Self.server()
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/sleep-entries") == true, request.httpMethod == "POST" {
                return .init(status: 409, contentType: "application/json",
                             body: #"{"detail":{"code":"cloud_precedence"}}"#)
            }
            return fallback(request)
        }
        let result = try await repo.syncHealth(session())
        let bodies = RepoStubURLProtocol.requests(pathSuffix: "/sleep-entries", method: "POST")
            .compactMap { seen -> SleepEntryCreate? in
                guard let data = seen.body else { return nil }
                return try? JSONDecoder().decode(SleepEntryCreate.self, from: data)
            }
        XCTAssertEqual(bodies.compactMap { $0.source_app }, ["Polar", "Samsung Health"])
        XCTAssertEqual(result.sleepImported, 0)
        XCTAssertEqual(result.sleepFailed, 0)
        XCTAssertEqual(result.skippedCloud, 2)
        XCTAssertNotNil(tokens.lastSync())
    }

    func testCountedBatchUsesServerAcceptedCountAndSettlesAllSkippedWindow() async throws {
        health.samples = [Self.reading]
        let fallback = Self.server()
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/measurements/batch") == true {
                XCTAssertTrue(request.url?.query?.contains("report_skipped_cloud=true") == true)
                return .init(status: 201, contentType: "application/json",
                             body: #"{"measurements":[],"skipped_cloud":1}"#)
            }
            return fallback(request)
        }
        let result = try await repo.syncHealth(session())
        XCTAssertEqual(result.count, 0)
        XCTAssertEqual(result.skippedCloud, 1)
        XCTAssertNotNil(tokens.lastSync())
    }

    func testOlderServerArrayReplySettlesTheSyncWithNoSkips() async throws {
        // An older server ignores ?report_skipped_cloud=true and answers the plain array.
        health.samples = [Self.reading]
        let fallback = Self.server()
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/measurements/batch") == true {
                return .init(status: 201, contentType: "application/json", body: "[]")
            }
            return fallback(request)
        }
        let result = try await repo.syncHealth(session())
        XCTAssertEqual(result.skippedCloud, 0)
        XCTAssertNotNil(tokens.lastSync())
    }

    func testAnotherWriterCanStoreACloudSkippedNight() async throws {
        health.samples = [Self.reading]
        var polar = Self.night
        polar.originApp = "Polar"
        var watch = Self.night
        watch.originApp = "Apple Health"
        health.sleep = [polar, watch]
        let fallback = Self.server()
        let posts = PostCounter()
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/sleep-entries") == true, request.httpMethod == "POST" {
                posts.count += 1
                if posts.count == 1 {
                    return .init(status: 409, contentType: "application/json",
                                 body: #"{"detail":{"code":"cloud_precedence"}}"#)
                }
            }
            return fallback(request)
        }

        let result = try await repo.syncHealth(session())

        let bodies = RepoStubURLProtocol.requests(pathSuffix: "/sleep-entries", method: "POST")
            .compactMap { seen -> SleepEntryCreate? in
                guard let data = seen.body else { return nil }
                return try? JSONDecoder().decode(SleepEntryCreate.self, from: data)
            }
        XCTAssertEqual(bodies.compactMap(\.source_app), ["Polar", "Apple Health"])
        XCTAssertEqual(result.sleepImported, 1)
        XCTAssertEqual(result.sleepFailed, 0)
        XCTAssertEqual(result.skippedCloud, 1)
        XCTAssertNotNil(tokens.lastSync())
    }

    func testCountedBatchReportsAcceptedRowsAndCloudSkipsSeparately() async throws {
        var a = Self.reading
        a.originApp = "Withings"
        var b = Self.reading
        b.originApp = "Apple Health"
        var c = Self.reading
        c.originApp = "vendor.c"
        health.samples = [a, b, c]
        let fallback = Self.server()
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/measurements/batch") == true {
                return .init(status: 201, contentType: "application/json", body:
                    #"{"measurements":[{"id":"r-1","member_id":"member-1","metric_type":"weight","value":70,"unit":"kg","measured_at":"2026-09-22T08:00:00Z","source":"health_app","source_app":"Apple Health"}],"skipped_cloud":1}"#)
            }
            return fallback(request)
        }

        let result = try await repo.syncHealth(session())

        XCTAssertEqual(result.count, 1, "use the accepted receipt, not submitted minus cloud skips")
        XCTAssertEqual(result.skippedCloud, 1)
        XCTAssertNotNil(tokens.lastSync())
    }

    // MARK: - first sync

    private func overwriteFlags() -> [Bool] {
        RepoStubURLProtocol.requests(pathSuffix: "/measurements/batch").compactMap { seen -> [Bool]? in
            guard let body = seen.body,
                  let json = try? JSONSerialization.jsonObject(with: body) as? [String: Any],
                  let rows = json["measurements"] as? [[String: Any]] else { return nil }
            return rows.map { $0["overwrite"] as? Bool ?? false }
        }.flatMap { $0 }
    }

    /// Part of the year may be on the server already: from an earlier login, an archive, or a first try
    /// that was cut short. The server leaves out what it has, for which it needs the family's keys, and
    /// replaces nothing. A day's total grows, so that one is replaced.
    func testAFirstSyncAddsOnlyWhatTheServerDoesNotHave() async throws {
        let steps = HcSample(metricType: "steps", value: 900, unit: "steps",
                             measuredAt: Date().addingTimeInterval(-86_400), totalDay: "2026-09-20")
        health.samples = [Self.reading, steps]
        for status in [502, 200] {
            RepoStubURLProtocol.reset()
            RepoStubURLProtocol.respond(Self.server(batch: status))
            let result = try? await repo.syncHealth(session())
            XCTAssertEqual(result != nil, status == 200)
            XCTAssertEqual(overwriteFlags(), [false, true])
            XCTAssertEqual(try keepStoredFlags(), [true])
            XCTAssertEqual(sentBatches().map(\.marked), [false])
            XCTAssertEqual(tokens.lastSync() != nil, status == 200)
        }

        RepoStubURLProtocol.reset()
        RepoStubURLProtocol.respond(Self.server())
        _ = try await repo.syncHealth(session())
        XCTAssertEqual(Set(try keepStoredFlags()), [false], "later syncs replace")
        XCTAssertEqual(Set(overwriteFlags()), [true])
    }

    func testAFirstSyncWithoutTheKeysWaitsForThem() async throws {
        health.samples = [Self.reading]
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/measurements/batch") == true {
                return Self.json(428, #"{"detail":{"code":"vault_locked","family_id":"family-1"}}"#)
            }
            return Self.server()(request)
        }
        let held = try await repo.syncHealth(session())
        XCTAssertEqual(held.heldForKeys, 1)
        XCTAssertFalse(held.complete)
        XCTAssertNil(tokens.lastSync())

        RepoStubURLProtocol.respond(Self.server())
        let sent = try await repo.syncHealth(session())
        XCTAssertTrue(sent.complete)
        XCTAssertNotNil(tokens.lastSync())
    }

    private func keepStoredFlags() throws -> [Bool] {
        try RepoStubURLProtocol.requests(pathSuffix: "/measurements/batch").map {
            try JSONDecoder().decode(MeasurementBatch.self, from: XCTUnwrap($0.body)).keep_stored
        }
    }

    /// The phone locked during the read. What was read goes up; the next sync reads the window again.
    func testAFailedReadOfTheHealthStoreKeepsTheCursor() async throws {
        let cursor = "2026-09-01T00:00:00Z"
        tokens.setLastSync(cursor)
        health.samples = [Self.reading]
        health.complete = false
        RepoStubURLProtocol.respond(Self.server())
        for reimport in [false, true] {
            let result = try await repo.syncHealth(session(), reimport: reimport)
            XCTAssertFalse(result.complete)
            XCTAssertEqual(tokens.lastSync(), cursor)
        }
        XCTAssertEqual(batches(), 2)

        health.complete = true
        health.sleepFailure = HKError(.errorDatabaseInaccessible)
        do {
            _ = try await repo.syncHealth(session())
            XCTFail("nights that could not be read are not \"no nights\"")
        } catch {}
        XCTAssertEqual(tokens.lastSync(), cursor)

        health.sleepFailure = nil
        let read = try await repo.syncHealth(session())
        XCTAssertTrue(read.complete)
        XCTAssertNotEqual(tokens.lastSync(), cursor)
    }

    private func heartRates(_ values: [(second: Int, value: Double)]) -> [HcSample] {
        let start = Date(timeIntervalSince1970: 1_790_000_000)
        return values.map {
            HcSample(metricType: "heart_rate", value: $0.value, unit: "bpm",
                     measuredAt: start.addingTimeInterval(Double($0.second)), originApp: "Apple Watch")
        }
    }

    /// A year of heart rate does not fit in memory: each batch leaves before the rest is read.
    func testALongHistoryIsSentWhileItIsRead() async throws {
        health.samples = heartRates((0..<10_000).map { ($0, 60) })
        health.partSize = 1000
        var partsReadAtEachBatch: [Int] = []
        let serve = Self.server()
        RepoStubURLProtocol.respond { [health] request in
            if request.url?.path.hasSuffix("/measurements/batch") == true {
                partsReadAtEachBatch.append(health!.partsRead)
            }
            return serve(request)
        }

        let result = try await repo.syncHealth(session())

        XCTAssertEqual(partsReadAtEachBatch, [3, 5, 7, 9, 10])
        XCTAssertEqual(sentBatches().map(\.metrics.count), [2000, 2000, 2000, 2000, 2000])
        XCTAssertTrue(result.complete)
        XCTAssertNotNil(tokens.lastSync())
    }

    /// The upload broke halfway: nothing more is read, and the next sync sends the whole window again.
    func testAFailedUploadEndsTheReadAndKeepsTheCursor() async throws {
        health.samples = heartRates((0..<10_000).map { ($0, 60) })
        health.partSize = 1000
        let good = Self.server()
        let bad = Self.server(batch: 502)
        RepoStubURLProtocol.respond { [health] request in
            health!.partsRead > 3 ? bad(request) : good(request)
        }
        do {
            _ = try await repo.syncHealth(session())
            XCTFail("a failed batch must fail the sync")
        } catch {}
        XCTAssertEqual(health.partsRead, 5)
        XCTAssertNil(tokens.lastSync())
    }

    /// Two values of one reading go up together, in their order: the server lets the later one win.
    func testACorrectionTravelsWithTheReadingItCorrects() async throws {
        health.samples = heartRates((0..<2000).map { ($0, 60) } + [(1999, 90), (2000, 60)])
        health.partSize = 2000
        RepoStubURLProtocol.respond(Self.server())

        _ = try await repo.syncHealth(session())

        let sent = try RepoStubURLProtocol.requests(pathSuffix: "/measurements/batch").map {
            try JSONDecoder().decode(MeasurementBatch.self, from: XCTUnwrap($0.body)).measurements
        }
        XCTAssertEqual(sent.map(\.count), [1999, 3])
        XCTAssertEqual(sent.last?.map(\.value), [60, 90, 60])
    }

    /// Two syncs of a first year would send it twice, so the later one waits. A sign-out ends the wait.
    func testOneHealthSyncAtATime() async throws {
        health.samples = [Self.reading]
        RepoStubURLProtocol.respond(Self.server())
        let session = self.session()
        var second: Task<HealthSyncResult, Error>?
        var signedOut: Task<HealthSyncResult, Error>?
        var ended: Result<HealthSyncResult, Error>?
        health.duringRead = { [repo] in
            second = Task { try await repo!.syncHealth(session) }
            signedOut = Task { try await repo!.syncHealth(session) }
            try? await Task.sleep(nanoseconds: 50_000_000)
            signedOut?.cancel()
            ended = await signedOut?.result
        }

        let first = try await repo.syncHealth(session)
        let next = try await XCTUnwrap(second).value

        XCTAssertThrowsError(try XCTUnwrap(ended).get(), "a cancelled sync does not wait for its turn")
        XCTAssertFalse(first.incremental)
        XCTAssertTrue(next.incremental, "the second sync starts after the first one ended")
        XCTAssertFalse(health.overlapped)
        XCTAssertEqual(sentBatches().count, 2)
    }

    func testAnUploadNeverSplitsTheReadingsOfOneMoment() {
        func rows(_ seconds: Int...) -> [MeasurementCreate] {
            DossierMDRepository.buildHealthDrafts(
                samples: heartRates(seconds.enumerated().map { ($0.element, Double(60 + $0.offset)) }),
                memberId: "m", overwrite: false)
        }
        XCTAssertEqual(healthUploadCut(rows(1, 2, 3), max: 3), 3)
        XCTAssertEqual(healthUploadCut(rows(1, 2, 3, 4), max: 3), 3)
        XCTAssertEqual(healthUploadCut(rows(1, 2, 2, 2), max: 3), 1)
        XCTAssertEqual(healthUploadCut(rows(1, 1, 1, 1), max: 3), 3, "one moment alone is more than an upload")
    }

    func testReadSlicesCoverTheWindowOnceAndCutOnWholeMinutes() {
        let since = Date(timeIntervalSince1970: 1_790_000_000.5)
        let until = since.addingTimeInterval(365 * 86_400)
        let slices = healthReadSlices(since: since, until: until)
        XCTAssertEqual(slices.first?.start, since)
        XCTAssertEqual(slices.last?.end, until)
        XCTAssertTrue((53...54).contains(slices.count))
        for (a, b) in zip(slices, slices.dropFirst()) {
            XCTAssertEqual(a.end, b.start)
            XCTAssertEqual(a.end.timeIntervalSince1970.truncatingRemainder(dividingBy: 60), 0)
        }
        XCTAssertTrue(healthReadSlices(since: since, until: since).isEmpty)
    }

    /// HealthKit does not say which types were refused, so a type without access still counts as read.
    func testOnlyARealFailureOfAHealthKitQueryCountsAsOne() throws {
        for code in [HKError.Code.errorNoData, .errorAuthorizationDenied, .errorAuthorizationNotDetermined,
                     .errorHealthDataUnavailable, .errorHealthDataRestricted] {
            XCTAssertEqual(try healthReadResult([Int]?.none, HKError(code)).get(), [])
        }
        XCTAssertEqual(try healthReadResult([1], nil).get(), [1])
        XCTAssertThrowsError(try healthReadResult([Int]?.none, HKError(.errorDatabaseInaccessible)).get())
        XCTAssertThrowsError(try healthReadResult([Int]?.none, URLError(.unknown)).get())
    }

    /// The background observer sent a finger-stick reading before any windowed sync ran. The server
    /// recognises it in the first sync only by the same time and writer.
    func testAFirstSyncSendsAnObservedGlucoseWithTheSameTimeAndWriter() async throws {
        let fingerstick = HcSample(metricType: "blood_glucose", value: 5.6, unit: "mmol/L",
                                   measuredAt: Date().addingTimeInterval(-86_400), originApp: "Apple Health")
        let observed = DossierMDRepository.buildHealthDrafts(samples: [fingerstick], memberId: "member-1", overwrite: true)
        RepoStubURLProtocol.respond(Self.server())
        health.samples = [fingerstick]
        _ = try await repo.syncHealth(session())

        let body = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/measurements/batch").first?.body)
        let sent = try JSONDecoder().decode(MeasurementBatch.self, from: body)
        XCTAssertEqual(sent.measurements.map(\.measured_at), observed.map(\.measured_at))
        XCTAssertEqual(sent.measurements.map(\.source_app), observed.map(\.source_app))
    }

    func testEverySyncKeepsEachWriter() async throws {
        var a = Self.reading
        a.originApp = "vendor.a"
        var b = Self.reading
        b.originApp = "vendor.b"
        health.samples = [a, b]
        for incremental in [true, false] {
            tokens.clearLastSync()
            if incremental { tokens.setLastSync("2026-09-01T00:00:00Z") }
            RepoStubURLProtocol.reset()
            RepoStubURLProtocol.respond(Self.server())

            let result = try await repo.syncHealth(session())

            let bodies = RepoStubURLProtocol.requests(pathSuffix: "/measurements/batch")
                .compactMap { seen -> MeasurementBatch? in
                    guard let data = seen.body else { return nil }
                    return try? JSONDecoder().decode(MeasurementBatch.self, from: data)
                }
            XCTAssertEqual(bodies.count, 1)
            XCTAssertEqual(bodies.first?.measurements.compactMap(\.source_app), ["vendor.a", "vendor.b"])
            XCTAssertEqual(overwriteFlags(), [incremental, incremental])
            XCTAssertEqual(result.incremental, incremental)
            XCTAssertNotNil(tokens.lastSync())
        }
    }

    func testGlucoseObserverKeepsWriterScopedCorrectionsOnTheLegacyBatch() async throws {
        let start = Date(timeIntervalSince1970: 1_700_000_037)
        let samples = [
            HcSample(metricType: "blood_glucose", value: 5.6, unit: "mmol/L", measuredAt: start,
                     originApp: "Dexcom", isCgm: true),
            HcSample(metricType: "blood_glucose", value: 5.7, unit: "mmol/L", measuredAt: start,
                     originApp: "Dexcom", isCgm: true),
            HcSample(metricType: "blood_glucose", value: 5.6, unit: "mmol/L", measuredAt: start,
                     originApp: "vendor.b", isCgm: true),
        ]
        let drafts = DossierMDRepository.buildHealthDrafts(samples: samples, memberId: "member-1", overwrite: true)
        RepoStubURLProtocol.respond(Self.server())

        _ = try await repo.ingestHealthKitReadings("family-1", "member-1", drafts)

        let batches = RepoStubURLProtocol.requests(pathSuffix: "/measurements/batch")
        XCTAssertEqual(batches.count, 1)
        XCTAssertFalse(batches[0].request.url?.query?.contains("report_skipped_cloud") == true)
        let body = try XCTUnwrap(batches[0].body)
        let batch = try JSONDecoder().decode(MeasurementBatch.self, from: body)
        XCTAssertEqual(batch.measurements.compactMap(\.source_app), ["Dexcom", "Dexcom", "vendor.b"])
        XCTAssertEqual(batch.measurements.map(\.source), ["health_app", "health_app", "health_app"])
        XCTAssertEqual(batch.measurements.map(\.value), [5.6, 5.7, 5.6])
        XCTAssertEqual(Set(batch.measurements.compactMap(\.measured_at)).count, 1)
        XCTAssertTrue(batch.measurements.allSatisfy(\.overwrite))
        XCTAssertNil(tokens.lastSync(), "the glucose observer must not move the windowed sync cursor")
    }

    // MARK: - cycle import

    /// The existing days could not be read: the import stops. Read as "nothing logged yet", every
    /// imported day replaced the user's own symptoms and notes, and cleared "Keep private".
    func testAFailedCycleReadAbortsTheImport() async throws {
        health.cycle = [HcCycleDay(date: "2026-09-20", flow: "light")]
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/cycle-logs") == true, request.httpMethod == "GET" {
                return .init(status: 503, contentType: "text/html", body: "<h1>Unavailable</h1>")
            }
            return .init(status: 201, contentType: "application/json", body: "{}")
        }

        do {
            _ = try await repo.importCycleFromHealthConnect(
                familyId: "family-1", memberId: "member-1",
                since: Date().addingTimeInterval(-30 * 86_400), until: Date()
            )
            XCTFail("a failed read of the existing days must abort the import")
        } catch {}
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count, 0,
                       "a day was overwritten without knowing what the user had logged on it")
    }

    // MARK: - re-import

    private static func json(_ status: Int, _ body: String) -> RepoStubURLProtocol.Reply {
        .init(status: status, contentType: "application/json", body: body)
    }

    private static let unavailable = RepoStubURLProtocol.Reply(
        status: 503, contentType: "text/html", body: "<h1>Unavailable</h1>"
    )

    private func batches() -> Int { RepoStubURLProtocol.requests(pathSuffix: "/measurements/batch").count }
    private func registrations() -> Int {
        RepoStubURLProtocol.requests(pathSuffix: "/health-sources", method: "POST").count
    }

    /// "Re-import" deletes nothing: every reading of the year goes up to replace the one already stored,
    /// with the family's keys, or the server could not find those that came from an archive.
    func testAReImportReplacesTheYearWithTheKeys() async throws {
        health.samples = [Self.reading]
        tokens.setLastSync("2026-09-01T00:00:00Z")
        RepoStubURLProtocol.respond(Self.server())

        let result = try await repo.resyncHealthFromScratch(session())

        XCTAssertFalse(result.incremental, "only the last days were read")
        XCTAssertEqual(overwriteFlags(), [true])
        XCTAssertEqual(sentBatches().map(\.marked), [false])
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "DELETE").count, 0)
        XCTAssertNotNil(tokens.lastSync())
    }

    /// A re-import that missed something says so and ends there: a later sync that finished it would
    /// undo a correction made since. The cursor stays, so no reading in between is lost.
    func testAReImportThatMissedSomethingIsNotFinishedByLaterSyncs() async throws {
        let cursor = "2026-09-01T00:00:00Z"
        health.samples = [Self.reading]
        health.sleep = [Self.night]
        for step in ["keys", "sleep", "upload"] {
            tokens.setLastSync(cursor)
            RepoStubURLProtocol.respond { request in
                if step == "keys", request.url?.path.hasSuffix("/measurements/batch") == true {
                    return Self.json(428, #"{"detail":{"code":"vault_locked","family_id":"family-1"}}"#)
                }
                return Self.server(batch: step == "upload" ? 502 : 200, sleepPost: step == "sleep" ? 503 : 201)(request)
            }
            do {
                let result = try await repo.resyncHealthFromScratch(session())
                XCTAssertNotEqual(step, "upload")
                XCTAssertFalse(result.complete, step)
                XCTAssertFalse(result.incremental, step)
            } catch { XCTAssertEqual(step, "upload") }
            XCTAssertEqual(tokens.lastSync(), cursor, step)

            RepoStubURLProtocol.respond(Self.server())
            let next = try await repo.syncHealth(session())
            XCTAssertTrue(next.incremental && next.complete, step)
        }
    }

    // MARK: - source lookup

    /// A cleared store (a re-login) adopts the source the server already has.
    func testAFirstSyncAdoptsTheSourceTheServerHas() async throws {
        health.samples = [Self.reading]
        tokens.clearHealthSourceId()
        let serve = Self.server()
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/health-sources") == true, request.httpMethod == "GET" {
                return Self.json(200, #"[{"id":"source-9","member_id":"member-1","kind":"apple_health","label":"iOS · HealthKit"}]"#)
            }
            return serve(request)
        }

        _ = try await repo.syncHealth(session())

        XCTAssertEqual(registrations(), 0, "a second source was registered beside the existing one")
        XCTAssertEqual(tokens.healthSourceId(), "source-9")
    }

    /// The source list could not be read: that is not "no source yet". Nothing is registered and
    /// nothing is sent.
    func testAFailedSourceLookupRegistersNothing() async throws {
        health.samples = [Self.reading]
        tokens.clearHealthSourceId()
        let serve = Self.server()
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/health-sources") == true, request.httpMethod == "GET" {
                return Self.unavailable
            }
            if request.url?.path.hasSuffix("/health-sources") == true {
                return Self.json(201, #"{"id":"source-2","member_id":"member-1","kind":"apple_health","label":"iOS · HealthKit"}"#)
            }
            return serve(request)
        }

        do {
            _ = try await repo.syncHealth(session())
            XCTFail("a failed source lookup must fail the sync")
        } catch {}

        XCTAssertEqual(registrations(), 0, "a failed lookup registered a duplicate source")
        XCTAssertEqual(batches(), 0)
        XCTAssertNil(tokens.healthSourceId())
    }

    // MARK: - a sign-out while the server is still answering

    /// Another person signs in on this phone.
    private func switchLogin() {
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access-2", refresh_token: "refresh-2", token_type: "bearer"))
    }

    /// The upload was answered after the sign-out: its cursor would make the next login's first sync
    /// read only the last few days, and never import their year of history.
    func testASyncThatOutlivesASignOutLeavesTheNextLoginNoCursor() async throws {
        health.samples = [Self.reading]
        let serve = Self.server()
        RepoStubURLProtocol.respond { [self] request in
            if request.url?.path.hasSuffix("/measurements/batch") == true { switchLogin() }
            return serve(request)
        }

        _ = try? await repo.syncHealth(session())

        XCTAssertEqual(batches(), 1)
        XCTAssertNil(tokens.lastSync())
    }

    /// Nor are the first person's nights sent on the next login's credentials.
    func testNoNightIsSentAfterASignOutDuringTheReadings() async throws {
        health.samples = [Self.reading]
        health.sleep = [Self.night]
        let serve = Self.server()
        RepoStubURLProtocol.respond { [self] request in
            if request.url?.path.hasSuffix("/measurements/batch") == true { switchLogin() }
            return serve(request)
        }

        _ = try? await repo.syncHealth(session())

        XCTAssertEqual(batches(), 1)
        XCTAssertEqual(sleepPosts(), 0)
    }

    /// Re-import: the upload was answered after the sign-out. The next login keeps its own cursor.
    func testAReimportThatOutlivesASignOutLeavesTheNextCursor() async throws {
        health.samples = [Self.reading]
        let kept = "2026-09-01T00:00:00Z"
        RepoStubURLProtocol.respond { [self] request in
            guard request.url?.path.hasSuffix("/measurements/batch") == true else { return Self.server()(request) }
            switchLogin()
            tokens.setLastSync(kept)
            return Self.server()(request)
        }

        do { _ = try await repo.resyncHealthFromScratch(session()); XCTFail("the login had ended") } catch {}

        XCTAssertEqual(batches(), 1)
        XCTAssertEqual(tokens.lastSync(), kept)
    }

    /// An app lock is not a sign-out: the upload it interrupted on screen still counts.
    func testASyncThatOutlivesAnAppLockKeepsItsCursor() async throws {
        health.samples = [Self.reading]
        let serve = Self.server()
        RepoStubURLProtocol.respond { [self] request in
            if request.url?.path.hasSuffix("/measurements/batch") == true { tokens.clearMemory() }
            return serve(request)
        }

        _ = try await repo.syncHealth(session())

        XCTAssertNotNil(tokens.lastSync())
    }

    /// The source lookup was answered after the sign-out: the id is not the next login's, and the
    /// readings are not sent on their credentials.
    func testAGlucoseUploadThatOutlivesASignOutSendsNothing() async throws {
        tokens.clearHealthSourceId()
        RepoStubURLProtocol.respond { [self] request in
            guard request.url?.path.hasSuffix("/health-sources") == true else { return Self.server()(request) }
            switchLogin()
            return Self.json(200, #"[{"id":"source-9","member_id":"member-1","kind":"apple_health","label":"iOS · HealthKit"}]"#)
        }
        let drafts = DossierMDRepository.buildHealthDrafts(samples: [Self.reading], memberId: "member-1", overwrite: true)

        _ = try? await repo.ingestHealthKitReadings("family-1", "member-1", drafts)

        XCTAssertEqual(batches(), 0)
        XCTAssertNil(tokens.healthSourceId())
    }

    /// New tokens for the person already signed in (a security setting changed) are not a sign-out.
    func testASyncThatOutlivesNewTokensForTheSameLoginKeepsItsCursor() async throws {
        health.samples = [Self.reading]
        let serve = Self.server()
        RepoStubURLProtocol.respond { [self] request in
            if request.url?.path.hasSuffix("/measurements/batch") == true {
                let store = tokens!
                let done = DispatchSemaphore(value: 0)
                Task.detached {
                    let owner = store.refreshOwner()!
                    let new = TokenPair(access_token: "access-2", refresh_token: "refresh-2", token_type: "bearer")
                    let saved = try! await store.saveRefreshed(owner, new)
                    XCTAssertTrue(saved)
                    done.signal()
                }
                done.wait()
            }
            return serve(request)
        }

        _ = try await repo.syncHealth(session())

        XCTAssertEqual(tokens.refreshToken(), "refresh-2")
        XCTAssertNotNil(tokens.lastSync())
    }

    /// The first person's cycle days are not sent on the next login's credentials.
    func testACycleImportThatOutlivesASignOutSendsNoMoreDays() async throws {
        health.cycle = [HcCycleDay(date: "2026-09-19", flow: "light"), HcCycleDay(date: "2026-09-20", flow: "medium")]
        RepoStubURLProtocol.respond { [self] request in
            if request.httpMethod == "GET" { return Self.json(200, "[]") }
            switchLogin()
            return Self.json(201, Self.cycleDay("2026-09-19"))
        }

        do { _ = try await importCycle(); XCTFail("the login had ended") } catch {}

        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count, 1)
    }

    // MARK: - cycle import outcome

    private static func cycleDay(_ date: String) -> String {
        #"{"id":"c-\#(date)","member_id":"member-1","logged_on":"\#(date)"}"#
    }

    private func importCycle() async throws -> CycleImportResult {
        try await repo.importCycleFromHealthConnect(
            familyId: "family-1", memberId: "member-1",
            since: Date().addingTimeInterval(-30 * 86_400), until: Date()
        )
    }

    /// Days were found but none could be saved: that is a failure, never "No cycle data found".
    func testACycleImportThatSavedNothingIsNotNoData() async throws {
        health.cycle = [HcCycleDay(date: "2026-09-19", flow: "light"), HcCycleDay(date: "2026-09-20", flow: "medium")]
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/cycle-logs") == true, request.httpMethod == "GET" {
                return Self.json(200, "[]")
            }
            return Self.unavailable
        }

        do {
            let result = try await importCycle()
            XCTFail("an import that saved none of the days it found must throw, not report \(result)")
        } catch {}
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/cycle-logs", method: "POST").count, 2)
    }

    /// One of two days saved: the result says so, so the screen can say "1 of 2".
    func testAPartialCycleImportReportsFoundAndImported() async throws {
        health.cycle = [HcCycleDay(date: "2026-09-19", flow: "light"), HcCycleDay(date: "2026-09-20", flow: "medium")]
        let posts = PostCounter()
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/cycle-logs") == true, request.httpMethod == "GET" {
                return Self.json(200, "[]")
            }
            // The stub answers under its own lock, so the count is serial.
            posts.count += 1
            return posts.count == 1 ? Self.json(201, Self.cycleDay("2026-09-19")) : Self.unavailable
        }

        let result = try await importCycle()

        XCTAssertEqual(result, CycleImportResult(found: 2, imported: 1))
    }

    /// Nothing in the health store is "no data", not a failure.
    func testACycleImportWithNoDaysFoundIsEmpty() async throws {
        health.cycle = []

        let result = try await importCycle()

        XCTAssertEqual(result, CycleImportResult(found: 0, imported: 0))
        XCTAssertTrue(RepoStubURLProtocol.requests.isEmpty)
    }
}

private final class PostCounter { var count = 0 }

/// The device health store, as the sync reads it.
private final class FakeHealthStore: HealthSyncing {
    var samples: [HcSample] = []
    var partSize = 10_000
    private(set) var partsRead = 0
    private(set) var overlapped = false
    private var reading = false
    /// Runs once, while the first read is under way.
    var duringRead: (() async -> Void)?
    var complete = true
    var sleepFailure: Error?
    var sleep: [HcSleepSession] = []
    var cycle: [HcCycleDay] = []

    func hasAllPermissions() async -> Bool { true }
    func hasCyclePermissions() async -> Bool { true }
    func readSamples(since: Date, until: Date, emit: ([HcSample]) async throws -> Void) async throws -> Bool {
        if reading { overlapped = true }
        reading = true
        defer { reading = false }
        if let work = duringRead {
            duringRead = nil
            await work()
        }
        for start in stride(from: 0, to: samples.count, by: partSize) {
            partsRead += 1
            try await emit(Array(samples[start..<min(start + partSize, samples.count)]))
        }
        return complete
    }
    func readSleepSessions(since: Date, until: Date) async throws -> [HcSleepSession] {
        if let sleepFailure { throw sleepFailure }
        return sleep
    }
    func readCycleDays(since: Date, until: Date) async throws -> [HcCycleDay] { cycle }
    let readingKinds: [String] = []
    let totalKinds: [String] = []
    func readAdded(_ kind: String, after anchor: Data?, since floor: Date, limit: Int) async throws -> HealthPage { HealthPage() }
    func readDayTotals(since: Date, until: Date) async throws -> [HcSample] { [] }
}
