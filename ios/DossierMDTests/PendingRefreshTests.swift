import CryptoKit
import Security
import XCTest
@testable import DossierMD

// TWIN: Android data/PendingRefreshTest.kt. Real device-only Keychain; run non-parallel.
final class PendingRefreshTests: XCTestCase {
    private var failWrite = false
    private var crash = false
    private lazy var tokens = TokenStore(beforeCredentialWrite: { [unowned self] in
        if self.failWrite { throw CredentialStorageError() }
    }, afterCredentialWrite: { [unowned self] in
        if self.crash { throw CredentialStorageError() }
    }, requestIdFactory: { NativeRefreshFixtures.RID }, apiBase: { NativeRefreshFixtures.BASE })
    private func restarted() -> TokenStore { TokenStore(apiBase: { NativeRefreshFixtures.BASE }) }
    override func setUp() {
        executionTimeAllowance = 600 // several waits of up to `pinWait`
        tokens.clear()
    }
    override func tearDown() { tokens.clear() }

    // TWIN: Android PendingRefreshTest.durableSuccessorHandsOffAccessOnce.
    func testDurableSuccessorHandsOffAccessOnce() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        _ = try await tokens.prepareRefresh(owner)
        let saved = try await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8))
        XCTAssertTrue(saved)
        let successor = try XCTUnwrap(tokens.refreshOwner())
        XCTAssertEqual(successor.sessionId, NativeRefreshFixtures.SID)
        XCTAssertEqual(successor.refreshGeneration, 8)
        let handoff = try await tokens.refreshSingleFlight(successor, reusePublishedAccess: true) { .unreachable }
        XCTAssertTrue(handoff == .refreshed(NativeRefreshFixtures.pair(generation: 8).access_token))
        let consumed = try await tokens.refreshSingleFlight(successor, reusePublishedAccess: true) { .unreachable }
        XCTAssertEqual(consumed, .unreachable)
        XCTAssertFalse(tokens.hasPendingRefresh())
    }

    // TWIN: Android PendingRefreshTest.stagingDoesNotPublishAnAccessHandoff.
    func testStagingDoesNotPublishAnAccessHandoff() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let pending = try await tokens.prepareRefresh(owner)
        let staged = try await tokens.refreshSingleFlight(owner, reusePublishedAccess: true) { .unreachable }
        XCTAssertEqual(staged, .unreachable)
        XCTAssertTrue(tokens.refreshOwner() == owner)
        XCTAssertTrue(tokens.pendingRefreshRequestId() == pending?.request.request_id)
        XCTAssertTrue(tokens.hasPendingRefresh())
    }

    // TWIN: PendingRefreshTest.refreshOnlyRecordSurvivesRestartAndCanStage.
    func testRefreshOnlyRecordSurvivesRestartAndCanStage() async throws {
        try NativeRefreshFixtures.saveRefreshOnly(tokens, pair: NativeRefreshFixtures.pair())
        let reopened = restarted()
        guard case .refreshOnly = reopened.loadCredentials() else { return XCTFail("refresh-only record lost") }
        XCTAssertNil(reopened.accessToken())
        let owner = try XCTUnwrap(reopened.refreshOwner())
        XCTAssertEqual(owner.sessionId, NativeRefreshFixtures.SID)
        XCTAssertEqual(owner.refreshGeneration, 7)
        XCTAssertTrue(reopened.rotationReady(owner))
        let staged = try await reopened.prepareRefresh(owner)
        let pending = try XCTUnwrap(staged)
        let again = restarted()
        guard case .refreshOnly = again.loadCredentials() else { return XCTFail("pending record lost") }
        XCTAssertTrue(again.pendingRefreshRequestId() == pending.request.request_id)
        XCTAssertTrue(again.refreshToken() == NativeRefreshFixtures.R0)
    }

    // TWIN: PendingRefreshTest.checkedStateKeepsALiveUnlockAndReportsReadFailure.
    func testCheckedStateKeepsALiveUnlockAndReportsReadFailure() async throws {
        XCTAssertEqual(tokens.credentialState(), .absent)
        try tokens.save(NativeRefreshFixtures.pair())
        let plaintext = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enablePinLock(PinLock.seal("246813", Data(plaintext.utf8)), PinLock.sealFillerDuress(), realPin: "246813")
        tokens.clearMemory()
        let proof = try tokens.beginUnlock()
        try await tokens.unlockCredentials(plaintext, proof: proof, pin: "246813")
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let before = KeychainStore.readCredential(account: "native_credentials_v1")
        guard case .refreshOnly = tokens.credentialState() else { return XCTFail("live unlock was retired") }
        XCTAssertTrue(tokens.refreshOwner() == owner)
        XCTAssertTrue(tokens.rotationReady(owner))
        tokens.beforeCredentialRead = { throw CredentialStorageError() }
        XCTAssertEqual(tokens.credentialState(), .unavailable)
        tokens.beforeCredentialRead = {}
        XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == before)
        guard case .refreshOnly = tokens.credentialState() else { return XCTFail("unlock stranded") }
        XCTAssertTrue(tokens.refreshOwner() == owner)
        XCTAssertTrue(tokens.rotationReady(owner))
        let published = try await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8))
        XCTAssertTrue(published)
        XCTAssertEqual(tokens.loadCredentials(), .locked("pin"))
    }

    // TWIN: PendingRefreshTest.revalidationPreservesOwnerPendingOperationAndHeldSealer.
    func testRevalidationPreservesOwnerPendingOperationAndHeldSealer() async throws {
        for mode in ["none", "pin", "biometric"] {
            let live = TokenStore(apiBase: { NativeRefreshFixtures.BASE }, credentialKeyAvailable: { true })
            live.clear(); try live.save(NativeRefreshFixtures.pair())
            let plaintext = try XCTUnwrap(live.credentialsToSeal(XCTUnwrap(live.refreshOwner())))
            if mode == "pin" { try live.enablePinLock(PinLock.seal("246813", Data(plaintext.utf8)), PinLock.sealFillerDuress(), realPin: "246813") }
            if mode == "biometric" {
                let key = SymmetricKey(size: .bits256)
                try live.enableBiometric(AppLock.reseal(key, Data(plaintext.utf8)), lockKey: key)
            }
            let owner = try XCTUnwrap(live.refreshOwner())
            _ = try await live.prepareRefresh(owner)
            let pending = live.pendingRefreshRequestId()
            live.beforeCredentialRead = { throw CredentialStorageError() }
            XCTAssertEqual(live.credentialState(), .unavailable)
            live.beforeCredentialRead = {}
            guard case .present = live.credentialState() else { return XCTFail("warm session stranded") }
            XCTAssertTrue(live.refreshOwner() == owner)
            XCTAssertTrue(live.pendingRefreshRequestId() == pending)
            XCTAssertTrue(live.rotationReady(owner))
            let published = try await live.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8))
            XCTAssertTrue(published)
            XCTAssertEqual(live.refreshOwner()?.refreshGeneration, 8)
            if mode != "none" {
                live.clearMemory()
                XCTAssertEqual(live.credentialState(), .locked(mode))
                XCTAssertNil(live.refreshOwner())
            }
        }
    }

    // TWIN: PendingRefreshTest.revalidationCannotAdoptAnotherOwnerOrUndoLock.
    func testRevalidationCannotAdoptAnotherOwnerOrUndoLock() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beforeCredentialRead = { throw CredentialStorageError() }
        XCTAssertEqual(tokens.credentialState(), .unavailable)
        tokens.beforeCredentialRead = {}
        let other = restarted()
        try other.save(NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID))
        XCTAssertEqual(tokens.credentialState(), .unavailable)
        XCTAssertNil(tokens.refreshOwner())
        XCTAssertFalse(tokens.rotationReady(owner))
        XCTAssertEqual(other.refreshOwner()?.sessionId, NativeRefreshFixtures.OTHER_SID)

        tokens.clear(); try tokens.save(NativeRefreshFixtures.pair())
        let plaintext = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enablePinLock(PinLock.seal("246813", Data(plaintext.utf8)), PinLock.sealFillerDuress(), realPin: "246813")
        let unlocked = try XCTUnwrap(tokens.refreshOwner())
        tokens.beforeCredentialRead = { throw CredentialStorageError() }
        XCTAssertEqual(tokens.credentialState(), .unavailable)
        tokens.clearMemory()
        tokens.beforeCredentialRead = {}
        XCTAssertEqual(tokens.credentialState(), .locked("pin"))
        XCTAssertNil(tokens.refreshOwner())
        let late = try await tokens.saveRefreshed(unlocked, NativeRefreshFixtures.pair(generation: 8))
        XCTAssertFalse(late)
    }

    // TWIN: PendingRefreshTest.unlockProofCannotAdoptAReplacedContainer.
    func testUnlockProofCannotAdoptAReplacedContainer() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let plaintext = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enablePinLock(PinLock.seal("246813", Data(plaintext.utf8)), PinLock.sealFillerDuress(), realPin: "246813")
        tokens.clearMemory()
        let proof = try tokens.beginUnlock()
        let replacement = restarted()
        try replacement.save(NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID))
        let before = KeychainStore.readCredential(account: "native_credentials_v1")
        do { try await tokens.unlockCredentials(plaintext, proof: proof, pin: "246813"); XCTFail("replaced container adopted") }
        catch { XCTAssertTrue(error is CredentialStorageError) }
        XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == before)
    }

    // TWIN: PendingRefreshTest.lockBeforeUnlockHandoverCannotAdoptTheNewGeneration.
    func testLockBeforeUnlockHandoverCannotAdoptTheNewGeneration() async throws {
        for biometric in [false, true] {
            tokens.clear()
            try tokens.save(NativeRefreshFixtures.pair())
            let plaintext = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
            let key = SymmetricKey(size: .bits256)
            if biometric { try tokens.enableBiometric(AppLock.reseal(key, Data(plaintext.utf8)), lockKey: key) }
            else { try tokens.enablePinLock(PinLock.seal("246813", Data(plaintext.utf8)), PinLock.sealFillerDuress(), realPin: "246813") }
            tokens.clearMemory()
            let proof = try tokens.beginUnlock()
            let before = KeychainStore.readCredential(account: "native_credentials_v1")
            let entered = DispatchSemaphore(value: 0)
            let release = DispatchSemaphore(value: 0)
            let handover = Task.detached { [self] in
                entered.signal()
                guard release.wait(timeout: .now() + pinWait) == .success else { throw CredentialStorageError() }
                // No unlockCredentials snapshot has run when the new lock lands.
                try await tokens.unlockCredentials(plaintext, proof: proof, pin: biometric ? nil : "246813", biometricKey: biometric ? key : nil)
            }
            let started = await Task.detached { entered.wait(timeout: .now() + pinWait) }.value
            XCTAssertEqual(started, .success)
            tokens.clearMemory()
            release.signal()
            do { try await handover.value; XCTFail("retired ceremony adopted a later lock") }
            catch { XCTAssertTrue(error is CredentialStorageError) }
            XCTAssertNil(tokens.refreshOwner())
            XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == before)
            // A fresh ceremony still works; its sealer can publish only after that new handover.
            try await tokens.unlockCredentials(plaintext, proof: tokens.beginUnlock(), pin: biometric ? nil : "246813", biometricKey: biometric ? key : nil)
            let published = try await tokens.saveRefreshed(XCTUnwrap(tokens.refreshOwner()), NativeRefreshFixtures.pair(generation: 8))
            XCTAssertTrue(published)
        }
    }

    func testPendingOperationSurvivesAProcessRestart() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let pending = try await tokens.prepareRefresh(XCTUnwrap(tokens.refreshOwner()))
        let next = restarted()
        guard case .present = next.loadCredentials() else { return XCTFail("missing credentials") }
        let resumed = try await next.prepareRefresh(XCTUnwrap(next.refreshOwner()))
        XCTAssertTrue(resumed?.request == pending?.request)
        XCTAssertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        XCTAssertEqual(next.refreshOwner()?.refreshGeneration, 7)
    }

    func testStageFailureDoesNotChangeOwner() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        failWrite = true
        do { _ = try await tokens.prepareRefresh(owner); XCTFail("expected unavailable") } catch {}
        XCTAssertTrue(tokens.refreshOwner() == owner)
        XCTAssertNil(tokens.pendingRefreshRequestId())
    }

    func testSuccessorWriteFailureLeavesPredecessorAndId() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        _ = try await tokens.prepareRefresh(owner)
        failWrite = true
        do { _ = try await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8)); XCTFail("expected unavailable") } catch {}
        let next = restarted()
        next.loadFlags()
        XCTAssertEqual(next.refreshOwner()?.refreshGeneration, 7)
        XCTAssertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        XCTAssertTrue(tokens.refreshOwner() == owner)
    }

    func testCrashAfterDurableSuccessReadsSuccessor() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        _ = try await tokens.prepareRefresh(owner)
        crash = true
        do { _ = try await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8)); XCTFail("expected unavailable") } catch {}
        let next = restarted()
        next.loadFlags()
        XCTAssertEqual(next.refreshOwner()?.refreshGeneration, 8)
        XCTAssertFalse(next.hasPendingRefresh())
        crash = false
        let stale = try await tokens.prepareRefresh(owner)
        XCTAssertNil(stale)
        XCTAssertEqual(tokens.refreshOwner()?.refreshGeneration, 8)
    }

    func testReadFailureAndWrongRegionNeverBecomeAbsent() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        _ = try await tokens.prepareRefresh(XCTUnwrap(tokens.refreshOwner()))
        let next = restarted()
        next.beforeCredentialRead = { throw CredentialStorageError() }
        XCTAssertEqual(next.loadCredentials(), .unavailable)
        XCTAssertNil(next.refreshOwner())
        next.beforeCredentialRead = {}
        guard case .present = next.loadCredentials() else { return XCTFail("missing credentials") }
        XCTAssertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        let other = TokenStore(apiBase: { "https://other.example.com/" })
        XCTAssertEqual(other.loadCredentials(), .unavailable)
        XCTAssertEqual(other.credentialFailureMessage(), "Couldn't read your saved sign-in. Try again.")
        for status in [errSecInteractionNotAllowed, errSecNotAvailable, errSecAuthFailed] {
            let blocked = TokenStore(credentialReader: { _ in KeychainStore.credentialItemRead(status: status, result: nil) })
            XCTAssertEqual(blocked.loadCredentials(), .unavailable)
        }
        XCTAssertEqual(KeychainStore.credentialItemRead(status: errSecItemNotFound, result: nil), .absent)
        XCTAssertEqual(KeychainStore.credentialItemRead(status: errSecSuccess, result: nil), .unavailable)
        let bytes = Data("fixture".utf8)
        XCTAssertEqual(KeychainStore.credentialItemRead(status: errSecSuccess, result: bytes as NSData), .present(bytes))
        XCTAssertEqual(KeychainStore.credentialItemRead(status: errSecSuccess, result: Data([0xff]) as NSData), .unavailable)
    }

    func testRandomFailureDoesNotStageAnOperation() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let next = TokenStore(requestIdFactory: { throw CredentialStorageError() }, apiBase: { NativeRefreshFixtures.BASE })
        next.loadFlags()
        do { _ = try await next.prepareRefresh(XCTUnwrap(next.refreshOwner())); XCTFail("expected unavailable") } catch {}
        XCTAssertFalse(next.hasPendingRefresh())
    }

    func testPinUnlockStagesBeforeItsFirstPostAndSealsBeforeSuccess() async throws {
        let pin = "246813"
        try tokens.save(NativeRefreshFixtures.pair())
        let initial = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enablePinLock(PinLock.seal(pin, Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: pin)
        tokens.clearMemory()
        try await tokens.unlockCredentials(initial, proof: tokens.beginUnlock(), pin: pin)
        let owner = try XCTUnwrap(tokens.refreshOwner())
        _ = try await tokens.prepareRefresh(owner)
        func decoded() throws -> CredentialRecord {
            let bytes = try XCTUnwrap(PinLock.open(pin, XCTUnwrap(tokens.pinSealedRefresh())))
            return try CredentialRecord.decode(String(decoding: bytes, as: UTF8.self), apiBase: NativeRefreshFixtures.BASE)
        }
        XCTAssertNotNil(try decoded().pending_request_id)
        XCTAssertNil(try decoded().access_token)
        let published = try await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8))
        XCTAssertTrue(published)
        XCTAssertEqual(try decoded().refresh_generation, 8)
        XCTAssertNil(try decoded().pending_request_id)
        _ = try await tokens.prepareRefresh(XCTUnwrap(tokens.refreshOwner()))
        XCTAssertTrue(try tokens.disablePinLock())
        let next = restarted()
        guard case .present = next.loadCredentials() else { return XCTFail("missing credentials") }
        XCTAssertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
    }

    func testLockedAmbiguousStageAndSuccessorSurviveDisarm() async throws {
        for successor in [false, true] {
            tokens.clear(); crash = false
            try tokens.save(NativeRefreshFixtures.pair())
            let initial = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
            try tokens.enablePinLock(PinLock.seal("246813", Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: "246813")
            let owner = try XCTUnwrap(tokens.refreshOwner())
            if successor { _ = try await tokens.prepareRefresh(owner) }
            crash = true
            do {
                if successor { _ = try await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8)) }
                else { _ = try await tokens.prepareRefresh(owner) }
                XCTFail("expected unavailable")
            } catch {}
            crash = false
            XCTAssertTrue(try tokens.disablePinLock())
            let next = restarted()
            let state = next.loadCredentials()
            if successor {
                guard case .refreshOnly = state else { return XCTFail("missing refresh-only successor") }
                XCTAssertEqual(next.refreshOwner()?.refreshGeneration, 8)
                XCTAssertFalse(next.hasPendingRefresh())
            } else {
                XCTAssertEqual(next.refreshOwner()?.refreshGeneration, 7)
                XCTAssertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
            }
        }
    }

    func testAmbiguousInteractiveLoginRetiresAnOldCredentialFence() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        crash = true
        do { try tokens.save(NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID)); XCTFail("expected unavailable") } catch {}
        crash = false
        // Given up whole: a session whose keys never followed must not open (NextLoginTests).
        XCTAssertEqual(tokens.loadCredentials(), .absent)
        let oldFence = try await tokens.publishCredentialPair(before: owner, pair: NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.SID))
        XCTAssertFalse(oldFence)
        XCTAssertNil(tokens.refreshOwner())
    }

    // TWIN: PendingRefreshTest.everyMixedLegacyLockStatePreservesAllSlots.
    func testEveryMixedLegacyLockStatePreservesAllSlots() throws {
        let artifacts = ["enc_refresh_pin", "duress_seal", "enc_refresh"]
        let accounts = ["access", "refresh"] + artifacts
        let flags: [String?] = [nil, "false", "true"]
        for plain in 1...3 { for mask in 0...7 { for pinFlag in flags { for bioFlag in flags {
            if mask == 0 && pinFlag == nil && bioFlag == nil { continue }
            tokens.clear()
            if plain & 1 != 0 { KeychainStore.set("fixture-access", for: "access") }
            if plain & 2 != 0 { KeychainStore.set("fixture-refresh", for: "refresh") }
            for (bit, name) in artifacts.enumerated() where mask & (1 << bit) != 0 {
                KeychainStore.set("fixture-sealed", for: name)
            }
            UserDefaults.standard.set(pinFlag, forKey: "pin_enabled")
            UserDefaults.standard.set(bioFlag, forKey: "biometric_enabled")
            let before = accounts.map { KeychainStore.readCredential(account: $0) }
            let headless = restarted()
            XCTAssertTrue(headless.pinLockArmed())
            XCTAssertTrue(headless.lockArmed())
            XCTAssertEqual(restarted().loadCredentials(), .unavailable)
            XCTAssertTrue(accounts.map { KeychainStore.readCredential(account: $0) } == before)
            XCTAssertEqual(UserDefaults.standard.string(forKey: "pin_enabled"), pinFlag)
            XCTAssertEqual(UserDefaults.standard.string(forKey: "biometric_enabled"), bioFlag)
            XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == .absent)
        } } } }
    }

    // TWIN: PendingRefreshTest.unavailableCopyDistinguishesOnlyDeviceLock.
    func testUnavailableCopyDistinguishesOnlyDeviceLock() throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let broken = restarted()
        broken.beforeCredentialRead = { throw CredentialStorageError() }
        XCTAssertEqual(broken.loadCredentials(), .unavailable)
        XCTAssertEqual(broken.credentialFailureMessage(), "Couldn't read your saved sign-in. Try again.")
        let locked = TokenStore(credentialReader: { _ in KeychainStore.credentialItemRead(status: errSecInteractionNotAllowed, result: nil) })
        XCTAssertEqual(locked.loadCredentials(), .unavailable)
        XCTAssertEqual(locked.credentialFailureMessage(), "Unlock your device and try again.")
        for status in [errSecNotAvailable, errSecAuthFailed, errSecDecode] {
            let unavailable = TokenStore(credentialReader: { _ in KeychainStore.credentialItemRead(status: status, result: nil) })
            XCTAssertEqual(unavailable.loadCredentials(), .unavailable)
            XCTAssertEqual(unavailable.credentialFailureMessage(), "Couldn't read your saved sign-in. Try again.")
        }
        broken.beforeCredentialRead = {}
        for raw in ["{", #"{"version":99}"#, try StoredCredentials(mode: "none", payload: "{}").encode()] {
            XCTAssertTrue(KeychainStore.putCredential(value: raw))
            XCTAssertEqual(broken.loadCredentials(), .unavailable)
            XCTAssertEqual(broken.credentialFailureMessage(), "Couldn't read your saved sign-in. Try again.")
        }
    }

    func testSplitPairMigrationIsCheckedAndUnknownCanonicalNeverFallsBack() throws {
        KeychainStore.set("fixture-access", for: "access")
        KeychainStore.set("fixture-refresh", for: "refresh")
        failWrite = true
        XCTAssertEqual(tokens.loadCredentials(), .unavailable)
        XCTAssertTrue(KeychainStore.get("refresh") == "fixture-refresh")
        failWrite = false
        guard case .present = tokens.loadCredentials() else { return XCTFail("missing migration") }
        XCTAssertNil(KeychainStore.get("refresh"))
        guard case .present = restarted().loadCredentials() else { return XCTFail("missing migrated item") }
        XCTAssertTrue(KeychainStore.putCredential(value: #"{"version":99}"#))
        KeychainStore.set("stale-fixture", for: "refresh")
        let next = restarted()
        XCTAssertEqual(next.loadCredentials(), .unavailable)
        XCTAssertNil(next.refreshOwner())
        XCTAssertTrue(KeychainStore.get("refresh") == "stale-fixture")
    }

    func testCrashDuringLegacyCleanupCanRetryCanonicalButNeverPost() throws {
        KeychainStore.set("fixture-access", for: "access")
        KeychainStore.set("fixture-refresh", for: "refresh")
        let blocked = TokenStore(apiBase: { NativeRefreshFixtures.BASE }, credentialRemover: { _ in false })
        XCTAssertEqual(blocked.loadCredentials(), .unavailable)
        XCTAssertNil(blocked.refreshOwner())
        XCTAssertTrue(KeychainStore.get("refresh") == "fixture-refresh")
        guard case .present = restarted().loadCredentials() else { return XCTFail("missing canonical recovery") }
        XCTAssertNil(KeychainStore.get("refresh"))
    }

    func testUnavailableRequiredKeyNeverCreatesOrRemovesCredentials() throws {
        tokens.setMemoryTokens("fixture-access", "fixture-refresh")
        try tokens.enableBiometric("fixture-sealed")
        let next = TokenStore(credentialKeyAvailable: { throw CredentialStorageError() })
        XCTAssertEqual(next.loadCredentials(), .unavailable)
        XCTAssertEqual(next.credentialFailureMessage(), "Couldn't read your saved sign-in. Try again.")
        XCTAssertNil(next.refreshOwner())
        XCTAssertTrue(tokens.sealedRefresh() == "fixture-sealed")
    }

    func testFailedKeychainUpdateLeavesExistingItem() throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let before = KeychainStore.readCredential(account: "native_credentials_v1")
        var adds = 0
        XCTAssertFalse(KeychainStore.putCredential(value: "unusable", updateStatus: { errSecNotAvailable }, addStatus: { adds += 1; return errSecSuccess }))
        XCTAssertEqual(adds, 0)
        XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == before)
    }

    func testLockOrCheckedReloadDuringSealWritesNothing() async throws {
        for action in ["lock", "reload", "unavailable"] {
            let entered = DispatchSemaphore(value: 0)
            let release = DispatchSemaphore(value: 0)
            let store = TokenStore(apiBase: { NativeRefreshFixtures.BASE }, pinResealer: { pin, current, plaintext in
                entered.signal()
                guard release.wait(timeout: .now() + pinWait) == .success else { throw CredentialStorageError() }
                guard PinLock.open(pin, current) != nil else { return nil }
                return PinLock.seal(pin, Data(plaintext.utf8))
            })
            store.clear()
            try store.save(NativeRefreshFixtures.pair())
            let initial = try XCTUnwrap(store.credentialsToSeal(XCTUnwrap(store.refreshOwner())))
            try store.enablePinLock(PinLock.seal("246813", Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: "246813")
            let before = store.pinSealedRefresh()
            let owner = try XCTUnwrap(store.refreshOwner())
            let publication = Task { try await store.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8)) }
            let started = await Task.detached { entered.wait(timeout: .now() + pinWait) }.value
            XCTAssertEqual(started, .success)
            if action == "reload" { XCTAssertEqual(store.loadCredentials(), .locked("pin")) }
            else if action == "unavailable" {
                store.beforeCredentialRead = { throw CredentialStorageError() }
                XCTAssertEqual(store.loadCredentials(), .unavailable)
                store.beforeCredentialRead = {}
            } else { store.clearMemory() }
            release.signal()
            if action == "unavailable" {
                do { _ = try await publication.value; XCTFail("unavailable storage reported stale") }
                catch { XCTAssertTrue(error is CredentialStorageError) }
            } else {
                let published = try await publication.value
                XCTAssertFalse(published)
            }
            XCTAssertNil(store.accessToken())
            XCTAssertTrue(store.pinSealedRefresh() == before)
            store.clear()
        }
    }

    func testSealFailureNeverPublishesOrChangesTheOriginalBlob() async throws {
        for biometric in [false, true] {
            let store = TokenStore(apiBase: { NativeRefreshFixtures.BASE },
                                   pinResealer: { _, _, _ in nil }, biometricResealer: { _, _, _ in nil })
            store.clear()
            try store.save(NativeRefreshFixtures.pair())
            let initial = try XCTUnwrap(store.credentialsToSeal(XCTUnwrap(store.refreshOwner())))
            let key = SymmetricKey(size: .bits256)
            if biometric { try store.enableBiometric(AppLock.reseal(key, Data(initial.utf8)), lockKey: key) }
            else { try store.enablePinLock(PinLock.seal("246813", Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: "246813") }
            let before = biometric ? store.sealedRefresh() : store.pinSealedRefresh()
            let owner = try XCTUnwrap(store.refreshOwner())
            do { _ = try await store.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8)); XCTFail("seal failure published") } catch {}
            XCTAssertTrue(store.refreshOwner() == owner)
            XCTAssertTrue((biometric ? store.sealedRefresh() : store.pinSealedRefresh()) == before)
            store.clear()
        }
    }

    func testFencedReplacementSealsAndRetiresPendingInBothModes() async throws {
        for biometric in [false, true] {
            tokens.clear()
            try tokens.save(NativeRefreshFixtures.pair())
            let initial = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
            let key = SymmetricKey(size: .bits256)
            if biometric { try tokens.enableBiometric(AppLock.reseal(key, Data(initial.utf8)), lockKey: key) }
            else { try tokens.enablePinLock(PinLock.seal("246813", Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: "246813") }
            let owner = try XCTUnwrap(tokens.refreshOwner())
            _ = try await tokens.prepareRefresh(owner)
            tokens.beginCredentialChange(owner)
            let replacement = NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID)
            failWrite = true
            do { _ = try await tokens.publishCredentialPair(before: owner, pair: replacement); XCTFail("write failure published") } catch {}
            XCTAssertTrue(tokens.refreshOwner() == owner)
            XCTAssertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
            failWrite = false
            let published = try await tokens.publishCredentialPair(before: owner, pair: replacement)
            tokens.endCredentialChange(owner, published: published)
            XCTAssertTrue(published)
            let bytes: Data
            if biometric { bytes = try AppLock.open(key: key, XCTUnwrap(tokens.sealedRefresh())) }
            else { bytes = try XCTUnwrap(PinLock.open("246813", XCTUnwrap(tokens.pinSealedRefresh()))) }
            let decoded = try CredentialRecord.decode(String(decoding: bytes, as: UTF8.self), apiBase: NativeRefreshFixtures.BASE)
            XCTAssertEqual(decoded.session_id, NativeRefreshFixtures.OTHER_SID)
            XCTAssertEqual(decoded.refresh_generation, 0)
            XCTAssertNil(decoded.access_token)
            XCTAssertNil(decoded.pending_request_id)
            XCTAssertFalse(tokens.rejectRefresh(owner))
        }
    }

    func testUnavailableLockedStoreExposesNoBearer() throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let initial = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enablePinLock(PinLock.seal("246813", Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: "246813")
        let before = KeychainStore.readCredential(account: "native_credentials_v1")
        tokens.beforeCredentialRead = { throw CredentialStorageError() }
        XCTAssertEqual(tokens.loadCredentials(), .unavailable)
        XCTAssertNil(tokens.accessBlocking())
        XCTAssertNil(tokens.refreshBlocking())
        XCTAssertNil(tokens.refreshOwner())
        tokens.beforeCredentialRead = {}
        XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == before)
        XCTAssertEqual(tokens.loadCredentials(), .locked("pin"))
    }

    func testAmbiguousFencedReplacementCannotApplyTheOldDeferredRefusal() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let initial = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
        try tokens.enablePinLock(PinLock.seal("246813", Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: "246813")
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        XCTAssertFalse(tokens.rejectRefresh(owner, .revoked))
        crash = true
        do { _ = try await tokens.publishCredentialPair(before: owner, pair: NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID)); XCTFail("expected unavailable") } catch {}
        tokens.endCredentialChange(owner, published: false)
        crash = false
        XCTAssertTrue(tokens.pinLockEnabled())
        let bytes = try XCTUnwrap(PinLock.open("246813", XCTUnwrap(tokens.pinSealedRefresh())))
        tokens.clearMemory()
        try await tokens.unlockCredentials(String(decoding: bytes, as: UTF8.self), proof: tokens.beginUnlock(), pin: "246813")
        XCTAssertEqual(tokens.refreshOwner()?.sessionId, NativeRefreshFixtures.OTHER_SID)
        XCTAssertEqual(tokens.refreshOwner()?.refreshGeneration, 0)
    }

    func testReplacementRereadsAnAmbiguousSealedSuccessWithoutSpinning() async throws {
        for alreadyReplaced in [false, true] {
            tokens.clear(); crash = false
            try tokens.save(NativeRefreshFixtures.pair())
            let initial = try XCTUnwrap(tokens.credentialsToSeal(XCTUnwrap(tokens.refreshOwner())))
            try tokens.enablePinLock(PinLock.seal("246813", Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: "246813")
            let owner = try XCTUnwrap(tokens.refreshOwner())
            let replacement = NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID)
            if alreadyReplaced { tokens.beginCredentialChange(owner) }
            crash = true
            do {
                if alreadyReplaced { _ = try await tokens.publishCredentialPair(before: owner, pair: replacement) }
                else { _ = try await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8)) }
                XCTFail("expected unavailable")
            } catch {}
            crash = false
            if !alreadyReplaced { tokens.beginCredentialChange(owner) }
            let published = try await tokens.publishCredentialPair(before: owner, pair: replacement)
            tokens.endCredentialChange(owner, published: published)
            XCTAssertTrue(published)
            XCTAssertEqual(tokens.refreshOwner()?.sessionId, NativeRefreshFixtures.OTHER_SID)
            XCTAssertEqual(tokens.refreshOwner()?.refreshGeneration, 0)
        }
    }

    func testACancelledPublicationKeepsThePendingPredecessor() async throws {
        let entered = DispatchSemaphore(value: 0)
        let release = DispatchSemaphore(value: 0)
        let store = TokenStore(requestIdFactory: { NativeRefreshFixtures.RID }, apiBase: { NativeRefreshFixtures.BASE }, pinResealer: { pin, current, plaintext in
            let decoded = try CredentialRecord.decode(plaintext, apiBase: NativeRefreshFixtures.BASE)
            if decoded.refresh_generation == 8 {
                entered.signal()
                guard release.wait(timeout: .now() + pinWait) == .success else { throw CredentialStorageError() }
            }
            guard PinLock.open(pin, current) != nil else { return nil }
            return PinLock.seal(pin, Data(plaintext.utf8))
        })
        store.clear()
        defer { release.signal(); store.clear() }
        try store.save(NativeRefreshFixtures.pair())
        let initial = try XCTUnwrap(store.credentialsToSeal(XCTUnwrap(store.refreshOwner())))
        try store.enablePinLock(PinLock.seal("246813", Data(initial.utf8)), PinLock.sealFillerDuress(), realPin: "246813")
        let owner = try XCTUnwrap(store.refreshOwner())
        _ = try await store.prepareRefresh(owner)
        let before = store.pinSealedRefresh()
        let publication = Task { try await store.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8)) }
        let started = await Task.detached { entered.wait(timeout: .now() + pinWait) }.value
        XCTAssertEqual(started, .success)
        publication.cancel()
        release.signal()
        do { _ = try await publication.value; XCTFail("cancelled publication committed") }
        catch { XCTAssertTrue(error is CancellationError) }
        XCTAssertTrue(store.pinSealedRefresh() == before)
        let next = restarted()
        XCTAssertEqual(next.loadCredentials(), .locked("pin"))
        let bytes = try XCTUnwrap(PinLock.open("246813", XCTUnwrap(next.pinSealedRefresh())))
        try await next.unlockCredentials(String(decoding: bytes, as: UTF8.self), proof: next.beginUnlock(), pin: "246813")
        XCTAssertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        XCTAssertEqual(next.refreshOwner()?.refreshGeneration, 7)
    }

    func testIdenticalReplacementRetryCannotLowerAnAdvancedGeneration() async throws {
        try tokens.save(NativeRefreshFixtures.pair())
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        let replacement = NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID)
        let published = try await tokens.publishCredentialPair(before: owner, pair: replacement)
        XCTAssertTrue(published)
        var advanced = replacement
        advanced.refresh_generation = 1
        let rotated = try await tokens.saveRefreshed(XCTUnwrap(tokens.refreshOwner()), advanced)
        XCTAssertTrue(rotated)
        do { _ = try await tokens.publishCredentialPair(before: owner, pair: replacement); XCTFail("generation lowered") } catch {}
        XCTAssertEqual(tokens.refreshOwner()?.refreshGeneration, 1)
        tokens.endCredentialChange(owner, published: false)
    }

}
