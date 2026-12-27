import XCTest
@testable import DossierMD

/// The PIN lock re-seals every refresh token minted while it is unlocked, under the PIN the unlock
/// held. Twin: Android `data/PinRefreshResealTest`.
///
/// A refresh JWT carries its own 30-day `exp`, and with a lock on the only token at rest is the
/// sealed one. The unlock used to re-seal only when its own 4 s mint answered in time, so a user
/// whose unlocks were offline or slow kept the day-one blob, and 30 days later the unlock got a JSON
/// 401 and wiped the vault and the unsent queue. The store now holds the typed PIN for the unlocked
/// session and re-seals at every publish, including the recovery loop's later mint.
final class PinRefreshResealTests: XCTestCase {
    private let tokens = TokenStore()
    private let pin = "246810"

    private func pair(_ name: String) -> TokenPair {
        TokenPair(access_token: "\(name)-access", refresh_token: "\(name)-refresh", token_type: "bearer")
    }

    /// What the at-rest PIN blob opens to under `pin`.
    private func sealed(under pin: String? = nil) -> String? {
        tokens.pinSealedRefresh().flatMap { PinLock.open(pin ?? self.pin, $0) }
            .flatMap { try? CredentialRecord.decodeUnlocked(String(decoding: $0, as: UTF8.self), apiBase: Network.baseURL.absoluteString).refresh_token }
    }

    override func setUp() {
        executionTimeAllowance = 600 // several waits of up to `pinWait`
        tokens.clear()
    }
    override func tearDown() { tokens.clear() }

    /// Cold start with the PIN lock on over `r0-refresh`, then the unlock: the sealed refresh token
    /// is back in memory, no access token yet, and the PIN just typed is handed over.
    private func unlockedWithoutAMint() async {
        tokens.setMemoryTokens("r0-access", "r0-refresh")
        let initial = tokens.credentialsToSeal(tokens.refreshOwner()!)!
        try! tokens.enablePinLock(PinLock.seal(pin, Data(initial.utf8)), PinLock.sealFillerDuress())
        tokens.clearMemory()
        try! await tokens.unlockCredentials(initial, proof: tokens.beginUnlock(), pin: pin)
    }

    // TWIN: PinRefreshResealTest.retryOfPendingRefreshKeepsTheCanonicalSeal.
    func testRetryOfPendingRefreshKeepsTheCanonicalSeal() async throws {
        await unlockedWithoutAMint()
        let owner = try XCTUnwrap(tokens.refreshOwner())
        func decoded() throws -> CredentialRecord {
            let blob = try XCTUnwrap(tokens.pinSealedRefresh())
            let plain = try XCTUnwrap(PinLock.open(pin, blob))
            return try CredentialRecord.decodeUnlocked(String(decoding: plain, as: UTF8.self), apiBase: Network.baseURL.absoluteString)
        }
        var predecessor = try decoded()
        let prepared = try await tokens.prepareRefresh(owner)
        let first = try XCTUnwrap(prepared)
        predecessor.pending_request_id = first.request.request_id
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        XCTAssertEqual(try encoder.encode(predecessor), try encoder.encode(decoded()))
        let before = tokens.pinSealedRefresh()
        let bytes = try XCTUnwrap(KeychainStore.data("native_credentials_v1"))
        XCTAssertEqual(sealed(), "r0-refresh")
        XCTAssertNil(tokens.accessToken())
        let retried = try await tokens.prepareRefresh(owner)
        let retry = try XCTUnwrap(retried)
        XCTAssertEqual(first.request.request_id, retry.request.request_id)
        XCTAssertEqual(first.request.refresh_token, retry.request.refresh_token)
        XCTAssertEqual(before, tokens.pinSealedRefresh(), "An unchanged pending operation must not re-seal")
        XCTAssertEqual(bytes, KeychainStore.data("native_credentials_v1"))
        XCTAssertEqual(sealed(), "r0-refresh")
        XCTAssertNil(tokens.accessToken())
    }

    func testASlowUnlockReSealsAtTheRecoveryMint() async throws {
        await unlockedWithoutAMint()
        XCTAssertEqual(sealed(), "r0-refresh", "nothing was minted, so nothing is re-sealed")

        // The unlock's own mint missed its deadline; the recovery loop mints later.
        let publication1 = try await tokens.saveRefreshed(try XCTUnwrap(tokens.refreshOwner()), pair("r1"))

        XCTAssertTrue(publication1)


        XCTAssertEqual(sealed(), "r1-refresh")
        XCTAssertTrue(tokens.pinLockArmed())
    }

