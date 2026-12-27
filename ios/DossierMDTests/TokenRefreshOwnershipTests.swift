import CryptoKit
import XCTest
@testable import DossierMD

/// Twin: Android TokenRefreshOwnershipTest; Xcode-only (not runnable on Linux).
final class TokenRefreshOwnershipTests: XCTestCase {
    private let tokens = TokenStore()
    private func pair(_ name: String) -> TokenPair {
        TokenPair(access_token: "\(name)-access", refresh_token: "\(name)-refresh", token_type: "bearer")
    }

    override func setUp() { tokens.clear(); try! tokens.save(pair("old")) }
    override func tearDown() { tokens.clear() }

    func testCurrentRefreshPublishesAndOldRejectionCannotClearIt() async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let publication1 = try await tokens.saveRefreshed(owner, pair("fresh"))

        XCTAssertTrue(publication1)
        XCTAssertFalse(tokens.rejectRefresh(owner))
        XCTAssertEqual(tokens.accessForOwner(owner), "fresh-access")
    }

    func testNewLoginRejectsBothLateSuccessAndLateRejection() async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.clear()
        try! tokens.save(pair("new"))
        let publication2 = try await tokens.saveRefreshed(owner, pair("late"))

        XCTAssertFalse(publication2)
        XCTAssertFalse(tokens.rejectRefresh(owner))
        XCTAssertNil(tokens.accessForOwner(owner))
        XCTAssertEqual(tokens.accessToken(), "new-access")
        XCTAssertEqual(tokens.refreshToken(), "new-refresh")
    }

    func testSameTokenReloginStillInvalidatesOldOwner() async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.clear()
        try! tokens.save(pair("old"))
        let publication3 = try await tokens.saveRefreshed(owner, pair("late"))

        XCTAssertFalse(publication3)
        XCTAssertFalse(tokens.rejectRefresh(owner))
    }

    func testLockCannotBeUndoneByLateRefresh() async throws {
        try NativeRefreshFixtures.armPinSession(tokens, pair: pair("old"))
        let owner = try XCTUnwrap(tokens.refreshOwner())
        XCTAssertTrue(tokens.rotationReady(owner))
        tokens.clearMemory()
        let publication4 = try await tokens.saveRefreshed(owner, pair("late"))

        XCTAssertFalse(publication4)
        XCTAssertFalse(tokens.rejectRefresh(owner))
        XCTAssertNil(tokens.accessToken())
        XCTAssertNil(tokens.refreshToken())
        XCTAssertTrue(tokens.pinMode)
    }

    func testQueuedRejectionDoesNotBelongToNewSealedAndRelockedLogin() throws {
        tokens.rejectRefresh(try XCTUnwrap(tokens.refreshOwner()))
        XCTAssertTrue(tokens.isCurrentRejection())
        try! tokens.save(pair("new"))
        tokens.setMemoryTokens("new-access", "new-refresh")
        try! tokens.enablePinLock("new-sealed", "new-duress")
        tokens.clearMemory()
        XCTAssertNil(tokens.accessToken())
        XCTAssertNil(tokens.refreshToken())
        XCTAssertFalse(tokens.isCurrentRejection())
        XCTAssertTrue(tokens.pinMode)
        XCTAssertEqual(tokens.pinSealedRefresh(), "new-sealed")
    }


    // TWIN: Android TokenRefreshOwnershipTest — server sid/generation publication fences.
    func testOnlyTheCredentialFenceCanReplaceSidAtGenerationZero() async throws {
        var failWrite = false
        let tokens = TokenStore(beforeCredentialWrite: { if failWrite { throw CredentialStorageError() } },
                                apiBase: { NativeRefreshFixtures.BASE })
        tokens.clear()

        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        _ = try await tokens.prepareRefresh(owner)
        let replacement = NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID)
        do { _ = try await tokens.saveRefreshed(owner, replacement); XCTFail("unfenced replacement") } catch {}
        let unfenced = try await tokens.publishCredentialPair(before: owner, pair: replacement)
        XCTAssertFalse(unfenced)
        tokens.beginCredentialChange(owner)
        XCTAssertFalse(tokens.rejectRefresh(owner, .revoked))
        let published = try await tokens.publishCredentialPair(before: owner, pair: replacement)
        tokens.endCredentialChange(owner, published: published)
        XCTAssertTrue(published)
        XCTAssertEqual(tokens.refreshOwner()?.generation, owner.generation)
        XCTAssertEqual(tokens.refreshOwner()?.sessionId, NativeRefreshFixtures.OTHER_SID)
        XCTAssertEqual(tokens.refreshOwner()?.refreshGeneration, 0)
        XCTAssertFalse(tokens.hasPendingRefresh())
        XCTAssertFalse(tokens.rejectRefresh(owner))
        let late = try await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8))
        XCTAssertFalse(late)
    }

    func testServerGenerationValidationAndIdenticalRetry() async throws {
        var failWrite = false
        let tokens = TokenStore(beforeCredentialWrite: { if failWrite { throw CredentialStorageError() } },
                                apiBase: { NativeRefreshFixtures.BASE })
        tokens.clear()

        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        var equalChanged = NativeRefreshFixtures.pair()
        equalChanged.refresh_token = NativeRefreshFixtures.R1
        for pair in [NativeRefreshFixtures.pair(generation: 6), equalChanged, NativeRefreshFixtures.legacyPair()] {
            do { _ = try await tokens.saveRefreshed(owner, pair); XCTFail("invalid successor") } catch {}
        }
        let identical = try await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair())
        XCTAssertTrue(identical)
        let next = try await tokens.saveRefreshed(XCTUnwrap(tokens.refreshOwner()), NativeRefreshFixtures.pair(generation: 8))
        XCTAssertTrue(next)
    }

    func testReplacementWriteFailureDoesNotDropDeferredRefusal() async throws {
        var failWrite = false
        let tokens = TokenStore(beforeCredentialWrite: { if failWrite { throw CredentialStorageError() } },
                                apiBase: { NativeRefreshFixtures.BASE })
        tokens.clear()

        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        XCTAssertFalse(tokens.rejectRefresh(owner, .revoked))
        failWrite = true
        do { _ = try await tokens.publishCredentialPair(before: owner, pair: NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID)); XCTFail("expected unavailable") } catch {}
        tokens.endCredentialChange(owner, published: false)
        XCTAssertNil(tokens.refreshOwner())
    }

    // --- One refresh per owner, whichever client asks ---
    //
    // The single-flight guard lived in each ApiService, and the app runs two over one store (the
    // offline-fallback client and the raw one), so an access-token expiry POSTed once per client.
    // Twin of Android `TokenStore.refreshOnce`.

    func testConcurrentRefreshesForOneOwnerRunTheRefreshOnce() async throws {
        let tokens = self.tokens
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let fresh = pair("fresh")
        let gate = Gate()
        let posts = Counter()
        let results = try await withThrowingTaskGroup(of: TokenStore.RefreshResult.self) { group in
            for _ in 0 ..< 8 {
                group.addTask {
                    try await tokens.refreshSingleFlight(owner) {
                        // Re-read first, as ApiService's flight does: a caller scheduled after
                        // the flight finished starts a new one, which must find the published token
                        // instead of POSTing again with a refresh token that has already rotated.
                        if let latest = tokens.accessForOwner(owner), latest != owner.access { return .refreshed(latest) }
                        posts.increment()
                        await gate.wait()
                        return (try? await tokens.saveRefreshed(owner, fresh)) == true ? .refreshed(fresh.access_token) : .unreachable
                    }
                }
            }
            // Every caller joins before the one refresh answers.
            try await Task.sleep(nanoseconds: 200_000_000)
            gate.open()
            var all: [TokenStore.RefreshResult] = []
            for try await result in group { all.append(result) }
            return all
        }
        XCTAssertEqual(1, posts.value)
        XCTAssertEqual(Array(repeating: .refreshed("fresh-access"), count: 8), results)
    }

    func testARefreshWaiterLeavesWhenItsTaskIsCancelled() async throws {
        let tokens = self.tokens
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let fresh = pair("fresh")
        let gate = Gate()
        // A refresh that is still on the wire when its caller's screen deadline fires.
        let waiter = Task {
            try await tokens.refreshSingleFlight(owner) {
                await gate.wait()
                // A cancelled POST fails, as URLSession's does, and publishes nothing.
                if Task.isCancelled { return .unreachable }
                return (try? await tokens.saveRefreshed(owner, fresh)) == true ? .refreshed(fresh.access_token) : .unreachable
            }
        }
        try await Task.sleep(nanoseconds: 100_000_000)
        let left = expectation(description: "the cancelled waiter left without the refresh's answer")
        let watcher = Task {
            do { _ = try await waiter.value } catch is CancellationError { left.fulfill() } catch {}
        }
        waiter.cancel()
        await fulfillment(of: [left], timeout: 30)

        // Opened only now, so a waiter wrongly held for the answer fails above instead of hanging.
        // The refresh itself was not cancelled with its waiter: it lands, under the ownership guard.
        gate.open()
        await watcher.value
        let end = Date().addingTimeInterval(30)
        while tokens.accessToken() != "fresh-access", Date() < end { try await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertEqual("fresh-access", tokens.accessToken())
    }

    func testANewerGenerationDoesNotJoinAnOlderRefresh() async throws {
        let tokens = self.tokens
        let old = try XCTUnwrap(tokens.refreshOwner())
        let gate = Gate()
        let posts = Counter()
        let stale = Task {
            // Outlasts the wait below, so the newer caller can't run only because this one gave up.
            try await tokens.refreshSingleFlight(old, deadline: 120) {
                posts.increment()
                await gate.wait()
                return .unreachable
            }
        }
        let startBy = Date().addingTimeInterval(30)
        while posts.value == 0, Date() < startBy { try await Task.sleep(nanoseconds: 20_000_000) }
        // A new session holding the SAME tokens while the old refresh is still on the wire (a
        // re-lock and unlock re-opens the same sealed refresh token). Only the generation differs,
        // and the old flight's answer cannot publish for it.
        try! tokens.save(pair("old"))
        let newer = try XCTUnwrap(tokens.refreshOwner())
        XCTAssertNotEqual(old.generation, newer.generation)
        XCTAssertEqual(old.refresh, newer.refresh)

        let answered = expectation(description: "the newer refresh ran on its own")
        let fresh = Task {
            let result = try await tokens.refreshSingleFlight(newer) {
                posts.increment()
                return .refreshed("newer-access")
            }
            answered.fulfill()
            return result
        }
        await fulfillment(of: [answered], timeout: 30)
        // Opened before awaiting either task, so a newer caller wrongly parked on the stale flight
        // fails the assertions below instead of hanging the suite.
        gate.open()
        let freshResult = try await fresh.value
        let staleResult = try await stale.value
        XCTAssertEqual(.refreshed("newer-access"), freshResult)
        XCTAssertEqual(.unreachable, staleResult)
        XCTAssertEqual(2, posts.value)
    }

    func testAFinishedRefreshIsNotReusedByTheNextOne() async throws {
        // A refresh that failed for want of a network must be tried again by the next 401, not
        // answered from the flight that already failed.
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let posts = Counter()
        let first = try await tokens.refreshSingleFlight(owner) { posts.increment(); return .unreachable }
        let second = try await tokens.refreshSingleFlight(owner) { posts.increment(); return .unreachable }
        XCTAssertEqual(.unreachable, first)
        XCTAssertEqual(.unreachable, second)
        XCTAssertEqual(2, posts.value)
    }

    func testAWaitIsOwnerKeyedAndLateRefusalCannotPoisonANewLogin() async throws {
        tokens.authRetryNow = { 1000 }
        let old = try XCTUnwrap(tokens.refreshOwner())
        let gate = Gate()
        let entered = Gate()
        let retry = parseAuthRetry("120", nil, 1000)
        let stale = Task {
            try await tokens.refreshSingleFlight(old) {
                entered.open()
                await gate.wait()
                return .deferred(retry)
            }
        }
        await entered.wait()
        XCTAssertEqual(tokens.refreshOwner(), old, "the stale flight entered under the original owner")
        try! tokens.save(pair("new"))
        let newer = try XCTUnwrap(tokens.refreshOwner())
        gate.open()
        let result = try await stale.value
        XCTAssertEqual(result, .deferred(retry), "the late refusal actually completed")
        XCTAssertNil(tokens.refreshCooldown(newer))
        XCTAssertNil(tokens.refreshCooldown(old))
        XCTAssertEqual(tokens.refreshOwner(), newer)
        XCTAssertFalse(tokens.isCurrentRejection())
    }

    func testPublishingReplacementCredentialsClearsTheWaitWithoutChangingGeneration() async throws {
        tokens.authRetryNow = { 1000 }
        let old = try XCTUnwrap(tokens.refreshOwner())
        let retry = parseAuthRetry("120", nil, 1000)
        _ = try await tokens.refreshSingleFlight(old) { .deferred(retry) }
        XCTAssertEqual(tokens.refreshCooldown(old), retry)
        tokens.beginCredentialChange(old)
        let published = try await tokens.publishCredentialPair(before: old, pair: pair("changed"))
        XCTAssertTrue(published)
        tokens.endCredentialChange(old, published: published)
        let changed = try XCTUnwrap(tokens.refreshOwner())
        XCTAssertEqual(old.generation, changed.generation)
        XCTAssertNil(tokens.refreshCooldown(changed))
    }

    func testRepositoryWaiterDeadlineDoesNotCancelTheSharedRefresh() async throws {
        tokens.authRetryNow = { 1000 }
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let gate = Gate()
        let entered = Gate()
        let retry = parseAuthRetry("120", nil, 1000)
        let first = Task {
            try await tokens.refreshSingleFlight(owner) {
                entered.open()
                await gate.wait()
                return .deferred(retry)
            }
        }
        await entered.wait()
        first.cancel()
        do { _ = try await first.value; XCTFail("cancelled waiter") } catch is CancellationError {} catch { XCTFail("\(error)") }
        gate.open()
        let result = try await tokens.refreshSingleFlight(owner) { XCTFail("must join the existing flight"); return .unreachable }
        XCTAssertEqual(result, .deferred(retry))
        XCTAssertEqual(tokens.refreshToken(), "old-refresh")
    }

    // --- The rejection cleanup runs outside the session lock ---
    //
    // Every authenticated request, and the workout editor on each main-thread render, reads
    // refreshOwner() under the session lock. The cleanup wipes the offline vault (file I/O behind
    // the vault's own lock), so running it under the session lock stalled all of them. Twin of
    // Android `TokenStore.announceRejection`. The probe reads from ANOTHER thread: the session lock
    // is recursive, so the rejecting thread itself would always get in.

    func testRejectionCleanupRunsWithoutHoldingTheSessionLock() {
        let probe = SessionLockProbe(tokens)
        tokens.setSessionRejectionCleanup { _ in probe.readFromAnotherThread() }

        tokens.clearBlocking()

        XCTAssertEqual(probe.outcome, .readEndingSession)
        XCTAssertTrue(tokens.isCurrentRejection(), "the cleanup ran to completion before the session was marked rejected")
    }

    func testARejectedRefreshAnnouncesWithoutHoldingTheSessionLock() throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let probe = SessionLockProbe(tokens)
        tokens.setSessionRejectionHandler { _ in probe.readFromAnotherThread() }

        XCTAssertTrue(tokens.rejectRefresh(owner))

        XCTAssertEqual(probe.outcome, .readRejectedSession)
    }

    // --- The sealed refresh token is re-sealed at unlock ---
    //
    // A refresh JWT has its own 30-day `exp`. Only the token sealed when the lock was turned on was
    // ever at rest, so 30 days later every cold unlock got a JSON 401 and signed the user out.

    func testAReSealReplacesOnlyTheRealPinBlob() async throws {
        let pin = "246813"
        let initial = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        let duress = PinLock.sealFillerDuress()
        try tokens.enablePinLock(PinLock.seal(pin, Data(initial.utf8)), duress, realPin: pin)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let published = try await tokens.saveRefreshed(owner, pair("fresh"))
        XCTAssertTrue(published)
        let bytes = try XCTUnwrap(PinLock.open(pin, XCTUnwrap(tokens.pinSealedRefresh())))
        let decoded = try CredentialRecord.decode(String(decoding: bytes, as: UTF8.self), apiBase: Network.baseURL.absoluteString)
        XCTAssertTrue(decoded.refresh_token == pair("fresh").refresh_token)
        XCTAssertNil(decoded.access_token)
        XCTAssertTrue(tokens.pinDuressBlob() == duress)
        XCTAssertTrue(tokens.pinLockArmed())
        XCTAssertTrue(tokens.refreshOwner() == TokenStore.RefreshOwner(generation: owner.generation,
            access: "fresh-access", refresh: pair("fresh").refresh_token))
        XCTAssertTrue(tokens.accessToken() == "fresh-access")
    }

    func testAReSealReplacesTheBiometricBlob() async throws {
        let key = SymmetricKey(size: .bits256)
        let initial = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enableBiometric(AppLock.reseal(key, Data(initial.utf8)), lockKey: key)
        let published = try await tokens.saveRefreshed(XCTUnwrap(tokens.refreshOwner()), pair("fresh"))
        XCTAssertTrue(published)
        XCTAssertEqual(try opened(key), "fresh-refresh")
        XCTAssertNil(tokens.pinSealedRefresh())
    }

    func testAReSealThatFinishesAfterTheSessionChangedWritesNothing() async throws {
        let pin = "246813"
        let initial = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enablePinLock(PinLock.seal(pin, Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: pin)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let newer = try await tokens.saveRefreshed(owner, pair("newer"))
        XCTAssertTrue(newer)
        let blob = tokens.pinSealedRefresh()
        let stale = try await tokens.saveRefreshed(owner, pair("stale"))
        XCTAssertFalse(stale)
        XCTAssertTrue(tokens.pinSealedRefresh() == blob)
        let relocked = try XCTUnwrap(tokens.refreshOwner())
        tokens.clearMemory()
        let late = try await tokens.saveRefreshed(relocked, pair("late"))
        XCTAssertFalse(late)
        XCTAssertTrue(tokens.pinSealedRefresh() == blob)
        tokens.setMemoryTokens(nil, "newer-refresh")
        let signedOut = try XCTUnwrap(tokens.refreshOwner())
        tokens.clear()
        let afterLogout = try await tokens.saveRefreshed(signedOut, pair("late"))
        XCTAssertFalse(afterLogout)
        XCTAssertNil(tokens.pinSealedRefresh())
        XCTAssertNil(tokens.sealedRefresh())
    }

    func testAReSealWithoutALockWritesNothing() async throws {
        let published = try await tokens.saveRefreshed(XCTUnwrap(tokens.refreshOwner()), pair("fresh"))
        XCTAssertTrue(published)
        XCTAssertNil(tokens.sealedRefresh())
        XCTAssertNil(tokens.pinSealedRefresh())
    }

    // --- The biometric lock re-seals every rotation under the key its unlock released ---
    //
    // The unlock's one Face ID releases the lock key; the store holds it for that session and
    // re-seals each published refresh token with a fresh nonce, so no second prompt is needed.

    private func opened(_ key: SymmetricKey) throws -> String {
        let plaintext = String(decoding: try AppLock.open(key: key, try XCTUnwrap(tokens.sealedRefresh())), as: UTF8.self)
        return try CredentialRecord.decodeUnlocked(plaintext, apiBase: Network.baseURL.absoluteString).refresh_token
    }

    func testARotationWhileBiometricUnlockedReSealsUnderTheReleasedKey() async throws {
        let key = SymmetricKey(size: .bits256)
        tokens.setMemoryTokens("old-access", "old-refresh")
        let enabled = try AppLock.reseal(key, Data("old-refresh".utf8))
        try! tokens.enableBiometric(enabled, lockKey: key)

        let publication7 = try await tokens.saveRefreshed(try XCTUnwrap(tokens.refreshOwner()), pair("fresh"))

        XCTAssertTrue(publication7)

        XCTAssertEqual(try opened(key), "fresh-refresh")
        XCTAssertNotEqual(try AppLock.ivOf(try XCTUnwrap(tokens.sealedRefresh())), try AppLock.ivOf(enabled))
        XCTAssertTrue(tokens.biometricMode)

        // A cold unlock hands the key over the same way.
        tokens.clearMemory()
        let plaintext = String(decoding: try AppLock.open(key: key, XCTUnwrap(tokens.sealedRefresh())), as: UTF8.self)
        try await tokens.unlockCredentials(plaintext, proof: tokens.beginUnlock(), biometricKey: key)
        let publication8 = try await tokens.saveRefreshed(try XCTUnwrap(tokens.refreshOwner()), pair("next"))

        XCTAssertTrue(publication8)
        XCTAssertEqual(try opened(key), "next-refresh")
    }

    func testALockDropsTheReleasedKey() async throws {
        let key = SymmetricKey(size: .bits256)
        tokens.setMemoryTokens("old-access", "old-refresh")
        let enabled = try AppLock.reseal(key, Data("old-refresh".utf8))
        try! tokens.enableBiometric(enabled, lockKey: key)
        tokens.clearMemory()

        // Whatever publishes next without a key of its own (here a session put back with none) must
        // not be sealed under the locked session's key.
        tokens.setMemoryTokens(nil, "old-refresh")
        do { _ = try await tokens.saveRefreshed(try XCTUnwrap(tokens.refreshOwner()), pair("late")); XCTFail("missing sealer published") } catch {}
        XCTAssertEqual(tokens.sealedRefresh(), enabled)
    }

    /// A key that does not open the blob at rest (it was replaced meanwhile) is never used.
    func testAReleasedKeyThatDoesNotOpenTheBlobSealsNothing() async throws {
        tokens.setMemoryTokens("old-access", "old-refresh")
        let other = try AppLock.reseal(SymmetricKey(size: .bits256), Data("old-refresh".utf8))
        try! tokens.enableBiometric(other, lockKey: SymmetricKey(size: .bits256))

        do { _ = try await tokens.saveRefreshed(try XCTUnwrap(tokens.refreshOwner()), pair("fresh")); XCTFail("missing sealer published") } catch {}

        XCTAssertEqual(tokens.sealedRefresh(), other)
    }

    /// T114: the HealthKit first-sync marker is session state (Android's dataStore.clear() drops it),
    /// so the next account's first sync must not take the resume path.
    func testClearDropsTheFirstSyncFlag() {
        UserDefaults.standard.set(true, forKey: "health_first_sync_started")
        tokens.clear()
        XCTAssertNil(UserDefaults.standard.object(forKey: "health_first_sync_started"))
    }
}

