import HealthKit
import XCTest
@testable import DossierMD

/// What a health sync sends besides the last days: the rest of the first year, and what an app wrote late.
/// Each type keeps its place in the health store once everything before it is sent, so a sync that is cut
/// short goes on from there, and a late record goes up alone.
final class HealthCatchUpTests: XCTestCase {
    private var tokens: TokenStore!
    private var health: WrittenHealthStore!
    private var repo: DossierMDRepository!

    override func setUp() {
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        tokens.setHealthSourceId("source-1")
        // Synced before, unless a test clears it.
        tokens.setLastSync(ISO8601DateFormatter().string(from: Date().addingTimeInterval(-3_600)))
        health = WrittenHealthStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, health: health)
        respond()
    }

    override func tearDown() {
        VaultUnlockPrompt.shared.clear()
        tokens?.clear()
        RepoStubURLProtocol.reset()
    }

    // MARK: - fixtures

    private func session(family: String = "family-1") -> Session {
        let me = try! JSONDecoder().decode(Me.self, from: Data(#"""
        {"id":"user-1","email":"ada@example.com","display_name":"Ada","units":[
          {"id":"family-1","name":"Family","is_personal":true,"role":"owner"},
          {"id":"family-2","name":"Other","is_personal":false,"role":"owner"}]}
        """#.utf8))
        return Session(me: me, activeFamilyId: family, selfMemberId: "member-1", flagResolution: .resolved)
    }

    private static func json(_ status: Int, _ body: String) -> RepoStubURLProtocol.Reply {
        .init(status: status, contentType: "application/json", body: body)
    }

    /// The server takes everything, but answers the batches as [batch] says.
    private func respond(batch: @escaping (MeasurementBatch) -> RepoStubURLProtocol.Reply? = { _ in nil }) {
        RepoStubURLProtocol.respond { request in
            let path = request.url?.path ?? ""
            if path.hasSuffix("/measurements/batch") {
                let sent = RepoStubURLProtocol.bodyData(request)
                    .flatMap { try? JSONDecoder().decode(MeasurementBatch.self, from: $0) }
                return sent.flatMap(batch) ?? Self.json(201, #"{"measurements":[],"skipped_cloud":0}"#)
            }
            if path.hasSuffix("/sleep-entries"), request.httpMethod == "GET" { return Self.json(200, "[]") }
            if path.hasSuffix("/sleep-entries") {
                return Self.json(201, #"{"id":"s-1","member_id":"member-1","night_of":"2026-09-22","source":"health_app"}"#)
            }
            return Self.json(404, #"{"detail":"not stubbed"}"#)
        }
    }

    private func sent() throws -> [MeasurementBatch] {
        try RepoStubURLProtocol.requests(pathSuffix: "/measurements/batch").map {
            try JSONDecoder().decode(MeasurementBatch.self, from: XCTUnwrap($0.body))
        }
    }

    private static func day(_ ago: Int) -> Date {
        Calendar.current.date(byAdding: .day, value: -ago, to: Calendar.current.startOfDay(for: Date()))!.addingTimeInterval(12 * 3_600)
    }

    private func weights(_ values: ClosedRange<Int>, daysAgo: Int = 90) -> HealthPage {
        HealthPage(samples: values.map {
            HcSample(metricType: "weight", value: Double($0), unit: "kg", measuredAt: Self.day(daysAgo).addingTimeInterval(Double($0)))
        })
    }

    private func total(_ daysAgo: Int) -> HcSample {
        HcSample(metricType: "steps", value: 900, unit: "steps", measuredAt: Self.day(daysAgo), totalDay: isoDate(Self.day(daysAgo), in: .current))
    }

    // MARK: - progress

    /// The upload of the second page failed: the first is not sent again.
    func testAnImportThatIsCutShortGoesOnWhereItStopped() async throws {
        health.pages["weight"] = [weights(1...2000), weights(2001...4000), weights(4001...4001)]
        respond { $0.measurements.first?.value == 2001 ? Self.json(502, "{}") : nil }

        let first = try await repo.syncHealth(session())

        XCTAssertTrue(first.moreToSend)
        XCTAssertTrue(first.complete, "the last days are sent")
        XCTAssertEqual(tokens.healthCatchUp()?.anchors["weight"], Data("1".utf8))

        RepoStubURLProtocol.reset()
        respond()
        let second = try await repo.syncHealth(session())

        XCTAssertFalse(second.moreToSend)
        XCTAssertEqual(try sent().map { $0.measurements.first?.value }, [2001, 4001])
        XCTAssertEqual(Set(try sent().map(\.keep_stored)), [true])
        XCTAssertEqual(Set(try sent().flatMap(\.measurements).map(\.overwrite)), [false], "a late row must not undo a correction")

        RepoStubURLProtocol.reset()
        respond()
        _ = try await repo.syncHealth(session())
        XCTAssertTrue(try sent().isEmpty, "nothing new was written")
    }

    func testCancellingKeepsWhatWasSent() async throws {
        health.pages["weight"] = [weights(1...2000), weights(2001...4000)]
        let session = self.session()
        var sync: Task<HealthSyncResult, Error>?
        health.onRead = { kind, page in if kind == "weight", page == 1 { sync?.cancel() } }
        sync = Task { try await repo.syncHealth(session) }

        let ended = await sync!.result

        XCTAssertThrowsError(try ended.get())
        XCTAssertEqual(tokens.healthCatchUp()?.anchors["weight"], Data("1".utf8))
    }

    /// The first sync finds nothing in the last days, only older readings: it is a first sync no more.
    func testAFirstSyncOfOldReadingsOnlySettles() async throws {
        tokens.clearLastSync()
        _ = try await repo.syncHealth(session())
        XCTAssertNil(tokens.lastSync(), "the health store is empty")

        health.pages["weight"] = [weights(1...1)]
        let result = try await repo.syncHealth(session())

        XCTAssertFalse(result.moreToSend)
        XCTAssertEqual(try sent().count, 1)
        XCTAssertNotNil(tokens.lastSync())
    }

    /// A type the person did not share gives nothing. Allowed later, its whole year is new.
    func testATypeAllowedLaterGetsItsHistory() async throws {
        _ = try await repo.syncHealth(session())
        XCTAssertEqual(tokens.healthCatchUp()?.anchors, [:])

        health.pages["weight"] = [weights(1...3)]
        _ = try await repo.syncHealth(session())

        XCTAssertEqual(try sent().flatMap(\.measurements).count, 3)
    }

    func testOnlyTheAppGoesOnAndOnlyInTheSameUnit() async throws {
        _ = try await repo.syncHealth(session())
        health.pages["weight"] = [weights(1...3)]

        _ = try await ApiService.$backgroundWrite.withValue(true) { try await repo.syncHealth(session()) }
        let elsewhere = try await repo.syncHealth(session(family: "family-2"))

        XCTAssertFalse(elsewhere.moreToSend)
        XCTAssertTrue(try sent().isEmpty)
        XCTAssertEqual(tokens.healthCatchUp()?.familyId, "family-1")

        respond { _ in Self.json(502, "{}") }
        _ = try await repo.syncHealth(session())
        let cutShort = try await repo.syncHealth(session(family: "family-2"))
        XCTAssertTrue(cutShort.moreToSend, "the first unit still waits for the rest")
        tokens.clear()
        XCTAssertNil(tokens.healthCatchUp(), "the next person starts anew")
    }

    func testWithoutTheKeysNothingIsCrossedOff() async throws {
        health.pages["steps"] = [HealthPage(days: [isoDate(Self.day(40), in: .current)])]
        health.pages["weight"] = [weights(1...3)]
        health.totals = [total(40)]
        respond { _ in Self.json(428, #"{"detail":{"code":"vault_locked","family_id":"family-1"}}"#) }

        let held = try await repo.syncHealth(session())

        XCTAssertEqual(held.heldForKeys, 4)
        XCTAssertTrue(held.moreToSend)
        XCTAssertNil(tokens.healthCatchUp()?.anchors["weight"])

        RepoStubURLProtocol.reset()
        respond()
        _ = try await repo.syncHealth(session())
        XCTAssertEqual(try sent().flatMap(\.measurements).count, 4)
    }

    /// The phone locked while the older data was read: the last days still count as synced.
    func testAFailedReadKeepsThePlace() async throws {
        health.pages["weight"] = [weights(1...3)]
        health.failure = HKError(.errorDatabaseInaccessible)

        let result = try await repo.syncHealth(session())

        XCTAssertTrue(result.complete && result.moreToSend)
        XCTAssertNotNil(result.failure)
        XCTAssertTrue(try sent().isEmpty)
        XCTAssertNil(tokens.healthCatchUp()?.anchors["weight"])
    }

    /// The server fails on one type only. The others are sent, and that one keeps its place for the next sync.
    func testOneFailingTypeDoesNotHoldBackTheOthers() async throws {
        health.pages["steps"] = [HealthPage(days: [isoDate(Self.day(40), in: .current)])]
        health.totals = [total(40)]
        health.pages["weight"] = [weights(1...3)]
        for failing in ["steps", "weight"] {
            tokens.setHealthCatchUp(HealthCatchUp(familyId: "family-1", floor: Self.day(300)))
            RepoStubURLProtocol.reset()
            respond { $0.measurements.contains { $0.metric_type == failing } ? Self.json(500, "{}") : nil }

            let result = try await repo.syncHealth(session())

            XCTAssertTrue(result.moreToSend, failing)
            XCTAssertEqual(try sent().count, 3, failing)
            let state = try XCTUnwrap(tokens.healthCatchUp())
            XCTAssertEqual(state.days.isEmpty, failing != "steps")
            XCTAssertEqual(state.anchors["weight"] == nil, failing == "weight")
        }
    }

    func testADayIsFoundWhateverCalendarThePhoneUses() {
        let noon = Self.day(40)
        XCTAssertEqual(healthDayStart(isoDate(noon, in: .current)), Calendar.current.startOfDay(for: noon))
        XCTAssertNil(healthDayStart("soon"))
    }

    func testAReImportLeavesThePlaces() async throws {
        health.pages["weight"] = [weights(1...3)]
        _ = try await repo.resyncHealthFromScratch(session())
        XCTAssertNil(tokens.healthCatchUp())
    }

    // MARK: - days and nights

    /// A late step sample sends that day's total, whole and in place of the old one, and no other day's.
    func testALateSampleSendsTheTotalOfItsDay() async throws {
        health.pages["steps"] = [HealthPage(days: [isoDate(Self.day(40), in: .current), isoDate(Self.day(42), in: .current)])]
        health.totals = [total(42), total(41), total(40)]

        _ = try await repo.syncHealth(session())

        let rows = try sent().flatMap(\.measurements)
        XCTAssertEqual(rows.map(\.total_day), [isoDate(Self.day(42), in: .current), isoDate(Self.day(40), in: .current)])
        XCTAssertEqual(rows.map(\.overwrite), [true, true])
        XCTAssertEqual(tokens.healthCatchUp()?.days, [])
    }

    /// The totals could not be read or sent: their days stay named, although the samples were read.
    func testDaysStayNamedUntilTheirTotalsAreSent() async throws {
        health.pages["steps"] = [HealthPage(days: [isoDate(Self.day(40), in: .current)])]
        health.totals = [total(40)]
        respond { _ in Self.json(502, "{}") }

        _ = try await repo.syncHealth(session())

        XCTAssertEqual(tokens.healthCatchUp()?.days, [isoDate(Self.day(40), in: .current)])
        RepoStubURLProtocol.reset()
        respond()
        _ = try await repo.syncHealth(session())
        XCTAssertEqual(try sent().flatMap(\.measurements).count, 1)
    }

    func testALateNightIsSentOnceAndANightOfTheLastDaysNotTwice() async throws {
        func night(_ ago: Int) -> HcSleepSession {
            HcSleepSession(start: Self.day(ago).addingTimeInterval(-12 * 3_600), end: Self.day(ago).addingTimeInterval(-5 * 3_600), stages: [])
        }
        health.sleep = [night(1), night(40), night(41)]
        health.pages[HEALTH_SLEEP_KIND] = [HealthPage(days: [isoDate(Self.day(1), in: .current), isoDate(Self.day(40), in: .current)])]

        let result = try await repo.syncHealth(session())

        let posts = try RepoStubURLProtocol.requests(pathSuffix: "/sleep-entries", method: "POST").map {
            try JSONDecoder().decode(SleepEntryCreate.self, from: XCTUnwrap($0.body)).night_of
        }
        XCTAssertEqual(posts, [isoDate(Self.day(1), in: .current), isoDate(Self.day(40), in: .current)])
        XCTAssertEqual(result.sleepImported, 2)
        XCTAssertEqual(tokens.healthCatchUp()?.nights, [])
    }

    // MARK: - what the result says

    /// The window has counted the readings of the last days: they go up again, but are no news.
    func testReadingsOfTheLastDaysAreNotCountedTwice() async throws {
        health.pages["weight"] = [HealthPage(samples: weights(1...3).samples + weights(4...5, daysAgo: 1).samples)]
        respond { batch in
            Self.json(201, #"{"measurements":[],"skipped_cloud":0,"skipped_stored":\#(batch.measurements.count)}"#)
        }
        let result = try await repo.syncHealth(session())
        XCTAssertEqual(try sent().map(\.measurements.count), [3, 2])
        XCTAssertEqual(result.skippedStored, 3)
    }

    /// A refused reading would be refused again: it is named, and nothing waits for it.
    func testARefusedReadingIsNamedAndNotSentAgain() async throws {
        health.pages["weight"] = [weights(1...3)]
        respond { _ in
            Self.json(201, #"{"measurements":[],"rejected":[{"index":1,"detail":{"code":"out_of_bounds","min":0.2,"max":500}}]}"#)
        }

        let result = try await repo.syncHealth(session())

        XCTAssertEqual(result.refused.map(\.reason), ["must be between 0.2 and 500"])
        XCTAssertEqual(result.refused.map(\.day), [try sent()[0].measurements[1].measured_at])
        XCTAssertFalse(result.moreToSend)
        XCTAssertEqual(tokens.healthCatchUp()?.anchors["weight"], Data("1".utf8))
    }

    func testTheDaysASampleCountsFor() {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Europe/Zurich")!
        func at(_ iso: String) -> Date { ISO8601DateFormatter().date(from: iso)! }
        XCTAssertEqual(healthSampleDays(at("2026-10-24T20:00:00Z"), at("2026-10-24T22:00:00Z"), calendar: calendar), ["2026-10-24"],
                       "it ended at local midnight")
        XCTAssertEqual(healthSampleDays(at("2026-10-24T20:00:00Z"), at("2026-10-26T08:00:00Z"), calendar: calendar),
                       ["2026-10-24", "2026-10-25", "2026-10-26"])
        XCTAssertEqual(healthSampleDays(at("2026-10-24T22:00:00Z"), at("2026-10-24T22:00:00Z"), calendar: calendar), ["2026-10-25"])
    }
}

/// A health store that knows only in which order things were written. A place is the number of pages read.
private final class WrittenHealthStore: HealthSyncing {
    var pages: [String: [HealthPage]] = [:]
    var totals: [HcSample] = []
    var sleep: [HcSleepSession] = []
    var failure: Error?
    var onRead: ((String, Int) -> Void)?

    let readingKinds = ["weight"]
    let totalKinds = ["steps"]
    func hasAllPermissions() async -> Bool { true }
    func hasCyclePermissions() async -> Bool { true }
    func readSamples(since: Date, until: Date, emit: ([HcSample]) async throws -> Void) async throws -> Bool { true }
    func readSleepSessions(since: Date, until: Date) async throws -> [HcSleepSession] {
        sleep.filter { $0.start >= since && $0.start < until }
    }
    func readCycleDays(since: Date, until: Date) async throws -> [HcCycleDay] { [] }
    func readAdded(_ kind: String, after anchor: Data?, since floor: Date, limit: Int) async throws -> HealthPage {
        if let failure { throw failure }
        let next = anchor.flatMap { Int(String(decoding: $0, as: UTF8.self)) } ?? 0
        onRead?(kind, next)
        guard let written = pages[kind], next < written.count else { return HealthPage() }
        var page = written[next]
        page.anchor = Data("\(next + 1)".utf8)
        return page
    }
    func readDayTotals(since: Date, until: Date) async throws -> [HcSample] { totals }
}
