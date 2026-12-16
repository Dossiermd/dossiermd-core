import XCTest
@testable import DossierMD

final class AppPrivacyTests: XCTestCase {
    func testArmedReminderDeliveryHasNoReminderTitleOrPersonName() {
        let text = reminderDeliveryText(lockArmed: true, title: "Private fixture", body: "Person fixture")
        XCTAssertEqual(text.title, "DossierMD")
        XCTAssertEqual(text.body, "1 reminder due")
        let unlocked = reminderDeliveryText(lockArmed: false, title: "Reminder", body: "Details")
        XCTAssertEqual(unlocked.title, "Reminder")
        XCTAssertEqual(unlocked.body, "Details")
    }
    func testBackgroundLaunchTrustsTokensOnlyWithoutAnAppLock() {
        XCTAssertTrue(widgetSessionOnLaunch(lockArmed: false, hasTokens: true))
        XCTAssertFalse(widgetSessionOnLaunch(lockArmed: true, hasTokens: true))
        XCTAssertFalse(widgetSessionOnLaunch(lockArmed: false, hasTokens: false))
        XCTAssertFalse(widgetSessionOnLaunch(lockArmed: true, hasTokens: false))
    }

    func testArmedFixedNoticesKeepTheirCopyAndNamedBodiesAreNeutral() {
        for kind in ["support", "security", "security_api_token", "file_blocked"] {
            let text = reminderDeliveryText(lockArmed: true, kind: kind, title: "Fixed title", body: "Fixed body")
            XCTAssertEqual(text.title, "Fixed title"); XCTAssertEqual(text.body, "Fixed body")
        }
        for kind in ["family_history", "adherence_drop", "inbox", "inbox_held", "supply_low", "supply_out"] {
            let text = reminderDeliveryText(lockArmed: true, kind: kind, title: "Fixed title", body: "Member fixture")
            XCTAssertEqual(text.title, "Fixed title"); XCTAssertEqual(text.body, "Open DossierMD to see it.")
            let disarmed = reminderDeliveryText(lockArmed: false, kind: kind, title: "Fixed title", body: "Member fixture")
            XCTAssertEqual(disarmed.body, "Member fixture")
        }
    }

    func testPrivacySelectionSkipsLocalAndAlreadyArmedNotifications() {
        let serverId = "00000000-0000-4000-8000-000000000001"
        XCTAssertNil(serverNotificationPrivacyReplacement(identifier: "mm-offline-sync-failed", kind: nil,
                                                           title: "Some entries couldn't sync", body: "Fixed warning"))
        XCTAssertNil(serverNotificationPrivacyReplacement(identifier: "another-local-id", kind: nil,
                                                           title: "Local notice", body: "Local copy"))
        XCTAssertNil(serverNotificationPrivacyReplacement(identifier: serverId, kind: "reminder",
                                                           title: "DossierMD", body: "1 reminder due"))
        let legacy = serverNotificationPrivacyReplacement(identifier: serverId, kind: nil,
                                                          title: "Private fixture", body: "Member fixture")
        XCTAssertEqual(legacy?.title, "DossierMD"); XCTAssertEqual(legacy?.body, "1 reminder due")
    }

}