/// An async gate a test opens by hand; waiting on it ignores cancellation, like a POST on the wire.
private final class Gate: @unchecked Sendable {
    private let lock = NSLock()
    private var isOpen = false
    private var waiters: [CheckedContinuation<Void, Never>] = []

    func wait() async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            lock.lock()
            if isOpen {
                lock.unlock()
                continuation.resume()
            } else {
                waiters.append(continuation)
                lock.unlock()
            }
        }
    }

    func open() {
        lock.lock()
        isOpen = true
        let released = waiters
        waiters = []
        lock.unlock()
        released.forEach { $0.resume() }
    }
}

/// The refusals a rejection cleanup was handed, in order.
private final class Refusals: @unchecked Sendable {
    private let lock = NSLock()
    private var seen: [RefreshRefusal] = []
    var all: [RefreshRefusal] { lock.lock(); defer { lock.unlock() }; return seen }
    func append(_ refusal: RefreshRefusal) { lock.lock(); seen.append(refusal); lock.unlock() }
}

private final class Counter: @unchecked Sendable {
    private let lock = NSLock()
    private var count = 0
    var value: Int { lock.lock(); defer { lock.unlock() }; return count }
    func increment() { lock.lock(); count += 1; lock.unlock() }
}

/// Called from inside a rejection callback: reads the session from another thread, as every
/// authenticated request does, and records whether it got in — and what it saw — within its wait.
private final class SessionLockProbe: @unchecked Sendable {
    enum Outcome: Equatable {
        case notCalled
        /// Blocked on the session lock for the whole wait.
        case blocked
        /// Got in, but could still read the session's tokens.
        case readLiveSession
        /// Got in while the ending was reserved: tokens withheld, not marked rejected until the cleanup is done.
        case readEndingSession
        /// Got in and found the session already cleared and marked rejected.
        case readRejectedSession
    }

