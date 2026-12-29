import CryptoKit
import UserNotifications
import XCTest
@testable import DossierMD

/// The reminder poll and a reminder's "✓ Taken" action on a bad network.
///
/// - The poll is single-flight with one coalesced rerun. Every foreground and every `notifications`
///   SSE event (published on every write) used to start another full poll of about a dozen
///   requests, all at once. Twin: Android `Reminders.pollNow` (unique one-off work).
/// - The poll reads the feed from the network, never from the vault fallback, and no single read
///   can hold it: a single-flight poll stuck on a trickling socket would hold back every later
///   trigger. Twin: Android `ReminderWorker` (`repo.rawApi`).
/// - "✓ Taken" is released by the quick-log's write deadline, and a dose that cannot reach
///   DossierMD is captured, not lost. It reports "not recorded" — which puts the reminder back —
///   only when nothing holds the dose. In a background launch that never built the view model, it
///   still runs on the app's shared repository.
///
/// Reuses `RepoStubURLProtocol` (QuickLogCaptureTests.swift).
final class ReminderPollTests: XCTestCase {
    private var directory: URL!
    private var tokens: TokenStore!
    /// What the test host configured, put back after each test.
    private var hostRepository: DossierMDRepository?
    private var hostAuthRequested = false
    private var delivery: ReminderPollDelivery!

    override func setUp() async throws {
        executionTimeAllowance = 600 // several waits of up to `pinWait`
        hostRepository = Reminders.repository
        hostAuthRequested = Reminders.authRequested
        Reminders.repository = nil
        RepoStubURLProtocol.reset()
        // The first authorization request puts up a system alert that nothing here can answer.
        Reminders.authRequested = true
        delivery = ReminderPollDelivery()
        tokens = TokenStore(reminderDelivery: delivery.delivery)
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        await MainActor.run { OfflineState.shared.markOnline() }
    }

    override func tearDown() async throws {
        Reminders.repository = hostRepository
        Reminders.authRequested = hostAuthRequested
        tokens?.clear()
        RepoStubURLProtocol.reset()
        await MainActor.run { OfflineState.shared.markOnline() }
        if let directory { try? FileManager.default.removeItem(at: directory) }
    }

    // MARK: - Lease ownership at every suspension and OS acceptance

    @MainActor
    private func fixture(stage: PollStage? = nil) -> ReminderPollFixture {
        let f = ReminderPollFixture(stage: stage)
        addTeardownBlock { await f.close() }
        return f
    }

    @MainActor
    func testEachAwaitDropsAnOldSessionBeforeAnyAdd() async {
        for stage in [PollStage.authorization, .session, .widgets, .feed] {
            let f = fixture(stage: stage)
            let work = f.start()
            await fulfillment(of: [f.parked], timeout: 30)
            f.tokens.clear()
            f.release() // Deliberately ignores cancellation.
            await work.value
            XCTAssertEqual(f.addAttempts, [], "\(stage)")
            XCTAssertEqual(f.tokens.shownNotificationIds(), [])
            await f.close()
        }
    }

    @MainActor
    func testRotationKeepsLeaseButNewSignInRetiresIt() async throws {
        let f = fixture()
        let lease = try XCTUnwrap(f.publication.capture())
        let owner = try XCTUnwrap(f.tokens.refreshOwner())
        let published = try await f.tokens.saveRefreshed(owner, TokenPair(access_token: "a2", refresh_token: "r2"))
        XCTAssertTrue(published)
        XCTAssertTrue(f.publication.isCurrent(lease))
        try! f.tokens.save(TokenPair(access_token: "a3", refresh_token: "r3"))
        XCTAssertFalse(f.publication.isCurrent(lease))
        XCTAssertNil(f.publication.capture(), "new login requires explicit adoption")
    }

    @MainActor
    func testLocalPHIClearRetiresPublicationWithoutTokenChange() async throws {
        let f = fixture()
        let lease = try XCTUnwrap(f.publication.capture())
        LocalPHI.clearAll()
        XCTAssertFalse(f.publication.isCurrent(lease))
        let request = Reminders.notificationRequest(f.notes[0], familyId: "family-1", lockArmed: false,
                                                   ownerStamp: lease.requestOwnerStamp)
        let accepted = await f.publication.publish(request, lease: lease, recordShown: true)
        XCTAssertFalse(accepted)
        XCTAssertEqual(f.addAttempts, [])
        XCTAssertEqual(f.tokens.shownNotificationIds(), [])
        XCTAssertEqual(f.tokens.accessToken(), "access")
    }

    @MainActor
    func testLoadedFamilyCannotReplaceTheAdoptedFamily() async {
        let f = fixture()
        f.session = Session(me: f.session.me, activeFamilyId: "family-2", selfMemberId: nil, flagResolution: .resolved)
        await f.start().value
        XCTAssertEqual(f.preferredFamilies, ["family-1"])
        XCTAssertEqual(f.feedFamilies, [])
        XCTAssertEqual(f.addAttempts, [])
        XCTAssertEqual(f.tokens.shownNotificationIds(), [])
    }

    @MainActor
    func testSuccessfulLivePollRecordsOnlyAcceptedUnreadIds() async {
        let f = fixture()
        f.tokens.addShownNotificationIds(["shown"])
        f.notes = [ReminderPollFixture.note("read", read: true), ReminderPollFixture.note("shown"),
                   ReminderPollFixture.note("old-1"), ReminderPollFixture.note("old-2")]
        f.fake.reject(["old-2"])
        await f.start().value
        XCTAssertEqual(f.addAttempts, ["old-1", "old-2"])
        XCTAssertEqual(f.deliveredIds, ["old-1"])
        XCTAssertEqual(f.tokens.shownNotificationIds(), ["shown", "old-1"])
        await f.start().value
        XCTAssertEqual(f.addAttempts, ["old-1", "old-2", "old-2"], "only failed delivery is retried")
        XCTAssertEqual(f.tokens.shownNotificationIds(), ["shown", "old-1"])
        let request = f.fake.deliveredRequests.first
        XCTAssertEqual(request?.content.userInfo["mm_reminder_owner"] as? String,
                       f.publication.capture()?.requestOwnerStamp)
    }

    @MainActor
    func testShownIdsRetainOnlyTheLatest500() async {
        let f = fixture()
        f.notes = (0 ... 500).map { ReminderPollFixture.note("n\($0)") }
        await f.start().value
        let shown = f.tokens.shownNotificationIds()
        XCTAssertEqual(shown.count, 500)
        XCTAssertFalse(shown.contains("n0"))
        XCTAssertTrue(shown.contains("n500"))
    }

    private func bindPollScope(_ familyId: String = "family-1") throws {
        let identity = try XCTUnwrap(tokens.reminderIdentity())
        XCTAssertTrue(tokens.reminderPublication.bind(ReminderScope(userId: "user-1", familyId: familyId), identity: identity))
    }

