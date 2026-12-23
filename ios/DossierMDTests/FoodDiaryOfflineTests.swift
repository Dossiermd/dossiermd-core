import CryptoKit
import XCTest
@testable import DossierMD

/// The food diary in the offline copy: which days it answers for, its totals with food still waiting
/// to be sent, and when it goes. TWIN: Android OfflineVaultDomainReadTest / VaultSyncDatasetsTest /
/// NutritionFoodLoggingTest.
@MainActor final class FoodDiaryOfflineTests: XCTestCase {
    private var tmp: URL!
    private var vault: OfflineVault!
    private let key = SymmetricKey(data: Data(repeating: 7, count: 32))
    private let diary = """
        {"rows":[
          {"id":"f1","member_id":"m1","logged_on":"2026-09-06","meal":"lunch","name":"Soup","nutrients":{"calories":410}},
          {"id":"f0","member_id":"m1","logged_on":"2026-08-10","meal":"lunch","name":"Rice","nutrients":{"calories":200}},
          {"id":"f2","member_id":"m2","logged_on":"2026-09-06","meal":"lunch","name":"Stew","nutrients":{"calories":500}}],
          "start":"2026-08-08","end":"2026-09-07","fetched_at":1000}
        """

    override func setUp() async throws {
        RepoStubURLProtocol.reset()
        tmp = FileManager.default.temporaryDirectory.appendingPathComponent("food-diary-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        vault = OfflineVault(baseDir: tmp) { [key] in key }
        vault.setActiveScope("u", "f")
        XCTAssertTrue(vault.write("u", "f", VaultDatasets.FOOD_ENTRIES, diary))
    }

    override func tearDown() async throws {
        OfflineState.shared.markOnline()
        RepoStubURLProtocol.reset()
        try? FileManager.default.removeItem(at: tmp)
    }

    private func client() -> OfflineFallbackApi {
        OfflineFallbackApi(tokens: TokenStore(), session: RepoStubURLProtocol.session(), vault: vault)
    }

    private func assertRefused<T>(_ read: () async throws -> T, _ message: String = "", line: UInt = #line) async {
        do { _ = try await read(); XCTFail("answered from a copy that does not hold the day \(message)", line: line) }
        catch { XCTAssertTrue(error is URLError, "\(error)", line: line) }
    }

    func testTheSavedFoodDiaryAnswersOnlyForTheDaysItHolds() async throws {
        OfflineState.shared.markOffline(nil)
        let api = client()
        func ids(_ start: String, _ end: String) async throws -> [String] {
            try await api.foodEntryHistory("f", memberId: "m1", start: start, end: end).completeOrThrow().map(\.id)
        }
        let whole = try await ids("2026-08-08", "2026-09-07")
        XCTAssertEqual(whole, ["f1", "f0"])
        let empty = try await ids("2026-09-07", "2026-09-07")
        XCTAssertEqual(empty, [], "a day inside the copy with no food IS empty")
        await assertRefused { try await ids("2026-08-07", "2026-09-07") }
        await assertRefused { try await ids("2026-09-08", "2026-09-08") }
        await assertRefused { try await api.foodEntryHistory("f", memberId: "m1") }

        // The diary itself: a viewed day inside the copy stays readable when the days before it are not.
        let read = try await api.foodHistory("f", memberId: "m1", start: "2026-07-30", end: "2026-08-12")
        XCTAssertEqual(read.rows.map(\.id), ["f0"])
        XCTAssertEqual(read.start, "2026-08-08")
        XCTAssertEqual(read.asOf, 1000)
        XCTAssertEqual(read.savedAt, vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)?.syncedAt)
        await assertRefused { try await api.foodHistory("f", memberId: "m1", start: "2026-08-26", end: "2026-09-08") }
        await assertRefused { try await api.foodHistory("f", memberId: "m1", start: "2026-07-20", end: "2026-08-02") }

        for unreadable in ["[]", "{}", "not json", #"{"rows":[]}"#, #"{"rows":[],"start":"2026-08-08","end":"2026-09-07"}"#] {
            XCTAssertTrue(vault.write("u", "f", VaultDatasets.FOOD_ENTRIES, unreadable))
            await assertRefused({ try await api.foodHistory("f", memberId: "m1", start: "2026-09-01", end: "2026-09-06") }, unreadable)
            await assertRefused({ try await ids("2026-09-06", "2026-09-06") }, unreadable)
        }
        XCTAssertTrue(RepoStubURLProtocol.requests.isEmpty)
    }

