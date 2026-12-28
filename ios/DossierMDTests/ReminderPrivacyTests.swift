import XCTest
import UserNotifications
@testable import DossierMD

final class ReminderPrivacyTests: XCTestCase {
    @MainActor
    func testArmedColdRestartRemovesDeliveredAndPendingWithoutAUsableOwner() async throws {
        let f = ReminderPollFixture()
        addTeardownBlock { await f.close() }
        let previous = try XCTUnwrap(f.publication.capture())
        let request = Reminders.notificationRequest(ReminderPollFixture.note("cold-delivered"),
            familyId: "family-1", lockArmed: false, ownerStamp: previous.requestOwnerStamp)
        f.fake.seed(request)
        f.fake.seedPending(UNNotificationRequest(identifier: "cold-pending", content: request.content,
            trigger: UNTimeIntervalNotificationTrigger(timeInterval: 60, repeats: false)))
        f.tokens.setMemoryTokens(f.tokens.accessToken(), f.tokens.refreshToken())
        try! f.tokens.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())

        // The old process died after persisting the lock, before replacing its rich shade.
        let restarted = TokenStore(reminderDelivery: f.fake.delivery)
        let api = ApiService(tokens: restarted, session: ReminderLifecycleURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: restarted)
        Reminders.configure(repository: repo)
        XCTAssertNil(restarted.reminderIdentity())
        let clears = f.fake.clearCount
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        try await waitUntil { vm.locked }
        await vm.awaitReminderTeardown()
        XCTAssertEqual(f.fake.clearCount - clears, 1, "cold lock must use one publication clear owner")
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertTrue(f.pendingIds.isEmpty)
        XCTAssertTrue(f.addAttempts.isEmpty)
        XCTAssertNotNil(restarted.pinSealedRefresh(), "privacy cleanup must preserve the sealed session")
        XCTAssertNil(restarted.accessToken())
        XCTAssertNil(restarted.reminderPublication.capture())
        XCTAssertFalse(restarted.reminderPublication.isCurrent(restarted.reminderPublication.captureActionOwner(
            familyId: "family-1", ownerStamp: previous.requestOwnerStamp)))
    }

    @MainActor
    func testArmingAfterRestartNeutralizesDeliveredAndPendingWithoutAdoptingTheirActions() async throws {
        let f = ReminderPollFixture()
        addTeardownBlock { await f.close() }
        let previous = try XCTUnwrap(f.publication.capture())
        let content = UNMutableNotificationContent()
        content.title = "Private medication fixture"
        content.subtitle = "Member fixture"
        content.body = "Member fixture · 08:00"
        content.categoryIdentifier = Reminders.supplementCategoryId
        content.userInfo = [serverNotificationKindKey: "reminder", "family_id": "family-1",
                            "supplement_id": "s", "mm_reminder_owner": previous.requestOwnerStamp]
        content.sound = .default
        f.fake.seed(UNNotificationRequest(identifier: "restart-delivered", content: content, trigger: nil))
        f.fake.seedPending(UNNotificationRequest(identifier: "restart-pending", content: content,
            trigger: UNTimeIntervalNotificationTrigger(timeInterval: 60, repeats: false)))

        // A fresh process reads the saved tokens; it never saves or retires the old OS notices.
        let restarted = TokenStore(reminderDelivery: f.fake.delivery)
        let api = ApiService(tokens: restarted, session: ReminderLifecycleURLProtocol.session())
        let repo = DossierMDRepository(api: api, rawApi: api, tokens: restarted)
        Reminders.configure(repository: repo)
        let publication = restarted.reminderPublication
        XCTAssertTrue(publication.bind(previous.scope, identity: try XCTUnwrap(restarted.reminderIdentity())))
        let current = try XCTUnwrap(publication.capture())
        XCTAssertNotEqual(current.requestOwnerStamp, previous.requestOwnerStamp)
        // Same login, nothing ended since: the earlier process's notice still works, until arming.
        XCTAssertTrue(publication.isCurrent(publication.captureActionOwner(
            familyId: "family-1", ownerStamp: previous.requestOwnerStamp)))
        restarted.setMemoryTokens(restarted.accessToken(), restarted.refreshToken())
        try! restarted.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())
        await Reminders.neutralizeExistingReminders()?.value

        let delivered = await publication.deliveredRequests()
        let pending = await publication.pendingRequests()
        XCTAssertEqual(delivered.map(\.identifier), ["restart-delivered"])
        XCTAssertEqual(pending.map(\.identifier), ["restart-pending"])
        XCTAssertEqual(f.addAttempts.count, 2, "both old-stamped requests must actually be replaced")
        XCTAssertNil(delivered.first?.trigger)
        XCTAssertNotNil(pending.first?.trigger)
        for request in delivered + pending {
            XCTAssertEqual(request.content.title, "DossierMD")
            XCTAssertEqual(request.content.body, "1 reminder due")
            XCTAssertTrue(request.content.subtitle.isEmpty)
            XCTAssertNil(request.content.sound)
            XCTAssertEqual(request.content.interruptionLevel, .passive)
            XCTAssertTrue(request.content.categoryIdentifier.isEmpty)
            XCTAssertNil(request.content.userInfo["family_id"])
            XCTAssertNil(request.content.userInfo["supplement_id"])
            XCTAssertNil(request.content.userInfo["mm_reminder_owner"], "privacy replacement must not transfer ownership")
            XCTAssertFalse(publication.isCurrent(publication.captureActionOwner(
                familyId: "family-1", ownerStamp: request.content.userInfo["mm_reminder_owner"] as? String)))
            await withCheckedContinuation { continuation in
                NotificationDelegate().handleTakenTap(request, familyId: "family-1", supplementId: "s", repository: repo) {
                    continuation.resume()
                }
            }
        }
        XCTAssertTrue(f.intakeRequests.isEmpty)
        XCTAssertTrue(restarted.shownNotificationIds().isEmpty)
        let liveLease = try XCTUnwrap(publication.capture())
        let staleAccepted = await publication.publish(
            UNNotificationRequest(identifier: "stale-direct", content: content, trigger: nil),
            lease: liveLease, recordShown: false)
        XCTAssertFalse(staleAccepted, "privacy must not weaken the ordinary owner-stamp guard")
        XCTAssertEqual(f.addAttempts.count, 2)
    }

    @MainActor
    func testAcceptedPrivacyReplacementJoinsTeardownAndCannotRefillShade() async throws {
        let f = ReminderPollFixture()
        addTeardownBlock { await f.close() }
        await f.start().value
        let gate = Parked<Void>("accepted passive replacement")
        f.fake.parkAdd(gate)
        f.tokens.setMemoryTokens(f.tokens.accessToken(), f.tokens.refreshToken())
        try! f.tokens.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())
        let neutralize = f.neutralize()
        await fulfillment(of: [gate.entered], timeout: 30)
        let retirement = f.begin(.familySwitch)
        XCTAssertFalse(retirement.isFinished)
        gate.release(())
        await retirement.finish()
        await neutralize?.value
        XCTAssertTrue(f.deliveredIds.isEmpty)
        XCTAssertTrue(f.pendingIds.isEmpty)
        XCTAssertTrue(f.tokens.shownNotificationIds().isEmpty)
    }

    func testArmingReplacesDeliveredAndPendingContentWithoutBreakingActions() throws {
        let content = UNMutableNotificationContent()
        content.title = "Private medication fixture"
        content.subtitle = "Member fixture"
        content.body = "Member fixture · 08:00"
        content.categoryIdentifier = "dose-fixture"
        content.userInfo = ["family_id": "family-fixture", "supplement_id": "supplement-fixture", "mm_reminder_owner": "current-owner"]
        content.sound = .default
        let trigger = UNTimeIntervalNotificationTrigger(timeInterval: 60, repeats: false)
        let request = UNNotificationRequest(identifier: "00000000-0000-4000-8000-000000000001", content: content, trigger: trigger)
        for keepTrigger in [false, true] {
            let neutral = try XCTUnwrap(Reminders.neutralReminderRequest(request, keepTrigger: keepTrigger, currentOwnerStamp: "current-owner"))
            XCTAssertEqual(neutral.identifier, request.identifier)
            XCTAssertEqual(neutral.content.categoryIdentifier, content.categoryIdentifier)
            XCTAssertEqual(neutral.content.userInfo as NSDictionary, content.userInfo as NSDictionary)
            XCTAssertEqual(neutral.content.title, "DossierMD")
            XCTAssertEqual(neutral.content.body, "1 reminder due")
            XCTAssertTrue(neutral.content.subtitle.isEmpty)
            XCTAssertTrue(neutral.content.attachments.isEmpty)
            XCTAssertNil(neutral.content.sound)
            XCTAssertEqual(neutral.content.interruptionLevel, .passive)
            XCTAssertEqual(neutral.trigger != nil, keepTrigger)
        }
    }
    private func request(_ kind: String?, title: String, body: String, id: String = "00000000-0000-4000-8000-000000000001") -> UNNotificationRequest {
        let content = UNMutableNotificationContent()
        content.title = title; content.body = body
        if let kind { content.userInfo[serverNotificationKindKey] = kind }
        return UNNotificationRequest(identifier: id, content: content, trigger: nil)
    }

    func testAlreadyNeutralAndLocalRequestsProduceNoReplacement() {
        XCTAssertNil(Reminders.neutralReminderRequest(request("reminder", title: "DossierMD", body: "1 reminder due"), keepTrigger: false))
        XCTAssertNil(Reminders.neutralReminderRequest(request(nil, title: "Some entries couldn't sync", body: "Fixed warning", id: "mm-offline-sync-failed"), keepTrigger: false))
        XCTAssertNil(Reminders.neutralReminderRequest(request(nil, title: "Local notice", body: "Local copy", id: "another-local-id"), keepTrigger: false))
    }

    func testSecurityAndSupportKeepTheirFixedCopy() {
        for kind in ["security", "support"] {
            XCTAssertNil(Reminders.neutralReminderRequest(request(kind, title: "Fixed title", body: "Fixed body"), keepTrigger: false))
        }
    }

    func testFamilyHistoryKeepsItsTitleAndReplacesTheNamedBody() throws {
        let neutral = try XCTUnwrap(Reminders.neutralReminderRequest(request("family_history", title: "Family health update", body: "Member fixture"), keepTrigger: false))
        XCTAssertEqual(neutral.content.title, "Family health update")
        XCTAssertEqual(neutral.content.body, "Open DossierMD to see it.")
        XCTAssertEqual(neutral.content.interruptionLevel, .passive)
        XCTAssertNil(neutral.content.sound)
    }

    func testServerRequestWithoutKindIsTreatedAsAReminder() throws {
        let neutral = try XCTUnwrap(Reminders.neutralReminderRequest(request(nil, title: "Private fixture", body: "Member fixture"), keepTrigger: false))
        XCTAssertEqual(neutral.content.title, "DossierMD")
        XCTAssertEqual(neutral.content.body, "1 reminder due")
    }

}
