import CryptoKit
import XCTest
@testable import DossierMD

/// The offline vault's locks and its scope check (
/// twins of android OfflineVaultReadCacheTest.queueLookupDoesNotWaitOnAnInFlightBlobDecrypt and
/// RecoveryPublicationTest.aDelayedDefaultSweepResponseCannotRecreateAWipedVault).
///
/// - The main thread reaches the vault through `DossierMDRepository.offlineQueue()`, which
///   is `activeScope()` + `queue()` (the workout editor, the offline workout rows). Both took the
///   lock a `publishForQueue` publish holds across a whole write, so they waited behind it.
/// - A sweep response that landed after a wipe re-created a dataset file, and asked for —
///   in the app, minted — a fresh Keychain key to seal it, for an account that had signed out.
final class OfflineVaultLockTests: XCTestCase {
    private var tmp: URL!
    private let key = SymmetricKey(data: Data((0 ..< 32).map { UInt8($0) }))

    override func setUpWithError() throws {
        tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("vault-lock-test-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        VaultSweepURLProtocol.duringMe(nil)
        try? FileManager.default.removeItem(at: tmp)
    }

    private func vault(_ asks: KeyAsks? = nil, onKey: @escaping () -> Void = {}) -> OfflineVault {
        OfflineVault(baseDir: tmp) { [key] in
            asks?.bump()
            onKey()
            return key
        }
    }

    private func file(_ dataset: String) -> URL {
        tmp.appendingPathComponent("user-1").appendingPathComponent("family-1")
            .appendingPathComponent("\(dataset).bin")
    }

    // --- A lookup never waits on a publish ------------------------------------------

    /// Holds a `publishForQueue` publish inside its write on another thread until [lookup] has
    /// returned, and times [lookup].
    private func timeDuringAPublish(_ v: OfflineVault, _ lookup: () -> Void) -> TimeInterval {
        let owner = v.queue("user-1")
        let entered = DispatchSemaphore(value: 0)
        let looked = DispatchSemaphore(value: 0)
        let finished = expectation(description: "publish finished")
        DispatchQueue.global().async {
            _ = v.publishForQueue(owner, "user-1", "family-1") {
                entered.signal()
                _ = looked.wait(timeout: .now() + 10) // a lookup that waits for this publish takes 10 s
            }
            finished.fulfill()
        }
        XCTAssertEqual(entered.wait(timeout: .now() + 30), .success, "the publish never started")
        let start = Date()
        lookup()
        let elapsed = Date().timeIntervalSince(start)
        looked.signal()
        wait(for: [finished], timeout: 30)
        return elapsed
    }

    func testQueueLookupDoesNotWaitOnAPublishForQueueWrite() {
        let v = vault()
        v.setActiveScope("user-1", "family-1")
        let shared = v.queue("user-1")
        let looked = Box<OfflineQueue>()
        let elapsed = timeDuringAPublish(v) { looked.set(v.queue("user-1")) }
        XCTAssertLessThan(elapsed, 5, "queue() waited on a publish in flight")
        XCTAssertTrue(looked.value === shared, "the lookup must still hand out the one shared instance")
    }

    func testScopeLookupDoesNotWaitOnAPublishForQueueWrite() {
        let v = vault()
        v.setActiveScope("user-1", "family-1")
        let scope = Box<(user: String, family: String)>()
        let elapsed = timeDuringAPublish(v) {
            if let current = v.activeScope() { scope.set(current) }
        }
        XCTAssertLessThan(elapsed, 5, "activeScope(), the other half of repo.offlineQueue(), waited on a publish in flight")
        XCTAssertEqual(scope.value?.user, "user-1")
        XCTAssertEqual(scope.value?.family, "family-1")
    }

    /// The record reader takes a scope stamp on the main thread at every step; it took [lock], so it
    /// waited behind a publish, a snapshot write or an explanation envelope being decrypted.
    func testScopeStampDoesNotWaitOnAPublishForQueueWrite() {
        let v = vault()
        v.setActiveScope("user-1", "family-1")
        let before = v.scopeStamp()
        let stamp = Box<OfflineVault.ScopeStamp>()
        let elapsed = timeDuringAPublish(v) { stamp.set(v.scopeStamp()) }
        XCTAssertLessThan(elapsed, 5, "scopeStamp() waited on a publish in flight")
        XCTAssertEqual(stamp.value, before)
    }

    /// Reading it without [lock] must not weaken the fence: a wipe, a scope change and a hold each
    /// give a new stamp, and `withScope` refuses the old one.
    func testScopeStampStillFencesAWipeAScopeChangeAndAHold() throws {
        let v = vault()
        v.setActiveScope("user-1", "family-1")
        let first = v.scopeStamp()
        XCTAssertEqual(try v.withScope(first) { 1 }, 1)
        v.wipeAll()
        XCTAssertNotEqual(v.scopeStamp(), first)
        XCTAssertThrowsError(try v.withScope(first) { 1 })
        v.setActiveScope("user-1", "family-1")
        let second = v.scopeStamp()
        XCTAssertNotEqual(second, first, "the same scope after a wipe is a new generation")
        v.setActiveScope("user-1", "family-2")
        XCTAssertNotEqual(v.scopeStamp(), second)
        XCTAssertThrowsError(try v.withScope(second) { 1 })
        let third = v.scopeStamp()
        v.hold()
        XCTAssertNil(v.scopeStamp().family, "a held vault has no scope to serve")
        XCTAssertThrowsError(try v.withScope(third) { 1 })
    }

    // --- Nothing is written, and no key asked for, outside the active scope --------

    func testAWriteAfterWipeMintsNoKeyAndNoFile() {
        let asks = KeyAsks()
        let v = vault(asks)
        v.setActiveScope("user-1", "family-1")
        v.write("user-1", "family-1", VaultDatasets.ME, "{}")
        XCTAssertEqual(asks.count, 1)
        v.wipeAll()
        v.write("user-1", "family-1", VaultDatasets.ME, "{}")
        XCTAssertEqual(asks.count, 1, "in the app every ask for the key can mint one (VaultKey.get)")
        XCTAssertFalse(FileManager.default.fileExists(atPath: file(VaultDatasets.ME).path))
        XCTAssertNil(v.activeScope())
    }

    func testAWriteForAnotherFamilyAsksForNoKey() {
        let asks = KeyAsks()
        let v = vault(asks)
        v.setActiveScope("user-1", "family-2")
        v.write("user-1", "family-1", VaultDatasets.ME, "{}")
        XCTAssertEqual(asks.count, 0)
        XCTAssertFalse(FileManager.default.fileExists(atPath: file(VaultDatasets.ME).path))
    }

    /// The scope check and the write are one step: a wipe that arrives while a write is sealing
    /// waits for it and then deletes what it wrote, instead of being followed by that file.
    func testAWipeWaitsForAWriteAlreadySealing() {
        let sealing = DispatchSemaphore(value: 0)
        let v = vault(onKey: {
            sealing.signal()
            Thread.sleep(forTimeInterval: 0.3)
        })
        v.setActiveScope("user-1", "family-1")
        let wrote = expectation(description: "write returned")
        DispatchQueue.global().async {
            v.write("user-1", "family-1", VaultDatasets.ME, "{}")
            wrote.fulfill()
        }
        XCTAssertEqual(sealing.wait(timeout: .now() + 30), .success, "the write never asked for its key")
        v.wipeAll()
        wait(for: [wrote], timeout: 30)
        XCTAssertFalse(FileManager.default.fileExists(atPath: file(VaultDatasets.ME).path),
                       "the write finished after the wipe and re-created the file")
    }

    func testWriteReportsWhetherItWrote() {
        let v = vault()
        v.setActiveScope("user-1", "family-1")
        XCTAssertTrue(v.write("user-1", "family-1", VaultDatasets.ME, "{}"))
        XCTAssertFalse(v.write("user-1", "family-2", VaultDatasets.ME, "{}"))
        v.wipeAll()
        XCTAssertFalse(v.write("user-1", "family-1", VaultDatasets.ME, "{}"))
    }

    /// A dataset counts as written only once it is on disk. `write` swallowed a failed file write
    /// and still reported it written, so a sweep on a full or unwritable disk counted datasets it
    /// never refreshed, and the repository's throttle then held the next sweep off.
    func testAWriteThatNeverReachedDiskIsNotReportedAsWritten() throws {
        let v = vault()
        v.setActiveScope("user-1", "family-1")
        try blockTheUserDirectory()
        XCTAssertFalse(v.write("user-1", "family-1", VaultDatasets.ME, "{}"))
    }

    /// `read` opens the blob before it asks for the key. A fallback read that saw the scope just
    /// before a sign-out finds the snapshot gone, and must not mint a fresh Keychain key
    /// (`VaultKey.get`) for the signed-out install, or behind the duress decoy.
    func testAReadOfAWipedSnapshotAsksForNoKey() {
        let asks = KeyAsks()
        let v = vault(asks)
        v.setActiveScope("user-1", "family-1")
        v.write("user-1", "family-1", VaultDatasets.ME, "{}")
        v.wipeAll()
        XCTAssertNil(v.read("user-1", "family-1", VaultDatasets.ME))
        XCTAssertEqual(asks.count, 1, "the read asked for, and in the app minted, a key after the wipe")
    }

    /// A plain file where user-1's directory belongs: every dataset write under it fails (ENOTDIR),
    /// as it would on a full or unwritable disk.
    private func blockTheUserDirectory() throws {
        try Data().write(to: tmp.appendingPathComponent("user-1"))
    }

    // --- No write outside the scope, through the sweep (VaultSync) -----------------------------

    private func sweepApi() -> ApiService {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [VaultSweepURLProtocol.self]
        return ApiService(tokens: TokenStore(), session: URLSession(configuration: configuration))
    }

    private func session() throws -> Session {
        let me = try JSONDecoder().decode(Me.self, from: Data(VaultSweepURLProtocol.me.utf8))
        return Session(me: me, activeFamilyId: "family-1", selfMemberId: nil, flagResolution: .resolved)
    }

    private func sweptFiles() -> [String] {
        let dir = tmp.appendingPathComponent("user-1").appendingPathComponent("family-1")
        return ((try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? [])
            .filter { $0.hasSuffix(".bin") }
    }

    /// The scope check is defence in depth: `refreshVaultSoon` publishes through the sign-in's
    /// guard, which a sign-out retires, but this test drives `VaultSync.refresh` with no guard at
    /// all, so the vault's own scope check is all that stands between a response landing after a
    /// sign-out and a re-created snapshot.
    func testASweepResponseThatLandsAfterAWipeWritesNothing() async throws {
        let asks = KeyAsks()
        let v = vault(asks)
        let s = try session()
        VaultSweepURLProtocol.duringMe { v.wipeAll() }
        await VaultSync.refresh(api: sweepApi(), vault: v, session: s)
        XCTAssertEqual(asks.count, 0, "a key was asked for, and in the app minted, after the wipe")
        XCTAssertNil(v.activeScope())
        XCTAssertEqual(sweptFiles(), [], "the sweep re-created the wiped snapshot")
    }

    /// What the repository's throttle reads: a sweep outlived by a wipe refreshed nothing.
    func testASweepCountsTheDatasetsItWrote() async throws {
        let v = vault()
        let s = try session()
        let all = await VaultSync.refresh(api: sweepApi(), vault: v, session: s)
        XCTAssertGreaterThan(all, 0)
        XCTAssertEqual(all, sweptFiles().count)
        VaultSweepURLProtocol.duringMe { v.wipeAll() }
        let none = await VaultSync.refresh(api: sweepApi(), vault: v, session: s)
        XCTAssertEqual(none, 0)
    }

    /// Every fetch succeeds but no dataset reaches disk: the sweep refreshed nothing, and must
    /// say so, or the throttle counts it as a refresh.
    func testASweepWhoseWritesAllFailedCountsNothing() async throws {
        let v = vault()
        let s = try session()
        try blockTheUserDirectory()
        let written = await VaultSync.refresh(api: sweepApi(), vault: v, session: s)
        XCTAssertEqual(written, 0, "the sweep counted datasets that never reached disk")
        XCTAssertEqual(v.activeScope()?.user, "user-1", "the scope was armed; only the dataset writes failed")
    }

    /// Every write goes through `epoch`, the repository's guard for the sign-in. Retiring it
    /// while a response is on the wire (what `wipeOfflineVault` does first) stops the writes even
    /// though the scope is still set.
    func testARetiredEpochStopsTheSweepWriting() async throws {
        let v = vault()
        let s = try session()
        let epoch = VaultRefreshGuard()
        VaultSweepURLProtocol.duringMe { epoch.cancel() }
        let written = await VaultSync.refresh(api: sweepApi(), vault: v, session: s, epoch: epoch)
        XCTAssertEqual(written, 0)
        XCTAssertEqual(v.activeScope()?.user, "user-1", "the scope was armed before the fetch")
        XCTAssertEqual(sweptFiles(), [])
    }

    /// The Android twin hands one guard to a sweep as both `publication` and `epoch`. The nested
    /// publish has to write, not deadlock the sweep, and every later cancel() behind it.
    func testASweepWritesThroughOneGuardGivenAsBothPublicationAndEpoch() async throws {
        let v = vault()
        let s = try session()
        let api = sweepApi()
        let both = VaultRefreshGuard()
        let written = Box<Int>()
        let done = expectation(description: "sweep finished")
        Task.detached {
            let n = await VaultSync.refresh(api: api, vault: v, session: s, publication: both, epoch: both)
            written.set(n)
            done.fulfill()
        }
        await fulfillment(of: [done], timeout: 30)
        XCTAssertGreaterThan(written.value ?? 0, 0)
        XCTAssertTrue(FileManager.default.fileExists(atPath: file(VaultDatasets.ME).path))
    }

    func testAGuardPublishedInsideItselfStillWrites() {
        let g = VaultRefreshGuard()
        let wrote = Box<Bool>()
        let done = expectation(description: "nested publish returned")
        DispatchQueue.global().async {
            g.publish { g.publish { wrote.set(true) } }
            done.fulfill()
        }
        wait(for: [done], timeout: 30)
        XCTAssertEqual(wrote.value, true)
    }
}

/// Counts how often the vault asks for its key. In the app each ask is `VaultKey.get()`, which
/// mints a key when none exists.
private final class KeyAsks: @unchecked Sendable {
    private let lock = NSLock()
    private var n = 0
    func bump() { lock.lock(); n += 1; lock.unlock() }
    var count: Int { lock.lock(); defer { lock.unlock() }; return n }
}

/// A value handed between threads under a lock.
private final class Box<T>: @unchecked Sendable {
    private let lock = NSLock()
    private var stored: T?
    func set(_ value: T) { lock.lock(); stored = value; lock.unlock() }
    var value: T? { lock.lock(); defer { lock.unlock() }; return stored }
}

/// Answers the vault sweep's GETs from memory. The `duringMe` hook runs while `/me` is on the wire,
/// before its response is delivered: where a sign-out lands in the bug these tests pin.
private final class VaultSweepURLProtocol: URLProtocol {
    static let me = #"{"id":"user-1","email":"test@example.com","display_name":"Person","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#
    private static let lock = NSLock()
    private static var hook: (() -> Void)?

    static func duringMe(_ run: (() -> Void)?) {
        lock.lock()
        hook = run
        lock.unlock()
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let path = request.url?.path ?? ""
        let isMe = path.hasSuffix("/me")
        if isMe {
            Self.lock.lock()
            let run = Self.hook
            Self.lock.unlock()
            run?()
        }
        let body = isMe ? Self.me : path.hasSuffix("/feature-flags") ? "{}" : "[]"
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