    private let tokens: TokenStore
    private let lock = NSLock()
    private var result = Outcome.notCalled
    var outcome: Outcome { lock.lock(); defer { lock.unlock() }; return result }

    init(_ tokens: TokenStore) { self.tokens = tokens }

    func readFromAnotherThread() {
        let done = DispatchSemaphore(value: 0)
        let withheld = Counter()
        let rejected = Counter()
        DispatchQueue.global().async { [tokens] in
            if tokens.refreshOwner() == nil, tokens.accessToken() == nil { withheld.increment() }
            if tokens.isCurrentRejection() { rejected.increment() }
            done.signal()
        }
        let got = done.wait(timeout: .now() + 30) == .success
        lock.lock()
        result = !got ? .blocked : withheld.value == 0 ? .readLiveSession
            : rejected.value == 1 ? .readRejectedSession : .readEndingSession
        lock.unlock()
    }
}

// MARK: - Across ApiService clients (Mac only: needs ApiService, a URLProtocol stub and the vault)

/// The refresh as ApiService drives it. The app runs two ApiService instances over one TokenStore
/// (`MainViewModel.makeDefaultRepository`: the offline-fallback client and the raw one), so the
/// single-flight guard and the rejection rule have to hold across both.
final class TokenRefreshAcrossClientsTests: XCTestCase {
    private let tokens = TokenStore()
    private var session: URLSession!