    func testProductionPollUsesAdoptedNonDefaultFamily() async throws {
        let me = #"{"id":"user-1","email":"ada@example.com","display_name":"Ada","units":[{"id":"family-1","name":"Personal","is_personal":true,"role":"owner"},{"id":"family-2","name":"Family","is_personal":false,"role":"owner"}]}"#
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/me") == true {
                return .init(status: 200, contentType: "application/json", body: me)
            }
            return Self.pollReply(request, feed: .init(status: 200, contentType: "application/json", body: "[\(Self.note("family-2-note"))]"))
        }
        try bindPollScope("family-2")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        await Reminders.poll(repo) // Real loadSession; nil reads.
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/families/family-2/members").count, 1)
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/families/family-2/notifications").count, 1)
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/members").isEmpty)
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/notifications").isEmpty)
        XCTAssertEqual(delivery.deliveredIds, ["family-2-note"])
        XCTAssertEqual(tokens.shownNotificationIds(), ["family-2-note"])
    }

    func testProductionPollRejectsFallbackWhenAdoptedFamilyDisappears() async throws {
        RepoStubURLProtocol.respond { Self.pollReply($0, feed: .init(status: 200, contentType: "application/json", body: "[\(Self.note("fallback"))]")) }
        try bindPollScope("family-2") // /me now contains only personal family-1.
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        await Reminders.poll(DossierMDRepository(api: api, rawApi: api, tokens: tokens))
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/members").count, 1)
        XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/notifications").isEmpty)
        XCTAssertEqual(delivery.addAttempts, [])
        XCTAssertEqual(tokens.shownNotificationIds(), [])
    }

    @MainActor
    func testRetiredFeedNeverPostsForAnyExit() async {
        for exit in Exit.allCases {
            let f = fixture(stage: .feed)
            f.tokens.addShownNotificationIds(["seed-old"])
            let work = f.start()
            await fulfillment(of: [f.parked], timeout: 30)
            let retirement = f.begin(exit)
            await retirement.finish()
            f.release()
            await work.value
            XCTAssertEqual(f.addAttempts, [])
            XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
            XCTAssertTrue(f.pendingIds.isEmpty)
            XCTAssertTrue(f.deliveredIds.isEmpty)
            await f.close()
        }
    }

    @MainActor
    func testTeardownWaitsForLateAddAndRemovesItForEveryExit() async {
        for exit in Exit.allCases {
            let f = fixture(stage: .add)
            f.tokens.addShownNotificationIds(["seed-old"])
            let work = f.start()
            await fulfillment(of: [f.parked], timeout: 30)
            let retirement = f.begin(exit)
            XCTAssertFalse(retirement.isFinished)
            XCTAssertNil(f.publication.capture())
            XCTAssertFalse(f.publication.bind(ReminderScope(userId: "user-1", familyId: "family-2"),
                                               identity: TokenStore.ReminderIdentity(generation: 0)))
            f.release()
            await retirement.finish()
            await work.value
            XCTAssertTrue(retirement.isFinished)
            XCTAssertEqual(f.addAttempts, ["old-1"])
            XCTAssertTrue(f.pendingIds.isEmpty)
            XCTAssertTrue(f.deliveredIds.isEmpty)
            XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
            await f.close()
        }
    }

    @MainActor
    func testFamilyABAKeepsOldLeaseRetiredAndAllowsSameIdAgain() async throws {
        let f = fixture(stage: .add)
        let old = try XCTUnwrap(f.publication.capture())
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        let retirement = f.begin(.familySwitch)
        XCTAssertFalse(retirement.isFinished)
        f.release()
        await retirement.finish()
        await work.value
        await f.adopt(userId: "user-1", familyId: "family-2")
        await f.adopt(userId: "user-1", familyId: "family-1")
        XCTAssertFalse(f.publication.isCurrent(old))
        await f.start().value
        XCTAssertEqual(f.deliveredIds, ["old-1", "old-2"])
        XCTAssertEqual(f.tokens.shownNotificationIds(), ["old-1", "old-2"])
    }

    @MainActor
    func testFailedAddIsNotShownAndDoesNotHoldTeardown() async {
        let f = fixture(stage: .add)
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        let retirement = f.begin(.signOut)
        XCTAssertFalse(retirement.isFinished)
        f.failAdd()
        await retirement.finish()
        await work.value
        XCTAssertTrue(retirement.isFinished)
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
    }

    @MainActor
    func testLockUnlockOfSameUserRejectsOldFeed() async {
        let f = fixture(stage: .feed)
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        await f.begin(.lock).finish()
        f.tokens.setMemoryTokens("access", "sealed.refresh.token")
        await f.adopt(userId: "user-1", familyId: "family-1")
        f.release()
        await work.value
        XCTAssertTrue(f.addAttempts.isEmpty)
        await f.start().value
        XCTAssertEqual(f.deliveredIds, ["old-1", "old-2"])
    }

    @MainActor
    func testNewTokenStoreCannotUseAnotherStoresLease() async throws {
        let f = fixture()
        // Both stores restore the same persisted pair at generation zero. Different initial
        // generations must not be the reason the foreign lease is refused.
        let first = TokenStore(reminderDelivery: f.fake.delivery)
        let other = TokenStore(reminderDelivery: ReminderPollDelivery().delivery)
        let scope = ReminderScope(userId: "user-1", familyId: "family-1")
        let firstIdentity = try XCTUnwrap(first.reminderIdentity())
        let identity = try XCTUnwrap(other.reminderIdentity())
        XCTAssertEqual(firstIdentity, identity)
        XCTAssertTrue(first.reminderPublication.bind(scope, identity: firstIdentity))
        XCTAssertTrue(other.reminderPublication.bind(scope, identity: identity))
        let lease = try XCTUnwrap(first.reminderPublication.capture())
        let otherLease = try XCTUnwrap(other.reminderPublication.capture())
        XCTAssertEqual(lease.teardownGeneration, otherLease.teardownGeneration)
        XCTAssertEqual(lease.localPHIGeneration, otherLease.localPHIGeneration)
        XCTAssertFalse(other.reminderPublication.isCurrent(lease))
    }

    @MainActor
    func testTwoTeardownsJoinTheSameLateAdd() async {
        let f = fixture(stage: .add)
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        let first = f.begin(.signOut)
        let second = f.publication.retire()
        XCTAssertTrue(first === second)
        XCTAssertFalse(second.isFinished)
        f.release()
        async let one: Void = first.finish()
        async let two: Void = second.finish()
        _ = await (one, two)
        await work.value
        XCTAssertTrue(first.isFinished)
        XCTAssertTrue(f.deliveredIds.isEmpty)
    }

    @MainActor
    func testArmingLockPreservesPassiveReplacementAndNewPolls() async throws {
        let f = fixture()
        await f.start().value
        let old = try XCTUnwrap(f.publication.capture())
        let clears = f.fake.clearCount
        f.tokens.setMemoryTokens(f.tokens.accessToken(), f.tokens.refreshToken())
        try! f.tokens.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())
        XCTAssertFalse(f.publication.isCurrent(old))
        let replacement = f.neutralize()
        await replacement?.value
        XCTAssertEqual(f.fake.clearCount, clears)
        XCTAssertEqual(f.deliveredIds, ["old-1", "old-2"])
        XCTAssertTrue(f.fake.deliveredRequests.allSatisfy { $0.content.sound == nil && $0.content.interruptionLevel == .passive })
        f.notes = [ReminderPollFixture.note("armed-new")]
        await f.start().value
        XCTAssertTrue(f.deliveredIds.contains("armed-new"))
    }

    @MainActor
    func testIdentityChangeSerializesSameIdAdd() async throws {
        let f = fixture(stage: .add)
        f.notes = [ReminderPollFixture.note("old-1")]
        let oldWork = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        f.tokens.setMemoryTokens(f.tokens.accessToken(), f.tokens.refreshToken())
        try! f.tokens.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())
        let lease = try XCTUnwrap(f.publication.capture())
        let request = Reminders.notificationRequest(f.notes[0], familyId: "family-1", lockArmed: true,
                                                  ownerStamp: lease.requestOwnerStamp)
        let waiting = expectation(description: "current identity waits for old same-ID cleanup")
        f.fake.expectSameIdWait(waiting)
        let current = Task { await f.publication.publish(request, lease: lease, recordShown: true) }
        await fulfillment(of: [waiting], timeout: 30)
        XCTAssertEqual(f.addAttempts, ["old-1"], "same-ID work reached admission but must wait")
        f.release()
        await oldWork.value
        let accepted = await current.value
        XCTAssertTrue(accepted)
        XCTAssertEqual(f.addAttempts, ["old-1", "old-1"])
        XCTAssertEqual(f.deliveredIds, ["old-1"])
        XCTAssertEqual(f.tokens.shownNotificationIds(), ["old-1"])
    }

    @MainActor
    func testCancelDropsCoalescedRerun() async {
        let first = Parked<Void>("first run")
        var runs = 0
        let runner = CoalescedRun { @MainActor in runs += 1; await first.wait() }
        let work = runner.request()
        await fulfillment(of: [first.entered], timeout: 30)
        for _ in 0..<5 { runner.request() }
        runner.cancel()
        first.release(())
        await work.value
        XCTAssertEqual(runs, 1)
    }

    @MainActor
    func testLateCancelledRunCannotClearANewRunnersTask() async {
        let old = Parked<Void>("old run"), fresh = Parked<Void>("new run"), rerun = Parked<Void>("coalesced rerun")
        let runner = CoalescedRun { await old.wait() }
        let oldTask = runner.request()
        await fulfillment(of: [old.entered], timeout: 30)
        runner.cancel()
        let freshTask = runner.request { await fresh.wait() }
        await fulfillment(of: [fresh.entered], timeout: 30)
        old.release(())
        await oldTask.value
        let joined = runner.request { await rerun.wait() }
        fresh.release(())
        await fulfillment(of: [rerun.entered], timeout: 30)
        rerun.release(())
        await joined.value
        await freshTask.value
    }

    @MainActor
    func testFreshTriggerAfterDrainRunsOnce() async {
        let gate = Parked<Void>("old run")
        var runs = 0
        let runner = CoalescedRun { @MainActor in runs += 1; await gate.wait() }
        let old = runner.request()
        await fulfillment(of: [gate.entered], timeout: 30)
        for _ in 0..<5 { runner.request() }
        runner.cancel()
        gate.release(())
        await old.value
        let fresh = runner.request { @MainActor in runs += 1 }
        await fresh.value
        XCTAssertEqual(runs, 2)
    }

    @MainActor
    func testLastCoalescedRequestSuppliesTheSingleRerun() async {
        let gate = Parked<Void>("original run")
        var ran: [String] = []
        let runner = CoalescedRun { @MainActor in ran.append("original"); await gate.wait() }
        let work = runner.request()
        await fulfillment(of: [gate.entered], timeout: 30)
        runner.request { @MainActor in ran.append("superseded") }
        runner.request { @MainActor in ran.append("last") }
        gate.release(())
        await work.value
        XCTAssertEqual(ran, ["original", "last"])
    }

    @MainActor
    func testQueuedTakenCannotBorrowAnAdoptedOwnersLease() async {
        for destination in [("user-1", "family-2"), ("user-2", "family-1")] {
            let f = fixture()
            f.queueTakenBeforeDispatch()
            if destination.0 == "user-2" { try! f.tokens.save(TokenPair(access_token: "other-access", refresh_token: "other-refresh")) }
            await f.adopt(userId: destination.0, familyId: destination.1)
            let shade = f.deliveredIds
            await f.runQueuedTaken()
            XCTAssertTrue(f.intakeRequests.isEmpty)
            XCTAssertEqual(f.putBackAttempts, [])
            XCTAssertEqual(f.deliveredIds, shade)
            XCTAssertEqual(f.takenCompletionCount, 1)
            await f.close()
        }
    }

    @MainActor
    func testRetainedTakenRequestCannotAcquireAnAlreadyAdoptedOwner() async {
        let f = fixture()
        f.retainTakenRequest()
        await f.adopt(userId: "user-1", familyId: "family-2")
        await f.dispatchRetainedTakenAndWait()
        XCTAssertTrue(f.intakeRequests.isEmpty)
        XCTAssertTrue(f.putBackAttempts.isEmpty)
        XCTAssertEqual(f.takenCompletionCount, 1)
    }

    @MainActor
    func testUnstampedTakenCannotLogUnderBoundOwner() async {
        let f = fixture()
        f.retainTakenRequest(includeOwnerStamp: false)
        await f.dispatchRetainedTakenAndWait()
        XCTAssertTrue(f.intakeRequests.isEmpty)
        XCTAssertTrue(f.putBackAttempts.isEmpty)
        XCTAssertTrue(f.cancellationAttempts.isEmpty)
        XCTAssertEqual(f.takenCompletionCount, 1)
    }

    @MainActor
    func testLiveStampedTakenStillLogsOnceAndQuietlyRestoresOnRefusal() async {
        let f = fixture()
        f.retainTakenRequest()
        await f.dispatchRetainedTakenAndWait()
        XCTAssertEqual(f.intakeRequests.count, 1)
        XCTAssertEqual(f.putBackAttempts, ["taken-1"])
        let request = f.fake.deliveredRequests.first
        XCTAssertEqual(request?.content.title, "Vitamin D")
        XCTAssertEqual(request?.content.categoryIdentifier, Reminders.supplementCategoryId)
        XCTAssertNil(request?.content.sound)
        XCTAssertEqual(request?.content.interruptionLevel, .passive)
        XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
        XCTAssertEqual(f.takenCompletionCount, 1)
    }

    @MainActor
    func testRetainedTakenIsRejectedWhileNewLoginSessionReadIsParked() async throws {
        for stamp in [true, false] {
            let f = fixture()
            f.retainTakenRequest(includeOwnerStamp: stamp)
            let login = f.startLoginWithParkedSessionRead()
            await fulfillment(of: [f.loginSessionReadParked], timeout: 30)
            XCTAssertEqual(f.tokens.accessToken(), "other-access")
            XCTAssertNil(f.publication.capture())
            let retirement = try XCTUnwrap(f.publication.currentRetirement)
            await retirement.finish()
            let removals = f.cancellationAttempts
            await f.dispatchRetainedTakenAndWait()
            XCTAssertTrue(f.intakeRequests.isEmpty)
            XCTAssertTrue(f.putBackAttempts.isEmpty)
            XCTAssertEqual(f.cancellationAttempts, removals)
            XCTAssertEqual(f.takenCompletionCount, 1)
            f.releaseLoginSessionRead()
            _ = try await login.value
            await f.adopt(userId: "user-2", familyId: "family-1")
            XCTAssertTrue(f.intakeRequests.isEmpty)
            await f.close()
        }
    }

    @MainActor
    func testRetainedTakenIsRejectedDuringRetirement() async {
        let f = fixture(stage: .add)
        f.retainTakenRequest()
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        let retirement = f.begin(.familySwitch)
        let removals = f.cancellationAttempts
        await f.dispatchRetainedTakenAndWait()
        XCTAssertFalse(retirement.isFinished)
        XCTAssertTrue(f.intakeRequests.isEmpty)
        XCTAssertEqual(f.cancellationAttempts, removals)
        f.release()
        await retirement.finish()
        await work.value
        // A finished drain with still usable tokens cannot manufacture a cold-start owner.
        await f.dispatchRetainedTakenAndWait()
        XCTAssertTrue(f.intakeRequests.isEmpty)
        XCTAssertTrue(f.putBackAttempts.isEmpty)
    }

    /// Without the family's keys the server answers 428: the dose is recorded and waits for them, so
    /// its reminder does not come back. TWIN: Android
    /// SupplementActionReceiverTest.aTakenTapWithoutTheFamilyKeysIsRecordedAndWaitsForThem.
    @MainActor
    func testTakenWithoutTheFamilyKeysIsRecordedAndWaits() async throws {
        let f = fixture()
        ReminderLifecycleURLProtocol.reply("/supplements/s/log", status: 428,
                                           body: #"{"detail":{"code":"vault_locked","family_id":"family-1"}}"#)
        let coldTokens = TokenStore(reminderDelivery: f.fake.delivery)
        let api = ApiService(tokens: coldTokens, session: ReminderLifecycleURLProtocol.session())
        let coldRepo = DossierMDRepository(api: api, rawApi: api, tokens: coldTokens, vault: f.vault)
        let content = UNMutableNotificationContent()
        content.userInfo = ["family_id": "family-1", "supplement_id": "s"]
        let request = UNNotificationRequest(identifier: "taken-1", content: content, trigger: nil)
        Reminders.repository = nil
        await withCheckedContinuation { continuation in
            NotificationDelegate().handleTakenTap(request, familyId: "family-1", supplementId: "s", repository: coldRepo) {
                continuation.resume()
            }
        }
        for _ in 0..<3000 where f.intakeRequests.isEmpty { try await Task.sleep(nanoseconds: 10_000_000) }
        XCTAssertEqual(f.intakeRequests.count, 1)
        let queue = try XCTUnwrap(coldRepo.offlineQueue())
        await queue.sender.acquire()
        let rows = await queue.snapshot()
        await queue.sender.release()
        XCTAssertEqual(rows.count, 1)
        XCTAssertEqual(rows.first?.willReplay, true)
        XCTAssertNil(rows.first?.failureStatus)
        XCTAssertTrue(f.putBackAttempts.isEmpty)
    }

    @MainActor
    func testUnchangedColdStartTakenCanStillRecordOffline() async throws {
        let f = fixture()
        f.retainTakenRequest(includeOwnerStamp: false)
        let coldTokens = TokenStore(reminderDelivery: f.fake.delivery)
        let api = ApiService(tokens: coldTokens, session: ReminderLifecycleURLProtocol.session())
        let coldRepo = DossierMDRepository(api: api, rawApi: api, tokens: coldTokens, vault: f.vault)
        let content = UNMutableNotificationContent()
        content.userInfo = ["family_id": "family-1", "supplement_id": "s"]
        let request = UNNotificationRequest(identifier: "taken-1", content: content, trigger: nil)
        Reminders.repository = nil
        let send = Parked<Void>("cold-start captured dose send")
        ReminderLifecycleURLProtocol.park("/supplements/s/log", send)
        ReminderLifecycleURLProtocol.reply("/supplements/s/log", status: 503, body: "{}")
        await withCheckedContinuation { continuation in
            NotificationDelegate().handleTakenTap(request, familyId: "family-1", supplementId: "s", repository: coldRepo) {
                continuation.resume()
            }
        }
        await fulfillment(of: [send.entered], timeout: 30)
        send.release(())
        let queue = try XCTUnwrap(coldRepo.offlineQueue())
        await queue.sender.acquire()
        let rows = await queue.snapshot()
        await queue.sender.release()
        XCTAssertEqual(rows.count, 1)
        XCTAssertEqual(f.intakeRequests.count, 1)
        XCTAssertTrue(f.putBackAttempts.isEmpty)
        XCTAssertTrue(f.cancellationAttempts.isEmpty)
    }

    @MainActor
    func testPrivacyEnumerationCannotReplaceAfterTeardown() async {
        let f = fixture()
        await f.start().value
        let enumeration = Parked<Void>("privacy enumeration")
        f.fake.parkEnumeration(enumeration)
        let neutralize = f.neutralize()
        await fulfillment(of: [enumeration.entered], timeout: 30)
        await f.begin(.signOut).finish()
        enumeration.release(())
        await neutralize?.value
        XCTAssertEqual(f.addAttempts, ["old-1", "old-2"])
        XCTAssertTrue(f.deliveredIds.isEmpty)
    }

    @MainActor
    func testTakenCompletionCannotPutBackAfterTeardown() async {
        let f = fixture()
        f.retainTakenRequest()
        let log = Parked<Void>("taken write")
        ReminderLifecycleURLProtocol.park("/supplements/s/log", log)
        let tap = Task { await f.dispatchRetainedTakenAndWait() }
        await fulfillment(of: [log.entered], timeout: 30)
        await f.begin(.signOut).finish()
        log.release(())
        await tap.value
        XCTAssertTrue(f.putBackAttempts.isEmpty)
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertEqual(f.takenCompletionCount, 1)
    }

    @MainActor
    func testViewModelLogoutRetiresBeforeServerReply() async throws {
        let f = fixture(stage: .add)
        let vm = await f.viewModel()
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        let server = Parked<Void>("logout server reply")
        ReminderLifecycleURLProtocol.park("/auth/logout", server)
        vm.logout()
        XCTAssertNil(f.publication.capture(), "ownership retires synchronously, before the server await")
        await fulfillment(of: [server.entered], timeout: 30)
        let retirement = try XCTUnwrap(f.publication.currentRetirement)
        XCTAssertFalse(retirement.isFinished)
        server.release(())
        f.release()
        await vm.awaitReminderTeardown()
        await f.loggedOut(vm)
        await work.value
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
    }

    @MainActor
    func testViewModelInstantLockDrainsBeforeUnlock() async throws {
        let f = fixture(stage: .add)
        let vm = await f.viewModel()
        await f.enablePin(vm)
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        vm.setLockTimeout(0)
        vm.onAppBackgrounded()
        XCTAssertTrue(vm.locked)
        XCTAssertNil(f.tokens.accessToken())
        let retirement = try XCTUnwrap(f.publication.currentRetirement)
        XCTAssertFalse(retirement.isFinished)
        vm.onAppForegrounded()
        let unlocking = Task { await f.unlock(vm) }
        XCTAssertNil(f.publication.capture())
        f.release()
        await vm.awaitReminderTeardown()
        await unlocking.value
        await work.value
        XCTAssertFalse(vm.locked)
        XCTAssertNotNil(f.publication.capture())
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
    }

    @MainActor
    func testViewModelFamilyAdoptionRetiresWithoutTokenMutation() async throws {
        let f = fixture(stage: .add)
        let vm = await f.viewModel()
        let identity = f.tokens.reminderIdentity()
        let old = try XCTUnwrap(f.publication.capture())
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        ReminderLifecycleURLProtocol.reply("/me", body: ReminderPollFixture.meJson.replacingOccurrences(of: "family-1", with: "family-2"))
        let retired = expectation(description: "production family adoption retires")
        f.fake.expectClear(retired)
        let adoption = Task { try await vm.adoptErasedFamilySession() }
        await fulfillment(of: [retired], timeout: 30)
        let retirement = try XCTUnwrap(f.publication.currentRetirement)
        XCTAssertFalse(retirement.isFinished)
        f.release()
        try await adoption.value
        await work.value
        XCTAssertEqual(f.tokens.reminderIdentity(), identity)
        XCTAssertFalse(f.publication.isCurrent(old))
        XCTAssertEqual(f.publication.capture()?.scope.familyId, "family-2")
        ReminderLifecycleURLProtocol.reply("/me", body: ReminderPollFixture.meJson)
        try await vm.adoptErasedFamilySession()
        XCTAssertEqual(f.publication.capture()?.scope.familyId, "family-1")
        XCTAssertFalse(f.publication.isCurrent(old))
        await f.start().value
        XCTAssertEqual(f.deliveredIds, ["old-1", "old-2"])
    }

    @MainActor
    func testViewModelDuressCannotRestoreOldNotification() async throws {
        let f = fixture(stage: .add)
        let vm = await f.viewModel()
        await f.enablePin(vm, duress: "135790")
        let sealed = f.tokens.pinSealedRefresh()
        let queue = try XCTUnwrap(f.repo.offlineQueue())
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: UUID().uuidString, kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
        for folder in LocalPHI.folders {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try Data("fictional fixture".utf8).write(to: folder.appendingPathComponent("duress-fixture"))
        }
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        vm.setLockTimeout(0)
        vm.onAppBackgrounded()
        XCTAssertTrue(vm.locked)
        vm.onAppForegrounded()
        let ended = expectation(description: "duress classified before token mutation")
        let prior = f.tokens.onSessionEnding
        f.tokens.onSessionEnding = {
            XCTAssertNil(f.tokens.refreshToken(), "ordinary lock already removed live tokens")
            prior?()
            ended.fulfill()
        }
        vm.unlockWithPin("135790")
        await fulfillment(of: [ended], timeout: pinWait)
        let retirement = try XCTUnwrap(f.publication.currentRetirement)
        XCTAssertFalse(retirement.isFinished)
        f.release()
        await vm.awaitReminderTeardown()
        await f.loggedOut(vm)
        await work.value
        XCTAssertEqual(f.tokens.pinSealedRefresh(), sealed)
        XCTAssertNil(f.repo.offlineQueue())
        for folder in LocalPHI.folders {
            XCTAssertTrue((try? FileManager.default.contentsOfDirectory(atPath: folder.path).isEmpty) ?? true)
        }
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
    }

    @MainActor
    func testCurrentRefreshExpiryClearsNoticesButKeepsHeldVault() async throws {
        let f = fixture(stage: .add)
        let vm = await f.viewModel()
        let queue = try XCTUnwrap(f.repo.offlineQueue())
        try await queue.enqueue(OfflineQueue.PendingWrite(idempotencyKey: UUID().uuidString, kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
        let work = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        let owner = try XCTUnwrap(f.tokens.refreshOwner())
        XCTAssertTrue(f.tokens.rejectRefresh(owner, .expired))
        f.release()
        await vm.awaitReminderTeardown()
        await f.loggedOut(vm)
        await work.value
        XCTAssertTrue(f.repo.holdsOfflineDataForSignIn())
        XCTAssertEqual(f.vault.heldUser(), "user-1")
        XCTAssertNil(f.repo.offlineScope())
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
        XCTAssertEqual(vm.loginError, MainViewModel.sessionExpiredKeepsEntries)
        // Hold invalidates the old queue object. Reopen its encrypted on-disk copy only after
        // checking the held/closed state, as the same user's next sign-in does.
        XCTAssertTrue(f.vault.release("user-1"))
        let rows = await f.vault.queue("user-1").snapshot()
        XCTAssertEqual(rows.count, 1)
    }

    @MainActor
    func testLockUnlockResumesLivePollingWithoutRestart() async {
        let f = fixture(stage: .feed)
        let vm = await f.viewModel()
        await f.enablePin(vm)
        let old = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        vm.setLockTimeout(0)
        vm.onAppBackgrounded()
        await vm.awaitReminderTeardown()
        vm.onAppForegrounded()
        await f.unlock(vm)
        f.release()
        await old.value
        await assertFreshProductionPoll(f)
    }

    @MainActor
    func testLogoutLoginResumesLivePollingWithoutRestart() async {
        let f = fixture(stage: .feed)
        let vm = await f.viewModel()
        let old = f.start()
        await fulfillment(of: [f.parked], timeout: 30)
        vm.logout()
        await f.loggedOut(vm)
        await vm.awaitReminderTeardown()
        ReminderLifecycleURLProtocol.reply("/auth/opaque/login/finish", body: #"{"access_token":"access-2","refresh_token":"new.refresh.token","token_type":"bearer"}"#)
        vm.loginStubbed()
        await f.loggedIn(vm)
        f.release()
        await old.value
        await assertFreshProductionPoll(f)
    }

    @MainActor
    func testOfflineUnlockKeepsUIAndResumesOnlyAfterAccessMint() async {
        let f = fixture()
        let vm = await f.viewModel()
        await f.enablePin(vm)
        vm.setLockTimeout(0)
        vm.onAppBackgrounded()
        await vm.awaitReminderTeardown()
        ReminderLifecycleURLProtocol.reply("/auth/refresh", status: 503, body: "{}")
        vm.onAppForegrounded()
        await f.unlock(vm)
        XCTAssertFalse(vm.locked)
        guard case .LoggedIn = vm.auth else { return XCTFail("offline unlock lost the held UI session") }
        XCTAssertNil(f.publication.capture(), "refresh-only sessions cannot poll")
        ReminderLifecycleURLProtocol.reply("/auth/refresh", body: #"{"access_token":"access-2","refresh_token":"new.refresh.token","token_type":"bearer"}"#)
        // A refresh joins one already on the wire, which may still get the 503.
        var refreshed = await f.repo.refreshAccess(deadline: pinWait)
        if refreshed == .offline { refreshed = await f.repo.refreshAccess(deadline: pinWait) }
        XCTAssertEqual(refreshed, .ok)
        await assertFreshProductionPoll(f)
    }

    // Coming back online starts a reconnect, and opening the app starts a reminder check. Whichever
    // read begins first is held at its last request until the other has finished.
    @MainActor
    func testReconnectDuringAReminderCheckLeavesBothWorking() async {
        let f = fixture()
        let vm = await f.viewModel()
        vm.onAppForegrounded()
        ReminderLifecycleURLProtocol.reply("/notifications", body: "[\(Self.note("fresh-owned"))]")
        let held = Parked<Void>("reminder check's session read")
        ReminderLifecycleURLProtocol.park("/usage", held)
        Reminders.pollNow()
        await fulfillment(of: [held.entered], timeout: 30)
        OfflineState.shared.markOffline(1_234)
        vm.reloadSession()
        await waitFor("the app came back online") { !OfflineState.shared.offline }
        held.release(())
        await waitFor("the reminder was posted") { f.deliveredIds == ["fresh-owned"] }
    }

    @MainActor
    func testReminderCheckDuringAReconnectLeavesBothWorking() async {
        let f = fixture()
        let vm = await f.viewModel()
        vm.onAppForegrounded()
        ReminderLifecycleURLProtocol.reply("/notifications", body: "[\(Self.note("fresh-owned"))]")
        let held = Parked<Void>("reconnect's session read")
        ReminderLifecycleURLProtocol.park("/usage", held)
        OfflineState.shared.markOffline(1_234)
        vm.reloadSession()
        await fulfillment(of: [held.entered], timeout: 30)
        Reminders.pollNow()
        await waitFor("the reminder was posted") { f.deliveredIds == ["fresh-owned"] }
        XCTAssertTrue(OfflineState.shared.offline)
        held.release(())
        await waitFor("the app came back online") { !OfflineState.shared.offline }
    }

    @MainActor
    private func waitFor(_ what: String, _ condition: () -> Bool) async {
        let deadline = Date().addingTimeInterval(15)
        while !condition(), Date() < deadline { try? await Task.sleep(nanoseconds: 20_000_000) }
        XCTAssertTrue(condition(), what)
    }

    @MainActor
    private func assertFreshProductionPoll(_ f: ReminderPollFixture) async {
        ReminderLifecycleURLProtocol.reply("/notifications", body: "[\(Self.note("fresh-owned"))]")
        let accepted = Parked<Void>("fresh production poll add")
        f.fake.parkAdd(accepted)
        Reminders.pollNow()
        await fulfillment(of: [accepted.entered], timeout: 30)
        accepted.release(())
        XCTAssertEqual(f.fake.addAttempts.filter { $0 == "fresh-owned" }.count, 1)
        XCTAssertEqual(f.deliveredIds, ["fresh-owned"])
        XCTAssertEqual(f.tokens.shownNotificationIds(), ["fresh-owned"])
    }

    // MARK: - One poll at a time, one coalesced rerun

    /// Holds every run until the test releases it, and records how many ran and how many were ever
    /// in flight at once.
    private final class HeldWork: @unchecked Sendable {
        private let lock = NSLock()
        private var runs = 0
        private var active = 0
        private var maxActive = 0
        private var held: [CheckedContinuation<Void, Never>] = []
        private let entries = [XCTestExpectation(description: "first run held"), XCTestExpectation(description: "second run held")]

        func run() async {
            began()
            await withCheckedContinuation { park($0) }
            ended()
        }

        // The lock is only ever taken in these synchronous steps (NSLock is not async-safe).
        private func began() {
            lock.lock(); defer { lock.unlock() }
            runs += 1
            active += 1
            maxActive = max(maxActive, active)
        }

        private func park(_ continuation: CheckedContinuation<Void, Never>) {
            lock.lock(); defer { lock.unlock() }
            held.append(continuation)
            entries[runs - 1].fulfill()
        }

        private func ended() {
            lock.lock(); defer { lock.unlock() }
            active -= 1
        }

        /// Release every held run.
        func release() {
            lock.lock()
            let waiting = held
            held = []
            lock.unlock()
            waiting.forEach { $0.resume() }
        }

        var counts: (runs: Int, maxActive: Int, held: Int) {
            lock.lock(); defer { lock.unlock() }
            return (runs, maxActive, held.count)
        }

        func entry(_ run: Int) -> XCTestExpectation { entries[run - 1] }
    }

    private struct NeverStarted: Error {}

    /// Five triggers while a poll is in flight — a burst of SSE events — make exactly ONE more poll,
    /// after the first, never alongside it. Before: six full polls at once.
    @MainActor
    func testOverlappingPollsCoalesceToOneRerun() async throws {
        let work = HeldWork()
        let runner = CoalescedRun { await work.run() }

        let served = runner.request()
        await fulfillment(of: [work.entry(1)], timeout: 30)
        for _ in 0 ..< 5 { runner.request() }
        XCTAssertEqual(work.counts.runs, 1, "a trigger started a second poll alongside the first")

        work.release()
        await fulfillment(of: [work.entry(2)], timeout: 30)
        XCTAssertEqual(work.counts.runs, 2, "the triggers made during the first poll were dropped, or made more than one rerun")
        work.release()
        await served.value

        XCTAssertEqual(work.counts.runs, 2)
        XCTAssertEqual(work.counts.maxActive, 1, "two polls ran at once")
    }

    /// A trigger after the last poll ended starts a fresh one: the single flight never wedges shut.
    @MainActor
    func testATriggerAfterThePollEndedStartsAFreshOne() async throws {
        let work = HeldWork()
        let runner = CoalescedRun { await work.run() }

        let first = runner.request()
        await fulfillment(of: [work.entry(1)], timeout: 30)
        work.release()
        await first.value

        let second = runner.request()
        await fulfillment(of: [work.entry(2)], timeout: 30)
        work.release()
        await second.value

        XCTAssertEqual(work.counts.runs, 2)
        XCTAssertEqual(work.counts.maxActive, 1)
    }

    /// Wait (up to 10 s) until at least [n] requests ending in [pathSuffix] have been sent.
    private func waitForRequests(_ pathSuffix: String, _ n: Int) async throws {
        let deadline = Date().addingTimeInterval(10)
        while RepoStubURLProtocol.requests(pathSuffix: pathSuffix).count < n {
            guard Date() < deadline else { throw NeverStarted() }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
    }

    /// The same burst through `pollNow` itself: it goes through the single flight, so six triggers
    /// make two polls. Before: six full polls at once, each reading the session and the feed.
    @MainActor
    func testOverlappingPollNowCallsMakeOneRerun() async throws {
        RepoStubURLProtocol.respond {
            Self.pollReply($0, feed: .init(status: 200, contentType: "application/json", body: "[]", delay: 1))
        }
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        Reminders.repository = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        try bindPollScope()

        Reminders.pollNow()
        try await waitForRequests("/notifications", 1) // the first poll is on its feed read
        for _ in 0 ..< 5 { Reminders.pollNow() }
        try await waitForRequests("/notifications", 2)
        // Past the rerun's own feed read: a third poll, had one been started, would have read by now.
        try await Task.sleep(nanoseconds: 2_500_000_000)

        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/notifications").count, 2, "feed reads")
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/me").count, 2, "session reads")
    }

    // MARK: - The poll's reads

    private static let meJson =
        #"{"id":"user-1","email":"ada@example.com","display_name":"Ada","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#

    private static func note(_ id: String) -> String {
        #"{"id":"\#(id)","kind":"reminder","read":false,"title":"Vitamin D"}"#
    }

    /// The session reads answer at once; the feed answers [feed].
    private static func pollReply(
        _ request: URLRequest, feed: RepoStubURLProtocol.Reply, meDelay: TimeInterval = 0
    ) -> RepoStubURLProtocol.Reply {
        let path = request.url?.path ?? ""
        if path.hasSuffix("/notifications") { return feed }
        if path.hasSuffix("/me") { return .init(status: 200, contentType: "application/json", body: meJson, delay: meDelay) }
        return .init(status: 200, contentType: "application/json", body: path.hasSuffix("/members") ? "[]" : "{}")
    }

    /// The app's two clients: [api] is the vault read-fallback over a snapshot whose feed holds one
    /// note already read on another device; [rawApi] is the plain client. The repository itself has
    /// no vault, so no snapshot sweep adds requests of its own.
    private func pollRepo() throws -> DossierMDRepository {
        try bindPollScope()
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("user-1", "family-1")
        XCTAssertTrue(vault.write("user-1", "family-1", VaultDatasets.NOTIFICATIONS, "[\(Self.note("stale"))]"))
        let fallback = OfflineFallbackApi(tokens: tokens, session: RepoStubURLProtocol.session(), vault: vault)
        let raw = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        return DossierMDRepository(api: fallback, rawApi: raw, tokens: tokens)
    }

    /// Known offline, the fallback client answers from the snapshot without asking. The poll read
    /// its feed through it, so it posted a stale list and never saw what is actually due.
    func testThePollReadsTheFeedFromTheNetworkNotTheOfflineSnapshot() async throws {
        RepoStubURLProtocol.respond {
            Self.pollReply($0, feed: .init(status: 200, contentType: "application/json", body: "[\(Self.note("fresh"))]"))
        }
        let repo = try pollRepo()
        await MainActor.run { OfflineState.shared.markOffline(nil) }

        await Reminders.poll(repo)

        let shown = tokens.shownNotificationIds()
        XCTAssertTrue(shown.contains("fresh"), "the reminder due now was never read")
        XCTAssertFalse(shown.contains("stale"), "a reminder from the offline snapshot was posted as new")
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/notifications").count, 1)
    }

    /// A 5xx on the feed read is not a reason to post the snapshot, nor to raise the offline banner
    /// from a poll.
    func testAFailedFeedReadNeitherPostsTheSnapshotNorMarksTheAppOffline() async throws {
        RepoStubURLProtocol.respond {
            Self.pollReply($0, feed: .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>"))
        }
        let repo = try pollRepo()

        await Reminders.poll(repo)

        XCTAssertFalse(tokens.shownNotificationIds().contains("stale"), "a reminder from the offline snapshot was posted as new")
        let offline = await MainActor.run { OfflineState.shared.offline }
        XCTAssertFalse(offline, "the poll marked the app offline")
    }

    /// A session read that never finishes gives up at its own deadline, so the single flight moves on.
    func testAStalledSessionReadDoesNotHoldThePoll() async throws {
        RepoStubURLProtocol.respond {
            Self.pollReply($0, feed: .init(status: 200, contentType: "application/json", body: "[]"), meDelay: 45)
        }
        let repo = try pollRepo()

        let started = Date()
        await Reminders.poll(repo)

        XCTAssertLessThan(Date().timeIntervalSince(started), OfflinePolicy.readDeadline + 5,
                          "the poll waited out a stalled /me")
    }

    /// A feed read that never finishes gives up at the read deadline too.
    func testAStalledFeedReadDoesNotHoldThePoll() async throws {
        RepoStubURLProtocol.respond {
            Self.pollReply($0, feed: .init(status: 200, contentType: "application/json", body: "[]", delay: 45))
        }
        let repo = try pollRepo()

        let started = Date()
        await Reminders.poll(repo)

        XCTAssertLessThan(Date().timeIntervalSince(started), OfflinePolicy.readDeadline + 5,
                          "the poll waited out a stalled feed read")
        XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/notifications").count, 1)
    }

    // MARK: - "✓ Taken"

    private static let intakeJson =
        #"{"id":"i","supplement_id":"s","member_id":"m","taken_on":"2026-09-24","source":"manual"}"#

    /// A repository with a live offline queue, as the app has once a session armed the vault scope.
    private func takenRepo(withVault: Bool = true) -> DossierMDRepository {
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("user-1", "family-1")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        return DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: withVault ? vault : nil)
    }

    private func sentKeys() -> [String] {
        RepoStubURLProtocol.requests(pathSuffix: "/families/family-1/supplements/s/log", method: "POST")
            .compactMap { $0.request.value(forHTTPHeaderField: "Idempotency-Key") }
    }

    private func capturedReply(_ reply: RepoStubURLProtocol.Reply) -> XCTestExpectation {
        let entered = expectation(description: "captured Taken sender entered")
        RepoStubURLProtocol.respond { request in
            if request.url?.path.hasSuffix("/supplements/s/log") == true { entered.fulfill() }
            return reply
        }
        return entered
    }

    private func settleCapturedTaken(_ repo: DossierMDRepository, entered: XCTestExpectation) async throws {
        await fulfillment(of: [entered], timeout: 30)
        let queue = try XCTUnwrap(repo.offlineQueue())
        // Entry proves the detached sender owns this lease; joining it proves its effect settled.
        await queue.sender.acquire()
        await queue.sender.release()
    }

    func testATakenTapDossierMDAnswersIsRecorded() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: Self.intakeJson) }
        let repo = takenRepo(withVault: false)

        let recorded = await Reminders.logTakenAction(repo, familyId: "family-1", supplementId: "s")

        XCTAssertTrue(recorded)
        XCTAssertEqual(sentKeys().count, 1)
        let queued = await repo.offlineQueue()?.snapshot() ?? []
        XCTAssertTrue(queued.isEmpty)
    }

    /// These two zones never share a date, so the device's own zone can match at most one of them.
    /// The dose is read from the offline queue: the tap answers once it is there, before it is sent,
    /// and a 503 keeps it there.
    func testATapThatStartsTheAppUsesTheStoredAccountZone() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>") }
        for zone in ["Pacific/Kiritimati", "Pacific/Pago_Pago"] {
            let today = isoDate(in: try XCTUnwrap(TimeZone(identifier: zone)))
            for (day, timed) in [(minusDays(today, 1), false), (today, true)] {
                let key = SymmetricKey(size: .bits256)
                let vault = OfflineVault(baseDir: directory.appendingPathComponent(UUID().uuidString)) { key }
                vault.setActiveScope("user-1", "family-1")
                let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
                let repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
                var me = Me(id: "user-1", email: "user-1@example.com", display_name: "Fictional person")
                me.timezone = zone
                vault.write("user-1", "family-1", VaultDatasets.ME, String(decoding: try JSONEncoder().encode(me), as: UTF8.self))

                let recorded = await Reminders.logTakenAction(repo, familyId: "family-1", supplementId: "s", dueOn: day)

                XCTAssertTrue(recorded, zone)
                let queued = await repo.offlineQueue()?.snapshot() ?? []
                XCTAssertEqual(queued.count, 1, zone)
                let bodyJson = try XCTUnwrap(queued.first?.bodyJson)
                let body = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(bodyJson.utf8)) as? [String: Any])
                XCTAssertEqual(body["taken_on"] as? String, day, zone)
                XCTAssertEqual(body["taken_at"] is String, timed, zone)
            }
        }
    }

    /// A proxy's 503 mid-deploy is "could not reach DossierMD": the dose is captured under the key
    /// the attempt carried and counts as recorded. It used to be `try?`-ed away.
    func testATakenTapThatCannotReachDossierMDIsCapturedAndRecorded() async throws {
        let entered = capturedReply(.init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>"))
        let repo = takenRepo()

        let recorded = await Reminders.logTakenAction(repo, familyId: "family-1", supplementId: "s")

        XCTAssertTrue(recorded, "a dose held in the offline queue is recorded")
        try await settleCapturedTaken(repo, entered: entered)
        let queued = await repo.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(queued.map(\.idempotencyKey), sentKeys())
        XCTAssertEqual(queued.first?.pathSuffix, "supplements/s/log")
    }

    /// A connection that accepts the request and never answers: the completion handler is released
    /// at the write deadline, not after the socket gives up, and the dose is in the queue.
    func testAStalledTakenTapIsReleasedAtTheWriteDeadline() async throws {
        let entered = capturedReply(.init(status: 201, contentType: "application/json", body: Self.intakeJson, delay: 30))
        let repo = takenRepo()

        let started = Date()
        let recorded = await Reminders.logTakenAction(repo, familyId: "family-1", supplementId: "s")

        XCTAssertLessThan(Date().timeIntervalSince(started), OfflinePolicy.writeDeadline + 10,
                          "the notification's completion handler waited out a stalled request")
        XCTAssertTrue(recorded)
        try await settleCapturedTaken(repo, entered: entered)
        let queued = await repo.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(queued.map(\.idempotencyKey), sentKeys())
    }

    /// DossierMD's own refusal (the supplement was deleted on another device) is not recorded — so
    /// the handler puts the reminder back — and nothing is queued to fail again at replay.
    func testATakenTapDossierMDRefusedIsNotRecorded() async throws {
        RepoStubURLProtocol.respond { _ in .init(status: 404, contentType: "application/json", body: #"{"detail":"not found"}"#) }
        let repo = takenRepo(withVault: false)

        let recorded = await Reminders.logTakenAction(repo, familyId: "family-1", supplementId: "s")

        XCTAssertFalse(recorded)
        let queued = await repo.offlineQueue()?.snapshot() ?? []
        XCTAssertTrue(queued.isEmpty)
    }

    /// Locked with memory wiped, or signed out: no usable token, so nothing is sent and the tap is
    /// not recorded — the reminder must survive it.
    func testATakenTapWithoutASessionIsNotRecordedAndSendsNothing() async throws {
        let repo = takenRepo()
        tokens.clear()

        let recorded = await Reminders.logTakenAction(repo, familyId: "family-1", supplementId: "s")

        XCTAssertFalse(recorded)
        XCTAssertTrue(RepoStubURLProtocol.requests.isEmpty)
    }

    /// A tap captured in a background launch must not latch the process known-offline: that launch
    /// has no MainViewModel to clear it, and every later `repo.api` call in it (the CGM flush, the
    /// next tap) would short-circuit. The capture itself is unchanged. Twin: Android
    /// SupplementActionReceiver passes `headless = true`.
    func testACapturedTakenTapDoesNotLatchTheAppOffline() async throws {
        let entered = capturedReply(.init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>"))
        let repo = takenRepo()

        let recorded = await Reminders.logTakenAction(repo, familyId: "family-1", supplementId: "s")

        XCTAssertTrue(recorded)
        try await settleCapturedTaken(repo, entered: entered)
        let queued = await repo.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(queued.count, 1)
        XCTAssertEqual(queued.map(\.idempotencyKey), sentKeys())
        let offline = await MainActor.run { OfflineState.shared.offline }
        XCTAssertFalse(offline, "a headless capture latched the whole process known-offline")
    }

    // MARK: - The repository a "✓ Taken" tap runs on

    /// The action launches the app in the background, and a launch that renders no scene never builds
    /// MainViewModel, which is what configures Reminders. The tap used to find no repository there —
    /// nothing sent, nothing queued. It now runs on the app's shared one, kept for the rest of the
    /// launch so a second tap or a sync does not build another.
    func testATapInALaunchNothingConfiguredRunsOnTheSharedRepository() {
        Reminders.repository = nil

        let repository = Reminders.resolveRepository()

        XCTAssertTrue(repository === MainViewModel.sharedRepository)
        XCTAssertTrue(Reminders.repository === repository, "the next tap in this launch would build another")
    }

    func testAConfiguredRepositoryIsTheOneATapRunsOn() {
        let configured = takenRepo()
        Reminders.configure(repository: configured)

        XCTAssertTrue(Reminders.resolveRepository() === configured)
    }

    // MARK: - Putting an unserved reminder back

    /// A supplement reminder as `post` builds it.
    private func reminder() -> UNNotificationRequest {
        let content = UNMutableNotificationContent()
        content.title = "Vitamin D"
        content.body = "Ada"
        content.sound = .default
        content.categoryIdentifier = Reminders.supplementCategoryId
        content.userInfo = ["family_id": "family-1", "supplement_id": "s", "route": "supplements"]
        content.userInfo["mm_reminder_owner"] = tokens.reminderPublication.capture()?.requestOwnerStamp
        return UNNotificationRequest(identifier: "n1", content: content, trigger: nil)
    }

    /// Serve a tap on [reminder] and return what it put back.
    private func serve(_ repo: DossierMDRepository) async -> (recorded: Bool, putBack: [UNNotificationRequest]) {
        let publication = repo.tokens.reminderPublication
        if let retirement = publication.currentRetirement { await retirement.finish() }
        if let identity = repo.tokens.reminderIdentity() {
            XCTAssertTrue(publication.bind(ReminderScope(userId: "user-1", familyId: "family-1"), identity: identity))
        }
        let request = reminder()
        let owner = publication.captureActionOwner(familyId: "family-1", ownerStamp: request.content.userInfo["mm_reminder_owner"] as? String)
        let recorded = await Reminders.serveTakenTap(
            request, familyId: "family-1", supplementId: "s", repository: repo, owner: owner
        )
        return (recorded, delivery.deliveredRequests)
    }

    /// A retired/absent owner must never restore cached content, even when the OS took it away.
    func testAnUnservedTapWithoutSessionCannotRestoreCachedContent() async {
        let repo = takenRepo()
        tokens.clear()
        let (recorded, putBack) = await serve(repo)
        XCTAssertFalse(recorded)
        XCTAssertTrue(putBack.isEmpty)
    }

    func testAPutBackIsAcceptedBeforeTheTapIsReleased() async {
        let repo = takenRepo(withVault: false)
        RepoStubURLProtocol.respond { _ in .init(status: 404, contentType: "application/json", body: #"{"detail":"not found"}"#) }
        let gate = Parked<Void>("put-back add accepted")
        delivery.parkAdd(gate)
        let tap = Task { await self.serve(repo) }
        await fulfillment(of: [gate.entered], timeout: 30)
        XCTAssertTrue(delivery.deliveredIds.isEmpty)
        gate.release(())
        let result = await tap.value
        XCTAssertFalse(result.recorded)
        XCTAssertEqual(result.putBack.map(\.identifier), ["n1"])
        XCTAssertNil(result.putBack.first?.content.sound)
        XCTAssertEqual(result.putBack.first?.content.interruptionLevel, .passive)
        XCTAssertEqual(result.putBack.first?.content.categoryIdentifier, Reminders.supplementCategoryId)
        XCTAssertEqual(result.putBack.first?.content.userInfo["supplement_id"] as? String, "s")
    }

    func testARefusedTapPutsTheReminderBack() async {
        RepoStubURLProtocol.respond { _ in .init(status: 404, contentType: "application/json", body: #"{"detail":"not found"}"#) }

        let (recorded, putBack) = await serve(takenRepo(withVault: false))

        XCTAssertFalse(recorded)
        XCTAssertEqual(putBack.map(\.identifier), ["n1"])
    }

    func testARecordedTapIsNotPutBack() async {
        RepoStubURLProtocol.respond { _ in .init(status: 201, contentType: "application/json", body: Self.intakeJson) }

        let (recorded, putBack) = await serve(takenRepo(withVault: false))

        XCTAssertTrue(recorded)
        XCTAssertTrue(putBack.isEmpty, "a logged dose's reminder came back")
    }

    /// A captured dose replays on its own; putting the reminder back would invite a second dose.
    func testACapturedTapIsNotPutBack() async throws {
        let entered = capturedReply(.init(status: 503, contentType: "text/html", body: "<h1>Service Unavailable</h1>"))
        let repo = takenRepo()

        let (recorded, putBack) = await serve(repo)

        XCTAssertTrue(recorded)
        XCTAssertTrue(putBack.isEmpty, "a queued dose's reminder came back")
        try await settleCapturedTaken(repo, entered: entered)
        let queued = await repo.offlineQueue()?.snapshot() ?? []
        XCTAssertEqual(queued.count, 1)
    }
}