    func testALiveReadThatFailsIsAnsweredAsTheSavedCopy() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "text/html", body: "down") }
        let read = try await client().foodHistory("f", memberId: "m1", start: "2026-08-24", end: "2026-09-06")
        XCTAssertEqual(read.rows.map(\.id), ["f1"])
        XCTAssertEqual(read.asOf, 1000, "a saved answer must never carry the time of the failed read")
        XCTAssertNotNil(read.savedAt)
    }

    func testSigningOutOrChangingAccountLeavesNoFoodDiary() async throws {
        OfflineState.shared.markOffline(nil)
        let api = client()
        vault.setActiveScope("other", "f")
        await assertRefused { try await api.foodHistory("f", memberId: "m1", start: "2026-09-01", end: "2026-09-06") }
        vault.setActiveScope("u", "f")
        let mine = try await api.foodHistory("f", memberId: "m1", start: "2026-09-01", end: "2026-09-06")
        XCTAssertEqual(mine.rows.count, 1)
        vault.wipeAll()
        XCTAssertNil(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES))
        await assertRefused { try await api.foodHistory("f", memberId: "m1", start: "2026-09-01", end: "2026-09-06") }
        let files = FileManager.default.enumerator(atPath: tmp.path)?.allObjects as? [String] ?? []
        XCTAssertFalse(files.contains { $0.contains(VaultDatasets.FOOD_ENTRIES) })
    }

    func testTheSavedDiaryAndWaitingFoodMakeOneTotalAndNeverCountTwice() async throws {
        OfflineState.shared.markOffline(nil)
        let day = "2026-09-06"
        let read = try await client().foodHistory("f", memberId: "m1", start: "2026-08-24", end: day)
        func capture(_ key: String, _ calories: Int, sent: Int64? = nil) -> OfflineQueue.PendingWrite {
            var write = OfflineQueue.PendingWrite(idempotencyKey: key, kind: "food_entry", familyId: "f", pathSuffix: "food-entries",
                bodyJson: #"{"member_id":"m1","logged_on":"\#(day)","meal":"lunch","name":"Toast","quantity":1,"serving_unit":"slice","nutrients":{"calories":\#(calories)}}"#,
                capturedAtEpochMs: 500)
            write.lastObservedAtEpochMs = sent
            return write
        }
        func total(_ writes: [OfflineQueue.PendingWrite]) -> Double {
            let pending = PendingProjection<FoodEntryOut>().update(writes, Set(read.rows.map(\.id)), answered: answeredBy(read, writes))
            return projectFood(read.rows, pending, "f", "m1", day).reduce(0) { $0 + $1.nutrients.calories }
        }
        XCTAssertEqual(total([capture("waiting", 320)]), 730)
        // Confirmed, and its row is in the copy: once.
        var held = capture("held", 410)
        held.confirmedId = "f1"
        held.acknowledgedAtEpochMs = 2000
        XCTAssertEqual(total([held]), 410)
        // Confirmed after the copy was read: still added. Confirmed before it and missing: deleted since.
        var late = capture("late", 320)
        late.confirmedId = "f9"
        late.acknowledgedAtEpochMs = 2000
        XCTAssertEqual(total([late]), 730)
        late.acknowledgedAtEpochMs = 900
        XCTAssertEqual(total([late]), 410)

        // Only a capture that was sent before the copy was stored may already be a row in it.
        XCTAssertFalse(capture("never-sent", 1).mayBeIn(read))
        XCTAssertTrue(capture("sent", 1, sent: 600).mayBeIn(read))
        var older = read
        older.savedAt = 400
        XCTAssertFalse(capture("sent", 1, sent: 600).mayBeIn(older))
        XCTAssertTrue(capture("never-sent", 1).mayBeIn(FoodHistoryRead(rows: [], start: day, asOf: 1)))
    }

    func testAWaitingSavedMealIsNamedForItsOwnPersonAndDay() {
        let meal = OfflineQueue.PendingWrite(idempotencyKey: "meal", kind: "meal_preset_log", familyId: "f",
            pathSuffix: "meal-presets/p/log", bodyJson: #"{"member_id":"m1","logged_on":"2026-09-06"}"#, capturedAtEpochMs: 1)
        let day = "2026-09-06" ... "2026-09-06"
        XCTAssertTrue(foodWaiting([meal], "f", "m1", day))
        XCTAssertFalse(foodWaiting([meal], "f", "m2", day))
        XCTAssertFalse(foodWaiting([meal], "f", "m1", "2026-09-07" ... "2026-09-08"))
        var settled = meal
        settled.confirmedId = "f5"
        XCTAssertFalse(foodWaiting([settled], "f", "m1", day))
        settled = meal
        settled.failureStatus = 422
        XCTAssertFalse(foodWaiting([settled], "f", "m1", day))
    }

    func testTheSweepReadsThirtyDaysForTheWholeFamily() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: "[]") }
        let api = ApiService(tokens: TokenStore(), session: RepoStubURLProtocol.session())
        let day = try XCTUnwrap(LocalDate.parse("2026-10-08"))
        let snapshot = try await VaultSync.fetchFoodSnapshot(api, "f", day: day, now: 5)
        XCTAssertEqual([snapshot.start, snapshot.end], ["2026-09-08", "2026-10-08"])
        XCTAssertEqual(snapshot.fetched_at, 5)
        let query = URLComponents(url: try XCTUnwrap(RepoStubURLProtocol.requests.last?.request.url), resolvingAgainstBaseURL: false)?.queryItems ?? []
        XCTAssertEqual(query.first { $0.name == "start" }?.value, "2026-09-08")
        XCTAssertEqual(query.first { $0.name == "end" }?.value, "2026-10-08")
        XCTAssertNil(query.first { $0.name == "member_id" }?.value)
        // What the sweep stores is what the reader opens.
        let stored = String(decoding: try JSONEncoder().encode(snapshot), as: UTF8.self)
        XCTAssertEqual(foodSnapshot(stored)?.end, "2026-10-08")
    }

    func testAFoodWriteThatIsNotACaptureReadsTheDiaryAgain() async throws {
        OfflineState.shared.markOnline()
        RepoStubURLProtocol.respond { request in
            request.httpMethod == "DELETE" ? .init(status: 204, contentType: nil, body: "")
                : .init(status: 200, contentType: "application/json", body: "[]")
        }
        let tokens = TokenStore()
        let api = client()
        let repo = DossierMDRepository(api: api, rawApi: ApiService(tokens: tokens, session: RepoStubURLProtocol.session()),
                                       tokens: tokens, vault: vault, deleteVaultKey: {})
        try await repo.api.deleteFood("f", "f1")
        let deadline = Date().addingTimeInterval(5)
        while foodSnapshot(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)?.json ?? "")?.rows.isEmpty != true, Date() < deadline {
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTAssertEqual(foodSnapshot(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)?.json ?? "")?.rows.count, 0)

        // A refresh that began before a sign-out writes nothing after it.
        let retired = VaultRefreshGuard()
        retired.cancel()
        vault.wipeAll()
        let wrote = await VaultSync.refreshFood(api: repo.rawApi, vault: vault, uid: "u", fid: "f", epoch: retired)
        XCTAssertFalse(wrote)
        XCTAssertNil(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES))
    }
}
