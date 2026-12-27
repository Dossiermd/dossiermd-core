import XCTest
@testable import DossierMD

/// A session DossierMD refused as `refresh_expired` keeps the offline snapshot and
/// the unsent queue for the SAME user's next sign-in. Every other refusal still wipes, and a different
/// user signing in wipes the held data. Twin: Android `data/HeldVaultTest.kt`.
///
/// The refusal comes through the real ApiService 401 → refresh flight with the repository's own
/// rejection cleanup wired to it, so these pin what the app does, not what the store alone does.
final class HeldVaultTests: XCTestCase {
    private var fixture: VMFixture!
    private var vm: MainViewModel?
    private let replays = ReplayCount()

    private let entry = OfflineQueue.PendingWrite(
        idempotencyKey: "held-key-1", kind: "measurement", familyId: "family-1",
        pathSuffix: "measurements", bodyJson: #"{"member_id":"member-1","metric_type":"weight","value":71}"#,
        capturedAtEpochMs: 1_788_851_100_000
    )

    override func setUp() async throws {
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
        fixture = VMFixture.make()
        let replays = replays
        fixture.repository.scheduleSessionReplay = { replays.increment() }
        // Signed in as user-1, with a snapshot and one entry still waiting to be sent.
        // The last test's view model may still be clearing the Keychain they share, so try again once.
        let pair = TokenPair(access_token: "access-1", refresh_token: "refresh-1", token_type: "bearer")
        do { try fixture.tokens.save(pair) } catch {
            try await Task.sleep(nanoseconds: 500_000_000)
            try fixture.tokens.save(pair)
        }
        fixture.seedVault()
        try await fixture.vault.queue("user-1").enqueue(entry)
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
        }
    }

    // MARK: - refresh_expired keeps it

    func testAnExpiredRefreshKeepsTheQueueForTheSameUser() async throws {
        try await refreshRefusedAs("refresh_expired")

        XCTAssertNil(fixture.tokens.refreshToken(), "the refused session's tokens must go")
        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
        XCTAssertTrue(FileManager.default.fileExists(atPath: queueFile("user-1").path), "the unsent queue was deleted")
        XCTAssertNil(fixture.vault.activeScope(), "held data must not be the active scope")

        RecoveryURLProtocol.route("/me", .init())
        _ = try await fixture.repository.loginStubbed()

        let queued = await fixture.repository.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(queued.map(\.idempotencyKey), [entry.idempotencyKey])
        XCTAssertNil(fixture.vault.heldUser(), "the claimed hold is gone")
        XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1")
        XCTAssertEqual(fixture.vault.activeScope()?.family, "family-1")
        XCTAssertEqual(replays.value, 1, "the replay was not asked to send the held entry")
    }

    func testADifferentUserSigningInWipesTheHeldQueue() async throws {
        try await refreshRefusedAs("refresh_expired")
        XCTAssertEqual(fixture.vault.heldUser(), "user-1")

        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Maya").replacingOccurrences(of: "user-1", with: "user-2")))
        _ = try await fixture.repository.loginStubbed()

        XCTAssertFalse(
            FileManager.default.fileExists(atPath: fixture.directory.appendingPathComponent("user-1").path),
            "another account's snapshot survived a different sign-in"
        )
        let left = await OfflineQueue(baseDir: fixture.directory, key: fixture.vault.key, userId: "user-1").snapshot()
        XCTAssertTrue(left.isEmpty)
        XCTAssertNil(fixture.vault.heldUser())
        XCTAssertEqual(replays.value, 0, "nothing of user-1 is replayed for user-2")
    }

    private func leaveADraft() throws -> WorkoutDraftData {
        let draft = WorkoutDraftData(familyId: "family-1", memberId: "member-1", day: "2026-12-20",
                                     title: "Leg day", ownerUserId: "user-1")
        try WorkoutDraftStore.save(XCTUnwrap(WorkoutDraftStore.toJson(draft)), generation: LocalPHI.generation)
        return draft
    }

    private var keptDraft: URL {
        fixture.directory.appendingPathComponent("user-1/workout-draft.json")
    }

    /// A workout being typed in is an entry the person has not sent either: the sign-in form says
    /// those are kept. TWIN: Android anExpiredRefreshKeepsTheWorkoutDraftAndTheRouteForTheSameUser.
    func testAnExpiredRefreshKeepsTheWorkoutDraftForTheSameUser() async throws {
        let draft = try leaveADraft()
        try await refreshRefusedAs("refresh_expired")
        XCTAssertNil(WorkoutDraftStore.load(), "the signed-out phone still held the draft")

        RecoveryURLProtocol.route("/me", .init())
        _ = try await fixture.repository.loginStubbed()

        XCTAssertEqual(WorkoutDraftStore.load(), draft)
        XCTAssertFalse(FileManager.default.fileExists(atPath: keptDraft.path))
    }

    /// The other way a session expires in the app, and a round given up after it took the draft back.
    func testAnAbandonedSignInHoldsTheDraftAgain() async throws {
        let draft = try leaveADraft()
        fixture.repository.endExpiredSession()
        try fixture.tokens.save(TokenPair(access_token: "access-2", refresh_token: "refresh-2", token_type: "bearer"))
        XCTAssertEqual(fixture.repository.reconcileHeldVault("user-1"), .resumed)
        fixture.repository.abandonSignIn()
        XCTAssertNil(WorkoutDraftStore.load())

        try fixture.tokens.save(TokenPair(access_token: "access-3", refresh_token: "refresh-3", token_type: "bearer"))
        XCTAssertEqual(fixture.repository.reconcileHeldVault("user-1"), .resumed)
        XCTAssertEqual(WorkoutDraftStore.load(), draft)
    }

    /// A hold cut short after the draft moved is run again: the draft it already moved stays kept.
    func testASecondHoldKeepsTheDraftTheFirstOneMoved() async throws {
        let draft = try leaveADraft()
        WorkoutDraftStore.keep(at: keptDraft)
        try await refreshRefusedAs("refresh_expired")

        RecoveryURLProtocol.route("/me", .init())
        _ = try await fixture.repository.loginStubbed()

        XCTAssertEqual(WorkoutDraftStore.load(), draft)
    }

    /// A draft left behind by a sign-in that could not give it back comes back when the app next starts,
    /// and never replaces a newer one.
    func testADraftLeftInTheVaultIsGivenBackLaterButNeverOverANewerOne() throws {
        let draft = try leaveADraft()
        WorkoutDraftStore.keep(at: keptDraft)
        XCTAssertNil(WorkoutDraftStore.load())
        XCTAssertEqual(fixture.repository.reconcileHeldVault("user-1"), .none)
        XCTAssertEqual(WorkoutDraftStore.load(), draft)

        WorkoutDraftStore.keep(at: keptDraft)
        var newer = draft
        newer.title = "Pull day"
        try WorkoutDraftStore.save(XCTUnwrap(WorkoutDraftStore.toJson(newer)), generation: LocalPHI.generation)
        fixture.repository.unsentWorkReturnedTo = nil // the app was started again
        XCTAssertEqual(fixture.repository.reconcileHeldVault("user-1"), .none)
        XCTAssertEqual(WorkoutDraftStore.load(), newer)
    }

    /// TWIN: Android aKeptCopyOfTheSameWorkoutIsDropped.
    func testAKeptCopyOfTheSameWorkoutIsDropped() throws {
        var draft = try leaveADraft()
        draft.submissionKey = "key-1"
        try WorkoutDraftStore.save(XCTUnwrap(WorkoutDraftStore.toJson(draft)), generation: LocalPHI.generation)
        WorkoutDraftStore.keep(at: keptDraft)
        draft.title = "Pull day"
        try WorkoutDraftStore.save(XCTUnwrap(WorkoutDraftStore.toJson(draft)), generation: LocalPHI.generation)

        XCTAssertEqual(fixture.repository.reconcileHeldVault("user-1"), .none)

        XCTAssertEqual(WorkoutDraftStore.load(), draft)
        XCTAssertFalse(FileManager.default.fileExists(atPath: keptDraft.path))
    }

    /// Holding failed and the session stays open, with its draft. TWIN: Android aHoldThatFailsLeavesNoCopyBehind.
    func testAHoldThatFailsPutsTheDraftBack() throws {
        let draft = try leaveADraft()
        fixture.vault.beforeRetentionActiveRemoval = { throw CredentialStorageError() }

        XCTAssertThrowsError(try fixture.vault.retainForReauthentication(expected: fixture.vault.scopeStamp()))

        XCTAssertEqual(WorkoutDraftStore.load(), draft)
        XCTAssertFalse(FileManager.default.fileExists(atPath: keptDraft.path))
    }

    /// TWIN: Android aRouteThatCannotBeKeptStopsSigningInAgain.
    func testADraftThatCannotBeKeptStopsSigningInAgain() throws {
        let draft = try leaveADraft()
        fixture.vault.keepUnsentWork = { _ in false }

        XCTAssertThrowsError(try fixture.vault.retainForReauthentication(expected: fixture.vault.scopeStamp()))

        XCTAssertNotNil(fixture.vault.activeScope())
        XCTAssertEqual(WorkoutDraftStore.load(), draft)
    }

    /// TWIN: Android workWithNoPersonToKeepItForStopsSigningInAgain.
    func testAWorkoutWithNoPersonToKeepItForStopsSigningInAgain() throws {
        let draft = try leaveADraft()
        fixture.vault.wipeAll()

        XCTAssertThrowsError(try fixture.vault.retainForReauthentication(expected: fixture.vault.scopeStamp())) {
            XCTAssertTrue($0 is UnsentWorkNotKeptError)
        }

        XCTAssertEqual(WorkoutDraftStore.load(), draft)
        XCTAssertTrue(try fixture.vault.retainForReauthentication(expected: fixture.vault.scopeStamp(), leaveUnkept: true))
    }

    /// TWIN: Android anotherWorkoutAlreadyKeptIsNotReplaced.
    func testAnotherWorkoutAlreadyKeptIsNotReplaced() throws {
        _ = try leaveADraft()
        WorkoutDraftStore.keep(at: keptDraft)
        let older = try Data(contentsOf: keptDraft)
        _ = try leaveADraft()

        fixture.repository.endExpiredSession()

        XCTAssertEqual(try Data(contentsOf: keptDraft), older)
        XCTAssertFalse(fixture.repository.holdsOfflineDataForSignIn())
    }

    /// TWIN: Android signingInAgainAfterAStopKeepsTheWork.
    func testSigningInAgainAfterAStopKeepsTheDraft() throws {
        XCTAssertTrue(try fixture.vault.retainForReauthentication(expected: fixture.vault.scopeStamp()))
        _ = try leaveADraft()

        XCTAssertTrue(try fixture.vault.retainForReauthentication(expected: fixture.vault.scopeStamp()))

        XCTAssertTrue(FileManager.default.fileExists(atPath: keptDraft.path))
    }

    func testADifferentUserSigningInNeverSeesTheDraft() async throws {
        _ = try leaveADraft()
        try await refreshRefusedAs("refresh_expired")

        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Maya").replacingOccurrences(of: "user-1", with: "user-2")))
        _ = try await fixture.repository.loginStubbed()

        XCTAssertNil(WorkoutDraftStore.load())
        XCTAssertFalse(FileManager.default.fileExists(atPath: keptDraft.path))
    }

    /// A login that ended while its /me was on the way takes nothing out of the vault.
    func testALoginThatEndedDoesNotTakeTheDraftBack() async throws {
        _ = try leaveADraft()
        try await refreshRefusedAs("refresh_expired")
        let login = try fixture.tokens.save(TokenPair(access_token: "access-2", refresh_token: "refresh-2", token_type: "bearer"))
        fixture.tokens.clear()

        XCTAssertEqual(fixture.repository.reconcileHeldVault("user-1", login: login), .none)
        XCTAssertNil(WorkoutDraftStore.load())
        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
    }

    /// A /me answer lands inside the sign-out, after the vault was held and before the tokens go: it
    /// used to claim the hold, and the entries were then active on a signed-out phone.
    /// TWIN: Android aClaimDuringAnExpiredSignOutLeavesTheHoldAlone.
    @MainActor func testAClaimDuringAnExpiredSignOutLeavesTheHoldAlone() async throws {
        let repo = fixture.repository, vault = fixture.vault, login = fixture.tokens.loginGeneration()
        let asked = ReplayCount()
        fixture.tokens.onSessionEnding = {
            guard vault.heldUser() != nil else { return }
            asked.increment()
            _ = repo.reconcileHeldVault("user-1", login: login)
        }
        defer { fixture.tokens.onSessionEnding = nil }

        repo.endExpiredSession()

        XCTAssertGreaterThan(asked.value, 0, "the answer never met the hold")
        await assertStillHeld()
    }

    /// The same answer inside an abandoned sign-in, between its check and its clear: the entries it
    /// took back are held again, never deleted. TWIN: Android aClaimDuringAnAbandonedSignInIsHeldAgain.
    @MainActor func testAClaimDuringAnAbandonedSignInIsHeldAgain() async throws {
        try await refreshRefusedAs("refresh_expired")
        let login = try fixture.tokens.save(TokenPair(access_token: "access-2", refresh_token: "refresh-2", token_type: "bearer"))
        let repo = fixture.repository
        let claimed = ReplayCount()
        fixture.tokens.onSessionEnding = {
            if claimed.value == 0, repo.reconcileHeldVault("user-1", login: login) == .resumed { claimed.increment() }
        }
        defer { fixture.tokens.onSessionEnding = nil }

        repo.abandonSignIn(login)

        XCTAssertEqual(claimed.value, 1, "the claim never landed inside the sign-out")
        XCTAssertNil(fixture.tokens.refreshToken())
        await assertStillHeld()
    }

    /// A late /me of an ended login for another account says nothing about what is held now.
    /// TWIN: Android anEndedLoginOfAnotherUserDoesNotWipeTheHold.
    func testAnEndedLoginOfAnotherUserDoesNotWipeTheHold() async throws {
        let login = fixture.tokens.loginGeneration()
        fixture.repository.endExpiredSession()

        XCTAssertEqual(fixture.repository.reconcileHeldVault("user-2", login: login), .none)

        await assertStillHeld()
    }

    /// "Sign out" on the screen for a server that can't be reached, after a sign-in took the held
    /// entries back but could not open: nobody saw them, so they wait for the next sign-in.
    /// TWIN: Android signingOutOfAnUnreachableServerHoldsClaimedEntries.
    @MainActor func testSigningOutOfAnUnreachableServerHoldsClaimedEntries() async throws {
        try await refreshRefusedAs("refresh_expired")
        let model = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        vm = model
        try await waitUntil { if case .LoggedOut = model.auth { return true } else { return false } }
        try fixture.tokens.save(TokenPair(access_token: "access-2", refresh_token: "refresh-2", token_type: "bearer"))
        XCTAssertEqual(fixture.repository.reconcileHeldVault("user-1"), .resumed)
        XCTAssertTrue(fixture.repository.keepsEntriesWhenAbandoned())

        model.signOutUnreachable()
        try await waitUntil { !self.fixture.repository.hasSession() && self.fixture.vault.heldUser() != nil }

        await assertStillHeld()
    }

    /// Once the app opened with the entries, a later sign-out from that screen deletes like any other:
    /// the person was using this account. TWIN: Android anOpenedAccountIsDeletedByALaterSignOut.
    @MainActor func testAnOpenedAccountIsDeletedByALaterSignOut() async throws {
        try await refreshRefusedAs("refresh_expired")
        let model = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        vm = model
        try await waitUntil { if case .LoggedOut = model.auth { return true } else { return false } }
        RecoveryURLProtocol.route("/me", .init())
        model.loginStubbed()
        try await waitUntil(timeout: 30) { if case .LoggedIn = model.auth { return true } else { return false } }
        XCTAssertFalse(fixture.repository.keepsEntriesWhenAbandoned())

        model.signOutUnreachable()
        try await waitUntil { if case .LoggedOut = model.auth { return true } else { return false } }

        XCTAssertNil(fixture.vault.heldUser())
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile("user-1").path))
    }

    private func assertStillHeld(line: UInt = #line) async {
        XCTAssertEqual(fixture.vault.heldUser(), "user-1", line: line)
        XCTAssertNil(fixture.vault.activeScope(), "held data must not be the active scope", line: line)
        let held = await OfflineQueue(baseDir: fixture.directory, key: fixture.vault.key, userId: "user-1").snapshot()
        XCTAssertEqual(held.map(\.idempotencyKey), [entry.idempotencyKey], line: line)
    }

    // MARK: - every other refusal still wipes

    func testARevokedRefreshStillWipes() async throws { try await assertRefusalWipes("revoked") }

    func testADeviceRevokedRefreshStillWipes() async throws { try await assertRefusalWipes("device_revoked") }

    /// An older server's string detail carries no code: `.unknown`, which wipes.
    func testAnUnknownRefusalStillWipes() async throws { try await assertRefusalWipes(nil) }

    // MARK: - ending up signed out must not wipe it

    /// The next cold start finds no session and goes to the sign-in form through
    /// `clearLocalSession`, which used to wipe unconditionally.
    @MainActor func testAColdStartAfterExpiryKeepsTheHeldVault() async throws {
        try await refreshRefusedAs("refresh_expired")

        let model = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        vm = model
        try await waitUntil { if case .LoggedOut = model.auth { return true } else { return false } }

        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
        let held = await OfflineQueue(baseDir: fixture.directory, key: fixture.vault.key, userId: "user-1").snapshot()
        XCTAssertEqual(held.map(\.idempotencyKey), [entry.idempotencyKey])
    }

    /// A sign-in cancelled after its POST answered clears what it saved (SignInDeadlineTests) — the
    /// tokens, never the held data, which is not the abandoned round's.
    @MainActor func testACancelledSignInKeepsTheHeldVault() async throws {
        try await refreshRefusedAs("refresh_expired")
        let model = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        vm = model
        try await waitUntil { if case .LoggedOut = model.auth { return true } else { return false } }
        // Far past the waits below, so only the Cancel can end the round.
        model.deadlines.signIn = 60
        RecoveryURLProtocol.route("/me", .init(delay: 120))

        let reads = RecoveryURLProtocol.count("/me")
        model.loginStubbed()
        try await waitUntil(timeout: 30) { RecoveryURLProtocol.count("/me") > reads }
        XCTAssertTrue(fixture.repository.hasSession())
        model.cancelSignIn()
        try await waitUntil(timeout: 30) { !self.fixture.repository.hasSession() }

        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
        let held = await OfflineQueue(baseDir: fixture.directory, key: fixture.vault.key, userId: "user-1").snapshot()
        XCTAssertEqual(held.map(\.idempotencyKey), [entry.idempotencyKey])
    }

    /// The same user signs back in on a slow link: /me answers (the hold is claimed), the members read
    /// behind it stalls, and they tap Cancel. The round opened no session, so the claimed data is held
    /// again for their next sign-in — never wiped with the round's tokens.
    @MainActor func testACancelAfterMeKeepsTheHeldQueue() async throws {
        try await refreshRefusedAs("refresh_expired")
        let model = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        vm = model
        try await waitUntil { if case .LoggedOut = model.auth { return true } else { return false } }
        RecoveryURLProtocol.route("/me", .init())
        RecoveryURLProtocol.route("/members", .init(delay: 120))

        model.deadlines.signIn = 60 // not about the deadline, and a busy machine can pass 20 s
        model.loginStubbed()
        try await waitUntil(timeout: 60) { self.fixture.vault.heldUser() == nil && self.fixture.vault.activeScope() != nil }
        model.cancelSignIn()
        try await waitUntil(timeout: 30) { !self.fixture.repository.hasSession() }
        try await waitUntil(timeout: 30) { self.fixture.vault.heldUser() != nil }

        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
        XCTAssertNil(fixture.vault.activeScope(), "held data must not be the active scope")
        let held = await OfflineQueue(baseDir: fixture.directory, key: fixture.vault.key, userId: "user-1").snapshot()
        XCTAssertEqual(held.map(\.idempotencyKey), [entry.idempotencyKey])
    }

    /// A session read behind /me that FAILS (not cancelled) leaves the claim standing: this device
    /// still holds the round's tokens, so it opens from the claimed snapshot (`signInFailed` →
    /// `openWithoutLiveSession`), as a cold start with those tokens would — never "can't reach" over
    /// the user's own data. Only an abandoned round gives the claim back. Twin: Android
    /// `HeldVaultTest.aSignInThatFailsAfterMeOpensFromTheClaimedSnapshot`.
    @MainActor func testASignInThatFailsAfterMeOpensFromTheClaimedSnapshot() async throws {
        try await refreshRefusedAs("refresh_expired")
        let model = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        vm = model
        try await waitUntil { if case .LoggedOut = model.auth { return true } else { return false } }
        RecoveryURLProtocol.route("/me", .init())
        RecoveryURLProtocol.route("/members", .init(status: 503, body: #"{"detail":"unavailable"}"#))

        model.loginStubbed()
        try await waitUntil {
            if case .LoggedIn = model.auth { return true }
            return model.restoreError != nil
        }

        guard case .LoggedIn(let opened) = model.auth else {
            return XCTFail("a failed session read hid the claimed snapshot: \(model.restoreError ?? "nil")")
        }
        XCTAssertEqual(opened.me.display_name, "Saved account", "not the claimed snapshot")
        XCTAssertNil(fixture.vault.heldUser())
        XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1")
        XCTAssertEqual(fixture.vault.activeScope()?.family, "family-1")
        let queued = await fixture.repository.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(queued.map(\.idempotencyKey), [entry.idempotencyKey])
    }

    /// The repository half of the above: a failed read after /me does not re-hold, and the claim is
    /// recorded, so an abandoned round can still give it back. Twin: Android
    /// `HeldVaultTest.aSessionReadThatFailsAfterMeKeepsTheClaim`.
    func testASessionReadThatFailsAfterMeKeepsTheClaim() async throws {
        try await refreshRefusedAs("refresh_expired")
        RecoveryURLProtocol.route("/me", .init())
        RecoveryURLProtocol.route("/members", .init(status: 503, body: #"{"detail":"unavailable"}"#))
        // The round's POST saved these; the abandon below must clear them.
        try! fixture.tokens.save(TokenPair(access_token: "access-2", refresh_token: "refresh-2", token_type: "bearer"))

        do {
            _ = try await fixture.repository.loadSession(refreshVault: false)
            XCTFail("a 503 on the members read opened a session")
        } catch {}

        XCTAssertNil(fixture.vault.heldUser())
        XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1")
        XCTAssertEqual(fixture.vault.activeScope()?.family, "family-1")
        fixture.repository.abandonSignIn()
        XCTAssertNil(fixture.tokens.refreshToken(), "the abandoned round's tokens must go")
        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
        let held = await OfflineQueue(baseDir: fixture.directory, key: fixture.vault.key, userId: "user-1").snapshot()
        XCTAssertEqual(held.map(\.idempotencyKey), [entry.idempotencyKey])
    }

    /// The sign-in form can be up while the cold start is still restoring: the rejection handler puts
    /// it up as soon as another request's refresh is refused, and `restore()` may still be on its
    /// session read. A sign-in started there waits for restore to settle. It used to run alongside
    /// it, and restore then acted on the ROUND's state: it adopted the round's fresh tokens and opened
    /// the claimed snapshot offline over the live session. Twin: Android
    /// `HeldVaultTest.aSignInStartedWhileTheColdStartIsRestoringWaitsForIt`.
    @MainActor func testASignInStartedWhileTheColdStartIsRestoringWaitsForIt() async throws {
        let restoreResponse = RecoveryResponseGate()
        defer { restoreResponse.release() }
        RecoveryURLProtocol.route("/me", .init(status: 401, body: #"{"detail":"Not authenticated"}"#, gate: restoreResponse))
        RecoveryURLProtocol.route("/auth/opaque/login/start", .init())
        let model = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        vm = model
        try await waitUntil { restoreResponse.isPending }
        // Another request's refresh is refused meanwhile: the rejection handler puts the form up.
        try await refreshRefusedAs("refresh_expired")
        try await waitUntil { if case .LoggedOut = model.auth { return true } else { return false } }
        RecoveryURLProtocol.route("/me", .init())

        model.loginStubbed()
        try await Task.sleep(nanoseconds: 250_000_000)
        XCTAssertTrue(restoreResponse.isPending)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 0, "sign-in must wait for the held restore response")
        restoreResponse.release()
        try await waitUntil(timeout: 30) { RecoveryURLProtocol.count("/auth/opaque/login/start") == 1 }

        try await waitUntil(timeout: 30) { if case .LoggedIn = model.auth { return true } else { return false } }
        guard case .LoggedIn(let opened) = model.auth else { return XCTFail("the sign-in did not open") }
        XCTAssertEqual(opened.me.display_name, "Live account", "the claimed snapshot was opened over the live session")
        XCTAssertFalse(OfflineState.shared.offline)
        XCTAssertTrue(fixture.repository.hasSession())
        XCTAssertNil(fixture.vault.heldUser())
        XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1")
        let queued = await fixture.repository.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(queued.map(\.idempotencyKey), [entry.idempotencyKey])
        XCTAssertEqual(replays.value, 1, "the claimed entry was not handed to the replay")
    }

    /// A claim lasts only until the vault next ends a session: after a sign-out wiped it, a later
    /// abandoned round (nothing claimed) clears as `clearLocalSession()` does. Twin: Android
    /// `HeldVaultTest.aClaimDoesNotOutliveTheSessionThatEnded`.
    func testAClaimDoesNotOutliveTheSessionThatEnded() async throws {
        try await refreshRefusedAs("refresh_expired")
        XCTAssertEqual(fixture.repository.reconcileHeldVault("user-1"), .resumed)
        fixture.repository.clearLocalSession()
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile("user-1").path),
                       "a sign-out kept the claimed user's queue")

        // The same user signs in again and abandons the round with nothing held.
        fixture.vault.setActiveScope("user-1", "family-1")
        try await fixture.vault.queue("user-1").enqueue(entry)
        try! fixture.tokens.save(TokenPair(access_token: "access-3", refresh_token: "refresh-3", token_type: "bearer"))
        fixture.repository.abandonSignIn()

        XCTAssertNil(fixture.vault.heldUser())
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile("user-1").path),
                       "a stale claim held data the round never claimed")
    }

    // MARK: - the sign-in form promises kept entries only when they are

    /// DossierMD refused a signed-in session as `refresh_expired`: the rejection handler signs out
    /// with the entries held, and the sign-in form says they are kept. Twin: Android
    /// `HeldVaultTest.anExpiredRefusalThatHeldSaysTheEntriesAreKept`.
    @MainActor func testAnExpiredRefusalThatHeldSaysTheEntriesAreKept() async throws {
        let model = try await signedInThenExpired(markerWritable: true)

        XCTAssertEqual(model.loginError, MainViewModel.sessionExpiredKeepsEntries)
        XCTAssertEqual(fixture.vault.heldUser(), "user-1")
    }

    /// The same expiry when the hold could not record its marker (a full disk): `OfflineVault.hold`
    /// wiped the data instead, so the form must not promise it is kept — it says only that the
    /// session expired (`MainViewModel.sessionExpired`). Twin: Android
    /// `HeldVaultTest.anExpiredRefusalWhoseHoldWipedDoesNotSayTheEntriesAreKept`.
    @MainActor func testAnExpiredRefusalWhoseHoldWipedDoesNotSayTheEntriesAreKept() async throws {
        let model = try await signedInThenExpired(markerWritable: false)

        XCTAssertNil(fixture.vault.heldUser())
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile("user-1").path))
        XCTAssertEqual(model.loginError, MainViewModel.sessionExpired)
    }

    /// A cold start that opens user-1's session live, then a request whose refresh is refused as
    /// `refresh_expired`; returns once the rejection handler has chosen the sign-in form's copy.
    @MainActor private func signedInThenExpired(markerWritable: Bool) async throws -> MainViewModel {
        let model = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        vm = model
        try await waitUntil { if case .LoggedIn = model.auth { return true } else { return false } }
        if !markerWritable {
            // A non-empty directory where held.json goes: the atomic write's rename cannot land.
            try FileManager.default.createDirectory(
                at: fixture.directory.appendingPathComponent("held.json").appendingPathComponent("blocker"),
                withIntermediateDirectories: true
            )
        }

        try await refreshRefusedAs("refresh_expired")
        try await waitUntil { model.loginError != nil }

        guard case .LoggedOut = model.auth else {
            XCTFail("an expired session stayed signed in: \(model.auth)")
            return model
        }
        return model
    }

    /// A hold that cannot record its marker (a full disk) must not leave the data neither active nor
    /// held — on disk under no marker, where the next sign-in would find it. It is wiped, as every
    /// refusal used to be.
    func testAHoldThatCannotRecordItsMarkerWipes() async throws {
        // A non-empty directory where held.json goes: the atomic write's rename cannot land.
        let marker = fixture.directory.appendingPathComponent("held.json")
        try FileManager.default.createDirectory(
            at: marker.appendingPathComponent("blocker"), withIntermediateDirectories: true
        )

        fixture.vault.hold()

        XCTAssertNil(fixture.vault.activeScope())
        XCTAssertNil(fixture.vault.heldUser())
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile("user-1").path),
                       "an unrecorded hold left the queue on disk")
    }

    /// release() re-points active.json and only then deletes held.json: a process that died between
    /// the two left both naming the signed-in user, and every later sign-out or revocation read that
    /// as data held for a signed-out user and skipped the wipe. Twin: Android
    /// `HeldVaultTest.aStaleHoldNamingTheSignedInUserDoesNotSurviveASignOut`.
    func testAStaleHoldNamingTheSignedInUserDoesNotSurviveASignOut() async throws {
        try #"{"user":"user-1","family":"family-1"}"#
            .write(to: fixture.directory.appendingPathComponent("held.json"), atomically: true, encoding: .utf8)
        XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1", "precondition: user-1 is signed in")

        fixture.repository.clearLocalSession()

        XCTAssertNil(fixture.vault.heldUser())
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile("user-1").path),
                       "a sign-out kept the signed-in user's queue")
    }

    /// Held data is for its owner's next sign-in only: no offline session, read or queue.
    func testAHeldVaultServesNoOfflineRead() async throws {
        try await refreshRefusedAs("refresh_expired")

        let offline = await fixture.repository.loadSessionOffline()
        XCTAssertNil(offline)
        XCTAssertNil(fixture.repository.offlineQueue())
        XCTAssertNil(fixture.repository.offlineScope())
    }

    // MARK: - harness

    private func assertRefusalWipes(_ code: String?, file: StaticString = #filePath, line: UInt = #line) async throws {
        try await refreshRefusedAs(code)

        XCTAssertNil(fixture.tokens.refreshToken(), file: file, line: line)
        XCTAssertNil(fixture.vault.heldUser(), file: file, line: line)
        XCTAssertNil(fixture.vault.activeScope(), file: file, line: line)
        XCTAssertFalse(FileManager.default.fileExists(atPath: queueFile("user-1").path),
                       "a \(code ?? "string-detail") refusal kept the queue", file: file, line: line)
    }

    /// A request 401s on `access-1` and the refresh POST is refused with DossierMD's JSON 401.
    private func refreshRefusedAs(_ code: String?) async throws {
        let detail = code.map { #"{"code":"\#($0)","message":"Please sign in again."}"# } ?? #""Not authenticated""#
        RecoveryURLProtocol.route("/auth/refresh", .init(status: 401, body: #"{"detail":\#(detail)}"#))
        RecoveryURLProtocol.route("/me", .init(status: 401, body: #"{"detail":"Not authenticated"}"#))
        _ = try? await fixture.repository.rawApi.me()
        XCTAssertTrue(fixture.tokens.isCurrentRejection(), "precondition: the refusal ended the session")
    }

    private func queueFile(_ userId: String) -> URL {
        fixture.directory.appendingPathComponent(userId).appendingPathComponent("queue.bin")
    }
}

/// How many times the repository asked for a replay of claimed held data.
final class ReplayCount: @unchecked Sendable {
    private let lock = NSLock()
    private var count = 0
    func increment() { lock.lock(); count += 1; lock.unlock() }
    var value: Int { lock.lock(); defer { lock.unlock() }; return count }
}
