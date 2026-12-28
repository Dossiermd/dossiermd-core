import CryptoKit
import Security
import UIKit
import XCTest
@testable import DossierMD

/// The PIN unlock's tail, `MainViewModel.finishUnlock`, against a real repository, token store and
/// vault. The PIN path stands in for both unlock paths: they share
/// finishUnlock, and only the PIN one can run without a device (the biometric one needs Face ID).
///
/// An unlock puts ONLY the sealed refresh token in memory, so until the token mint succeeds
/// there is no access token. finishUnlock used to test `hasSession()` — the access token — and so
/// signed out every offline, slow (past the 4 s deadline) or 5xx cold unlock, wiping the vault and
/// the unsent queue with it. Twin: Android `ui/MainViewModel.kt finishUnlock`.
final class UnlockTests: XCTestCase {
    private var fixture: VMFixture!
    private var vm: MainViewModel!
    /// The real `Reminders.clearShade`, restored after the shade tests' synthetic OS boundary.
    private var defaultClearShade: (() -> Void)?

    override func setUp() async throws {
        executionTimeAllowance = 600 // several waits of up to `pinWait`
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
            defaultClearShade = Reminders.clearShade
        }
    }

    override func tearDown() async throws {
        await MainActor.run {
            vm?.onAppBackgrounded()
            fixture?.tearDown()
        }
        await RecoveryURLProtocol.cancelAll()
        await MainActor.run {
            OfflineState.shared.markOnline()
            RecoveryURLProtocol.reset()
            RefreshGateURLProtocol.accept(nil)
            if let defaultClearShade { Reminders.clearShade = defaultClearShade }
        }
    }

    // TWIN: MainViewModelOfflineUnlockTest aborted-refusal cleanup regressions.
    @MainActor func testAbortedRefusalCleanupAllowsRestoreRetry() async throws { try await abortedRefusalCleanup(false) }
    @MainActor func testThrowingRefusalCleanupAllowsRestoreRetry() async throws { try await abortedRefusalCleanup(true) }

    @MainActor func testScratchWarmRounds() async throws {
        executionTimeAllowance = 3000
        for round in 0..<150 {
            try await testUnreadableCredentialsKeepTheQueuedVaultAndRetryTheSameOperation()
            try await tearDown(); try await setUp()
            executionTimeAllowance = 3000
            try await warmReadRetry(restoreRetry: nil)
            try await tearDown(); try await setUp()
            if round % 10 == 0 { print("SCRATCH round \(round)") }
        }
    }

    // TWIN: MainViewModelOfflineUnlockTest. Swift's cleanup closure cannot throw; false also
    // represents storage failure here, so both ordering cases exercise the same recovery boundary.
    @MainActor private func abortedRefusalCleanup(_ storageFailure: Bool) async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(NativeRefreshFixtures.legacyPair())
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: "abort-queue", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
        let tokens = fixture.tokens
        let vault = fixture.vault
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let factory = try XCTUnwrap(tokens.rejectionCleanupFactory)
        tokens.rejectionCleanupFactory = { reservation, refusal in
            let cleanup = factory(reservation, refusal)
            return {
                if storageFailure { return false }
                vault.setActiveScope("user-1", "other-family")
                return cleanup()
            }
        }
        defer { tokens.rejectionCleanupFactory = factory }
        let ended = await Task.detached { tokens.rejectRefresh(owner) }.value
        XCTAssertFalse(ended)
        XCTAssertEqual(tokens.refreshOwner(), owner)
        XCTAssertFalse(tokens.isCurrentRejection())
        if case .Loading = vm.auth {} else { XCTFail("failed cleanup must offer recovery") }
        XCTAssertNotNil(vm.restoreError)
        vault.setActiveScope("user-1", "family-1")
        vm.retryRestore()
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
        // A changed scope retires the queue object held above; the saved entries belong to the vault.
        let count = await vault.queue("user-1").size()
        XCTAssertEqual(count, 1)
        XCTAssertNotNil(vault.read("user-1", "family-1", VaultDatasets.ME))
    }

    // TWIN: MainViewModelOfflineUnlockTest.lateRestoreCannotDismissSupersededRecovery.
    @MainActor func testLateRestoreCannotDismissSupersededRecovery() async throws { try await lateSupersededRestore(notify: true) }
    @MainActor func testLateRestoreChecksPersistedSupersededWithoutNotification() async throws { try await lateSupersededRestore(notify: false) }

    @MainActor private func lateSupersededRestore(notify: Bool) async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(NativeRefreshFixtures.legacyPair())
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route("/usage", .init(body: #"{"members_used":1,"users_used":1}"#, gate: gate))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { gate.isPending }
        if !notify { fixture.tokens.onRefreshSignInRequired = {} }
        let marked = try await fixture.tokens.markRefreshSuperseded(XCTUnwrap(fixture.tokens.refreshOwner()))
        XCTAssertTrue(marked)
        if notify { try await waitUntil { self.vm.refreshSignInRequired } }
        gate.release()
        try await waitUntil { self.vm.refreshSignInRequired }
        // Retry starts a second restore too; the persisted state must keep it in recovery.
        vm.retryRestore()
        try await waitUntil { self.vm.restoreError == REFRESH_SUPERSEDED }
        if case .Loading = vm.auth {} else { XCTFail("late restore dismissed superseded recovery") }
        XCTAssertTrue(fixture.tokens.requiresRefreshSignIn())
        vm.reauthenticate()
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
    }

    // TWIN: MainViewModelOfflineUnlockTest.signingInAgainWarnsBeforeItLeavesWorkBehind.
    @MainActor func testSigningInAgainWarnsBeforeItLeavesAWorkoutBehind() async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(NativeRefreshFixtures.legacyPair())
        _ = try await fixture.tokens.markRefreshSuperseded(XCTUnwrap(fixture.tokens.refreshOwner()))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { self.vm.refreshSignInRequired }
        fixture.vault.keepUnsentWork = { _ in false }

        vm.reauthenticate()
        try await waitUntil { self.vm.restoreError == UNSENT_WORK_NOT_KEPT }
        XCTAssertNotNil(fixture.tokens.refreshToken())

        vm.reauthenticate()
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
    }

    // TWIN: MainViewModelOfflineUnlockTest.failedReauthenticationKeepsRecoveryAndQueue.
    @MainActor func testFailedReauthenticationKeepsRecoveryAndQueue() async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: "reauth-queue", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
        try fixture.tokens.save(NativeRefreshFixtures.legacyPair())
        _ = try await fixture.tokens.markRefreshSuperseded(XCTUnwrap(fixture.tokens.refreshOwner()))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { self.vm.refreshSignInRequired }
        let file = fixture.directory.appendingPathComponent("user-1/queue.bin")
        let ciphertext = try Data(contentsOf: file)
        fixture.vault.beforeRetentionMarkerWrite = { throw CredentialStorageError() }
        vm.reauthenticate()
        try await waitUntil { self.vm.restoreError == "Couldn't keep your saved entries. Try again." }
        if case .LoggedOut = vm.auth { XCTFail("failed retention signed out") }
        XCTAssertTrue(try Data(contentsOf: file) == ciphertext)
        let count = await queue.size()
        XCTAssertEqual(count, 1)
        XCTAssertNotNil(fixture.tokens.refreshToken())
        fixture.vault.beforeRetentionMarkerWrite = {}
        vm.reauthenticate()
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
    }


    // TWIN: MainViewModelOfflineUnlockTest checked native restart cases.
    @MainActor func testRefreshOnlyPendingRestartRecoversBeforeMe() async throws { try await pendingRestart("none") }
    @MainActor func testPinDisarmRestartKeepsPendingOperation() async throws { try await pendingRestart("pin") }
    @MainActor func testBiometricDisarmRestartKeepsPendingOperation() async throws { try await pendingRestart("biometric") }
    @MainActor func testStartupReadFailureWithQueueOffersRetry() async throws { try await pendingRestart("none", readFault: true) }
    @MainActor func testRetryAfterDeviceUnlockRecoversSameOperation() async throws { try await pendingRestart("pin", readFault: true) }
    @MainActor func testUnavailablePendingRestartOpensMatchingVault() async throws { try await pendingRestart("none", offline: true) }

    @MainActor private func pendingRestart(_ mode: String, readFault: Bool = false, offline: Bool = false) async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: "queued-native-startup", kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
        let old = fixture.tokens
        if mode == "none" { try NativeRefreshFixtures.saveRefreshOnly(old, pair: NativeRefreshFixtures.pair()) }
        else {
            try old.save(NativeRefreshFixtures.pair())
            let plaintext = try XCTUnwrap(old.credentialsToSeal(XCTUnwrap(old.refreshOwner())))
            if mode == "pin" {
                try old.enablePinLock(PinLock.seal(VMFixture.pin, Data(plaintext.utf8)), PinLock.sealFillerDuress(), realPin: VMFixture.pin)
                old.clearMemory()
                try await old.unlockCredentials(plaintext, proof: old.beginUnlock(), pin: VMFixture.pin)
            } else {
                let key = SymmetricKey(data: Data(repeating: 5, count: 32))
                try old.enableBiometric(AppLock.reseal(key, Data(plaintext.utf8)))
                old.clearMemory()
                try await old.unlockCredentials(plaintext, proof: old.beginUnlock(), biometricKey: key)
            }
        }
        _ = try await old.prepareRefresh(XCTUnwrap(old.refreshOwner()))
        if mode == "pin" { XCTAssertTrue(try old.disablePinLock()) }
        if mode == "biometric" { XCTAssertTrue(try old.disableBiometric()) }
        let pending = try XCTUnwrap(old.pendingRefreshRequestId())
        let restarted = TokenStore()
        let session = RecoveryURLProtocol.session()
        let repository = DossierMDRepository(api: OfflineFallbackApi(tokens: restarted, session: session, vault: fixture.vault),
            rawApi: ApiService(tokens: restarted, session: session), tokens: restarted, vault: fixture.vault)
        fixture = VMFixture(directory: fixture.directory, tokens: restarted, vault: fixture.vault, repository: repository)
        guard case .refreshOnly = restarted.loadCredentials() else { return XCTFail("restart lost refresh-only record") }
        let queueFile = fixture.directory.appendingPathComponent("user-1/queue.bin")
        let queueBytes = try Data(contentsOf: queueFile)
        let authBytes = try XCTUnwrap(KeychainStore.data("native_credentials_v1"))
        if readFault { restarted.beforeCredentialRead = { throw NSError(domain: NSOSStatusErrorDomain, code: Int(errSecInteractionNotAllowed)) } }
        let gate = RecoveryResponseGate()
        defer { gate.release(); restarted.beforeCredentialRead = {} }
        let successor = String(decoding: try JSONEncoder().encode(NativeRefreshFixtures.pair(generation: 8)), as: UTF8.self)
        RecoveryURLProtocol.route("/auth/refresh", .init(status: offline ? 503 : 200, body: offline ? "{}" : successor, gate: gate))
        vm = MainViewModel(repo: repository, startBackgroundWork: false)
        if readFault {
            try await waitUntil { self.vm.restoreError != nil }
            XCTAssertEqual(vm.restoreError, "Unlock your device and try again.")
            if case .LoggedOut = vm.auth { XCTFail("read fault signed out") }
            XCTAssertTrue(try Data(contentsOf: queueFile) == queueBytes)
            XCTAssertTrue(KeychainStore.data("native_credentials_v1") == authBytes)
            XCTAssertEqual(RecoveryURLProtocol.count("/auth/refresh"), 0)
            restarted.beforeCredentialRead = {}
            vm.retryRestore()
        }
        try await waitUntil { gate.isPending }
        XCTAssertEqual(RecoveryURLProtocol.count("/me"), 0)
        XCTAssertEqual(RecoveryURLProtocol.count("/measurements"), 0)
        XCTAssertTrue(restarted.pendingRefreshRequestId() == pending)
        let request = try XCTUnwrap(RecoveryURLProtocol.requests().first { $0.url?.path.hasSuffix("/auth/refresh") == true })
        var body = request.httpBody ?? Data()
        if body.isEmpty, let stream = request.httpBodyStream {
            stream.open(); defer { stream.close() }
            var buffer = [UInt8](repeating: 0, count: 1024)
            while stream.hasBytesAvailable {
                let count = stream.read(&buffer, maxLength: buffer.count)
                guard count >= 0 else { return XCTFail("cannot read fixture request") }
                if count == 0 { break }
                body.append(contentsOf: buffer.prefix(count))
            }
        }
        let sent = try JSONDecoder().decode(NativeRefreshRequest.self, from: body)
        XCTAssertTrue(sent.request_id == pending)
        XCTAssertTrue(sent.refresh_token == NativeRefreshFixtures.R0)
        gate.release()
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["queued-native-startup"])
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        if offline {
            XCTAssertTrue(restarted.pendingRefreshRequestId() == pending)
            XCTAssertEqual(RecoveryURLProtocol.count("/me"), 0)
        } else {
            XCTAssertNil(restarted.pendingRefreshRequestId())
            XCTAssertEqual(restarted.refreshOwner()?.refreshGeneration, 8)
        }
    }

    /// A cold start with the PIN lock on, a saved snapshot and one unsent entry; returns the queue.
    @MainActor private func lockedWithAQueuedEntry(_ make: () -> VMFixture = VMFixture.make) async throws -> OfflineQueue {
        fixture = make()
        fixture.seedVault()
        fixture.armPinLock(VMFixture.pin, refresh: VMFixture.sealedRefresh)
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(
            idempotencyKey: UUID().uuidString, kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: #"{"metric_type":"weight","value":70}"#,
            capturedAtEpochMs: Int64(Date().timeIntervalSince1970 * 1000)
        ))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        // A busy test machine can take longer than 4 s over one PIN unlock. Tests about the
        // deadline set their own.
        vm.deadlines.session = pinWait
        try await waitUntil { self.vm.locked }
        return queue
    }

    // TWIN: MainViewModelOfflineUnlockTest warm-session Retry regressions.
    @MainActor func testWarmSessionReadFailureRecoversOnRestoreRetry() async throws { try await warmReadRetry(restoreRetry: true) }
    @MainActor func testWarmSessionReadFailureRecoversOnOfflineRetry() async throws { try await warmReadRetry(restoreRetry: false) }

    @MainActor func testWarmSessionReadFailureRecoversOnNextRecoveryAttempt() async throws { try await warmReadRetry(restoreRetry: nil) }

    @MainActor private func warmReadRetry(restoreRetry: Bool?) async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(TokenPair(access_token: "fixture-access", refresh_token: "fixture-refresh"))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
        vm.onAppForegrounded()
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: "warm-retry-key", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: #"{"value":70}"#, capturedAtEpochMs: Int64(Date().timeIntervalSince1970 * 1000)))
        let owner = try XCTUnwrap(fixture.tokens.refreshOwner())
        fixture.tokens.beforeCredentialRead = { throw CredentialStorageError() }
        do { _ = try await fixture.repository.rawApi.me(); XCTFail("unreadable request sent") }
        catch { XCTAssertTrue(OfflinePolicy.isUnreachable(error)) }
        OfflineState.shared.markOffline(nil)
        let queued = await queue.size()
        XCTAssertEqual(queued, 1)
        fixture.tokens.beforeCredentialRead = {}
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Recovered account")))
        RecoveryURLProtocol.route("/measurements", .init(body: #"{"id":"saved-entry"}"#))
        switch restoreRetry {
        case true?: vm.retryRestore()
        case false?: vm.retryOffline()
        case nil: break // The recovery timer must revalidate without a tap.
        }
        try await waitUntil {
            if case .LoggedIn(let session) = self.vm.auth { return session.me.display_name == "Recovered account" && !OfflineState.shared.offline }
            return false
        }
        let after = fixture.tokens.refreshOwner()
        if after != owner {
            print("SCRATCH changed before=\(owner.generation)|\(owner.access ?? "nil")|\(owner.refresh)|\(owner.sessionId ?? "nil")|\(String(describing: owner.refreshGeneration)) after=\(after.map { "\($0.generation)|\($0.access ?? "nil")|\($0.refresh)|\($0.sessionId ?? "nil")|\(String(describing: $0.refreshGeneration))" } ?? "NIL") state=\(fixture.tokens.credentialState()) requests=\(RecoveryURLProtocol.requests().map { ($0.httpMethod ?? "") + " " + ($0.url?.path ?? "") })")
        }
        XCTAssertTrue(after == owner)
        let fresh = try await fixture.repository.rawApi.me()
        XCTAssertEqual(fresh.display_name, "Recovered account")
        await ReplayWorker.drain(fixture.repository)
        let left = await queue.size()
        XCTAssertEqual(left, 0)
        XCTAssertTrue(RecoveryURLProtocol.requests().contains { $0.url?.path.hasSuffix("/measurements") == true && $0.value(forHTTPHeaderField: "Idempotency-Key") == "warm-retry-key" })
    }

    // TWIN: MainViewModelOfflineUnlockTest.pinSetupDistinguishesUnreadableOwnerAndSealableRecordFromAbsence.
    @MainActor func testPinSetupDistinguishesUnreadableOwnerAndSealableRecordFromAbsence() async throws {
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "fixture-access", refresh_token: "fixture-refresh"))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
        for failAfter in [0, 2] {
            var reads = 0
            fixture.tokens.beforeCredentialRead = { reads += 1; if reads > failAfter { throw CredentialStorageError() } }
            vm.enablePinLock(VMFixture.pin, nil)
            try await waitUntil { self.vm.pinError != nil }
            XCTAssertEqual(vm.pinError, "Couldn't read your saved sign-in. Try again.")
            XCTAssertFalse(vm.pinLockEnabled)
            fixture.tokens.beforeCredentialRead = {}
            guard case .present = fixture.tokens.credentialState() else { return XCTFail("session lost") }
        }
        fixture.tokens.clear()
        vm.enablePinLock(VMFixture.pin, nil)
        try await waitUntil { self.vm.pinError != nil }
        XCTAssertEqual(vm.pinError, "No active session to protect.")
    }

    // TWIN: MainViewModelOfflineUnlockTest.storeBecomingUnreadableAfterStartupReadKeepsRetryAndVault.
    @MainActor func testStoreBecomingUnreadableAfterStartupReadKeepsRetryAndVault() async throws {
        fixture = Self.protocolFixture([AuthStubURLProtocol.self])
        defer { AuthStubURLProtocol.reset() }
        fixture.seedVault()
        try fixture.tokens.save(TokenPair(access_token: "fixture-access", refresh_token: "fixture-refresh"))
        let before = KeychainStore.readCredential(account: "native_credentials_v1")
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: "startup-key", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: #"{"value":70}"#, capturedAtEpochMs: Int64(Date().timeIntervalSince1970 * 1000)))
        let tokens = fixture.tokens
        AuthStubURLProtocol.respond { _ in
            tokens.beforeCredentialRead = { throw CredentialStorageError() }
            return .init(status: 503, contentType: "application/json", body: "{}")
        }
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { self.vm.restoreError != nil }
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/me"), 1)
        XCTAssertEqual(vm.restoreError, "Couldn't read your saved sign-in. Try again.")
        guard case .Loading = vm.auth else { return XCTFail("read failure routed to sign-out") }
        XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == before)
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        let queued = await queue.size()
        XCTAssertEqual(queued, 1)
        tokens.beforeCredentialRead = {}
        guard case .present = tokens.loadCredentials() else { return XCTFail("saved sign-in lost") }
        XCTAssertEqual(tokens.refreshToken(), "fixture-refresh")
        AuthStubURLProtocol.respond { request in
            .init(status: 200, contentType: "application/json", body: request.url?.path.hasSuffix("/me") == true ? RecoveryURLProtocol.me("Saved account") : "{}")
        }
        vm.retryRestore()
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
    }

    // TWIN: MainViewModelOfflineUnlockTest final-adoption read failures. Arm the existing
    // storage fault only after session loading and the reminder fences have succeeded.
    @MainActor func testFinalAdoptionReadFailureKeepsRetryAndQueuedEntries() async throws { try await finalAdoptionReadFailure(false) }
    @MainActor func testFinalAdoptionDeviceLockKeepsRetryAndQueuedEntries() async throws { try await finalAdoptionReadFailure(true) }

    @MainActor private func finalAdoptionReadFailure(_ deviceLocked: Bool) async throws {
        fixture = VMFixture.make()
        let tokens = fixture.tokens
        try tokens.save(TokenPair(access_token: "fixture-access", refresh_token: "fixture-refresh"))
        fixture.seedVault()
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: "adoption-key", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: #"{"value":70}"#, capturedAtEpochMs: Int64(Date().timeIntervalSince1970 * 1000)))
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let credentials = KeychainStore.readCredential(account: "native_credentials_v1")
        let queueFile = fixture.directory.appendingPathComponent("user-1/queue.bin")
        let ciphertext = try Data(contentsOf: queueFile)
        let key = try XCTUnwrap(fixture.vault.key()).withUnsafeBytes { Data($0) }
        var attempted = 0
        tokens.beforeSessionAdoptionRead = {
            attempted += 1
            tokens.beforeCredentialRead = {
                if deviceLocked { throw NSError(domain: NSOSStatusErrorDomain, code: Int(errSecInteractionNotAllowed)) }
                throw CredentialStorageError()
            }
        }
        defer { tokens.beforeSessionAdoptionRead = {}; tokens.beforeCredentialRead = {} }
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { self.vm.restoreError != nil }
        XCTAssertEqual(attempted, 1)
        XCTAssertFalse(OfflineState.shared.offline)
        guard case .Loading = vm.auth else { return XCTFail("unreadable adoption published or signed out") }
        XCTAssertEqual(vm.restoreError, deviceLocked ? "Unlock your device and try again." : "Couldn't read your saved sign-in. Try again.")
        XCTAssertFalse(vm.refreshSignInRequired)
        XCTAssertFalse(tokens.isCurrentRejection())
        XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == credentials)
        XCTAssertTrue(try Data(contentsOf: queueFile) == ciphertext)
        XCTAssertTrue(fixture.vault.key()?.withUnsafeBytes { Data($0) } == key)
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        let queued = await queue.size()
        XCTAssertEqual(queued, 1)
        tokens.beforeSessionAdoptionRead = {}
        tokens.beforeCredentialRead = {}
        vm.retryRestore()
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
        XCTAssertNil(vm.restoreError)
        XCTAssertTrue(tokens.refreshOwner() == owner)
        XCTAssertTrue(KeychainStore.readCredential(account: "native_credentials_v1") == credentials)
        XCTAssertTrue(try Data(contentsOf: queueFile) == ciphertext)
        let retained = await queue.size()
        XCTAssertEqual(retained, 1)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/refresh"), 0)
    }

    // TWIN: MainViewModelOfflineUnlockTest warm-unlock final-adoption failures. A real idle
    // re-lock keeps the adopted session; fail only the final read after the PIN ceremony/mint.
    @MainActor func testWarmUnlockFinalReadFailureKeepsLockRetryAndQueuedEntries() async throws { try await warmUnlockFinalReadFailure(false) }
    @MainActor func testWarmUnlockFinalDeviceLockKeepsLockRetryAndQueuedEntries() async throws { try await warmUnlockFinalReadFailure(true) }

    @MainActor private func warmUnlockFinalReadFailure(_ deviceLocked: Bool) async throws {
        let queue = try await lockedWithAQueuedEntry()
        try await unlock()
        guard case .LoggedIn(let session) = vm.auth else { return XCTFail("initial unlock failed") }
        XCTAssertFalse(vm.locked)
        // The live unlock also saves an offline copy in the background, which reads /me once more.
        try await waitUntil { RecoveryURLProtocol.count("/me") == 2 }
        vm.setLockTimeout(0)
        vm.onAppBackgrounded()
        vm.setLockTimeout(1)
        vm.onAppForegrounded()
        XCTAssertTrue(vm.locked)
        guard case .LoggedIn = vm.auth else { return XCTFail("idle lock lost the warm session") }
        let meReads = RecoveryURLProtocol.count("/me")
        let queueFile = fixture.directory.appendingPathComponent("user-1/queue.bin")
        let ciphertext = try Data(contentsOf: queueFile)
        let key = try XCTUnwrap(fixture.vault.key()).withUnsafeBytes { Data($0) }
        let tokens = fixture.tokens
        var attempted = 0
        var generation = 0
        tokens.beforeSessionAdoptionRead = {
            attempted += 1
            generation = tokens.displayGeneration()
            tokens.beforeCredentialRead = {
                if deviceLocked { throw NSError(domain: NSOSStatusErrorDomain, code: Int(errSecInteractionNotAllowed)) }
                throw CredentialStorageError()
            }
        }
        defer { tokens.beforeSessionAdoptionRead = {}; tokens.beforeCredentialRead = {} }
        vm.unlockWithPin(VMFixture.pin)
        try await waitUntil(timeout: pinWait) { attempted > 0 && (self.vm.pinError != nil || self.vm.restoreError != nil) }
        XCTAssertEqual(attempted, 1)
        XCTAssertTrue(vm.locked, "A failed final read must keep the lock screen")
        XCTAssertFalse(vm.unlocking, "The lock-screen retry must not stay busy")
        guard case .LoggedIn = vm.auth else { return XCTFail("the lock retry lost the held session") }
        XCTAssertNil(vm.restoreError)
        XCTAssertEqual(vm.pinError, deviceLocked ? "Unlock your device and try again." : "Couldn't read your saved sign-in. Try again.")
        XCTAssertEqual(tokens.displayGeneration(), generation)
        XCTAssertFalse(vm.refreshSignInRequired)
        XCTAssertFalse(tokens.isCurrentRejection())
        XCTAssertTrue(try Data(contentsOf: queueFile) == ciphertext)
        XCTAssertTrue(fixture.vault.key()?.withUnsafeBytes { Data($0) } == key)
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        let queued = await queue.size()
        XCTAssertEqual(queued, 1)
        tokens.beforeSessionAdoptionRead = {}
        tokens.beforeCredentialRead = {}
        try await unlock()
        XCTAssertFalse(vm.locked)
        XCTAssertNil(vm.pinError)
        XCTAssertNil(vm.restoreError)
        guard case .LoggedIn(let restored) = vm.auth else { return XCTFail("lock retry did not restore the same session") }
        XCTAssertEqual(restored.me.id, session.me.id)
        XCTAssertEqual(restored.activeFamilyId, session.activeFamilyId)
        XCTAssertEqual(RecoveryURLProtocol.count("/me"), meReads)
        XCTAssertTrue(try Data(contentsOf: queueFile) == ciphertext)
        XCTAssertTrue(fixture.vault.key()?.withUnsafeBytes { Data($0) } == key)
        XCTAssertNotNil(tokens.pinSealedRefresh())
        let retained = await queue.size()
        XCTAssertEqual(retained, 1)
    }

    // TWIN: MainViewModelOfflineUnlockTest.staleAdoptionSkipsUnavailableCredentials.
    @MainActor func testStaleAdoptionSkipsUnavailableCredentials() throws {
        fixture = VMFixture.make()
        let tokens = fixture.tokens
        try tokens.save(TokenPair(access_token: "fixture-access", refresh_token: "fixture-refresh"))
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beforeCredentialRead = { XCTFail("stale adoption read credentials"); throw CredentialStorageError() }
        defer { tokens.beforeCredentialRead = {} }
        XCTAssertFalse(try tokens.withSessionAdoption(owner.generation - 1) { XCTFail("stale session adopted") })
        tokens.beforeCredentialRead = {}
        XCTAssertTrue(tokens.refreshOwner() == owner)
    }

    // TWIN: MainViewModelOfflineUnlockTest.deviceLockedStartupUsesDeviceUnlockCopy.
    @MainActor func testDeviceLockedStartupUsesDeviceUnlockCopy() async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(TokenPair(access_token: "fixture-access", refresh_token: "fixture-refresh"))
        fixture.tokens.beforeCredentialRead = { throw NSError(domain: NSOSStatusErrorDomain, code: Int(errSecInteractionNotAllowed)) }
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { self.vm.restoreError != nil }
        XCTAssertEqual(vm.restoreError, "Unlock your device and try again.")
        guard case .Loading = vm.auth else { return XCTFail("device lock routed to sign-out") }
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        fixture.tokens.beforeCredentialRead = {}
    }

    @MainActor func testUnreadableCredentialsKeepTheQueuedVaultAndRetryTheSameOperation() async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(TokenPair(access_token: "fixture-access", refresh_token: "fixture-refresh"))
        _ = try await fixture.tokens.prepareRefresh(XCTUnwrap(fixture.tokens.refreshOwner()))
        let pending = fixture.tokens.pendingRefreshRequestId()
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: UUID().uuidString, kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: #"{"metric_type":"weight","value":70}"#,
            capturedAtEpochMs: Int64(Date().timeIntervalSince1970 * 1000)))
        fixture.tokens.beforeCredentialRead = { throw CredentialStorageError() }
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { self.vm.restoreError != nil }
        XCTAssertEqual(vm.restoreError, "Couldn't read your saved sign-in. Try again.")
        guard case .Loading = vm.auth else { return XCTFail("unreadable credentials signed out") }
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/refresh"), 0)
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        let queued = await queue.size()
        XCTAssertEqual(queued, 1)
        fixture.tokens.beforeCredentialRead = {}
        guard case .present = fixture.tokens.loadCredentials() else { return XCTFail("missing credentials") }
        XCTAssertTrue(fixture.tokens.pendingRefreshRequestId() == pending)
        vm.retryRestore()
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
    }

    @MainActor func testAStorageFailureOnThePinScreenKeepsItsSessionAndQueuedEntries() async throws {
        let queue = try await lockedWithAQueuedEntry()
        let before = fixture.tokens.pinSealedRefresh()
        fixture.tokens.beforeCredentialRead = { throw CredentialStorageError() }
        try await unlock()
        XCTAssertTrue(vm.locked)
        XCTAssertEqual(vm.pinError, "Couldn't read your saved sign-in. Try again.")
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/refresh"), 0)
        let queued = await queue.size()
        XCTAssertEqual(queued, 1)
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        fixture.tokens.beforeCredentialRead = {}
        XCTAssertTrue(fixture.tokens.pinSealedRefresh() == before)
        try await unlock()
        XCTAssertFalse(vm.locked)
    }

    // TWIN: MainViewModelOfflineUnlockTest.answeredFlag404CannotUnlockWithSavedEnablement.
    @MainActor func testAnsweredFlag404CannotUnlockWithSavedEnablement() async throws {
        let queue = try await lockedWithAQueuedEntry()
        fixture.vault.write("user-1", "family-1", VaultDatasets.FEATURE_FLAGS, #"{"genetics":true}"#)
        func snapshot() throws -> [String: Data] {
            let files = FileManager.default.enumerator(at: fixture.directory, includingPropertiesForKeys: [.isRegularFileKey])!
            var result: [String: Data] = [:]
            for case let url as URL in files where (try url.resourceValues(forKeys: [.isRegularFileKey])).isRegularFile == true {
                result[url.path] = try Data(contentsOf: url)
            }
            return result
        }
        let before = try snapshot()
        RecoveryURLProtocol.route("/feature-flags", .init(status: 404, body: #"{"detail":"feature not available"}"#))
        vm.unlockWithPin(VMFixture.pin)
        try await waitUntil(timeout: pinWait) { !self.vm.unlocking && (self.vm.pinError != nil || !self.vm.locked) }
        XCTAssertTrue(vm.locked)
        guard case .Loading = vm.auth else { return XCTFail("Answered refusal reopened the saved session") }
        XCTAssertEqual(vm.pinError, "Couldn't check which pages are available. Try again.")
        XCTAssertFalse(vm.refreshSignInRequired)
        XCTAssertNotNil(fixture.tokens.pinSealedRefresh())
        XCTAssertTrue(before == (try snapshot()), "A policy refusal must preserve the vault and queue")
        XCTAssertEqual(RecoveryURLProtocol.count("/usage"), 0)
        XCTAssertEqual(RecoveryURLProtocol.count("/measurements"), 0)
        withExtendedLifetime(queue) {}
    }

    @MainActor private func unlock() async throws {
        vm.unlockWithPin(VMFixture.pin)
        try await waitUntil(timeout: pinWait) { !self.vm.unlocking }
    }

    /// The sign-in form can be up while an unlock is still reading its session. A sign-in started there
    /// ends the unlock first: both used to decide what the phone holds at the same time.
    /// TWIN: MainViewModelOfflineUnlockTest.aSignInEndsAnUnlockStillReadingItsSession.
    @MainActor func testASignInEndsAnUnlockStillReadingItsSession() async throws {
        _ = try await lockedWithAQueuedEntry()
        let unlockRead = RecoveryResponseGate()
        defer { unlockRead.release() }
        RecoveryURLProtocol.route("/me", .init(gate: unlockRead))
        vm.unlockWithPin(VMFixture.pin)
        try await waitUntil(timeout: pinWait) { unlockRead.isPending }
        let unlock = try XCTUnwrap(vm.unlockTask)
        XCTAssertFalse(unlock.isCancelled)
        vm.signInWithPassword()
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true } else { return false } }

        vm.loginStubbed()
        try await waitUntil(timeout: 30) { RecoveryURLProtocol.count("/auth/opaque/login/start") == 1 }

        XCTAssertTrue(unlock.isCancelled, "the sign-in ran beside the unlock")
        vm.cancelSignIn()
    }

    // TWIN: MainViewModelOfflineUnlockTest.storeBecomingUnreadableAfterUnlockKeepsCiphertextKeyAndCredentials.
    @MainActor func testStoreBecomingUnreadableAfterUnlockKeepsCiphertextKeyAndCredentials() async throws {
        let deviceKey = try XCTUnwrap(VaultKey.get())
        let deviceKeyBefore = try XCTUnwrap(KeychainStore.data("mm-offline-vault"))
        let queue = try await lockedWithAQueuedEntry { Self.protocolFixture([AuthStubURLProtocol.self], key: deviceKey) }
        defer { AuthStubURLProtocol.reset(); VaultKey.delete() }
        try await NativeRefreshFixtures.unlockPinSession(fixture.tokens, pin: VMFixture.pin)
        let prepared = try await fixture.tokens.prepareRefresh(XCTUnwrap(fixture.tokens.refreshOwner()))
        XCTAssertNotNil(prepared)
        fixture.tokens.clearMemory()
        let before = fixture.tokens.pinSealedRefresh()
        let keyBefore = try XCTUnwrap(fixture.vault.key())
        let files = try FileManager.default.subpathsOfDirectory(atPath: fixture.directory.path).filter {
            var isDirectory: ObjCBool = false
            return FileManager.default.fileExists(atPath: fixture.directory.appendingPathComponent($0).path, isDirectory: &isDirectory) && !isDirectory.boolValue
        }
        let ciphertext = try files.map { try Data(contentsOf: fixture.directory.appendingPathComponent($0)) }
        let tokens = fixture.tokens
        AuthStubURLProtocol.respond { _ in
            // The request can start only AFTER REAL unlock installed the refresh and sealer.
            XCTAssertNotNil(tokens.refreshOwner())
            tokens.beforeCredentialRead = { throw CredentialStorageError() }
            return .init(status: 503, contentType: "application/json", body: "{}")
        }
        try await unlock()
        XCTAssertEqual(AuthStubURLProtocol.count(pathSuffix: "/auth/refresh"), 1)
        XCTAssertTrue(vm.locked)
        if case .LoggedOut = vm.auth { XCTFail("unavailable store signed out") }
        XCTAssertEqual(vm.pinError, "Couldn't read your saved sign-in. Try again.")
        for (path, bytes) in zip(files, ciphertext) {
            XCTAssertTrue(try Data(contentsOf: fixture.directory.appendingPathComponent(path)) == bytes)
        }
        XCTAssertTrue(fixture.vault.key()?.withUnsafeBytes { Data($0) } == keyBefore.withUnsafeBytes { Data($0) })
        XCTAssertTrue(KeychainStore.data("mm-offline-vault") == deviceKeyBefore)
        let queued = await queue.size()
        XCTAssertEqual(queued, 1)
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        tokens.beforeCredentialRead = {}
        XCTAssertTrue(tokens.pinSealedRefresh() == before)
        guard case .locked = tokens.loadCredentials() else { return XCTFail("sealed credentials lost") }
    }

    // TWIN: MainViewModelOfflineUnlockTest.retiredUnlockTailCannotRefreshCurrentCredentials.
    @MainActor func testRetiredUnlockTailCannotRefreshCurrentCredentials() async throws {
        _ = try await lockedWithAQueuedEntry()
        let proof = try fixture.tokens.beginUnlock()
        let bytes = try XCTUnwrap(PinLock.open(VMFixture.pin, proof.payload))
        try await fixture.tokens.unlockCredentials(String(decoding: bytes, as: UTF8.self), proof: proof, pin: VMFixture.pin)
        let owner = fixture.tokens.refreshOwner()
        let before = RecoveryURLProtocol.count("/auth/refresh")
        _ = await vm.finishUnlock(attempt: UInt64.max) { _ in XCTFail("a retired attempt changed the error") }
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/refresh"), before)
        XCTAssertTrue(fixture.tokens.refreshOwner() == owner)
        XCTAssertTrue(vm.locked)
    }

    @MainActor func testUnlockPredatingAnInstantBackgroundCannotReopenOnReturn() async throws {
        _ = try await lockedWithAQueuedEntry()
        vm.onAppForegrounded()
        vm.setLockTimeout(0)
        vm.unlockWithPin(VMFixture.pin)
        vm.onAppBackgrounded()
        vm.onAppForegrounded()
        try await Task.sleep(nanoseconds: 2_000_000_000)
        XCTAssertTrue(vm.locked)
        XCTAssertNil(fixture.tokens.refreshToken())
        XCTAssertFalse(vm.unlocking)
    }

    @MainActor func testSessionEndingRetiresPinUnlockBeforeSuspendedLogoutCleanup() async throws {
        _ = try await lockedWithAQueuedEntry()
        let before = RecoveryURLProtocol.count("/auth/refresh")
        RecoveryURLProtocol.route("/auth/refresh", .init(delay: 1))
        RecoveryURLProtocol.route("/auth/logout", .init(delay: 5))
        vm.unlockWithPin(VMFixture.pin)
        try await waitUntil(timeout: pinWait) { RecoveryURLProtocol.count("/auth/refresh") > before }
        vm.logout()
        try await Task.sleep(nanoseconds: 2_000_000_000)
        XCTAssertTrue(vm.locked, "the old unlock cannot reopen during logout cleanup")
        if case .LoggedIn = vm.auth { XCTFail("the old unlock published a session") }
        try await waitUntil(timeout: 10) { if case .LoggedOut = self.vm.auth { return true }; return false }
    }

    @MainActor func testPinSetupFinishingAfterInstantBackgroundLocksWidgets() async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: VMFixture.sealedRefresh, token_type: "bearer"))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
        vm.onAppForegrounded()
        vm.setLockTimeout(0)
        vm.enablePinLock(VMFixture.pin, nil)
        vm.onAppBackgrounded()
        try await waitUntil(timeout: pinWait) { self.vm.pinLockEnabled }
        XCTAssertTrue(vm.locked)
        XCTAssertFalse(WidgetSnapshotStore.read().canWrite(at: widgetEpochMs(Date())))
    }

    /// Home Screen quick actions carry condition names. With a lock armed they go when the
    /// app backgrounds and when the lock engages, and the shortcut task may publish them again only
    /// once unlocked and in front. TWIN: Android IdleLockVaultPlaintextTest
    /// .theArmedLockTakesTheLauncherShortcutLabelsWithIt.
    @MainActor func testTheArmedLockTakesTheLauncherShortcutLabelsWithIt() async throws {
        defer { UIApplication.shared.shortcutItems = [] }
        func publishHubShortcut() {
            UIApplication.shared.shortcutItems = [UIApplicationShortcutItem(
                type: "hub", localizedTitle: "Personal asthma title", localizedSubtitle: nil,
                icon: nil, userInfo: ["route": "hubs/a" as NSString])]
        }
        _ = try await lockedWithAQueuedEntry()
        XCTAssertFalse(vm.launcherShortcutsAllowed, "a locked app must not publish")
        vm.onAppForegrounded()
        try await unlock()
        XCTAssertFalse(vm.locked)
        XCTAssertTrue(vm.launcherShortcutsAllowed, "unlocked and in front: the task rebuilds them")
        publishHubShortcut()
        vm.onAppBackgrounded()
        XCTAssertEqual(UIApplication.shared.shortcutItems?.count ?? 0, 0, "backgrounding with a lock armed kept them")
        XCTAssertFalse(vm.launcherShortcutsAllowed)

        publishHubShortcut()
        vm.setLockTimeout(0) // already backgrounded: Instant is due, so this runs lockNow()
        XCTAssertTrue(vm.locked)
        XCTAssertEqual(UIApplication.shared.shortcutItems?.count ?? 0, 0, "lockNow() kept them")
        XCTAssertFalse(vm.launcherShortcutsAllowed)
    }

    /// No network at the unlock. The sealed refresh token, the vault and the queue survive,
    /// and the app opens from the snapshot.
    @MainActor func testAnOfflineUnlockOpensFromTheVault() async throws {
        let queue = try await lockedWithAQueuedEntry()
        RecoveryURLProtocol.route("/auth/refresh", .init(failure: .notConnectedToInternet))
        try await unlock()
        XCTAssertFalse(vm.locked, "an offline unlock stayed on the lock screen")
        XCTAssertNil(vm.pinError)
        guard case .LoggedIn(let saved) = vm.auth else { return XCTFail("an offline unlock signed out: \(vm.auth)") }
        XCTAssertEqual(saved.me.display_name, "Saved account")
        XCTAssertEqual(fixture.tokens.refreshToken(), VMFixture.sealedRefresh)
        XCTAssertTrue(fixture.tokens.pinLockArmed(), "the PIN lock was torn down")
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME), "the vault was wiped")
        let queued = await queue.size()
        XCTAssertEqual(queued, 1, "the unsent entry was deleted")
        // Nothing new was minted, so nothing is re-sealed: the sealed token is the one it was.
        let sealed = try XCTUnwrap(fixture.tokens.pinSealedRefresh())
        XCTAssertEqual(PinLock.open(VMFixture.pin, sealed).flatMap { try? CredentialRecord.decodeUnlocked(String(decoding: $0, as: UTF8.self), apiBase: Network.baseURL.absoluteString).refresh_token }, VMFixture.sealedRefresh)
    }

    /// A token mint slower than the unlock's deadline is the same situation: the network may be up,
    /// but it did not answer in time. (6 s is past the 4 s default, so the pre-fix run fails too.)
    @MainActor func testASlowUnlockRefreshOpensFromTheVault() async throws {
        let queue = try await lockedWithAQueuedEntry()
        vm.deadlines.session = 0.5
        RecoveryURLProtocol.route("/auth/refresh", .init(delay: 6))
        try await unlock()
        XCTAssertFalse(vm.locked)
        guard case .LoggedIn(let saved) = vm.auth else { return XCTFail("a slow unlock signed out: \(vm.auth)") }
        XCTAssertEqual(saved.me.display_name, "Saved account")
        XCTAssertEqual(fixture.tokens.refreshToken(), VMFixture.sealedRefresh)
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        let queued = await queue.size()
        XCTAssertEqual(queued, 1)
    }

    /// A 5xx from a proxy while the server restarts: not a rejection either.
    @MainActor func testA503OnTheUnlockRefreshOpensFromTheVault() async throws {
        _ = try await lockedWithAQueuedEntry()
        RecoveryURLProtocol.route("/auth/refresh", .init(status: 503, contentType: "text/html", body: "<h1>503</h1>"))
        try await unlock()
        guard case .LoggedIn = vm.auth else { return XCTFail("a 503 on the refresh signed out: \(vm.auth)") }
        XCTAssertEqual(fixture.tokens.refreshToken(), VMFixture.sealedRefresh)
    }

    /// The control: DossierMD refusing the refresh token (a JSON 401) still signs out.
    @MainActor func testARejectedRefreshStillSignsOut() async throws {
        _ = try await lockedWithAQueuedEntry()
        RecoveryURLProtocol.route("/auth/refresh", .init(status: 401, body: #"{"detail":"invalid"}"#))
        try await unlock()
        guard case .LoggedOut = vm.auth else { return XCTFail("a rejected refresh kept the session: \(vm.auth)") }
        XCTAssertNil(fixture.tokens.refreshToken())
    }

    /// A refresh token that merely aged out still signs out, but the snapshot and
    /// the unsent entry are held for the same user's next sign-in, and the sign-in form says so.
    /// Twin: Android `MainViewModelOfflineUnlockTest.anExpiredRefreshAtUnlockKeepsTheQueue`.
    @MainActor func testAnExpiredRefreshAtUnlockKeepsTheQueue() async throws {
        let queue = try await lockedWithAQueuedEntry()
        RecoveryURLProtocol.route("/auth/refresh", .init(
            status: 401, body: #"{"detail":{"code":"refresh_expired","message":"Please sign in again."}}"#
        ))
        try await unlock()
        guard case .LoggedOut = vm.auth else { return XCTFail("an expired refresh kept the session: \(vm.auth)") }
        XCTAssertEqual(vm.loginError, MainViewModel.sessionExpiredKeepsEntries)
        XCTAssertNil(fixture.tokens.refreshToken())
        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
        XCTAssertNil(fixture.vault.activeScope(), "held data must not be the active scope")
        let held = await OfflineQueue(baseDir: fixture.directory, key: fixture.vault.key, userId: "user-1").snapshot()
        XCTAssertEqual(held.count, 1, "the unsent entry was deleted")
        withExtendedLifetime(queue) {}
    }

    /// The same expiry when the hold could not record its marker (a full disk): `OfflineVault.hold`
    /// wiped the snapshot and the entry instead, so the sign-in form must not promise they are kept.
    /// `expireToLogin` asks the repository (`holdsOfflineDataForSignIn`) and says only that the
    /// session expired. Twin: Android
    /// `MainViewModelOfflineUnlockTest.anExpiredRefreshAtUnlockWhoseHoldWipedDoesNotSayTheQueueIsKept`.
    @MainActor func testAnExpiredRefreshAtUnlockWhoseHoldWipedDoesNotSayTheQueueIsKept() async throws {
        let queue = try await lockedWithAQueuedEntry()
        // A non-empty directory where held.json goes: the atomic write's rename cannot land.
        try FileManager.default.createDirectory(
            at: fixture.directory.appendingPathComponent("held.json").appendingPathComponent("blocker"),
            withIntermediateDirectories: true
        )
        RecoveryURLProtocol.route("/auth/refresh", .init(
            status: 401, body: #"{"detail":{"code":"refresh_expired","message":"Please sign in again."}}"#
        ))
        try await unlock()
        guard case .LoggedOut = vm.auth else { return XCTFail("an expired refresh kept the session: \(vm.auth)") }
        XCTAssertNil(fixture.vault.heldUser())
        XCTAssertEqual(vm.loginError, MainViewModel.sessionExpired)
        withExtendedLifetime(queue) {}
    }

    /// The sign-out confirmations count EVERY row signing out would delete — a row the server
    /// refused included, since it is deleted just the same.
    @MainActor func testTheSignOutLineCountsEveryRowSigningOutWouldDelete() async throws {
        let queue = try await lockedWithAQueuedEntry()
        let refused = OfflineQueue.PendingWrite(
            idempotencyKey: UUID().uuidString, kind: "dose", familyId: "family-1",
            pathSuffix: "doses", bodyJson: "{}", capturedAtEpochMs: 1_700_000_000_001
        )
        try await queue.enqueue(refused)
        try await queue.setFailure(refused.idempotencyKey, 422)
        let line = await vm.signOutQueueLine()
        XCTAssertEqual(line, "2 entries saved on this device have not been sent yet. Signing out deletes them.")
    }

    /// A new recovery phrase nobody has saved yet is lost with the login: it is said first, and it
    /// asks even when no entry waits. TWIN: Android FamilyKeyChangeTest.
    @MainActor func testTheSignOutLineNamesAnUnsavedRecoveryPhrase() async throws {
        FamilyKeyChange.shared.forget()
        defer { FamilyKeyChange.shared.forget() }
        let queue = try await lockedWithAQueuedEntry()
        for done in [false, true] {
            FamilyKeyChange.shared.publish(.init(
                familyId: "family-1", attemptId: "a", recoveryPhrase: "alpha bravo", done: done, userId: "user-1",
                bundle: .init(familyId: "family-1", keyEpoch: 2, dkStandard: Data(repeating: 1, count: 32),
                              dkPrivate: nil, privVaultSeed: nil, privVaultPrivateSeed: nil)
            ))
            let line = await vm.signOutQueueLine()
            XCTAssertEqual(
                line,
                KeyChangeCopy.SIGN_OUT + "\n\n1 entry saved on this device has not been sent yet. Signing out deletes it."
            )
        }
        for entry in await queue.snapshot() { try await queue.remove(entry.idempotencyKey) }
        let alone = await vm.signOutQueueLine()
        XCTAssertEqual(alone, KeyChangeCopy.SIGN_OUT)
        FamilyKeyChange.shared.forget()
        let none = await vm.signOutQueueLine()
        XCTAssertNil(none)
    }

    /// A file that cannot be opened is not "nothing waiting": the same line for every sign-out confirm,
    /// the change-email dialog and the lock screens.
    @MainActor func testTheSignOutLineSaysWhenTheEntriesCannotBeOpened() async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        let folder = fixture.directory.appendingPathComponent("user-1")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try Data([2, 0]).write(to: folder.appendingPathComponent("queue.bin"))
        let line = await vm.signOutQueueLine()
        XCTAssertEqual(line, QUEUE_CANNOT_OPEN_SIGN_OUT)
    }

    /// An online unlock mints a fresh pair, and the fresh refresh token is re-sealed under the
    /// PIN just typed — otherwise the at-rest token is the one sealed when the lock was turned on,
    /// and 30 days later every unlock is refused and signs the user out.
    @MainActor func testUnlockReSealsTheRefreshedToken() async throws {
        _ = try await lockedWithAQueuedEntry()
        vm.deadlines.session = pinWait // not about the deadline, and a busy machine can pass 4 s
        let duress = try XCTUnwrap(fixture.tokens.pinDuressBlob())
        try await unlock()
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("unlock failed: \(vm.auth)") }
        XCTAssertEqual(live.me.display_name, "Live account")
        XCTAssertEqual(fixture.tokens.refreshToken(), RecoveryURLProtocol.mintedRefresh)
        try await waitUntil(timeout: pinWait) {
            self.fixture.tokens.pinSealedRefresh().flatMap { PinLock.open(VMFixture.pin, $0) }
                .flatMap { try? CredentialRecord.decodeUnlocked(String(decoding: $0, as: UTF8.self), apiBase: Network.baseURL.absoluteString).refresh_token } == RecoveryURLProtocol.mintedRefresh
        }
        XCTAssertEqual(fixture.tokens.pinDuressBlob(), duress, "the duress blob was touched")
        XCTAssertTrue(fixture.tokens.pinLockArmed())
    }

    /// An unlock whose own mint misses the deadline opens from the vault, and the
    /// pair the recovery loop mints later is sealed under the PIN the unlock handed over. Before,
    /// only a mint inside the 4 s bound was re-sealed, so a user whose unlocks were all slow or
    /// offline kept the day-one token until it expired and the unlock wiped the queue. Twin:
    /// Android `MainViewModelOfflineUnlockTest.aSlowPinUnlockReSealsAtTheRecoveryLoopsMint`.
    @MainActor func testASlowPinUnlockReSealsAtTheRecoveryMint() async throws {
        _ = try await lockedWithAQueuedEntry()
        vm.onAppForegrounded() // the lock screen is on screen: recovery may run once it is gone
        vm.deadlines.session = 0.5
        RecoveryURLProtocol.route("/auth/refresh", .init(delay: 2))
        try await unlock()
        XCTAssertEqual(fixture.tokens.refreshToken(), VMFixture.sealedRefresh, "the unlock's own mint answered in time")
        guard case .LoggedIn = vm.auth else { return XCTFail("a slow unlock signed out: \(vm.auth)") }
        try await waitUntil(timeout: pinWait) {
            self.fixture.tokens.pinSealedRefresh().flatMap { PinLock.open(VMFixture.pin, $0) }
                .flatMap { try? CredentialRecord.decodeUnlocked(String(decoding: $0, as: UTF8.self), apiBase: Network.baseURL.absoluteString).refresh_token } == RecoveryURLProtocol.mintedRefresh
        }
        XCTAssertTrue(fixture.tokens.pinLockArmed())
    }

    /// The biometric half: the unlock's one Face ID released the lock key, and the pair its mint
    /// published is re-sealed under that key with a fresh nonce. Before, `enc_refresh` held the token
    /// sealed when the lock was turned on for ever, and 30 days later every unlock was refused and
    /// wiped the vault and the queue. Face ID needs a device, so the authed cipher is built through
    /// the DEBUG Cipher init and handed to `onUnlocked` as `AppLock.authenticate` would.
    @MainActor func testABiometricUnlockHoldsTheReleasedKeyAndReSealsTheMint() async throws {
        fixture = VMFixture.make()
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true } else { return false } }
        // Armed afterwards: a test run has no lock key in the Keychain, so a cold start would not
        // show the lock screen; the unlock below is the one `unlock()` hands over after Face ID.
        fixture.seedVault()
        let key = SymmetricKey(size: .bits256)
        let enabled = try AppLock.reseal(key, Data(VMFixture.sealedRefresh.utf8))
        fixture.tokens.setMemoryTokens("access", VMFixture.sealedRefresh)
        try! fixture.tokens.enableBiometric(enabled)
        fixture.tokens.clearMemory()

        vm.onUnlocked(authedCipher: AppLock.Cipher(mode: .decrypt, iv: try AppLock.ivOf(enabled), key: key), blob: enabled, proof: try fixture.tokens.beginUnlock())

        try await waitUntil(timeout: 30) {
            if case .LoggedIn = self.vm.auth { return !self.vm.unlocking } else { return false }
        }
        XCTAssertEqual(fixture.tokens.refreshToken(), RecoveryURLProtocol.mintedRefresh)
        let sealed = try XCTUnwrap(fixture.tokens.sealedRefresh())
        XCTAssertEqual(try CredentialRecord.decode(String(decoding: AppLock.open(key: key, sealed), as: UTF8.self), apiBase: Network.baseURL.absoluteString).refresh_token, RecoveryURLProtocol.mintedRefresh)
        XCTAssertNotEqual(try AppLock.ivOf(sealed), try AppLock.ivOf(enabled), "the re-seal reused the blob's nonce")
        XCTAssertTrue(fixture.tokens.biometricMode)
    }

    // MARK: - The notification shade

    private final class ShadeRecorder: @unchecked Sendable {
        private let lock = NSLock()
        private var value = 0
        private var delivered = Set(["delivered-reminder"])
        private var pending = Set(["pending-reminder"])
        func clear() {
            lock.lock(); defer { lock.unlock() }
            value += 1
            delivered.removeAll()
            pending.removeAll()
        }
        var count: Int { lock.lock(); defer { lock.unlock() }; return value }
        var isEmpty: Bool { lock.lock(); defer { lock.unlock() }; return delivered.isEmpty && pending.isEmpty }
    }

    /// Replace the OS boundary with seeded delivered/pending reminders and a call count.
    @MainActor private func countShadeClears() -> ShadeRecorder {
        let counter = ShadeRecorder()
        Reminders.clearShade = { counter.clear() }
        return counter
    }

    /// The duress PIN opens the empty decoy, so the shade must not keep the real account's reminders:
    /// a leftover "Take Levothyroxine · Maya" with a live ✓ Taken is itself the tell that the app was
    /// decoyed. Twin: Android `NotificationManagerCompat.cancelAll()` in the duress branch.
    @MainActor func testADuressUnlockClearsDeliveredReminders() async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        fixture.tokens.setMemoryTokens("access", VMFixture.sealedRefresh)
        try! fixture.tokens.enablePinLock(PinLock.seal(VMFixture.pin, Data(VMFixture.sealedRefresh.utf8)), PinLock.sealDuress(Self.duressPin))
        fixture.tokens.clearMemory()
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { self.vm.locked }
        let clears = countShadeClears()
        for folder in LocalPHI.folders {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try Data("duress fixture".utf8).write(to: folder.appendingPathComponent("fixture"))
        }
        let draft = WorkoutDraftData(familyId: "family-1", memberId: "member-1", day: "2026-10-12")
        try WorkoutDraftStore.save(try XCTUnwrap(WorkoutDraftStore.toJson(draft)), generation: LocalPHI.generation)
        vm.unlockWithPin(Self.duressPin)
        try await waitUntil(timeout: pinWait) { !self.vm.unlocking }
        guard case .LoggedOut = vm.auth else { return XCTFail("the duress PIN did not open the decoy: \(vm.auth)") }
        await vm.awaitReminderTeardown()
        XCTAssertEqual(clears.count, 1, "the decoy kept the real account's reminders in the shade")
        XCTAssertTrue(clears.isEmpty, "duress must remove delivered and pending reminders")
        XCTAssertNil(WorkoutDraftStore.load())
        for folder in LocalPHI.folders {
            XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: folder.path), [])
        }
    }

    /// iOS can stop the app with an original open, and then nothing deletes its file until the next start.
    @MainActor func testAStartDeletesAnOriginalLeftByAStoppedApp() throws {
        let left = LocalPHI.documents.appendingPathComponent("left-behind/report.bin")
        try FileManager.default.createDirectory(at: left.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("original".utf8).write(to: left)
        fixture = VMFixture.make()
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        XCTAssertFalse(FileManager.default.fileExists(atPath: left.path))
    }

    /// The lock takes the page that would delete an opened original, so it deletes the file itself,
    /// and a download that was still running can't write one behind the lock screen.
    @MainActor func testALockDeletesOpenedOriginalsAndRefusesALateOne() async throws {
        _ = try await lockedWithAQueuedEntry()
        RecoveryURLProtocol.route("/auth/refresh", .init(failure: .notConnectedToInternet))
        try await unlock()
        let generation = LocalPHI.documentsGeneration
        let session = LocalPHI.generation
        let opened = try DecryptedFile(name: "report.bin", bytes: Data("original".utf8), generation: generation)
        XCTAssertTrue(FileManager.default.fileExists(atPath: opened.url.path))
        vm.setLockTimeout(0)

        vm.onAppBackgrounded()

        XCTAssertTrue(vm.locked)
        XCTAssertFalse(FileManager.default.fileExists(atPath: opened.url.path))
        XCTAssertThrowsError(try DecryptedFile(name: "late.bin", bytes: Data("late".utf8), generation: generation))
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: LocalPHI.documents.path), [])
        XCTAssertEqual(LocalPHI.generation, session, "a lock is not a sign-out: an unfinished workout stays")
        await vm.awaitReminderTeardown()
    }

    @MainActor func testInstantLocksOnBackgroundBeforeAnyForegroundEvent() async throws {
        _ = try await lockedWithAQueuedEntry()
        RecoveryURLProtocol.route("/auth/refresh", .init(failure: .notConnectedToInternet))
        try await unlock()
        XCTAssertFalse(vm.locked)
        vm.setLockTimeout(0)
        let clears = countShadeClears()

        vm.onAppBackgrounded()

        XCTAssertTrue(vm.locked)
        await vm.awaitReminderTeardown()
        XCTAssertEqual(clears.count, 1, "Instant lock must clear through one owner")
        XCTAssertTrue(clears.isEmpty, "lock must remove delivered and pending reminders")
        XCTAssertNil(fixture.tokens.refreshToken())
        XCTAssertEqual(WidgetSnapshotStore.read().mode(at: widgetEpochMs(Date()), onLockScreen: true), .LOCKED)
    }

    /// Twin: Android MainViewModelOfflineUnlockTest.anUnlockFinishingInBackgroundKeepsTheWidgetLockDeadline.
    @MainActor func testAnUnlockFinishingInBackgroundKeepsTheWidgetLockDeadline() async throws {
        _ = try await lockedWithAQueuedEntry()
        RecoveryURLProtocol.route("/auth/refresh", .init(failure: .notConnectedToInternet))
        vm.setLockTimeout(0)
        vm.onAppBackgrounded()

        try await unlock()

        let snapshot = WidgetSnapshotStore.read()
        let due = try XCTUnwrap(snapshot.lockDueAtMs)
        XCTAssertLessThanOrEqual(due, widgetEpochMs(Date()))
        XCTAssertEqual(snapshot.mode(at: widgetEpochMs(Date()), onLockScreen: true), .LOCKED)
    }

    /// TokenStore retirement owns the clear; finishing the logged-out UI must not clear again.
    /// Twin: Android `cancelAll()` on the logged-out end.
    @MainActor func testSigningOutClearsDeliveredReminders() async throws {
        _ = try await lockedWithAQueuedEntry()
        try await unlock()
        guard case .LoggedIn = vm.auth else { return XCTFail("unlock failed: \(vm.auth)") }
        let clears = countShadeClears()
        vm.logout()
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true } else { return false } }
        await vm.awaitReminderTeardown()
        XCTAssertEqual(clears.count, 1, "signing out left the reminders in the shade")
        XCTAssertTrue(clears.isEmpty, "sign-out must remove delivered and pending reminders")
    }

    @MainActor func testFamilyRoundtripClearsRemindersOncePerChangedScope() async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: VMFixture.sealedRefresh))
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }

        for familyId in ["family-2", "family-1"] {
            let clears = countShadeClears()
            fixture.tokens.addShownNotificationIds(["old-reminder"])
            RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Account")
                .replacingOccurrences(of: "family-1", with: familyId)))
            try await vm.adoptErasedFamilySession()
            await vm.awaitReminderTeardown()
            guard case .LoggedIn(let session) = vm.auth else { return XCTFail("family adoption signed out") }
            XCTAssertEqual(session.activeFamilyId, familyId)
            XCTAssertEqual(clears.count, 1, "a changed family must clear through one owner")
            XCTAssertTrue(clears.isEmpty, "family change must remove delivered and pending reminders")
            XCTAssertEqual(fixture.tokens.shownNotificationIds(), [])

            try await vm.adoptErasedFamilySession()
            await vm.awaitReminderTeardown()
            XCTAssertEqual(clears.count, 1, "refreshing the same scope must not clear again")
        }
    }

    private static let duressPin = "135790"

    // MARK: - A password change with the lock on

    private static let postChange = "post.change.token"

    /// The change's pair, published into the unlocked session. With the lock on the live tokens are in
    /// memory only, so unless the publish re-seals the new refresh token, the blob at rest keeps the
    /// pre-change one, which the `token_version` bump revoked: the next lock and unlock is then refused
    /// and signs the user out, wiping the vault and the unsent queue.
    @MainActor private func changePassword() async throws {
        RecoveryURLProtocol.route(CHANGE_PASSWORD_PATH, .init(
            body: #"{"access_token":"post.change.access","refresh_token":"\#(Self.postChange)","token_type":"bearer"}"#
        ))
        try await fixture.repository.changePasswordForTest()
        XCTAssertEqual(fixture.tokens.refreshToken(), Self.postChange)
    }

    @MainActor private func assertTheSessionAndItsDataSurvived(_ queue: OfflineQueue) async throws {
        guard case .LoggedIn = vm.auth else { return XCTFail("the unlock after a password change signed out: \(vm.auth)") }
        XCTAssertEqual(fixture.tokens.refreshToken(), RefreshGateURLProtocol.minted, "the unlock did not refresh with the post-change token")
        let queued = await queue.size()
        XCTAssertEqual(queued, 1, "the unsent entry was deleted")
        XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1")
        XCTAssertEqual(fixture.vault.activeScope()?.family, "family-1")
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME), "the vault was wiped")
    }

    /// PIN: the PIN the unlock verified is held for the session, and the change's refresh token is
    /// sealed under it off the main thread. The next lock and unlock sends that token, which is the
    /// only one the server still accepts.
    @MainActor func testAPinLockedPasswordChangeSurvivesTheNextLockAndUnlock() async throws {
        let queue = try await lockedWithAQueuedEntry(Self.gatedFixture)
        try await unlock()
        guard case .LoggedIn = vm.auth else { return XCTFail("unlock failed: \(vm.auth)") }

        try await changePassword()

        try await waitUntil(timeout: pinWait) {
            self.fixture.tokens.pinSealedRefresh().flatMap { PinLock.open(VMFixture.pin, $0) }
                .flatMap { try? CredentialRecord.decodeUnlocked(String(decoding: $0, as: UTF8.self), apiBase: Network.baseURL.absoluteString).refresh_token } == Self.postChange
        }

        vm.setLockTimeout(0)
        vm.onAppBackgrounded()
        vm.onAppForegrounded()
        XCTAssertTrue(vm.locked, "the idle lock did not engage")
        RefreshGateURLProtocol.accept(Self.postChange)
        try await unlock()

        XCTAssertFalse(vm.locked)
        try await assertTheSessionAndItsDataSurvived(queue)
    }

    /// Biometric: the key the unlock's Face ID released re-seals the change's refresh token at once.
    /// The key is injected as in `testABiometricUnlockHoldsTheReleasedKeyAndReSealsTheMint`; the
    /// lock is the token store's half of the idle lock (`lockNow` is private, and the view model does
    /// not know about a lock armed after its cold start).
    @MainActor func testABiometricLockedPasswordChangeSurvivesTheNextLockAndUnlock() async throws {
        fixture = Self.gatedFixture()
        vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true } else { return false } }
        fixture.seedVault()
        let queue = fixture.vault.queue("user-1")
        try await queue.enqueue(OfflineQueue.PendingWrite(
            idempotencyKey: UUID().uuidString, kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: #"{"metric_type":"weight","value":70}"#,
            capturedAtEpochMs: Int64(Date().timeIntervalSince1970 * 1000)
        ))
        let key = SymmetricKey(size: .bits256)
        let enabled = try AppLock.reseal(key, Data(VMFixture.sealedRefresh.utf8))
        fixture.tokens.setMemoryTokens("access", VMFixture.sealedRefresh)
        try! fixture.tokens.enableBiometric(enabled)
        fixture.tokens.clearMemory()
        vm.onUnlocked(authedCipher: AppLock.Cipher(mode: .decrypt, iv: try AppLock.ivOf(enabled), key: key), blob: enabled, proof: try fixture.tokens.beginUnlock())
        try await waitUntil(timeout: 30) {
            if case .LoggedIn = self.vm.auth { return !self.vm.unlocking } else { return false }
        }

        try await changePassword()
        let sealed = try XCTUnwrap(fixture.tokens.sealedRefresh())
        XCTAssertEqual(try CredentialRecord.decode(String(decoding: AppLock.open(key: key, sealed), as: UTF8.self), apiBase: Network.baseURL.absoluteString).refresh_token, Self.postChange)

        fixture.tokens.clearMemory()
        RefreshGateURLProtocol.accept(Self.postChange)
        vm.onUnlocked(authedCipher: AppLock.Cipher(mode: .decrypt, iv: try AppLock.ivOf(sealed), key: key), blob: sealed, proof: try fixture.tokens.beginUnlock())
        try await waitUntil(timeout: 30) {
            if case .LoggedOut = self.vm.auth { return true }
            return self.fixture.tokens.refreshToken() == RefreshGateURLProtocol.minted
        }

        try await assertTheSessionAndItsDataSurvived(queue)
    }

    /// ``VMFixture/make()`` with ``RefreshGateURLProtocol`` in front of ``RecoveryURLProtocol``.
    private static func gatedFixture() -> VMFixture {
        protocolFixture([RefreshGateURLProtocol.self, RecoveryURLProtocol.self])
    }

    private static func protocolFixture(_ protocols: [AnyClass], key: SymmetricKey? = nil) -> VMFixture {
        let tokens = TokenStore()
        tokens.clear()
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let vaultKey = key ?? SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory) { vaultKey }
        let session = RecoveryURLProtocol.session(protocols)
        let repository = DossierMDRepository(
            api: OfflineFallbackApi(tokens: tokens, session: session, vault: vault),
            rawApi: ApiService(tokens: tokens, session: session), tokens: tokens, vault: vault
        )
        return VMFixture(directory: directory, tokens: tokens, vault: vault, repository: repository)
    }
}

