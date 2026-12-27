import CryptoKit
import XCTest
@testable import DossierMD

/// The whole-vault sweep's lifecycle in the repository. Twin of Android `RecoveryPublicationTest`'s sweep cases.
///
/// - The throttle is stamped when a sweep COMPLETES and wrote something — stamped up front, a sweep
///   cancelled two datasets in (or one where every fetch failed) suppressed the sweep that would
///   have finished, for five minutes.
/// - A sign-out resets the throttle and retires the sign-in's publication guard, which also cancels
///   the sweep in flight: a response landing afterwards writes nothing and mints no key.
/// - `refreshVaultSoon` arms the offline scope ahead of the throttle, so signing back in (or
///   switching family) inside five minutes still has an offline queue for that account.
final class VaultSweepLifecycleTests: XCTestCase {
    private var directory: URL!
    private var tokens: TokenStore!
    private var keys: KeyAsks!
    private var vault: OfflineVault!
    private var repo: DossierMDRepository!
    private var urlSession: URLSession!

    override func setUp() async throws {
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let keys = KeyAsks()
        self.keys = keys
        vault = OfflineVault(baseDir: directory) { keys.key() }
        vault.setActiveScope("user-1", "family-1")
        urlSession = RepoStubURLProtocol.session()
        let api = ApiService(tokens: tokens, session: urlSession)
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
    }

    override func tearDown() async throws {
        // End a sweep the test left running, or its requests are counted in the next test.
        repo?.wipeOfflineVault()
        for task in await urlSession?.allTasks ?? [] { task.cancel() }
        tokens?.clear()
        RepoStubURLProtocol.reset()
        await MainActor.run { OfflineState.shared.markOnline() }
        if let directory { try? FileManager.default.removeItem(at: directory) }
    }

    // MARK: - fixtures

    private static let meJson =
        #"{"id":"user-1","email":"ada@example.com","display_name":"Ada","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"},{"id":"family-2","name":"Other","is_personal":false,"role":"member"}]}"#

    private func session(_ familyId: String = "family-1") throws -> Session {
        let me = try JSONDecoder().decode(Me.self, from: Data(Self.meJson.utf8))
        return Session(me: me, activeFamilyId: familyId, selfMemberId: nil, flagResolution: .resolved)
    }

    /// What each of the sweep's eleven reads answers: the account, the flags, an empty list.
    private static func sweepReply(_ request: URLRequest, status: Int = 200, delay: TimeInterval = 0) -> RepoStubURLProtocol.Reply {
        let path = request.url?.path ?? ""
        let body = path.hasSuffix("/me") ? meJson : path.hasSuffix("/feature-flags") ? "{}" : "[]"
        return .init(status: status, contentType: "application/json", body: body, delay: delay)
    }

    private func meRequests() -> Int { RepoStubURLProtocol.requests(pathSuffix: "/me").count }

    private func snapshotFiles() -> [String] {
        let walker = FileManager.default.enumerator(at: directory, includingPropertiesForKeys: nil)
        return (walker?.allObjects as? [URL] ?? []).map(\.lastPathComponent).filter { $0.hasSuffix(".bin") }
    }

