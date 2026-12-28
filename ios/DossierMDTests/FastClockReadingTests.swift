import CryptoKit
import SwiftUI
import XCTest
@testable import DossierMD

/// A reading taken now on a phone whose clock runs fast is saved with its time put right; a time the
/// person typed is never changed. Twin of Android `FastClockReadingTest`, `AddMeasurementFutureTimeTest`
/// and the birth date case of `CreateFormMemoryTest`.
final class FastClockReadingTests: XCTestCase {
    /// 2026-10-16T12:00:00Z. The phone runs one hour ahead of DossierMD.
    private let real: Int64 = 1_792_152_000_000
    private var clock = MutableRetryClock()
    private var directory: URL!
    private let key = SymmetricKey(data: Data(repeating: 9, count: 32))
    private var tokens: TokenStore!
    private var repo: DossierMDRepository!
    /// What DossierMD's clock says; nil answers 503, as in an outage.
    private var server = Server()

    private final class Server: @unchecked Sendable {
        private let lock = NSLock()
        private var _now: Int64? = nil
        var now: Int64? {
            get { lock.lock(); defer { lock.unlock() }; return _now }
            set { lock.lock(); _now = newValue; lock.unlock() }
        }
        var failAfterRefusal = false
        var onRefusal: () -> Void = {}
        var refusal = #"{"detail":[{"loc":["body","measured_at"],"msg":"Value error, measured_at cannot be in the future"}]}"#
        var refusalType = "application/json"