/// A server after a password change: once told which refresh token it still ``accept(_:)``s, it answers
/// `/auth/refresh` for that one token and refuses every other with DossierMD's JSON 401 `revoked`.
/// Until then, and for every other request, ``RecoveryURLProtocol`` answers.
final class RefreshGateURLProtocol: URLProtocol {
    static let minted = "gate.refresh.token"
    private static let lock = NSLock()
    private static var accepted: String?

    static func accept(_ token: String?) {
        lock.lock(); defer { lock.unlock() }
        accepted = token
    }

    override class func canInit(with request: URLRequest) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return accepted != nil && request.url?.path.hasSuffix("/auth/refresh") == true
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.lock.lock()
        let accepted = Self.accepted
        Self.lock.unlock()
        let sent = (try? JSONSerialization.jsonObject(with: Self.body(of: request)) as? [String: Any])?["refresh_token"] as? String
        let (status, body) = sent != nil && sent == accepted
            ? (200, #"{"access_token":"gate.access","refresh_token":"\#(Self.minted)","token_type":"bearer"}"#)
            : (401, #"{"detail":{"code":"revoked","message":"Please sign in again."}}"#)
        let response = HTTPURLResponse(
            url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "application/json"]
        )!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}

    /// URLSession hands a protocol the body as a stream, not as `httpBody`.
    private static func body(of request: URLRequest) -> Data {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while true {
            let read = stream.read(&buffer, maxLength: buffer.count)
            if read <= 0 { break }
            data.append(buffer, count: read)
        }
        return data
    }
}