    private func waitUntil(
        _ what: String, timeout: TimeInterval = 30, _ condition: () -> Bool
    ) async throws {
        let end = Date().addingTimeInterval(timeout)
        while !condition(), Date() < end { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertTrue(condition(), what)
    }

    /// Whether `refreshVaultSoon` starts a sweep now, i.e. whether the throttle is open.
    private func sweepStarts(_ session: Session, within seconds: TimeInterval = 10) async throws -> Bool {
        let before = meRequests()
        repo.refreshVaultSoon(session)
        let end = Date().addingTimeInterval(seconds)
        while meRequests() == before, Date() < end { try await Task.sleep(nanoseconds: 20_000_000) }
        return meRequests() > before
    }


    // TWIN: Android RecoveryPublicationTest.styleSavePreservesInFlightDatasetAndSweep.
    func testStyleSavePreservesInFlightDatasetAndSweep() async throws {
        for suffix in ["/me", "/measurements"] {
            let account = try session()
            let gate = RecoveryResponseGate()
            defer { gate.release() }
            RepoStubURLProtocol.respond { request in
                var reply = Self.sweepReply(request)
                if request.url?.path.hasSuffix(suffix) == true { reply.gate = gate }
                return reply
            }
            repo.refreshVaultSoon(account)
            try await waitUntil("delayed read never started") { gate.isPending }
            XCTAssertNil(vault.read("user-1", "family-1", VaultDatasets.MEASUREMENTS))
            let styled = try JSONDecoder().decode(Me.self, from: Data((String(Self.meJson.dropLast()) + #", "date_style":"mdy"}"#).utf8))
            repo.persistDisplayPrefs(styled, generation: tokens.displayGeneration())
            XCTAssertTrue(gate.isPending)
            XCTAssertNil(vault.read("user-1", "family-1", VaultDatasets.MEASUREMENTS))
            gate.release()
            try await waitUntil("measurement publication was interrupted") {
                self.vault.read("user-1", "family-1", VaultDatasets.MEASUREMENTS) != nil
            }
            XCTAssertEqual(vault.read("user-1", "family-1", VaultDatasets.MEASUREMENTS)?.json, "[]")
            let stored = try XCTUnwrap(vault.read("user-1", "family-1", VaultDatasets.ME))
            XCTAssertEqual(try JSONDecoder().decode(Me.self, from: Data(stored.json.utf8)).date_style, "mdy")
            repo.wipeOfflineVault(); vault.setActiveScope("user-1", "family-1")
        }
    }

    // MARK: - the throttle

    /// Control: a sweep that ran to the end and wrote the snapshot does hold the next one off.
    func testACompletedSweepThrottlesTheNextOne() async throws {
        let account = try session()
        RepoStubURLProtocol.respond { Self.sweepReply($0) }
        await repo.refreshVaultNow(account)
        XCTAssertFalse(snapshotFiles().isEmpty)

        let started = try await sweepStarts(account, within: 0.5)
        XCTAssertFalse(started, "a sweep that just completed must throttle the next one")
    }

    /// A sweep cancelled part-way (the recovery loop's, stopped by background, lock or a flip back
    /// offline) is not a refresh: the throttled sweep that would finish the job must still run.
    func testACancelledSweepDoesNotStampTheThrottle() async throws {
        let account = try session()
        RepoStubURLProtocol.respond { Self.sweepReply($0, delay: 0.3) }
        let repo = self.repo!
        let cancelled = Task { await repo.refreshVaultNow(account) }
        try await waitUntil("the sweep never started") { RepoStubURLProtocol.requests.count >= 2 }
        cancelled.cancel()
        await cancelled.value

        RepoStubURLProtocol.respond { Self.sweepReply($0) }
        let started = try await sweepStarts(account)
        XCTAssertTrue(started, "a cancelled sweep stamped the throttle and suppressed the next one")
    }

    /// A sweep in which every read failed refreshed nothing, and must not count as having done so.
    func testASweepThatWroteNothingDoesNotStampTheThrottle() async throws {
        let account = try session()
        RepoStubURLProtocol.respond { Self.sweepReply($0, status: 503) }
        await repo.refreshVaultNow(account)
        XCTAssertTrue(snapshotFiles().isEmpty)

        RepoStubURLProtocol.respond { Self.sweepReply($0) }
        let started = try await sweepStarts(account)
        XCTAssertTrue(started, "a sweep that wrote nothing stamped the throttle")
    }

    // MARK: - sign-out and sign-in

    /// Sign out and back in inside five minutes: the throttle is reset by the wipe and the scope is
    /// armed ahead of it, so the offline queue exists again. It used to stay nil until the throttle
    /// ran out, and every offline save in between was refused.
    func testSigningBackInWithinTheThrottleStillArmsTheOfflineQueue() async throws {
        let account = try session()
        RepoStubURLProtocol.respond { Self.sweepReply($0) }
        await repo.refreshVaultNow(account)
        repo.wipeOfflineVault()
        XCTAssertNil(repo.offlineQueue(), "a sign-out leaves no queue")

        repo.refreshVaultSoon(account)

        try await waitUntil("no offline queue after signing back in within the throttle") { self.repo.offlineQueue() != nil }
    }

    /// A sign-out resets the throttle: the next sign-in inside five minutes refreshes the snapshot
    /// instead of inheriting the stamp of a sweep that filled a vault which no longer exists.
    func testASignOutResetsTheThrottle() async throws {
        let account = try session()
        RepoStubURLProtocol.respond { Self.sweepReply($0) }
        await repo.refreshVaultNow(account)
        repo.wipeOfflineVault()

        let started = try await sweepStarts(account)

        XCTAssertTrue(started, "the sign-in after a sign-out inherited the previous sign-in's throttle")
    }

    /// The scope is armed on EVERY call, ahead of the throttle — a family switch inside five minutes
    /// moves the offline scope (and so where a workout may be captured) even though no sweep runs.
    func testAFamilySwitchWithinTheThrottleMovesTheOfflineScope() async throws {
        let first = try session("family-1"), second = try session("family-2")
        RepoStubURLProtocol.respond { Self.sweepReply($0) }
        await repo.refreshVaultNow(first)
        let sweeps = meRequests()

        repo.refreshVaultSoon(second)

        try await waitUntil("the offline scope stayed on the previous family") { self.repo.offlineScope()?.family == "family-2" }
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertEqual(meRequests(), sweeps, "the throttle must still hold the sweep itself")
    }

    /// A response that lands after the sign-out re-creates nothing and mints no key for the account
    /// that signed out (or behind the duress decoy, which must hold no snapshot at all).
    func testADelayedDefaultSweepResponseCannotRecreateAWipedVault() async throws {
        let account = try session()
        RepoStubURLProtocol.respond { Self.sweepReply($0, delay: $0.url?.path.hasSuffix("/me") == true ? 0.5 : 0) }
        repo.refreshVaultSoon(account)
        try await waitUntil("the sweep never asked for /me") { self.meRequests() == 1 }

        repo.wipeOfflineVault()
        let asksAtWipe = keys.asks
        try await Task.sleep(nanoseconds: 1_500_000_000)

        XCTAssertEqual(snapshotFiles(), [], "the wiped snapshot came back")
        XCTAssertNil(vault.activeScope())
        XCTAssertEqual(keys.asks, asksAtWipe, "a vault key was asked for — and in the app minted — after the wipe")
    }

    /// The sign-out cancels the sweep in flight rather than letting it fetch the rest of a signed-out
    /// account's datasets into a vault that no longer exists.
    func testAWipeStopsTheSweepInFlight() async throws {
        let account = try session()
        RepoStubURLProtocol.respond { Self.sweepReply($0, delay: $0.url?.path.hasSuffix("/me") == true ? 0.5 : 0) }
        repo.refreshVaultSoon(account)
        try await waitUntil("the sweep never asked for /me") { self.meRequests() == 1 }

        repo.wipeOfflineVault()
        let requestsAtWipe = RepoStubURLProtocol.requests.count
        try await Task.sleep(nanoseconds: 1_500_000_000)

        XCTAssertEqual(RepoStubURLProtocol.requests.count, requestsAtWipe, "the sweep kept fetching after the sign-out")
        XCTAssertEqual(RepoStubURLProtocol.aborted(pathSuffix: "/me"), 1,
                       "the request in flight was left to run for an account that had signed out")
    }

    /// A sweep started with its OWN guard still live — the recovery loop's, which the rejection
    /// cleanup's wipe runs before recovery is cancelled — still stops at the sign-out, because every
    /// write also goes through the sign-in's guard, which the wipe retires.
    func testAWipeStopsARecoverySweepWhoseOwnGuardIsStillLive() async throws {
        let account = try session()
        // Held, not delayed: on a busy machine a timed answer can land before the wipe does.
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RepoStubURLProtocol.respond { request in
            var reply = Self.sweepReply(request)
            if request.url?.path.hasSuffix("/me") == true { reply.gate = gate }
            return reply
        }
        let recovery = VaultRefreshGuard()
        let repo = self.repo!
        let sweep = Task { await repo.refreshVaultNow(account, publication: recovery) }
        try await waitUntil("the sweep never asked for /me") { gate.isPending }

        repo.wipeOfflineVault()
        let requestsAtWipe = RepoStubURLProtocol.requests.count
        let asksAtWipe = keys.asks
        gate.release()
        await sweep.value

        XCTAssertTrue(recovery.active, "the point: the caller's own guard never stopped this sweep")
        XCTAssertEqual(RepoStubURLProtocol.requests.count, requestsAtWipe, "the sweep kept fetching after the sign-out")
        XCTAssertEqual(snapshotFiles(), [])
        XCTAssertEqual(keys.asks, asksAtWipe)
    }

    /// `refreshVaultSoon` arms the scope in a detached task, so the arm can run after a sign-out has
    /// wiped the vault. It goes through the sign-in's guard, which the sign-out retires first: armed
    /// directly, it would re-create the offline scope — and so an offline queue that accepts
    /// captures — for an account that has just signed out.
    ///
    /// Made deterministic by parking the sign-out inside `wipeAll`: a queue read holds its queue's
    /// lock while it asks for the vault key, and `wipeAll` invalidates every queue while holding the
    /// queue-map lock that `activeScope()` needs. The call lands while it is parked — after the
    /// guard it hands out was retired, before the next sign-in's replaces it — so the arm cannot look
    /// at the scope until the wipe is over.
    func testAScopeArmThatRunsAfterASignOutDoesNotReArmTheScope() async throws {
        let account = try session()
        RepoStubURLProtocol.respond { Self.sweepReply($0) }
        await repo.refreshVaultNow(account) // stamps the throttle, so the call below starts no sweep
        let vault = self.vault!, repo = self.repo!

        // Saved through another vault, so this one's queue is unloaded and its first read asks for the key.
        let keys = self.keys!
        try await OfflineVault(baseDir: directory) { keys.key() }.queue("user-9").enqueue(OfflineQueue.PendingWrite(
            idempotencyKey: "stored", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1
        ))
        let reader = vault.queue("user-9")
        keys.holdNextAsk()
        let read = Task.detached { await reader.size() }
        try await waitUntil("the queue read never asked for the key") { self.keys.parked }

        let signedOut = CrossThreadFlag()
        DispatchQueue.global().async { repo.wipeOfflineVault(); signedOut.set() }
        try await Task.sleep(nanoseconds: 300_000_000)
        let probe = CrossThreadFlag()
        DispatchQueue.global().async { _ = vault.queue("probe"); probe.set() }
        try await Task.sleep(nanoseconds: 100_000_000)
        XCTAssertFalse(probe.isSet, "precondition: the sign-out must be parked inside wipeAll, holding the queue map")

        repo.refreshVaultSoon(account) // still hands out this sign-in's guard: the wipe installs the next one last
        keys.release()
        _ = await read.value
        try await waitUntil("the sign-out never finished") { signedOut.isSet }
        try await Task.sleep(nanoseconds: 300_000_000) // the arm, if it was going to write, has by now

        XCTAssertNil(vault.activeScope(), "the scope arm re-armed the offline scope for an account that had signed out")
        XCTAssertNil(repo.offlineQueue())
    }
}

/// A one-way flag set from another thread.
private final class CrossThreadFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var value = false

    var isSet: Bool {
        lock.lock(); defer { lock.unlock() }
        return value
    }

    func set() {
        lock.lock(); defer { lock.unlock() }
        value = true
    }
}

/// The vault key, counting every time it is asked for (`VaultKey.get` mints one when absent).
/// [holdNextAsk] parks the next asker until [release], so a test can keep whatever lock it is under.
private final class KeyAsks: @unchecked Sendable {
    private let lock = NSLock()
    private let value = SymmetricKey(size: .bits256)
    private var count = 0
    private var holdNext = false
    private var isParked = false
    private let gate = DispatchSemaphore(value: 0)

    var asks: Int {
        lock.lock(); defer { lock.unlock() }
        return count
    }

    var parked: Bool {
        lock.lock(); defer { lock.unlock() }
        return isParked
    }

    func holdNextAsk() {
        lock.lock(); defer { lock.unlock() }
        holdNext = true
    }

    func release() { gate.signal() }

    func key() -> SymmetricKey {
        lock.lock()
        count += 1
        let park = holdNext
        holdNext = false
        if park { isParked = true }
        lock.unlock()
        // Bounded, so a broken test fails rather than hanging the run.
        if park { _ = gate.wait(timeout: .now() + 10) }
        return value
    }
}