        func answer(_ request: URLRequest) -> RepoStubURLProtocol.Reply {
            guard request.httpMethod == "POST", request.url?.path.hasSuffix("/measurements") == true, let now,
                  let body = try? JSONDecoder().decode(MeasurementCreate.self, from: RepoStubURLProtocol.bodyData(request) ?? Data()),
                  let measured = captureInstant(body.measured_at) else {
                return .init(status: 503, contentType: "application/json", body: #"{"detail":"Unavailable"}"#)
            }
            let format = DateFormatter()
            format.locale = Locale(identifier: "en_US_POSIX"); format.timeZone = TimeZone(identifier: "GMT")
            format.dateFormat = "EEE, dd MMM yyyy HH:mm:ss 'GMT'"
            let headers = ["Date": format.string(from: Date(timeIntervalSince1970: Double(now) / 1000))]
            if Int64(measured.timeIntervalSince1970 * 1000) > now + 300_000 {
                if failAfterRefusal { self.now = nil }
                onRefusal()
                return .init(status: 422, contentType: refusalType, body: refusal, headers: headers)
            }
            return .init(status: 201, contentType: "application/json", body: #"{"id":"row-1"}"#, headers: headers)
        }
    }

    override func setUpWithError() throws {
        clock = MutableRetryClock()
        clock.wall = real + 3_600_000
        directory = FileManager.default.temporaryDirectory.appendingPathComponent("fast-clock-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        RepoStubURLProtocol.reset()
        server = Server(); server.now = real
        RepoStubURLProtocol.respond { [server] in server.answer($0) }
        tokens = TokenStore()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        repo = repository()
    }

    override func tearDownWithError() throws {
        tokens.clear()
        RepoStubURLProtocol.reset()
        try? FileManager.default.removeItem(at: directory)
    }

    /// A new one over the same folder is the app after a restart.
    private func repository() -> DossierMDRepository {
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let vault = OfflineVault(baseDir: directory, key: { [key] in key }, retryClock: clock.clock)
        vault.setActiveScope("user-1", "family-1")
        return DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
    }

    private func body(_ measuredMs: Int64) -> MeasurementCreate {
        MeasurementCreate(member_id: "mem-1", metric_type: "weight", value: 71.2, unit: "kg", measured_at: isoInstantW(measuredMs))
    }

    /// A reading waiting in the queue, taken `formOpenMs` before it was captured.
    private func waiting(formOpenMs: Int64 = 0) throws -> OfflineQueue.PendingWrite {
        OfflineQueue.PendingWrite(idempotencyKey: "waiting-reading", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: try captureBodyJson(body(clock.wall - formOpenMs)),
            capturedAtEpochMs: clock.wall, takenNow: true)
    }

    private func pass(_ ms: Int64) { clock.wall += ms; clock.mono += ms; server.now = server.now.map { $0 + ms } }

    private var sent: [RepoStubURLProtocol.Seen] { RepoStubURLProtocol.requests(pathSuffix: "/measurements", method: "POST") }
    private func sentTimes() throws -> [Int64] {
        try sent.map { seen in
            let body = try JSONDecoder().decode(MeasurementCreate.self, from: XCTUnwrap(seen.body))
            return Int64(try XCTUnwrap(captureInstant(body.measured_at)).timeIntervalSince1970 * 1000)
        }
    }

    private func stored() async throws -> OfflineQueue.PendingWrite {
        let rows = await repo.offlineQueue()!.projectionSnapshot()
        return try XCTUnwrap(rows.first)
    }

    private func save(takenNow: Bool) async throws {
        await MainActor.run { OfflineState.shared.markOnline() }
        _ = try await repo.logMeasurement("family-1", body(clock.wall), confirmOffline: false, takenNow: takenNow)
        for _ in 0..<1500 {
            if try await !stored().willReplay { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("The reading got no answer")
    }

    func testAReadingTakenNowIsSentOnceMoreWithItsTimePutRight() async throws {
        try await save(takenNow: true)

        XCTAssertEqual(try sentTimes(), [real + 3_600_000, real])
        XCTAssertEqual(Set(sent.map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }).count, 1)
        let row = try await stored()
        XCTAssertEqual(row.confirmedId, "row-1")
    }

    // --- a log that belongs to a day (water, a self-rated scale) ---

    /// `zone`: the account's. The phone says 13:00Z, DossierMD 12:00Z.
    private func saveDayLog(_ zone: String) async throws {
        await MainActor.run { OfflineState.shared.markOnline() }
        _ = try await repo.logMeasurement("family-1", body(clock.wall), confirmOffline: false, dayLogZone: XCTUnwrap(TimeZone(identifier: zone)))
        for _ in 0..<1500 {
            if try await !stored().willReplay { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("The log got no answer")
    }

    func testADayLogIsSentOnceMoreAtDossierMDsTime() async throws {
        try await saveDayLog("Europe/London")

        XCTAssertEqual(try sentTimes(), [real + 3_600_000, real])
        XCTAssertEqual(Set(sent.map { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }).count, 1)
        let row = try await stored()
        XCTAssertEqual(row.confirmedId, "row-1")
    }

    func testADayThatHasNotBegunYetIsRefused() async throws {
        try await saveDayLog("Asia/Magadan") // 23:00 on the 16th by DossierMD, 00:00 on the 17th by the phone

        XCTAssertEqual(sent.count, 1)
        let row = try await stored()
        XCTAssertEqual(row.failureStatus, 422)
    }

    func testADayLogKeepsItsCorrectedTimeThroughALostAnswerAndARestart() async throws {
        server.failAfterRefusal = true
        var log = try waiting()
        log.takenNow = false
        log.dayStartMs = real - 13 * 3_600_000 // 2026-10-15T23:00:00Z, midnight in London
        try await repo.offlineQueue()!.enqueue(log)
        repo = repository()
        await ReplayWorker.drain(repo)

        server.now = real
        pass(30 * 60_000)
        repo = repository()
        await ReplayWorker.drain(repo)

        XCTAssertEqual(Set(try sentTimes().dropFirst()), [real])
        let row = try await stored()
        XCTAssertEqual(row.confirmedId, "row-1")
    }

    func testATypedTimeIsNeverChanged() async throws {
        try await save(takenNow: false)

        XCTAssertEqual(try sentTimes(), [real + 3_600_000])
        let row = try await stored()
        XCTAssertEqual(row.failureStatus, 422)
        XCTAssertNil(row.timePutRight)
        XCTAssertEqual(serverDetail(row.failureBody ?? ""), "This time is in the future. Check the date and time set on this device.")
    }

    func testAReadingThatWaitedKeepsTheTimeItWasTakenNotTheTimeItWasSent() async throws {
        try await repo.offlineQueue()!.enqueue(waiting(formOpenMs: 60_000))
        pass(20 * 60_000)

        await ReplayWorker.drain(repo)

        XCTAssertEqual(try sentTimes().last, real - 60_000)
        XCTAssertEqual(sent.count, 2)
        let row = try await stored()
        XCTAssertEqual(row.confirmedId, "row-1")
    }

    func testAClockPutRightWhileTheReadingWaitedDoesNotMoveIt() async throws {
        try await repo.offlineQueue()!.enqueue(waiting())
        pass(20 * 60_000)
        clock.wall -= 3_600_000

        await ReplayWorker.drain(repo)

        XCTAssertEqual(try sentTimes().last, real)
    }

    func testAReadingWhoseAgeIsNotKnownIsNotGuessed() async throws {
        try await repo.offlineQueue()!.enqueue(waiting())
        // The clock was put right while the app was closed: nothing counted the time in between.
        clock.wall -= 3_600_000; clock.mono = 5
        repo = repository()

        await ReplayWorker.drain(repo)

        XCTAssertEqual(sent.count, 1)
        let row = try await stored()
        XCTAssertEqual(row.failureStatus, 422)
    }

    func testAClockMovedAheadWhileTheReadingWaitedDoesNotMoveIt() async throws {
        try await repo.offlineQueue()!.enqueue(waiting())
        pass(10 * 60_000)
        clock.wall += 3_600_000

        await ReplayWorker.drain(repo)

        XCTAssertEqual(try sentTimes().last, real)
    }

    func testAReadingThatWaitedThroughAnAppRestartKeepsTheTimeItWasTaken() async throws {
        try await repo.offlineQueue()!.enqueue(waiting())
        pass(20 * 60_000)
        repo = repository()

        await ReplayWorker.drain(repo)

        XCTAssertEqual(try sentTimes().last, real)
        let row = try await stored()
        XCTAssertEqual(row.confirmedId, "row-1")
    }

    func testAClockPartlySetBackWhileTheAppWasClosedIsNotGuessed() async throws {
        try await repo.offlineQueue()!.enqueue(waiting())
        // Later than the capture, so the wall clock alone looks right, but 30 minutes are missing.
        pass(40 * 60_000)
        clock.wall -= 30 * 60_000; clock.mono = 5
        repo = repository()

        await ReplayWorker.drain(repo)

        XCTAssertEqual(sent.count, 1)
        let row = try await stored()
        XCTAssertEqual(row.failureStatus, 422)
    }

    func testAnAnswerReadLongAfterItWasSentIsNotGuessed() async throws {
        server.onRefusal = { [clock] in clock.wall += 20 * 60_000; clock.mono += 20 * 60_000 }
        try await repo.offlineQueue()!.enqueue(waiting())

        await ReplayWorker.drain(repo)

        XCTAssertEqual(sent.count, 1)
        let row = try await stored()
        XCTAssertEqual(row.failureStatus, 422)
    }

    func testAClockSetBackBeforeTheReadingWasCapturedIsNotGuessed() async throws {
        try await repo.offlineQueue()!.enqueue(waiting(formOpenMs: -1_800_000))

        await ReplayWorker.drain(repo)

        XCTAssertEqual(sent.count, 1)
        let row = try await stored()
        XCTAssertEqual(row.failureStatus, 422)
    }

    func testEveryLaterSendCarriesTheSameCorrectedTime() async throws {
        server.failAfterRefusal = true
        try await repo.offlineQueue()!.enqueue(waiting())
        await ReplayWorker.drain(repo)
        let corrected = try await stored()
        XCTAssertNotNil(corrected.timePutRight)

        server.now = real
        pass(30 * 60_000)
        repo = repository()
        await ReplayWorker.drain(repo)

        XCTAssertGreaterThanOrEqual(sent.count, 3)
        XCTAssertEqual(Set(try sentTimes().dropFirst()), [real])
        let row = try await stored()
        XCTAssertEqual(row.confirmedId, "row-1")
    }

    func testOnlyDossierMDsOwnRefusalOfTheTimePutsItRight() async throws {
        server.refusal = #"{"detail":[{"loc":["body","value"],"msg":"too high"}]}"#
        try await repo.offlineQueue()!.enqueue(waiting())
        await ReplayWorker.drain(repo)
        XCTAssertEqual(sent.count, 1)
        let row = try await stored()
        XCTAssertNil(row.timePutRight)
    }

    func testAPageFromSomethingInBetweenPutsNothingRight() async throws {
        server.refusalType = "text/html"
        try await repo.offlineQueue()!.enqueue(waiting())
        await ReplayWorker.drain(repo)
        XCTAssertEqual(sent.count, 1)
        let row = try await stored()
        XCTAssertNil(row.timePutRight)
        XCTAssertTrue(row.willReplay)
    }

    // --- the single reading form ---

    @MainActor private func saveIsOff<Content: View>(_ host: DecimalFormHost<Content>) -> Bool {
        host.accessibleObjects.contains { $0.accessibilityLabel == "Save" && $0.accessibilityTraits.contains(.notEnabled) }
    }

    @MainActor private func says<Content: View>(_ host: DecimalFormHost<Content>, _ text: String) -> Bool {
        host.accessibleObjects.contains { $0.accessibilityLabel == text }
    }

    @MainActor private func form(takenAt: Int64) async throws -> DecimalFormHost<some View> {
        let host = DecimalFormHost(AddMeasurementDialog(memberId: "mem-1", onDismiss: {}, onSave: { _ in }, defaultMetric: "weight",
            repo: repo, familyId: "family-1", initialCapturedAt: Date(timeIntervalSince1970: Double(takenAt) / 1000),
            userId: "user-1", onCreated: {}))
        try await host.waitFor { host.fields.contains { $0.placeholder == "Tap to enter" } }
        try await host.paste("72.5", into: XCTUnwrap(host.fields.first { $0.placeholder == "Tap to enter" }))
        return host
    }

    @MainActor func testAFutureTimeIsRefusedBesideTheTimeUntilItArrives() async throws {
        let host = try await form(takenAt: clock.wall + 7_200_000)
        defer { host.close() }
        try await host.waitFor { self.says(host, MEASUREMENT_FUTURE_TIME) }
        XCTAssertTrue(saveIsOff(host))
        try await host.reveal(MEASUREMENT_FUTURE_TIME)
        add(host.picture("reading-in-the-future"))

        clock.wall += 7_200_000
        try await host.waitFor { !self.says(host, MEASUREMENT_FUTURE_TIME) && !self.saveIsOff(host) }
        XCTAssertTrue(sent.isEmpty)
    }

    @MainActor func testAPastTimeIsAccepted() async throws {
        let host = try await form(takenAt: clock.wall - 3_600_000)
        defer { host.close() }
        try await host.waitFor { !self.saveIsOff(host) }
        XCTAssertFalse(says(host, MEASUREMENT_FUTURE_TIME))

        // Nobody picked the time, so it may be put right.
        let takenNow = try await savedAsTakenNow(host)
        XCTAssertTrue(takenNow)
    }

    @MainActor func testAClockChangedWhileTheFormWasOpenPutsNothingRight() async throws {
        let host = try await form(takenAt: clock.wall - 3_600_000)
        defer { host.close() }
        try await host.waitFor { !self.saveIsOff(host) }
        clock.wall -= 1_800_000
        let takenNow = try await savedAsTakenNow(host)
        XCTAssertFalse(takenNow)
    }

    @MainActor private func savedAsTakenNow<Content: View>(_ host: DecimalFormHost<Content>) async throws -> Bool {
        try await host.activate("Save")
        let queue = repo.offlineQueue()!
        for _ in 0..<1500 {
            if await !queue.projectionSnapshot().isEmpty { break }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        return try await stored().takenNow
    }

    @MainActor func testAnEditThatLeavesTheStoredTimeAloneCanStillBeSaved() async throws {
        // A device whose clock runs slightly fast can store a time just ahead of this phone's.
        let stored = MeasurementOut(id: "w-1", member_id: "mem-1", metric_type: "weight", unit: "kg",
            measured_at: isoInstantW(clock.wall + 90_000), value: 82)
        var saved: MeasurementCreate?
        let host = DecimalFormHost(AddMeasurementDialog(memberId: "mem-1", onDismiss: {}, onSave: { saved = $0 },
            editing: stored, repo: repo, familyId: "family-1"))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.text == "82" } }
        XCTAssertFalse(says(host, MEASUREMENT_FUTURE_TIME))
        try await host.activate("Save")
        try await host.waitFor { saved != nil }
        XCTAssertEqual(saved?.measured_at, stored.measured_at)
    }

    // --- the date of birth ---

    @MainActor private final class Birth: ObservableObject {
        @Published var date = "1975-04-12"
        @Published var year = "1975"
        @Published var unknown = false
    }
    private struct BirthFixture: View {
        @ObservedObject var birth: Birth
        var body: some View {
            BirthDateField(birthDate: birth.date, birthYear: birth.year, onChange: { birth.date = $0; birth.year = $1 },
                allowUnknown: true, unknown: birth.unknown, onUnknownChange: { birth.unknown = $0 })
        }
    }

    @MainActor func testTheExactBirthDateComesBackOnlyWhileItsYearStands() async throws {
        let birth = Birth(), host = DecimalFormHost(BirthFixture(birth: birth))
        defer { host.close() }
        func pick(_ choice: String, _ date: String, _ year: String) async throws {
            try await host.activate(choice)
            try await host.waitFor { birth.date == date && birth.year == year }
        }
        try await pick("Year only", "", "1975"); try await pick("Exact date", "1975-04-12", "1975")
        try await pick("Year only", "", "1975"); try await pick("Unknown", "", "")
        try await pick("Exact date", "1975-04-12", "1975")
        try await pick("Year only", "", "1975")
        birth.year = "1980"
        try await pick("Exact date", "", "1980")
    }
}