    func testTheHeldPinOutlivesItsFirstReSeal() async throws {
        await unlockedWithoutAMint()
        let publication2 = try await tokens.saveRefreshed(try XCTUnwrap(tokens.refreshOwner()), pair("r1"))

        XCTAssertTrue(publication2)

        XCTAssertEqual(sealed(), "r1-refresh")

        // The next access-token expiry rotates again, and that one is sealed too.
        let publication3 = try await tokens.saveRefreshed(try XCTUnwrap(tokens.refreshOwner()), pair("r2"))

        XCTAssertTrue(publication3)

        XCTAssertEqual(sealed(), "r2-refresh")

        // Locked: the PIN goes with the session. An unlock that hands no PIN over seals nothing.
        tokens.clearMemory()
        tokens.setMemoryTokens(nil, "r2-refresh")
        do { _ = try await tokens.saveRefreshed(XCTUnwrap(tokens.refreshOwner()), pair("r3")); XCTFail("missing PIN published") } catch {}

        XCTAssertEqual(sealed(), "r2-refresh")
    }

    /// Signed out and back in under the SAME PIN while the re-seal derives its keys: the late write
    /// would put the old account's token under the new sign-in's lock.
    func testASignOutDuringAHeldPinResealWritesNothing() async throws {
        let entered = DispatchSemaphore(value: 0)
        let release = DispatchSemaphore(value: 0)
        let store = TokenStore(pinResealer: { pin, current, plaintext in
            entered.signal()
            guard release.wait(timeout: .now() + pinWait) == .success else { throw CredentialStorageError() }
            guard PinLock.open(pin, current) != nil else { return nil }
            return PinLock.seal(pin, Data(plaintext.utf8))
        })
        store.clear()
        defer { release.signal(); store.clear() }
        try store.save(pair("r0"))
        let initial = try XCTUnwrap(store.credentialsToSeal(XCTUnwrap(store.refreshOwner())))
        try store.enablePinLock(PinLock.seal(pin, Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: pin)
        let owner = try XCTUnwrap(store.refreshOwner())
        let next = pair("r1")
        let publication = Task { try await store.saveRefreshed(owner, next) }
        let started = await Task.detached { entered.wait(timeout: .now() + pinWait) }.value
        XCTAssertEqual(started, .success)
        store.clear()
        store.setMemoryTokens("b-access", "b-refresh")
        let nextLock = PinLock.seal(pin, Data("b-refresh".utf8))
        try store.enablePinLock(nextLock, PinLock.sealFillerDuress())
        release.signal()
        let published = try await publication.value
        XCTAssertFalse(published)
        XCTAssertTrue(store.pinSealedRefresh() == nextLock)
        XCTAssertTrue(store.refreshToken() == "b-refresh")
    }

    func testTurningThePinLockOffDropsTheHeldPin() async throws {
        await unlockedWithoutAMint()
        XCTAssertTrue(try! tokens.disablePinLock())

        // Turned back on with a new PIN that was not handed over: the old one must seal nothing.
        let newPin = "135790"
        try! tokens.enablePinLock(PinLock.seal(newPin, Data("r0-refresh".utf8)), PinLock.sealFillerDuress())
        do { _ = try await tokens.saveRefreshed(try XCTUnwrap(tokens.refreshOwner()), pair("r1")); XCTFail("old PIN survived disarm") } catch {}


        XCTAssertEqual(sealed(under: newPin), "r0-refresh")
    }

    /// Turning the lock on hands the PIN over for that session, so a rotation before the first
    /// lock is sealed too.
    func testEnablingThePinLockHoldsThePinForTheSession() async throws {
        tokens.setMemoryTokens("r0-access", "r0-refresh")
        try! tokens.enablePinLock(PinLock.seal(pin, Data("r0-refresh".utf8)), PinLock.sealFillerDuress(), realPin: pin)

        let publication7 = try await tokens.saveRefreshed(try XCTUnwrap(tokens.refreshOwner()), pair("r1"))

        XCTAssertTrue(publication7)


        XCTAssertEqual(sealed(), "r1-refresh")
    }
}
