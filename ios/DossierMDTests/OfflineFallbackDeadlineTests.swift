import CryptoKit
import XCTest
@testable import DossierMD

/// The vaulted read's two deadlines, and what a failed attempt is allowed to mean.
///
/// `OfflineFallbackApi.fallback` bounds its network attempt (``OfflinePolicy/vaultAttemptDeadline``,
/// the INNER bound) so a read that never answers is served from the encrypted snapshot and marks
/// the app offline. Before, nothing bounded it but URLSession's 10 s INACTIVITY timer, which a
/// network that associates but never routes (or trickles bytes) does not trip — so the screen sat
/// on a skeleton, the snapshot on disk went unread and nothing short-circuited the next read.
/// Every screen read has an OUTER bound too (``OfflinePolicy/readDeadline``, `UI/Loadable.swift`),
/// strictly longer, so the inner one wins and the snapshot answers.
///
/// Which failures fall back is ``OfflinePolicy/isUnreachable(_:)``'s answer: a proxy's 503 does,
/// a cancelled read (the user navigated away) does NOT.
///
/// Twin of `android/app/src/test/java/com/dossiermd/OfflineFallbackDeadlineTest.kt`.
final class OfflineFallbackDeadlineTests: XCTestCase {
    private var tmp: URL!
    private var vault: OfflineVault!
    private let key = SymmetricKey(data: Data((0 ..< 32).map { UInt8($0) }))