    override func setUp() {
        RefreshStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "old-access", refresh_token: "old-refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [RefreshStubURLProtocol.self]
        session = URLSession(configuration: config)
    }

    override func tearDown() {
        // A reply still pending (a refresh POST the deadline gave up on) must not land in the next test.
        session.invalidateAndCancel()
        tokens.setSessionRejectionCleanup(nil)
        tokens.clear()
        RefreshStubURLProtocol.reset()
    }

    /// The old access token has expired (a JSON 401 — the API speaking); the new one is accepted.
    private func expireTheOldAccessToken(refresh: RefreshStubURLProtocol.Reply) {
        RefreshStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true { return refresh }
            if request.value(forHTTPHeaderField: "Authorization") == "Bearer new-access" {
                return .init(status: 200, contentType: "application/json", body: "[]")
            }
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }
    }

    func testConcurrentUnauthorizedCallsAcrossBothClientsIssueOneRefresh() async throws {
        // Slow enough that all eight 401s are in before the one refresh answers.
        expireTheOldAccessToken(refresh: .init(
            status: 200, contentType: "application/json",
            body: #"{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}"#,
            delay: 0.5
        ))
        let first = ApiService(tokens: tokens, session: session)
        let second = ApiService(tokens: tokens, session: session)

        try await withThrowingTaskGroup(of: Void.self) { group in
            for call in 0 ..< 8 {
                let api = call % 2 == 0 ? first : second
                group.addTask { _ = try await api.notifications("family-1") }
            }
            try await group.waitForAll()
        }

        XCTAssertEqual(1, RefreshStubURLProtocol.count(pathSuffix: "/auth/refresh"))
        XCTAssertEqual("new-access", tokens.accessToken())
    }

    func testAnHtml403OnRefreshDoesNotEndTheSession() async throws {
        let cleanup = Counter()
        tokens.setSessionRejectionCleanup { _ in cleanup.increment() }
        // A WAF block page in front of /auth/refresh, not DossierMD refusing the token.
        expireTheOldAccessToken(refresh: .init(
            status: 403, contentType: "text/html; charset=utf-8", body: "<html>Request blocked</html>"
        ))

        _ = try? await ApiService(tokens: tokens, session: session).notifications("family-1")

        XCTAssertEqual("old-access", tokens.accessToken())
        XCTAssertEqual("old-refresh", tokens.refreshToken())
        XCTAssertFalse(tokens.isCurrentRejection())
        XCTAssertEqual(0, cleanup.value)

        // Control: DossierMD's own JSON refusal still ends it.
        expireTheOldAccessToken(refresh: .init(
            status: 401, contentType: "application/json",
            body: #"{"detail":{"code":"revoked","message":"session expired, please sign in again"}}"#
        ))
        _ = try? await ApiService(tokens: tokens, session: session).notifications("family-1")
        XCTAssertNil(tokens.refreshToken())
        XCTAssertTrue(tokens.isCurrentRejection())
        XCTAssertEqual(1, cleanup.value)
    }

    func testAnHtml401FromAProxyDoesNotWipeTheQueue() async throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString, isDirectory: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory, key: { key })
        vault.setActiveScope("user-1", "family-1")
        try await vault.queue("user-1").enqueue(OfflineQueue.PendingWrite(
            idempotencyKey: "queued-before-the-proxy", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: #"{"metric":"weight","value":70}"#, capturedAtEpochMs: 1
        ))
        let api = ApiService(tokens: tokens, session: session)
        let repository = DossierMDRepository(api: api, tokens: tokens, vault: vault)
        // A self-hosted reverse proxy's auth gate answers the refresh POST with its own HTML 401.
        expireTheOldAccessToken(refresh: .init(
            status: 401, contentType: "text/html", body: "<html>401 Authorization Required</html>"
        ))

        _ = try? await api.notifications("family-1")

        let queued = await vault.queue("user-1").snapshot().map(\.idempotencyKey)
        XCTAssertEqual(["queued-before-the-proxy"], queued)
        XCTAssertNotNil(vault.activeScope())
        XCTAssertEqual("old-refresh", tokens.refreshToken())
        withExtendedLifetime(repository) {}
    }

    // --- The refusal reason reaches the cleanup ---

    func testARejectedRefreshHandsItsReasonToTheCleanup() async throws {
        let refusals = Refusals()
        tokens.setSessionRejectionCleanup { refusal in refusals.append(refusal) }
        expireTheOldAccessToken(refresh: .init(
            status: 401, contentType: "application/json",
            body: #"{"detail":{"code":"refresh_expired","message":"session expired, please sign in again"}}"#
        ))

        _ = try? await ApiService(tokens: tokens, session: session).notifications("family-1")

        XCTAssertEqual([.expired], refusals.all)
        XCTAssertNil(tokens.refreshToken())
        XCTAssertTrue(tokens.isCurrentRejection())
    }

    // --- only the session that sent the request may use a refreshed token ---

    func testASessionReplacedBeforeThe401IsNotRefreshed() async throws {
        let tokens = self.tokens
        RefreshStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                return .init(status: 200, contentType: "application/json",
                             body: #"{"access_token":"late-access","refresh_token":"late-refresh","token_type":"bearer"}"#)
            }
            // A sign-out and a sign-in land while this request is on the wire; then its 401 comes back.
            tokens.clear()
            try! tokens.save(TokenPair(access_token: "other-access", refresh_token: "other-refresh", token_type: "bearer"))
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }

        do {
            _ = try await ApiService(tokens: tokens, session: session).notifications("family-1")
            XCTFail("expected the 401 to stand")
        } catch let error as ApiError {
            XCTAssertEqual(401, error.status)
        }

        XCTAssertEqual(0, RefreshStubURLProtocol.count(pathSuffix: "/auth/refresh"))
        XCTAssertEqual(1, RefreshStubURLProtocol.count(pathSuffix: "/notifications"))
        XCTAssertEqual("other-access", tokens.accessToken())
        XCTAssertEqual("other-refresh", tokens.refreshToken())
        XCTAssertFalse(tokens.isCurrentRejection())
    }

    /// An app lock is not a sign-out: read as DossierMD's own 401, it would delete saved explanations.
    func testAnAppLockBeforeThe401ReadsAsOffline() async throws {
        let tokens = self.tokens
        RefreshStubURLProtocol.respond { _ in
            tokens.clearMemory()
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }

        do {
            _ = try await ApiService(tokens: tokens, session: session).notifications("family-1")
            XCTFail("expected a transport failure")
        } catch let error as URLError {
            XCTAssertEqual(.notConnectedToInternet, error.code)
        }

        XCTAssertEqual(0, RefreshStubURLProtocol.count(pathSuffix: "/auth/refresh"))
        XCTAssertFalse(tokens.isCurrentRejection())
    }

    /// Kills the "trust the flight's own answer" mutant: this flight fails, but a token published
    /// for the same session meanwhile is as good as its own.
    func testATokenPublishedDuringAFailedRefreshIsUsed() async throws {
        let tokens = self.tokens
        RefreshStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/auth/refresh") == true {
                if let owner = tokens.refreshOwner() {
                    let published = DispatchSemaphore(value: 0)
                    Task.detached {
                        defer { published.signal() }
                        _ = try? await tokens.saveRefreshed(owner, TokenPair(
                        access_token: "side-access", refresh_token: "side-refresh", token_type: "bearer"
                        ))
                    }
                    XCTAssertEqual(published.wait(timeout: .now() + 10), .success)
                }
                return .init(status: 503, contentType: "text/html", body: "<html>Service Unavailable</html>")
            }
            if request.value(forHTTPHeaderField: "Authorization") == "Bearer side-access" {
                return .init(status: 200, contentType: "application/json", body: "[]")
            }
            return .init(status: 401, contentType: "application/json", body: #"{"detail":"token expired"}"#)
        }

        let notes = try await ApiService(tokens: tokens, session: session).notifications("family-1")

        XCTAssertTrue(notes.isEmpty)
        XCTAssertEqual(1, RefreshStubURLProtocol.count(pathSuffix: "/auth/refresh"))
        XCTAssertEqual(
            ["Bearer old-access", "Bearer side-access"],
            RefreshStubURLProtocol.authorizations(pathSuffix: "/notifications")
        )
        XCTAssertEqual("side-access", tokens.accessToken())
    }

    // --- the Android refresh cases (TokenRefreshOwnershipTest) ---

    func testATokenless200RefreshSurfacesAsTransportAndKeepsTheSession() async throws {
        let cleanup = Counter()
        tokens.setSessionRejectionCleanup { _ in cleanup.increment() }
        expireTheOldAccessToken(refresh: .init(status: 200, contentType: "application/json", body: #"{"ok":true}"#))

        do {
            _ = try await ApiService(tokens: tokens, session: session).notifications("family-1")
            XCTFail("expected a transport failure")
        } catch let error as URLError {
            XCTAssertEqual(.notConnectedToInternet, error.code)
        }

        XCTAssertEqual("old-access", tokens.accessToken())
        XCTAssertEqual("old-refresh", tokens.refreshToken())
        XCTAssertFalse(tokens.isCurrentRejection())
        XCTAssertEqual(0, cleanup.value)
    }

    func testConcurrentUnauthorizedCallsShareOneFailedRefresh() async throws {
        let cleanup = Counter()
        tokens.setSessionRejectionCleanup { _ in cleanup.increment() }
        // Slow enough that all eight 401s join the one refresh before it fails.
        expireTheOldAccessToken(refresh: .init(
            status: 503, contentType: "text/html", body: "<html>Service Unavailable</html>", delay: 0.5
        ))
        let api = ApiService(tokens: tokens, session: session)

        let transportFailures = try await withThrowingTaskGroup(of: Bool.self) { group in
            for _ in 0 ..< 8 {
                group.addTask {
                    do {
                        _ = try await api.notifications("family-1")
                        return false
                    } catch let error as URLError {
                        return error.code == .notConnectedToInternet
                    }
                }
            }
            var all: [Bool] = []
            for try await failed in group { all.append(failed) }
            return all
        }

        XCTAssertEqual(Array(repeating: true, count: 8), transportFailures)
        XCTAssertEqual(1, RefreshStubURLProtocol.count(pathSuffix: "/auth/refresh"))
        XCTAssertEqual("old-access", tokens.accessToken())
        XCTAssertEqual("old-refresh", tokens.refreshToken())
        XCTAssertEqual(0, cleanup.value)
    }

    // --- the refresh POST has a whole-call bound (Android: refreshClient.callTimeout) ---

    func testTheRefreshPostIsBounded() async throws {
        let cleanup = Counter()
        tokens.setSessionRejectionCleanup { _ in cleanup.increment() }
        // A link that associates but trickles: the answer would come, just far too late.
        expireTheOldAccessToken(refresh: .init(
            status: 200, contentType: "application/json",
            body: #"{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}"#,
            delay: 30
        ))
        let api = ApiService(tokens: tokens, session: session, refreshDeadline: 0.3)

        let started = Date()
        do {
            _ = try await api.notifications("family-1")
            XCTFail("expected a transport failure at the refresh deadline")
        } catch let error as URLError {
            XCTAssertEqual(.notConnectedToInternet, error.code)
        }
        XCTAssertLessThan(Date().timeIntervalSince(started), 15)
        XCTAssertEqual("old-access", tokens.accessToken())
        XCTAssertEqual("old-refresh", tokens.refreshToken())
        XCTAssertEqual(0, cleanup.value)

        // The bounded flight is over: the next 401 POSTs anew instead of joining it.
        _ = try? await api.notifications("family-1")
        XCTAssertEqual(2, RefreshStubURLProtocol.count(pathSuffix: "/auth/refresh"))
    }
}

/// URLSession stand-in answering per request, with a Content-Type (or none) and an optional delay.
private final class RefreshStubURLProtocol: URLProtocol {
    struct Reply {
        let status: Int
        let contentType: String?
        let body: String
        var delay: TimeInterval = 0
    }

    private static let lock = NSLock()
    private static var responder: (URLRequest) -> Reply = defaultResponder
    private static var seen: [URLRequest] = []
    private static let defaultResponder: (URLRequest) -> Reply = { _ in
        Reply(status: 200, contentType: "application/json", body: "{}")
    }
    private var completion: DispatchWorkItem?

    static func reset() {
        lock.lock(); defer { lock.unlock() }
        responder = defaultResponder
        seen = []
    }

    static func respond(_ responder: @escaping (URLRequest) -> Reply) {
        lock.lock(); defer { lock.unlock() }
        self.responder = responder
    }

    static func count(pathSuffix: String) -> Int {
        lock.lock(); defer { lock.unlock() }
        return seen.filter { $0.url?.path.hasSuffix(pathSuffix) == true }.count
    }

    /// The bearer each request to `pathSuffix` carried, in the order they were sent.
    static func authorizations(pathSuffix: String) -> [String?] {
        lock.lock(); defer { lock.unlock() }
        return seen.filter { $0.url?.path.hasSuffix(pathSuffix) == true }
            .map { $0.value(forHTTPHeaderField: "Authorization") }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.lock.lock()
        Self.seen.append(request)
        let reply = Self.responder(request)
        Self.lock.unlock()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            var headers: [String: String] = [:]
            if let contentType = reply.contentType { headers["Content-Type"] = contentType }
            let response = HTTPURLResponse(
                url: self.request.url!, statusCode: reply.status, httpVersion: "HTTP/1.1", headerFields: headers
            )!
            self.client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            self.client?.urlProtocol(self, didLoad: Data(reply.body.utf8))
            self.client?.urlProtocolDidFinishLoading(self)
        }
        completion = work
        DispatchQueue.global().asyncAfter(deadline: .now() + reply.delay, execute: work)
    }

    override func stopLoading() { completion?.cancel() }
}
