import Combine
import CryptoKit
import XCTest
@testable import DossierMD

/// Real view-model/repository over an isolated URLSession transport; twins of Android recovery tests.
///
/// setUp/tearDown are nonisolated and hop to the main actor, and each test is `@MainActor … async`:
/// a `@MainActor override` of XCTestCase's nonisolated setUp/tearDown does not compile everywhere.
final class OfflineRecoveryTests: XCTestCase {
    private var fixture: VMFixture!
    private var repository: DossierMDRepository! { fixture?.repository }
    private var vm: MainViewModel!

    @MainActor private func openOffline() async throws {
        RecoveryURLProtocol.configure(status: 503)
        fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        fixture.seedVault()
        // Suppress OS permission/background jobs, not recovery transport or publication.
        vm = MainViewModel(repo: repository, startBackgroundWork: false)
        try await waitUntil {
            if case .LoggedIn = self.vm.auth { return OfflineState.shared.offline }
            return false
        }
    }

    override func setUp() async throws {
        executionTimeAllowance = 600 // several waits of up to `pinWait`
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.now = { Date() }
            OfflineState.shared.markOnline()
        }
    }

    override func tearDown() async throws {
        await MainActor.run {
            vm?.onAppBackgrounded()
            fixture?.tearDown()
        }
        await RecoveryURLProtocol.cancelAll()
        await MainActor.run {
            OfflineState.shared.now = { Date() }
            OfflineState.shared.markOnline()
            RecoveryURLProtocol.reset()
        }
    }

    // TWIN: Android MainViewModelOfflineRecoveryTest.answeredFlag404CannotRestoreSavedEnablement.
    @MainActor func testAnsweredFlag404CannotRestoreSavedEnablement() async throws {
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        fixture.seedVault()
        fixture.vault.write("user-1", "family-1", VaultDatasets.FEATURE_FLAGS, #"{"genetics":true}"#)
        fixture.vault.write("user-1", "family-1", VaultDatasets.RECORDS, #"{"rows":[],"complete":true}"#)
        try fixture.vault.queue("user-1").enqueueNow(.init(idempotencyKey: "flag-refusal", kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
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
        vm = MainViewModel(repo: repository, startBackgroundWork: false)
        try await waitUntil {
            if case .LoggedIn = self.vm.auth { return true }
            return self.vm.restoreError != nil
        }
        guard case .Loading = vm.auth else { return XCTFail("An answered policy refusal reopened saved enablement") }
        XCTAssertEqual(vm.restoreError, "Couldn't check which pages are available. Try again.")
        XCTAssertTrue(repository.hasSession())
        XCTAssertTrue(before == (try snapshot()), "A policy refusal must preserve encrypted snapshots and queued writes")
        XCTAssertEqual(RecoveryURLProtocol.count("/usage"), 0)
        XCTAssertEqual(RecoveryURLProtocol.count("/measurements"), 0)
    }

    // TWIN: Android MainViewModelOfflineRecoveryTest.answeredFlag404RetiresRecoveredEnablement.
    @MainActor func testAnsweredFlag404RetiresRecoveredEnablement() async throws {
        RecoveryURLProtocol.configure(status: 503)
        fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        fixture.seedVault()
        fixture.vault.write("user-1", "family-1", VaultDatasets.FEATURE_FLAGS, #"{"genetics":true}"#)
        try fixture.vault.queue("user-1").enqueueNow(.init(idempotencyKey: "flag-recovery", kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
        vm = MainViewModel(repo: repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedIn = self.vm.auth { return true }; return false }
        guard case .LoggedIn(let saved) = vm.auth else { return XCTFail("Saved session did not open") }
        XCTAssertTrue(saved.flag("genetics"))
        func snapshot() throws -> [String: Data] {
            let files = FileManager.default.enumerator(at: fixture.directory, includingPropertiesForKeys: [.isRegularFileKey])!
            var result: [String: Data] = [:]
            for case let url as URL in files where (try url.resourceValues(forKeys: [.isRegularFileKey])).isRegularFile == true {
                result[url.path] = try Data(contentsOf: url)
            }
            return result
        }
        let before = try snapshot()
        RecoveryURLProtocol.configure(status: 200)
        RecoveryURLProtocol.route("/feature-flags", .init(status: 404, body: #"{"detail":"feature not available"}"#))
        vm.onAppForegrounded(); vm.reloadSession()
        try await waitUntil {
            if case .LoggedIn(let session) = self.vm.auth { return session.flagResolution == .error }
            return false
        }
        guard case .LoggedIn(let current) = vm.auth else { return XCTFail("Policy refusal ended session") }
        XCTAssertFalse(current.flag("genetics"))
        XCTAssertFalse(current.featureFlagsLive)
        XCTAssertTrue(repository.hasSession())
        XCTAssertTrue(before == (try snapshot()), "A policy refusal must preserve encrypted snapshots and queued writes")
        XCTAssertEqual(RecoveryURLProtocol.count("/measurements"), 0)
    }

    // TWIN: Android MainViewModelOfflineRecoveryTest.recoveryKeepsOfflineUntilSessionAdoptionFinishes.
    @MainActor func testOnlineSignalObservesTheAdoptedSession() async throws {
        try await openOffline()
        let fresh = String(RecoveryURLProtocol.me("Adopted account").dropLast()) + #", "date_style":"mdy"}"#
        RecoveryURLProtocol.configure(status: 200)
        RecoveryURLProtocol.route("/me", .init(body: fresh))
        var onlineNames: [String] = []
        var onlineStyles: [String] = []
        let observation = OfflineState.shared.$offline.dropFirst().filter { !$0 }.sink { _ in
            if case .LoggedIn(let session) = self.vm.auth {
                onlineNames.append(session.me.display_name)
            } else {
                onlineNames.append("No adopted session")
            }
            onlineStyles.append(DateFormatPrefs.dateStyle)
        }
        defer { observation.cancel() }
        vm.onAppForegrounded()
        vm.reloadSession()
        try await waitUntil { !onlineNames.isEmpty }
        XCTAssertEqual(onlineNames, ["Adopted account"])
        XCTAssertEqual(onlineStyles, ["mdy"])
    }

    // TWIN: Android MainViewModelOfflineRecoveryTest.emptyRestoreFinishesItsOwnSessionCleanup.
    @MainActor func testEmptyRestoreFinishesItsOwnSessionCleanup() async throws {
        fixture = VMFixture.make()
        fixture.tokens.clear()
        vm = MainViewModel(repo: repository, startBackgroundWork: false)
        try await waitUntil { if case .LoggedOut = self.vm.auth { return true }; return false }
        XCTAssertNil(vm.restoreError)
        XCTAssertFalse(vm.unlocking)
        XCTAssertNil(fixture.tokens.accessToken())
        XCTAssertNil(fixture.tokens.refreshToken())
        XCTAssertEqual(RecoveryURLProtocol.count("/me"), 0)
    }

    // TWIN: Android MainViewModelOfflineRecoveryTest.styleSavePreservesRecoveryDatasetPublication.
    @MainActor func testStyleSavePreservesRecoveryDatasetPublication() async throws {
        try await openOffline()
        let initial = String(RecoveryURLProtocol.me("Format").dropLast()) + #", "country":"GB","timezone":"UTC"}"#
        RecoveryURLProtocol.route("/me", .init(body: initial))
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route("/measurements", .init(body: "[]", gate: gate))
        vm.onAppForegrounded(); vm.reloadSession()
        try await waitUntil { gate.isPending }
        XCTAssertNil(fixture.vault.read("user-1", "family-1", VaultDatasets.MEASUREMENTS))
        let styled = String(initial.dropLast()) + #", "date_style":"mdy"}"#
        RecoveryURLProtocol.route("/me", .init(body: styled))
        vm.updateDateStyle("mdy")
        try await waitUntil { self.vm.formatSaveReceipt == "Saved" }
        XCTAssertTrue(gate.isPending)
        XCTAssertNil(fixture.vault.read("user-1", "family-1", VaultDatasets.MEASUREMENTS))
        gate.release()
        try await waitUntil { self.fixture.vault.read("user-1", "family-1", VaultDatasets.MEASUREMENTS) != nil }
        XCTAssertEqual(fixture.vault.read("user-1", "family-1", VaultDatasets.MEASUREMENTS)?.json, "[]")
        let stored = try XCTUnwrap(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        XCTAssertEqual(try JSONDecoder().decode(Me.self, from: Data(stored.json.utf8)).date_style, "mdy")
    }

    @MainActor func testInviteeRoleUpdatesWithoutChangingActivePerson() async throws {
        try await openOffline()
        guard case .LoggedIn(let initial) = vm.auth else { return XCTFail("session not restored") }
        ActivePerson.shared.bindScope(PersonSelectionScope(userId: initial.me.id, familyId: initial.activeFamilyId))
        ActivePerson.shared.memberId = "child"
        defer { ActivePerson.shared.clear() }
        let waitingMe = RecoveryURLProtocol.me("Waiting").replacingOccurrences(of: "\"role\":\"owner\"", with: "\"role\":\"viewer\",\"pending_role\":\"admin\"")
        RecoveryURLProtocol.route("/me", .init(body: waitingMe))
        vm.onAppForegrounded()
        vm.reloadSession()
        try await waitUntil {
            if case .LoggedIn(let session) = self.vm.auth { return session.me.display_name == "Waiting" && !OfflineState.shared.offline }
            return false
        }
        // Both resolution paths: confirmed admin, then a pending viewer whose decline clears
        // the waiting role while their actual role stays viewer.
        for (step, role, pending) in [(1, "admin", ""), (2, "viewer", "owner"), (3, "viewer", "")] {
            let unitRole = "\"role\":\"\(role)\"" + (pending.isEmpty ? "" : ",\"pending_role\":\"\(pending)\"")
            let me = RecoveryURLProtocol.me("Step \(step)").replacingOccurrences(of: "\"role\":\"owner\"", with: unitRole)
            RecoveryURLProtocol.route("/me", .init(body: me))
            applyMainShellRealtimeResource("profile", notifications: {}, reloadSession: vm.reloadSession, measurements: {})
            try await waitUntil {
                if case .LoggedIn(let session) = self.vm.auth {
                    return session.role == role && session.me.display_name == "Step \(step)" &&
                        session.me.units.first?.pending_role == (pending.isEmpty ? nil : pending) && !OfflineState.shared.offline
                }
                return false
            }
            XCTAssertEqual(ActivePerson.shared.memberId, "child")
        }
    }

    @MainActor func testForegroundDetectsServerReturnWithoutAnotherLifecycleEvent() async throws {
        try await openOffline()
        vm.onAppForegrounded()
        try await Task.sleep(nanoseconds: 200_000_000)
        RecoveryURLProtocol.configure(status: 200)
        try await waitUntil {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return !OfflineState.shared.offline && live.me.display_name == "Live account"
        }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.me.display_name, "Live account")
    }

    @MainActor func testRepeatedRetriesAllowSlowSessionAndDoNotOverlap() async throws {
        try await openOffline()
        RecoveryURLProtocol.configure(status: 200, delay: 4.5)
        vm.onAppForegrounded()
        for _ in 0..<5 { vm.reloadSession() }
        try await waitUntil {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return !OfflineState.shared.offline && live.me.display_name == "Live account"
        }
        XCTAssertEqual(RecoveryURLProtocol.peakMeRequests, 1)
    }

    // TWIN: Android MainViewModelOfflineRecoveryTest.aReloadEndedByAnotherReadIsTriedAgain.
    @MainActor func testAReloadEndedByAnotherReadIsTriedAgain() async throws {
        for offline in [true, false] {
            try await openOffline()
            if !offline { OfflineState.shared.markOnline() }
            let gate = RecoveryResponseGate()
            defer { gate.release() }
            RecoveryURLProtocol.configure(status: 200)
            RecoveryURLProtocol.route("/feature-flags", .init(body: "{}", gate: gate), .init(body: "{}"))
            vm.onAppForegrounded(); vm.reloadSession()
            try await waitUntil { gate.isPending }
            repository.invalidateFeatureFlags()
            gate.release()
            try await waitUntil {
                guard case .LoggedIn(let live) = self.vm.auth else { return false }
                return !OfflineState.shared.offline && live.me.display_name == "Live account"
            }
            vm.onAppBackgrounded()
            fixture.tearDown()
            await RecoveryURLProtocol.cancelAll()
            RecoveryURLProtocol.reset()
        }
    }

    @MainActor func testMissingAccessIsMintedBeforeRecoveryRead() async throws {
        try await openOffline()
        try NativeRefreshFixtures.armPinSession(repository.tokens, pair: TokenPair(access_token: "access", refresh_token: "sealed-refresh"))
        try await NativeRefreshFixtures.unlockPinSession(repository.tokens)
        guard case .refreshOnly = repository.tokens.credentialState() else { return XCTFail("expected refresh-only unlock") }
        XCTAssertTrue(repository.tokens.rotationReady(try XCTUnwrap(repository.tokens.refreshOwner())))
        RecoveryURLProtocol.configure(status: 200)
        vm.onAppForegrounded()
        try await waitUntil {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return !OfflineState.shared.offline && live.me.display_name == "Live account"
        }
        XCTAssertEqual(repository.tokens.accessToken(), "new-access")
        try await NativeRefreshFixtures.unlockPinSession(repository.tokens)
        guard case .refreshOnly = repository.tokens.credentialState() else { return XCTFail("successor not recoverable") }
        XCTAssertTrue(repository.tokens.refreshToken() == RecoveryURLProtocol.mintedRefresh)
        XCTAssertTrue(repository.tokens.rotationReady(try XCTUnwrap(repository.tokens.refreshOwner())))
    }

    @MainActor func testRecoveryVersionChangesOnlyForRealReturnOnline() async {
        let state = OfflineState.shared
        state.markOnline()
        let before = state.recoveryVersion
        state.markOnline()
        XCTAssertEqual(state.recoveryVersion, before)
        state.markOffline(1234)
        state.markOnline()
        XCTAssertEqual(state.recoveryVersion, before + 1)
    }

    @MainActor func testBackgroundCancelsSlowRecoveryAndForegroundRetries() async throws {
        try await openOffline()
        RecoveryURLProtocol.configure(status: 200, delay: 0.5)
        vm.onAppForegrounded()
        try await Task.sleep(nanoseconds: 100_000_000)
        vm.onAppBackgrounded()
        try await Task.sleep(nanoseconds: 700_000_000)
        XCTAssertTrue(OfflineState.shared.offline)
        guard case .LoggedIn(let saved) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(saved.me.display_name, "Saved account")
        RecoveryURLProtocol.configure(status: 200)
        vm.onAppForegrounded()
        try await waitUntil {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return !OfflineState.shared.offline && live.me.display_name == "Live account"
        }
    }

    @MainActor func testLogoutCannotBeUndoneBySlowRecovery() async throws {
        try await openOffline()
        RecoveryURLProtocol.configure(status: 200, delay: 0.5)
        vm.onAppForegrounded()
        try await Task.sleep(nanoseconds: 100_000_000)
        vm.logout()
        try await Task.sleep(nanoseconds: 700_000_000)
        guard case .LoggedOut = vm.auth else { return XCTFail("old account was reopened") }
        XCTAssertFalse(repository.hasSession())
    }

    /// One repository per process. A HealthKit launch builds it (GlucoseObserver) before the
    /// view model exists; a second one meant two token stores, whose refresh flights and session
    /// generations never met, and two vault instances over the same queue file.
    func testTheProcessHasOneRepository() {
        XCTAssertTrue(MainViewModel.makeDefaultRepository() === MainViewModel.makeDefaultRepository())
    }

    func testCancelledSnapshotGuardCannotPublishAfterWipe() {
        let guardOwner = VaultRefreshGuard()
        var published = false
        guardOwner.cancel()
        guardOwner.publish { published = true }
        XCTAssertFalse(published)
    }

    // MARK: - Only DossierMD's own 403 ends the session

    /// A hotel portal answers the recovery read with its own HTML sign-in page as a 403. That is
    /// not DossierMD refusing the session, and signing out on it wiped the vault and the unsent
    /// queue on the network the user most needs them on (OfflinePolicy.isApiRejection).
    @MainActor func testAnHtml403DuringRecoveryKeepsTheSessionAndVault() async throws {
        try await openOffline()
        let before = RecoveryURLProtocol.count("/me")
        RecoveryURLProtocol.route("/me", .init(status: 403, contentType: "text/html", body: "<html>Hotel Wi-Fi</html>"))
        vm.onAppForegrounded()
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        try await Task.sleep(nanoseconds: 300_000_000)
        guard case .LoggedIn(let saved) = vm.auth else { return XCTFail("a portal's HTML 403 signed the user out") }
        XCTAssertEqual(saved.me.display_name, "Saved account")
        XCTAssertTrue(repository.hasSession())
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME), "the vault was wiped")
    }

    /// The control: DossierMD's own JSON 403 still ends the session.
    @MainActor func testAJson403DuringRecoveryStillSignsOut() async throws {
        try await openOffline()
        RecoveryURLProtocol.route("/me", .init(status: 403, body: #"{"detail":"account disabled"}"#))
        vm.onAppForegrounded()
        try await waitUntil {
            if case .LoggedOut = self.vm.auth { return true }
            return false
        }
        XCTAssertFalse(repository.hasSession())
    }

    /// The same portal on the unlock's token mint (the refresh POST): the unlock must open from the
    /// vault, not sign out. Needs both the repository's `isApiRejection` (refreshAccess → .offline)
    /// and the unlock rule (finishUnlock tests the refresh token, not the access token).
    @MainActor func testAnHtml403OnUnlockRefreshOpensFromTheVault() async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        fixture.armPinLock(VMFixture.pin, refresh: VMFixture.sealedRefresh)
        RecoveryURLProtocol.route("/auth/refresh", .init(status: 403, contentType: "text/html", body: "<html>Sign in</html>"))
        vm = MainViewModel(repo: repository, startBackgroundWork: false)
        try await waitUntil { self.vm.locked }
        vm.unlockWithPin(VMFixture.pin)
        try await waitUntil(timeout: pinWait) { !self.vm.unlocking }
        XCTAssertFalse(vm.locked)
        guard case .LoggedIn(let saved) = vm.auth else { return XCTFail("signed out on a portal's HTML 403") }
        XCTAssertEqual(saved.me.display_name, "Saved account")
        XCTAssertEqual(repository.tokens.refreshToken(), VMFixture.sealedRefresh)
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
    }

    // MARK: - The exit dwell

    /// The first automatic answer may not end an episode younger than the dwell; the loop waits it
    /// out and reads again, so the exit rests on an answer from after it.
    @MainActor func testRecoveryWaitsOutTheDwellBeforeReturningOnline() async throws {
        let clock = FrozenClock()
        OfflineState.shared.now = { clock.now }
        try await openOffline()
        RecoveryURLProtocol.configure(status: 200)
        let before = RecoveryURLProtocol.count("/me")
        vm.onAppForegrounded()
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertTrue(OfflineState.shared.offline, "an automatic answer ended the episode inside the dwell")
        guard case .LoggedIn(let saved) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(saved.me.display_name, "Saved account", "the live session was adopted inside the dwell")
        let answeredInsideTheDwell = RecoveryURLProtocol.count("/me")
        clock.now = clock.now.addingTimeInterval(OfflineState.minDwell + 0.1)
        vm.reloadSession() // any wake: the loop re-checks the dwell, finds it passed, and reads again
        try await waitUntil {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return !OfflineState.shared.offline && live.me.display_name == "Live account"
        }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.me.display_name, "Live account")
        XCTAssertGreaterThan(RecoveryURLProtocol.count("/me"), answeredInsideTheDwell, "the exit did not re-read")
    }

    /// Recovery has a live answer inside the dwell when something else ends the episode, and no later
    /// read succeeds.
    @MainActor private func anotherReadEndsTheEpisodeInsideTheDwell(_ meanwhile: () -> Void = {}) async throws {
        let clock = FrozenClock()
        OfflineState.shared.now = { clock.now }
        try await openOffline()
        RecoveryURLProtocol.configure(status: 200)
        let before = RecoveryURLProtocol.count("/usage")
        vm.onAppForegrounded()
        try await waitUntil { RecoveryURLProtocol.count("/usage") > before }
        try await Task.sleep(nanoseconds: 500_000_000)
        XCTAssertTrue(OfflineState.shared.offline)
        RecoveryURLProtocol.configure(status: 503)
        meanwhile()
        OfflineState.shared.markOnline()
    }

    /// Twin: Android anAnswerInsideTheDwellIsUsedWhenSomethingElseEndsTheEpisode.
    @MainActor func testAnAnswerInsideTheDwellIsUsedWhenSomethingElseEndsTheEpisode() async throws {
        try await anotherReadEndsTheEpisodeInsideTheDwell()
        try await waitUntil {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return live.me.display_name == "Live account"
        }
    }

    /// Twin: Android aReloadAskedForInsideTheDwellIsReadAgain.
    @MainActor func testAReloadAskedForInsideTheDwellIsReadAgain() async throws {
        try await anotherReadEndsTheEpisodeInsideTheDwell {
            RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Changed account")))
            self.vm.reloadSession()
        }
        try await waitUntil {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return live.me.display_name == "Changed account"
        }
    }

    /// The banner's Retry is the user asking: it lifts the dwell, so the answer ends the episode at
    /// once instead of after it.
    @MainActor func testBannerRetryEndsADwellingEpisodeAtOnce() async throws {
        let clock = FrozenClock() // the dwell never passes on its own
        OfflineState.shared.now = { clock.now }
        try await openOffline()
        RecoveryURLProtocol.configure(status: 200)
        let before = RecoveryURLProtocol.count("/me")
        vm.onAppForegrounded()
        try await waitUntil { RecoveryURLProtocol.count("/me") > before }
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertTrue(OfflineState.shared.offline, "an automatic answer ended the episode inside the dwell")
        vm.retryOffline()
        try await waitUntil {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return !OfflineState.shared.offline && live.me.display_name == "Live account"
        }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.me.display_name, "Live account")
    }

    /// An unlock that just loaded the live session is authoritative: it clears an episode left over
    /// from before the lock at once, not after a dwell.
    @MainActor func testALiveUnlockClearsOfflineAtOnce() async throws {
        fixture = VMFixture.make()
        fixture.seedVault()
        fixture.armPinLock(VMFixture.pin, refresh: VMFixture.sealedRefresh)
        OfflineState.shared.markOffline(1234)
        vm = MainViewModel(repo: repository, startBackgroundWork: false)
        vm.deadlines.session = pinWait // not about the deadline, and a busy machine can pass 4 s
        try await waitUntil { self.vm.locked }
        vm.unlockWithPin(VMFixture.pin)
        try await waitUntil(timeout: pinWait) { !self.vm.unlocking }
        XCTAssertFalse(vm.locked)
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("unlock failed") }
        XCTAssertEqual(live.me.display_name, "Live account")
        XCTAssertFalse(OfflineState.shared.offline, "a live unlock left the app offline behind the dwell")
    }

    // MARK: - A budget per round trip

    /// Three reads of 1.2 s each under a 3 s budget: every call answers inside its own bound, so
    /// recovery succeeds — where one bound across the whole attempt never could.
    @MainActor func testRecoverySucceedsWhenEachCallIsSlowButUnderItsOwnDeadline() async throws {
        let clock = FrozenClock()
        OfflineState.shared.now = { clock.now }
        try await openOffline()
        clock.now = clock.now.addingTimeInterval(60) // past any dwell: this test is about the budget
        vm.deadlines.recovery = 3
        for path in ["/me", "/members", "/feature-flags"] {
            RecoveryURLProtocol.route(path, .init(delay: 1.2))
        }
        vm.onAppForegrounded()
        try await waitUntil {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return !OfflineState.shared.offline && live.me.display_name == "Live account"
        }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.me.display_name, "Live account")
    }

    /// Seat usage is the one session read with no vault fallback, bounded on its own at the read
    /// deadline and optional. A usage read that never answers must not sink the attempt around it.
    @MainActor func testASlowUsageDoesNotSinkRecovery() async throws {
        let clock = FrozenClock()
        OfflineState.shared.now = { clock.now }
        try await openOffline()
        clock.now = clock.now.addingTimeInterval(60)
        RecoveryURLProtocol.configure(status: 200)
        for path in ["/me", "/members", "/feature-flags"] {
            RecoveryURLProtocol.route(path, .init(delay: 0.3))
        }
        RecoveryURLProtocol.route("/usage", .init(delay: 60))
        vm.onAppForegrounded()
        try await waitUntil(timeout: OfflinePolicy.readDeadline + 10) {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return !OfflineState.shared.offline && live.me.display_name == "Live account"
        }
        guard case .LoggedIn(let live) = vm.auth else { return XCTFail("session lost") }
        XCTAssertEqual(live.me.display_name, "Live account")
        XCTAssertNil(live.usage)
    }

    /// An attempt past one round trip's budget no longer owns the wakes: the next tap starts a
    /// fresh attempt instead of queueing behind the stalled one. Twin: Android `attemptOverdue`.
    @MainActor func testATapAfterAnOverdueAttemptStartsAFreshOne() async throws {
        let clock = FrozenClock()
        OfflineState.shared.now = { clock.now }
        try await openOffline()
        clock.now = clock.now.addingTimeInterval(60)
        vm.deadlines.recovery = 3
        RecoveryURLProtocol.configure(status: 200)
        // The first attempt answers its three reads, then stalls on seat usage for that read's own 20 s.
        RecoveryURLProtocol.route("/usage", .init(delay: 60), .init())
        let before = RecoveryURLProtocol.count("/me")
        vm.onAppForegrounded()
        // The clock starts at the attempt's first read, not at the foreground: a loaded runner can
        // start the attempt late, and a tap before it is overdue rightly queues behind it.
        try await waitUntil { RecoveryURLProtocol.count("/me") == before + 1 }
        try await waitUntil { RecoveryURLProtocol.count("/usage") == 1 }
        try await Task.sleep(nanoseconds: 4_000_000_000) // past the 3 s budget
        XCTAssertEqual(RecoveryURLProtocol.count("/me"), before + 1)
        vm.reloadSession()
        // Well before the stalled read gives up, which is what a tap queued behind it would wait for.
        try await waitUntil(timeout: 10) { RecoveryURLProtocol.count("/me") == before + 2 }
        try await waitUntil {
            guard case .LoggedIn(let live) = self.vm.auth else { return false }
            return !OfflineState.shared.offline && live.me.display_name == "Live account"
        }
    }

    /// Each round trip gives up at its OWN budget: a /me that never answers ends the attempt at the
    /// 1 s bound, and the retry (2 s later) reads again well inside 15 s. Without the shortened bound
    /// the stalled read would hold the attempt for the default 20 s.
    @MainActor func testEachRecoveryCallIsBoundedByItsOwnBudget() async throws {
        let clock = FrozenClock()
        OfflineState.shared.now = { clock.now }
        try await openOffline()
        clock.now = clock.now.addingTimeInterval(60)
        vm.deadlines.recovery = 1
        RecoveryURLProtocol.route("/me", .init(delay: 60))
        let before = RecoveryURLProtocol.count("/me")
        vm.onAppForegrounded()
        try await waitUntil(timeout: 15) { RecoveryURLProtocol.count("/me") >= before + 2 }
    }
}

// MARK: - Shared view-model test scaffolding (UnlockTests, SignInDeadlineTests, UploadClaimTests)

/// Poll `condition` on the main actor until it holds or `timeout` passes, then assert it.
@MainActor func waitUntil(
    // 30 s: a sign-in now includes the OPAQUE exchange (key stretching and curve arithmetic on the
    // device) before its first answer. A condition that holds still returns at once.
    timeout: TimeInterval = 30, file: StaticString = #filePath, line: UInt = #line, _ condition: @MainActor () -> Bool
) async throws {
    let end = Date().addingTimeInterval(timeout)
    while !condition(), Date() < end { try await Task.sleep(nanoseconds: 20_000_000) }
    XCTAssertTrue(condition(), "Did not reach the expected state within \(timeout) s (\(("\(file)" as NSString).lastPathComponent):\(line))", file: file, line: line)
}

/// The wait for anything that seals or opens with a PIN. Stretching the PIN takes 210,000 rounds,
/// unoptimised in a test build: about a second, but over a minute on an overloaded machine.
let pinWait: TimeInterval = 120

/// A wall clock that only moves when a test moves it — for OfflineState's dwell.
@MainActor final class FrozenClock {
    var now = Date()
}

/// A real repository over ``RecoveryURLProtocol`` and a temp-dir vault with a software key.
struct VMFixture {
    static let pin = "246810"
    static let sealedRefresh = "sealed.refresh.token"

    let directory: URL
    let tokens: TokenStore
    let vault: OfflineVault
    let repository: DossierMDRepository

    static func make() -> VMFixture {
        let tokens = TokenStore()
        tokens.clear()
        // After the clear (which wipes vault custody): pin the stub server's keys and fix the
        // OPAQUE client randomness, so a test's sign-in can be answered.
        try? OpaqueLoginStub.arm()
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory) { key }
        let session = RecoveryURLProtocol.session()
        let repository = DossierMDRepository(
            api: OfflineFallbackApi(tokens: tokens, session: session, vault: vault),
            // A refresh under a PIN lock stretches the PIN several times.
            rawApi: ApiService(tokens: tokens, session: session, refreshDeadline: pinWait), tokens: tokens, vault: vault
        )
        return VMFixture(directory: directory, tokens: tokens, vault: vault, repository: repository)
    }

    /// The snapshot a vault-served open reads: "Saved account".
    func seedVault() {
        vault.setActiveScope("user-1", "family-1")
        vault.write("user-1", "family-1", VaultDatasets.ME, RecoveryURLProtocol.me("Saved account"))
        vault.write("user-1", "family-1", VaultDatasets.MEMBERS, #"[{"id":"member-1","display_name":"Person","is_self":true,"journal_visibility":"private"}]"#)
        vault.write("user-1", "family-1", VaultDatasets.FEATURE_FLAGS, "{}")
    }

    /// A cold start with the PIN lock on: the refresh token is sealed under `pin`, nothing is in
    /// memory, so the app opens on the lock screen.
    func armPinLock(_ pin: String, refresh: String) {
        try! NativeRefreshFixtures.armPinSession(tokens, pair: TokenPair(access_token: "access", refresh_token: refresh), pin: pin)
        tokens.clearMemory()
    }

    func tearDown() {
        tokens.clear()
        OpaqueLoginStub.disarm()
        try? FileManager.default.removeItem(at: directory)
    }
}

/// A URLProtocol stub for the view-model tests. Each request is answered by the reply a test
/// scripted for its path — status, CONTENT TYPE (a captive portal's HTML 403 is not DossierMD's
/// JSON one, and a fixed `application/json` could never tell them apart), delay or transport
/// failure — else by a default JSON body for that path. A delay is cut short when the request's
/// task is cancelled.
final class RecoveryURLProtocol: URLProtocol {
    struct Reply {
        var status = 200
        var contentType: String? = "application/json"
        var body: String? = nil
        var delay: TimeInterval = 0
        var failure: URLError.Code? = nil
        var gate: RecoveryResponseGate? = nil
        /// Extra response headers (e.g. Retry-After for the recovery/busy refusals).
        var headers: [String: String] = [:]
    }

    private static let lock = NSLock()
    /// Per path suffix, the replies still to give; the last one repeats.
    private static var scripts: [String: [Reply]] = [:]
    private static var patched: [String: [String: Reply]] = [:]
    private static var seen: [String] = []
    private static var captured: [URLRequest] = []
    private static var sessions: [String: URLSession] = [:]
    private static var retired: Set<String> = []
    private static let sessionHeader = "X-Test-Session"
    private static var inFlight = 0
    private static var peak = 0
    private var completion: DispatchWorkItem?
    private var counted = false
    /// Under `lock`: answered, or stopped before it was. A protocol must not talk to its client
    /// after `stopLoading` (swift-corelibs traps on it), and a cancel can race the answer.
    private var settled = false

    static let loginRefresh = "login.refresh.token"
    static let mintedRefresh = "new.refresh.token"

    static func session(_ protocols: [AnyClass] = [RecoveryURLProtocol.self]) -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = protocols
        let id = UUID().uuidString
        configuration.httpAdditionalHeaders = [sessionHeader: id]
        let session = URLSession(configuration: configuration)
        lock.lock(); defer { lock.unlock() }
        sessions[id] = session
        return session
    }

    /// Cancel what a finished test left loading, and refuse what its view model still sends, so
    /// neither is counted in the next test.
    static func cancelAll() async {
        for session in takeSessions() { for task in await session.allTasks { task.cancel() } }
    }

    /// The same for every test, called before each one starts (`TestBundleSetup`). A cancelled task
    /// may still start late: its session is refused from now on, so it is never counted.
    static func retireSessions() {
        for session in takeSessions() { session.getAllTasks { $0.forEach { $0.cancel() } } }
    }

    private static func takeSessions() -> [URLSession] {
        lock.lock(); defer { lock.unlock() }
        defer { sessions = [:] }
        retired.formUnion(sessions.keys)
        return Array(sessions.values)
    }

    static func reset() {
        lock.lock(); defer { lock.unlock() }
        patched = [:]; scripts = [:]; seen = []; captured = []; peak = inFlight
    }

    /// Answer requests whose path ends in `suffix` with `replies`, in order; the last one repeats.
    static func route(_ suffix: String, _ replies: Reply...) {
        lock.lock(); defer { lock.unlock() }
        scripts[suffix] = replies
    }

    /// Answer the next PATCH of `suffix`, and every request to it after that, with `reply`. Reads
    /// before the PATCH, however many, still get what `route` gives. `patching` names the path
    /// whose PATCH counts, when it is another one.
    static func routeOncePatched(_ suffix: String, patching path: String? = nil, _ reply: Reply) {
        lock.lock(); defer { lock.unlock() }
        patched[path ?? suffix, default: [:]][suffix] = reply
    }

    /// Script `/me` alone (the other session reads answer 200 at once).
    static func configure(status: Int, delay: TimeInterval = 0) {
        route("/me", Reply(status: status, delay: delay))
        lock.lock(); defer { lock.unlock() }
        peak = inFlight
    }

    static var peakMeRequests: Int { lock.lock(); defer { lock.unlock() }; return peak }

    /// Requests seen whose path ends in `suffix`.
    static func count(_ suffix: String) -> Int {
        lock.lock(); defer { lock.unlock() }
        return seen.filter { $0.hasSuffix(suffix) }.count
    }

    static func requests() -> [URLRequest] {
        lock.lock(); defer { lock.unlock() }
        return captured
    }

    static func me(_ name: String) -> String {
        #"{"id":"user-1","email":"test@example.com","display_name":"NAME","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#.replacingOccurrences(of: "NAME", with: name)
    }

    private static func defaultBody(_ path: String) -> String {
        if path.hasSuffix("/auth/refresh") {
            return #"{"access_token":"new-access","refresh_token":"\#(mintedRefresh)","token_type":"bearer"}"#
        }
        // The sign-in the app performs (OpaqueLoginStub): the pin check, the OPAQUE exchange and
        // the key bundle read. The app no longer calls the legacy `/auth/login`.
        if path.hasSuffix("/auth/vault-epoch") { return OpaqueLoginStub.vaultEpochBody }
        if path.hasSuffix("/auth/opaque/login/start") { return OpaqueLoginStub.loginStartBody }
        if path.hasSuffix("/auth/opaque/login/finish") {
            return #"{"access_token":"login-access","refresh_token":"\#(loginRefresh)","token_type":"bearer"}"#
        }
        if path.hasSuffix("/auth/vault-keys") { return OpaqueLoginStub.vaultKeysBody }
        if path.hasSuffix("/auth/2fa/verify") {
            return #"{"access_token":"twofa-access","refresh_token":"twofa.refresh.token","token_type":"bearer"}"#
        }
        if path.hasSuffix("/me") { return me("Live account") }
        if path.hasSuffix("/members") { return "[]" }
        if path.hasSuffix("/documents") {
            return #"[{"id":"doc-1","member_id":"member-1","filename":"scan.pdf","content_type":"application/pdf","document_type":"other"}]"#
        }
        return "{}"
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let path = request.url!.path
        let isMe = path.hasSuffix("/me")
        Self.lock.lock()
        if let id = request.value(forHTTPHeaderField: Self.sessionHeader), Self.retired.contains(id) {
            Self.lock.unlock()
            client?.urlProtocol(self, didFailWithError: URLError(.cancelled))
            return
        }
        Self.seen.append(path)
        Self.captured.append(request)
        if request.httpMethod == "PATCH", let suffix = Self.patched.keys.first(where: { path.hasSuffix($0) }) {
            for (target, reply) in Self.patched.removeValue(forKey: suffix) ?? [:] { Self.scripts[target] = [reply] }
        }
        var reply = Reply()
        if let suffix = Self.scripts.keys.filter({ path.hasSuffix($0) }).max(by: { $0.count < $1.count }),
           var replies = Self.scripts[suffix], !replies.isEmpty {
            reply = replies.count > 1 ? replies.removeFirst() : replies[0]
            Self.scripts[suffix] = replies
        }
        if isMe { counted = true; Self.inFlight += 1; Self.peak = max(Self.peak, Self.inFlight) }
        Self.lock.unlock()
        let body = reply.body ?? Self.defaultBody(path)
        let work = DispatchWorkItem { [weak self] in
            guard let self, self.settle() else { return }
            if let failure = reply.failure {
                self.client?.urlProtocol(self, didFailWithError: URLError(failure))
                return
            }
            var headers = reply.headers
            if let contentType = reply.contentType { headers["Content-Type"] = contentType }
            let response = HTTPURLResponse(url: self.request.url!, statusCode: reply.status, httpVersion: "HTTP/1.1", headerFields: headers)!
            self.client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            self.client?.urlProtocol(self, didLoad: Data(body.utf8))
            self.client?.urlProtocolDidFinishLoading(self)
        }
        // An immediate reply is given right here, on the loading thread, where it is serialised with
        // a cancel; answering from another queue raced one (a sweep cancelled at tearDown).
        if let gate = reply.gate { completion = work; gate.hold(work); return }
        if reply.delay <= 0 { work.perform(); return }
        completion = work
        DispatchQueue.global().asyncAfter(deadline: .now() + reply.delay, execute: work)
    }

    /// Claims the right to finish this request: true once, for whichever of the answer and
    /// `stopLoading` comes first.
    private func settle() -> Bool {
        Self.lock.lock(); defer { Self.lock.unlock() }
        if counted { Self.inFlight -= 1; counted = false }
        if settled { return false }
        settled = true
        return true
    }

    override func stopLoading() { completion?.cancel(); _ = settle() }
}

// TWIN: Android ScreenHarness.ControlledResponse. No elapsed delay determines completion order.
final class RecoveryResponseGate: @unchecked Sendable {
    private let lock = NSLock()
    private var work: [DispatchWorkItem] = []
    private var released = false
    var isPending: Bool {
        lock.lock(); defer { lock.unlock() }
        return !work.isEmpty && !released
    }
    func hold(_ item: DispatchWorkItem) {
        lock.lock()
        if released { lock.unlock(); item.perform(); return }
        work.append(item)
        lock.unlock()
    }
    func release() {
        lock.lock()
        released = true
        let items = work; work = []
        lock.unlock()
        items.forEach { $0.perform() }
    }
}
