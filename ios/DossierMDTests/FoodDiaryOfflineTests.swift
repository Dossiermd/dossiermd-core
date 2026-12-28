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

    private func assertRefused<T>(_ read: () async throws -> T, unreadable message: String = "", line: UInt = #line) async {
        do { _ = try await read(); XCTFail("answered from a copy that does not hold the day \(message)", line: line) }
        catch { XCTAssertTrue(message.isEmpty ? error is URLError : error is SavedCopyUnreadableError, "\(message) \(error)", line: line) }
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
            await assertRefused({ try await api.foodHistory("f", memberId: "m1", start: "2026-09-01", end: "2026-09-06") }, unreadable: unreadable)
            await assertRefused({ try await ids("2026-09-06", "2026-09-06") }, unreadable: unreadable)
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
            let screen = FoodProjection()
            _ = screen.adopt(read, awaitingIdentity: false)
            let pending = screen.waiting(writes)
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
        let read = FoodHistoryRead(rows: [], start: "2026-09-06", asOf: 1000)
        XCTAssertTrue(foodWaiting([meal], "f", "m1", day, read))
        XCTAssertFalse(foodWaiting([meal], "f", "m2", day, read))
        XCTAssertFalse(foodWaiting([meal], "f", "m1", "2026-09-07" ... "2026-09-08", read))
        var settled = meal
        settled.confirmedId = "f5"
        settled.acknowledgedAtEpochMs = 2000
        XCTAssertTrue(foodWaiting([settled], "f", "m1", day, read), "confirmed, but this read does not hold it yet")
        XCTAssertFalse(foodWaiting([settled], "f", "m1", day, FoodHistoryRead(rows: [food("f5")], start: "2026-09-06", asOf: 1000)))
        XCTAssertFalse(foodWaiting([settled], "f", "m1", day, FoodHistoryRead(rows: [], start: "2026-09-06", asOf: 3000)), "deleted since")
        settled = meal
        settled.retryBlockedReason = "clock"
        XCTAssertFalse(foodWaiting([settled], "f", "m1", day, read))
        settled = meal
        settled.failureStatus = 422
        XCTAssertFalse(foodWaiting([settled], "f", "m1", day, read))
    }

    private func savedFood() -> FoodSnapshot? { foodSnapshot(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)?.json ?? "") }

    private func foodJson(_ id: String, day: String = "2026-09-06") -> String {
        #"{"id":"\#(id)","member_id":"m1","logged_on":"\#(day)","meal":"lunch","name":"\#(id)","nutrients":{"calories":100}}"#
    }

    private func food(_ id: String) -> FoodEntryOut {
        try! JSONDecoder().decode(FoodEntryOut.self, from: Data(foodJson(id).utf8))
    }

    private func capture(_ key: String, _ confirmedId: String? = nil, _ acknowledgedAt: Int64? = nil) -> OfflineQueue.PendingWrite {
        var write = OfflineQueue.PendingWrite(idempotencyKey: key, kind: "food_entry", familyId: "f", pathSuffix: "food-entries",
            bodyJson: #"{"member_id":"m1","logged_on":"2026-09-06"}"#, capturedAtEpochMs: 1)
        write.confirmedId = confirmedId
        write.acknowledgedAtEpochMs = acknowledgedAt
        return write
    }

    /// TWIN: Android OfflineVaultDomainReadTest.anOlderAnswerNeverReplacesALaterSavedDiary.
    func testAnOlderAnswerNeverReplacesALaterSavedDiary() {
        func answer(_ sentAt: Int64) -> String { #"{"rows":[],"start":"2026-08-08","end":"2026-09-07","fetched_at":\#(sentAt)}"# }
        XCTAssertTrue(vault.write("u", "f", VaultDatasets.FOOD_ENTRIES, answer(999)))
        XCTAssertEqual(savedFood()?.rows.count, 3)
        vault.write("u", "f", VaultDatasets.FOOD_ENTRIES, answer(1001))
        XCTAssertEqual(savedFood()?.rows.count, 0)
        // The clock was moved back since: the stored time proves nothing.
        vault.write("u", "f", VaultDatasets.FOOD_ENTRIES, answer(Int64.max))
        vault.write("u", "f", VaultDatasets.FOOD_ENTRIES, answer(1002))
        XCTAssertEqual(savedFood()?.fetched_at, 1002)
    }

    func testAnOlderPageThatFailsIsNeverAWholeDiary() async throws {
        let page = "[\(foodJson("new"))]"
        RepoStubURLProtocol.respond { request in
            request.url?.query?.contains("cursor=") == true
                ? .init(status: 503, contentType: "text/html", body: "down")
                : .init(status: 200, contentType: "application/json", body: page, headers: [nextCursorHeader: "older"])
        }
        let api = client()
        do {
            _ = try await api.foodHistory("f", memberId: "m1", start: "2026-08-08", end: "2026-09-06")
            XCTFail("a prefix is not the diary")
        } catch {}
        let newest = try await api.foodHistory("f", memberId: "m1", start: "2026-08-08", end: "2026-09-06", partial: true)
        XCTAssertEqual(newest.rows.map(\.id), ["new"])
        XCTAssertNil(newest.savedAt)
    }

    func testAConfirmedDeleteOrBatchChangesTheSavedDiaryAtOnce() async throws {
        let batch = "[\(foodJson("f0")),\(foodJson("f7")),\(foodJson("later", day: "2026-09-08"))]"
        RepoStubURLProtocol.respond { request in
            request.httpMethod == "DELETE" ? .init(status: 204, contentType: nil, body: "")
                : .init(status: 201, contentType: "application/json", body: batch)
        }
        let syncedAt = vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)?.syncedAt
        try await Task.sleep(nanoseconds: 5_000_000)
        let queue = vault.queue("u")
        try await queue.enqueue(capture("deleted-row-1"))
        try await queue.acknowledge("deleted-row-1", "f1")
        let api = client()
        try await api.deleteFood("f", "f1")
        XCTAssertEqual(savedFood()?.rows.map(\.id), ["f0", "f2"])
        XCTAssertEqual(savedFood()?.fetched_at, 1000, "the read's own time stays: this was not a read")
        let receipts = await queue.projectionSnapshot()
        XCTAssertTrue(receipts.isEmpty, "its receipt would add it back")

        XCTAssertEqual(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)?.syncedAt, syncedAt, "nor was the copy synced")
        // A sweep sent before the delete lands after it: it still has the row, and food logged elsewhere.
        let deletedAt = try XCTUnwrap(savedFood()?.edits?.first?.at)
        vault.write("u", "f", VaultDatasets.FOOD_ENTRIES, #"""
            {"rows":[\#(foodJson("f1")),\#(foodJson("f0")),\#(foodJson("f2"))],"start":"2026-08-08","end":"2026-09-07","fetched_at":\#(deletedAt - 2)}
            """#)
        XCTAssertEqual(savedFood()?.rows.map(\.id), ["f0", "f2"])
        XCTAssertEqual(savedFood()?.fetched_at, deletedAt - 2)

        _ = try await api.logFoodBatch("f", idempotencyKey: "batch-key-1", bodyJson: #"{"member_id":"m1","logged_on":"2026-09-06","entries":[]}"#)
        XCTAssertEqual(savedFood()?.rows.map(\.id), ["f2", "f0", "f7"])
        // The screen's last live answer is newer than the copy but older than its edits: it keeps
        // food the copy never held, and takes the edits.
        OfflineState.shared.markOffline(nil)
        let screen = FoodProjection()
        _ = screen.adopt(FoodHistoryRead(rows: [food("f1"), food("elsewhere")], start: "2026-08-08", asOf: deletedAt - 1), awaitingIdentity: false)
        let copy = try await api.foodHistory("f", memberId: "m1", start: "2026-08-08", end: "2026-09-06")
        XCTAssertEqual(screen.adopt(copy, awaitingIdentity: false)?.rows.map(\.id), ["elsewhere", "f0", "f7"])
        OfflineState.shared.markOnline()
        // Another account's answer changes nothing here.
        vault.setActiveScope("other", "f")
        try await api.deleteFood("f", "f2")
        vault.setActiveScope("u", "f")
        XCTAssertEqual(savedFood()?.rows.map(\.id), ["f2", "f0", "f7"])

        // The first delete's answer was lost: DossierMD's own 404 means the row is gone.
        RepoStubURLProtocol.respond { _ in .init(status: 404, contentType: "application/json", body: #"{"detail":"entry not found"}"#) }
        do { try await api.deleteFood("f", "f7"); XCTFail("the 404 is still the caller's answer") } catch {}
        XCTAssertEqual(savedFood()?.rows.map(\.id), ["f2", "f0"])
    }

    func testTheDiaryOnScreenCountsEveryCaptureOnce() {
        func read(_ sentAt: Int64, _ ids: String...) -> FoodHistoryRead {
            FoodHistoryRead(rows: ids.map { food($0) }, start: "2026-08-08", asOf: sentAt)
        }
        let screen = FoodProjection()
        func shown(_ read: FoodHistoryRead?, awaiting: Bool = false, failed: Bool = false) -> [String]? {
            screen.adopt(read, awaitingIdentity: awaiting, failed: failed)?.rows.map(\.id)
        }
        func waiting(_ writes: OfflineQueue.PendingWrite...) -> [String] { screen.waiting(writes).map(\.idempotencyKey).sorted() }

        XCTAssertEqual(shown(read(1000, "f1")), ["f1"])
        // One capture is confirmed while another has no answer yet. The newer read holds the first, but
        // is not adopted, so the first must still be added.
        let confirmed = capture("confirmed", "f2", 1500)
        let unanswered = capture("unanswered")
        XCTAssertEqual(shown(read(2000, "f1", "f2"), awaiting: true), ["f1"])
        XCTAssertEqual(waiting(confirmed, unanswered), ["confirmed", "unanswered"])
        // Its receipt can leave the queue first; the food does not blink out.
        XCTAssertEqual(waiting(unanswered), ["confirmed", "unanswered"])
        XCTAssertEqual(shown(read(2000, "f1", "f2")), ["f1", "f2"])
        XCTAssertEqual(waiting(), [])
        // A saved copy read before that answer never replaces it.
        var saved = read(1000, "f1")
        saved.savedAt = 1100
        XCTAssertEqual(shown(saved), ["f1", "f2"])
        // A removed row stays away, whatever answers later, and so does its capture.
        screen.remove("f2")
        XCTAssertEqual(shown(read(2000, "f1", "f2")), ["f1"])
        XCTAssertEqual(waiting(confirmed), [])
        XCTAssertNil(shown(nil, failed: true))
        // The clock ran ahead when this answer was read: it never blocks a later one.
        _ = shown(read(Int64.max, "f1"))
        XCTAssertEqual(shown(read(3000, "f3")), ["f3"])
        // The screen keeps its own answer when a refresh ends at the saved copy. A copy read later wins.
        var later = read(3500, "f3", "f4")
        later.savedAt = 3600
        screen.offer(later)
        XCTAssertEqual(shown(read(3000, "f3")), ["f3", "f4"])
        XCTAssertEqual(shown(read(4000, "f5")), ["f5"])
        // Unless it reaches less far back than the days on screen.
        var shorter = read(4500, "f6")
        shorter.start = "2026-09-05"
        shorter.savedAt = 4600
        screen.offer(shorter)
        XCTAssertEqual(shown(read(4000, "f5")), ["f5"])
        // The screen's own window moves on at midnight.
        var nextDay = read(5000, "f7")
        nextDay.start = "2026-08-09"
        XCTAssertEqual(shown(nextDay), ["f7"])
    }

    func testAWindowTheSavedDiaryDoesNotReachIsAFailedRead() throws {
        let read = FoodHistoryRead(rows: [], start: "2026-08-08", asOf: 1)
        XCTAssertEqual(try read.requireFrom("2026-08-08").asOf, 1)
        XCTAssertThrowsError(try read.requireFrom("2026-08-07")) { XCTAssertTrue($0 is URLError) }
    }

    func testAnEarlierDaysCopyStillOffersTheFoodItHas() async throws {
        OfflineState.shared.markOffline(nil)
        let api = client()
        let recent = try await api.foodHistory("f", memberId: "m1", start: "2026-07-10", end: "2026-09-08", partial: true)
        XCTAssertEqual(recent.rows.map(\.id), ["f1", "f0"])
        await assertRefused { try await api.foodHistory("f", memberId: "m1", start: "2026-07-10", end: "2026-09-08") }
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
        let deadline = Date().addingTimeInterval(30)
        while foodSnapshot(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)?.json ?? "")?.rows.isEmpty != true, Date() < deadline {
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTAssertEqual(foodSnapshot(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)?.json ?? "")?.rows.count, 0)

        // A refresh that began before a sign-out writes nothing after it.
        let retired = VaultRefreshGuard()
        retired.cancel()
        vault.wipeAll()
        let wrote = await VaultSync.refreshDataset(api: repo.rawApi, vault: vault, uid: "u", fid: "f", dataset: VaultDatasets.FOOD_ENTRIES, epoch: retired)
        XCTAssertFalse(wrote)
        XCTAssertNil(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES))
    }
}