    // Nonisolated overrides that hop to the main actor, and `async` tests: a `@MainActor` override
    // of XCTest's nonisolated `setUp()` is rejected on swift-corelibs-xctest, which also cannot call
    // a synchronous `@MainActor` test. Both shapes are valid on Darwin XCTest.
    override func setUp() async throws {
        try await super.setUp()
        FallbackURLProtocol.configure(.stall)
        tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("offline-fallback-deadline-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        vault = OfflineVault(baseDir: tmp) { [key] in key }
        vault.setActiveScope("user-1", "family-1")
        // The flag is process-wide: a class that left it set would send every read below down the
        // known-offline short-circuit, and the network attempt these tests pin would never run.
        await MainActor.run { OfflineState.shared.markOnline() }
    }

    override func tearDown() async throws {
        await MainActor.run { OfflineState.shared.markOnline() }
        try? FileManager.default.removeItem(at: tmp)
        try await super.tearDown()
    }

    /// Every MemberDto body here carries `journal_visibility`: it is a REQUIRED key of the real DTO
    /// (a plain stored property, not a `CodableDefault`), so without it the snapshot never decodes,
    /// a live answer throws `keyNotFound`, and the fallback tests pass or fail for fixture reasons.
    private func seedMembers() {
        vault.write("user-1", "family-1", VaultDatasets.MEMBERS,
                    #"[{"id":"member-1","display_name":"Saved person","is_self":true,"journal_visibility":"private"}]"#)
    }

    private func makeApi(attemptDeadline: TimeInterval = OfflinePolicy.vaultAttemptDeadline) -> OfflineFallbackApi {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [FallbackURLProtocol.self]
        return OfflineFallbackApi(
            tokens: TokenStore(),
            session: URLSession(configuration: config),
            vault: vault,
            attemptDeadline: attemptDeadline
        )
    }

    // MARK: - The inner bound

    func testTheVaultAttemptIsStrictlyShorterThanTheScreenDeadline() {
        // Strictly less, not less-or-equal: the screen's timer starts first, so a tie loses.
        XCTAssertLessThan(OfflinePolicy.vaultAttemptDeadline, OfflinePolicy.readDeadline)
    }

    /// The "associates but never routes" network: the request is accepted and never answered.
    @MainActor func testAStalledReadServesTheSnapshotWithinTheAttemptDeadline() async throws {
        seedMembers()
        FallbackURLProtocol.configure(.stall)
        let api = makeApi(attemptDeadline: 0.5)

        let started = Date()
        // The test's own backstop (30 s), so a regression fails instead of hanging the run.
        let members = try await OfflinePolicy.withDeadline(30) { try await api.members("family-1") }
        let elapsed = Date().timeIntervalSince(started)

        // Before the fix this was nil: the read waited on URLSession, which a silent peer never ends.
        XCTAssertEqual(["member-1"], members?.map(\.id))
        XCTAssertLessThan(elapsed, 10, "the stalled read took \(elapsed)s — past the attempt deadline")
        XCTAssertTrue(OfflineState.shared.offline, "a stalled read must latch offline mode")
        XCTAssertEqual(1, FallbackURLProtocol.requestCount)
    }

    /// With no snapshot to answer from, the attempt deadline is the failure the screen is handed —
    /// and it must read as a transport failure ("could not reach DossierMD"), not an HTTP error.
    @MainActor func testAStalledReadWithNoSnapshotStillReadsAsCouldNotReachDossierMD() async throws {
        FallbackURLProtocol.configure(.stall)
        let api = makeApi(attemptDeadline: 0.5)

        do {
            _ = try await OfflinePolicy.withDeadline(30) { try await api.members("family-1") }
            XCTFail("expected the stalled read to fail at the attempt deadline")
        } catch {
            XCTAssertTrue(OfflinePolicy.isTransportFailure(error), "got \(error)")
            XCTAssertEqual(.timedOut, (error as? URLError)?.code)
        }
        XCTAssertFalse(OfflineState.shared.offline, "nothing was served offline, so nothing is claimed")
    }

    /// A slow transport failure the session itself reports is still an ordinary fallback — the
    /// cancellation check below must not swallow it.
    @MainActor func testATimedOutVaultedReadStillFallsBack() async throws {
        seedMembers()
        FallbackURLProtocol.configure(.fail(.timedOut))

        let members = try await makeApi().members("family-1")

        XCTAssertEqual(["member-1"], members.map(\.id))
        XCTAssertTrue(OfflineState.shared.offline)
    }

    // TWIN: Android OfflineVaultDomainReadTest.aConnectionLostBetweenPagesOfRecordsServesTheWholeCopy.
    @MainActor func testAConnectionLostBetweenPagesOfRecordsServesTheWholeCopy() async throws {
        defer { RepoStubURLProtocol.reset() }
        vault.write("user-1", "family-1", VaultDatasets.RECORDS, #"{"complete":true,"rows":[{"id":"saved","member_id":"m1","record_type":"allergy","title":"Peanuts"}]}"#)
        RepoStubURLProtocol.respond { request in
            let query = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems ?? []
            guard query.first(where: { $0.name == "offset" })?.value ?? "0" == "0" else { return .init(status: 502, contentType: "text/html", body: "") }
            let rows = (0..<ALL_RECORDS_PAGE).map { #"{"id":"r\#($0)","member_id":"m1","record_type":"note","title":"Note"}"# }
            return .init(status: 200, contentType: "application/json", body: "[\(rows.joined(separator: ","))]")
        }
        let api = OfflineFallbackApi(tokens: TokenStore(), session: RepoStubURLProtocol.session(), vault: vault)
        let records = try await api.allRecords("family-1", memberId: "m1")
        XCTAssertEqual(records.map(\.id), ["saved"])
        XCTAssertTrue(OfflineState.shared.offline)
    }

    // MARK: - An answer is automatic evidence, not an authoritative return online

    /// On a slow link one heavy read runs out its attempt and flips the app offline while a lighter
    /// read that started earlier is still in flight; that read answering a moment later used to
    /// clear the flag (`markOnline`), and the recovery sweep re-ran the heavy read, which stalled
    /// again — a flap, indefinitely. A background answer now goes through `markReachable`, which
    /// may not end an episode younger than the exit dwell.
    @MainActor func testALateAnswerCannotEndAFreshOfflineEpisode() async throws {
        FallbackURLProtocol.configure(
            .answer(status: 200, body: #"[{"id":"member-2","display_name":"Live person","is_self":true,"journal_visibility":"private"}]"#,
                    contentType: "application/json", after: 0.3)
        )
        let api = makeApi()

        let read = Task { try await api.members("family-1") }
        try await Task.sleep(nanoseconds: 100_000_000)
        OfflineState.shared.markOffline(nil) // another read has just failed
        let members = try await read.value

        XCTAssertEqual(["member-2"], members.map(\.id), "the answer itself is still returned")
        XCTAssertTrue(OfflineState.shared.offline, "a late answer ended an offline episode inside its dwell")
    }

    // MARK: - Which failures fall back

    /// A proxy's 503 while the server restarts is "we could not reach DossierMD": the snapshot
    /// answers exactly as for a dropped connection. It used to surface as an ApiError, because the
    /// gate was `catch let e as URLError`.
    @MainActor func testA503ServesTheSnapshot() async throws {
        seedMembers()
        FallbackURLProtocol.configure(
            .answer(status: 503, body: "<html>Service Unavailable</html>", contentType: "text/html", after: 0)
        )

        let members = try await makeApi().members("family-1")

        XCTAssertEqual(["member-1"], members.map(\.id))
        XCTAssertTrue(OfflineState.shared.offline)
    }

    /// Anything DossierMD said itself still surfaces: a validation error masked by stale data
    /// would hide a real problem behind a plausible screen.
    @MainActor func testAnApiValidationErrorIsNotMaskedByTheSnapshot() async throws {
        seedMembers()
        FallbackURLProtocol.configure(
            .answer(status: 422, body: #"{"detail":"Bad member"}"#, contentType: "application/json", after: 0)
        )

        do {
            _ = try await makeApi().members("family-1")
            XCTFail("expected the 422 to surface")
        } catch let error as ApiError {
            XCTAssertEqual(422, error.status)
        }
        XCTAssertFalse(OfflineState.shared.offline)
    }

    // MARK: - Leaving the screen is not "offline"

    /// URLSession reports a cancelled task as `URLError(.cancelled)`, and SwiftUI cancels a
    /// screen's read the moment the user navigates away. That used to serve the vault and mark the
    /// whole app offline — which started the recovery loop and, on its answer, a recovery sweep of
    /// every mounted read.
    @MainActor func testACancelledReadDoesNotMarkTheAppOffline() async throws {
        seedMembers()
        FallbackURLProtocol.configure(
            .answer(status: 200, body: #"[{"id":"member-2","display_name":"Live person","is_self":true,"journal_visibility":"private"}]"#,
                    contentType: "application/json", after: 1)
        )
        let api = makeApi()
        let version = OfflineState.shared.recoveryVersion

        let read = Task { try await api.members("family-1") }
        try await Task.sleep(nanoseconds: 100_000_000)
        read.cancel()
        let outcome = await read.result

        switch outcome {
        case .success(let members):
            XCTFail("a cancelled read must not be answered, got \(members.map(\.id))")
        case .failure(let error):
            XCTAssertTrue(error is CancellationError, "got \(error)")
        }
        XCTAssertFalse(OfflineState.shared.offline, "navigating away marked the app offline")
        XCTAssertEqual(version, OfflineState.shared.recoveryVersion)
    }

    // MARK: - The outer bound (UI/Loadable.swift)

    /// A screen's read that never answers settles as a failure at the read deadline — even when the
    /// work ignores cancellation — so the screen shows its error and retry instead of a skeleton.
    @MainActor func testLoadTaskFailsAtTheReadDeadline() async {
        let started = Date()

        let settled = await LoadState<Int>.bounded(within: 0.3) {
            // Ignores cancellation: only a deadline that abandons the work can end the wait.
            await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
                DispatchQueue.global().asyncAfter(deadline: .now() + 30) { continuation.resume() }
            }
            return 1
        }

        XCTAssertLessThan(Date().timeIntervalSince(started), 15)
        XCTAssertEqual(LoadState<Int>.timedOutMessage, settled?.error)
    }

    @MainActor func testAnAnsweredLoadSettlesAndAnErrorKeepsItsDetail() async {
        let loaded = await LoadState<Int>.bounded(within: 5) { 7 }
        XCTAssertEqual(7, loaded?.value)

        let failed = await LoadState<Int>.bounded(within: 5) {
            throw ApiError.http(status: 422, body: #"{"detail":"Bad value"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        }
        XCTAssertEqual("Bad value", failed?.error)
    }

    /// Leaving the screen is not a failure to report: the view keeps whatever it had.
    @MainActor func testACancelledLoadLeavesTheStateAlone() async throws {
        let load = Task { @MainActor in
            await LoadState<Int>.bounded(within: 5) {
                try await Task.sleep(nanoseconds: 2_000_000_000)
                return 1
            }
        }
        try await Task.sleep(nanoseconds: 100_000_000)
        load.cancel()

        let settled = await load.value
        XCTAssertNil(settled, "a cancelled load must not settle the screen's state")
    }
}

/// A server that stalls, answers (late), or whose transport gives up — one behaviour per test.
final class FallbackURLProtocol: URLProtocol {
    enum Behaviour {
        /// Accepts the request and never answers — a network that associates but never routes.
        case stall
        case answer(status: Int, body: String, contentType: String, after: TimeInterval)
        case fail(URLError.Code)
    }

    private static let lock = NSLock()
    private static var behaviour = Behaviour.stall
    private static var started = 0
    private var stopped = false

    static func configure(_ next: Behaviour) {
        lock.lock()
        defer { lock.unlock() }
        behaviour = next
        started = 0
    }

    static var requestCount: Int {
        lock.lock()
        defer { lock.unlock() }
        return started
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.lock.lock()
        Self.started += 1
        let behaviour = Self.behaviour
        Self.lock.unlock()
        switch behaviour {
        case .stall:
            return
        case .fail(let code):
            client?.urlProtocol(self, didFailWithError: URLError(code))
        case let .answer(status, body, contentType, delay):
            onClientThread(after: delay) { [weak self] in
                self?.deliver(status: status, body: body, contentType: contentType)
            }
        }
    }

    /// Runs `work` after `delay` on the thread that called `startLoading`, in its run loop's default
    /// (and current) mode — what Darwin's URLProtocol client expects, and what Apple's
    /// CustomHTTPProtocol sample does. A callback from a background queue can race `stopLoading`
    /// or go missing, which would fail the late-answer and cancelled-read tests for no reason of
    /// the code under test.
    private func onClientThread(after delay: TimeInterval, _ work: @escaping @Sendable () -> Void) {
        #if canImport(FoundationNetworking)
        // swift-corelibs-foundation starts a protocol on a dispatch queue with no run loop to
        // schedule on, and accepts client callbacks from any thread.
        DispatchQueue.global().asyncAfter(deadline: .now() + delay, execute: work)
        #else
        let runLoop = RunLoop.current
        let timer = Timer(timeInterval: delay, repeats: false) { _ in work() }
        runLoop.add(timer, forMode: .default)
        if let mode = runLoop.currentMode, mode != .default { runLoop.add(timer, forMode: mode) }
        #endif
    }

    private func deliver(status: Int, body: String, contentType: String) {
        Self.lock.lock()
        let cancelled = stopped
        Self.lock.unlock()
        guard !cancelled, let url = request.url,
              let response = HTTPURLResponse(
                  url: url, statusCode: status, httpVersion: "HTTP/1.1",
                  headerFields: ["Content-Type": contentType]
              ) else { return }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {
        Self.lock.lock()
        stopped = true
        Self.lock.unlock()
    }
}
