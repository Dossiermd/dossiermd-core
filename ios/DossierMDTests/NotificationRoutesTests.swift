import UserNotifications
import XCTest
@testable import DossierMD

final class NotificationRoutesTests: XCTestCase {
    func testRepeatedExplicitSurveyRequestsGetDistinctPresentationGenerations() {
        let route = "assessments/mem-2?take=phq9"
        let first = nextAssessmentRequestGeneration(for: route, current: 0)
        XCTAssertEqual(first, 1)
        XCTAssertEqual(nextAssessmentRequestGeneration(for: route, current: first), 2)
    }

    func testOtherNavigationAndMalformedRequestsPreservePresentationGeneration() {
        for route in ["assessments", "assessments/mem-2", "assessments?take=phq9",
                      "assessments/mem-2?take=",
                      "assessments/../mem-2?take=phq9", "assessments/mem-2?take=phq9\n",
                      "sleep/mem-2?log=true", "home"] {
            XCTAssertEqual(nextAssessmentRequestGeneration(for: route, current: 4), 4, route)
        }
    }

    func testAssessmentCarriesPersonAndQuestionnaire() {
        XCTAssertEqual(assessmentReminderRoute("mem-2", "phq9"), "assessments/mem-2?take=phq9")
        XCTAssertTrue(isAllowedPendingRoute("assessments/mem-2?take=phq9"))
    }

    func testOnlyNarrowReadOrEditorRoutesAreAccepted() {
        for route in ["assessments/mem-2", "assessments/mem-2?take=",
                      "assessments/../mem-2?take=phq9", "assessments/mem-2?take=phq9\n", "delete/mem-2", "https://example.test"] {
            XCTAssertFalse(isAllowedPendingRoute(route), route)
        }
        XCTAssertNil(assessmentReminderRoute(nil, "phq9"))
        XCTAssertNil(assessmentReminderRoute("mem-2", "phq9&save=true"))
        XCTAssertTrue(isAllowedPendingRoute("assessments/mem-2?take=phq9&save=true"))
        XCTAssertEqual(pendingNavDestination("assessments/mem-2?take=phq9&save=true"), "assessments/mem-2?take=phq9")
        XCTAssertTrue(isAllowedPendingRoute("log/event-1"))
        XCTAssertTrue(isAllowedPendingRoute("security"))
    }

    func testApiTokenAlertOpensTheKeysFromTheBellAndOsNotification() throws {
        let note = try JSONDecoder().decode(NotificationOut.self, from: Data(#"{"id":"pat-alert","kind":"security_api_token"}"#.utf8))
        XCTAssertEqual(notificationActionRoute(note), "api-keys")
        XCTAssertEqual(notificationUserInfo(note, familyId: "family-1")["route"], "api-keys")
        XCTAssertTrue(isAllowedPendingRoute("api-keys"))
        XCTAssertTrue(isAllowedPendingRoute("api-keys?create=true"))
        XCTAssertEqual(pendingNavDestination("api-keys?create=true"), "api-keys")
        for route in ["api-keys/other", "api-keys\n"] {
            XCTAssertFalse(isAllowedPendingRoute(route), route)
        }
    }

    func testApiTokenAlertDeliveryUsesSecurityCopyInsteadOfReminderData() throws {
        let note = try JSONDecoder().decode(NotificationOut.self, from: Data(#"{"id":"pat-alert","kind":"security_api_token","title":"Other title","member_name":"Other person","due_on":"2026-10-11"}"#.utf8))
        XCTAssertEqual(Reminders.title(for: note), "API token added")
        XCTAssertEqual(Reminders.body(for: note), "Review your API tokens in Settings → Advanced → API keys.")
    }

    // Supply alerts — twin of Android
    // NotificationRoutesTest / ReminderNotificationContentTest. In the app the bell opens the ITEM on the
    // alert's own person; an OS tap keeps the allowlist unwidened — Medications only where it is admitted
    // exactly, else nil (the app opens normally). Nothing routes to the Notifications list.
    private func supplyAlert(_ kind: String, regimenKind: String?, memberId: String? = "mem-2",
                             supplementId: String? = "s-1") throws -> NotificationOut {
        let regimen = regimenKind.map { #","regimen_kind":"\#($0)""# } ?? ""
        let member = memberId.map { #","member_id":"\#($0)""# } ?? ""
        let item = supplementId.map { #","supplement_id":"\#($0)""# } ?? ""
        let json = #"{"id":"alert-1","kind":"\#(kind)","member_name":"Alex","title":"Metformin","due_on":"2026-11-15","scheduled_for":"2026-11-15"\#(member)\#(item)\#(regimen)}"#
        return try JSONDecoder().decode(NotificationOut.self, from: Data(json.utf8))
    }

    @MainActor
    func testASupplyAlertInTheBellOpensItsItemOnTheAlertsOwnPerson() throws {
        for kind in ["supply_low", "supply_out"] {
            let medication = try supplyAlert(kind, regimenKind: "medication")
            XCTAssertEqual(destinationFor(medication), "medications/mem-2?item=s-1", kind)
            XCTAssertEqual(destinationFor(medication), regimenSearchRoute("medication", "mem-2", "s-1"), kind)
            // An older server sends no kind: a supply alert is a medication's (web `?? "medication"`).
            XCTAssertEqual(destinationFor(try supplyAlert(kind, regimenKind: nil)), "medications/mem-2?item=s-1", kind)
            XCTAssertEqual(destinationFor(try supplyAlert(kind, regimenKind: "supplement")), "supplements/mem-2?item=s-1", kind)
            // An alert naming no person or item stays on the list — never the person page or the calendar.
            XCTAssertNil(destinationFor(try supplyAlert(kind, regimenKind: "medication", memberId: nil)), kind)
            XCTAssertNil(destinationFor(try supplyAlert(kind, regimenKind: "medication", supplementId: " ")), kind)
        }
    }

    @MainActor
    func testASupplyAlertOsTapOpensMedicationsOnlyWhereTheAllowlistAdmitsItExactly() throws {
        for kind in ["supply_low", "supply_out"] {
            let medication = try supplyAlert(kind, regimenKind: "medication")
            XCTAssertEqual(notificationActionRoute(medication), "medications", kind)
            XCTAssertEqual(notificationUserInfo(medication, familyId: "family-1")["route"], "medications", kind)
            XCTAssertTrue(isAllowedPendingRoute("medications"))
            XCTAssertEqual(notificationActionRoute(try supplyAlert(kind, regimenKind: nil)), "medications", kind)
            // "supplements" is not admitted, so a supplement's OS tap opens the app normally.
            let supplement = try supplyAlert(kind, regimenKind: "supplement")
            XCTAssertNil(notificationActionRoute(supplement), kind)
            XCTAssertNil(notificationUserInfo(supplement, familyId: "family-1")["route"], kind)
        }
        XCTAssertEqual(supplyAlertDestination("medication"), "medications")
        XCTAssertNil(supplyAlertDestination("supplement"))
        for regimenKind in ["medication", "supplement", nil, "unknown-kind"] {
            XCTAssertNotEqual(supplyAlertDestination(regimenKind), "notifications")
        }
    }

    /// One `security_reset_hold` row serves a password reset AND a 72-hour recovery: it is worded
    /// from `/me`'s reset_hold_kind. TWIN: Android NotificationRoutesTest
    /// `theHoldRowIsWordedForTheKindOfHoldThatIsWaiting`.
    func testTheHoldRowIsWordedForTheKindOfHoldThatIsWaiting() throws {
        let n = try JSONDecoder().decode(NotificationOut.self, from: Data(
            #"{"id":"hold-1","kind":"security_reset_hold","member_name":"Alex"}"#.utf8))
        XCTAssertEqual(notificationTitle(n), RESET_HOLD_TITLE)
        func me(_ extra: String) throws -> Me {
            let json = RecoveryURLProtocol.me("A").replacingOccurrences(of: #""display_name":"A","#,
                with: #""display_name":"A",\#(extra)"#)
            return try JSONDecoder().decode(Me.self, from: Data(json.utf8))
        }
        let recovery = heldNotice(try me(#""reset_hold_kind":"recovery","reset_hold_release_at":"2026-11-09T14:00:00Z","#))
        XCTAssertEqual(recovery.kind, "recovery")
        XCTAssertEqual(notificationTitle(n, held: recovery), RECOVERY_HOLD_TITLE)
        XCTAssertTrue(recovery.banner?.hasPrefix("A 72-hour account recovery was requested. On ") == true)
        let ready = heldNotice(try me(#""reset_hold_kind":"recovery_ready","#))
        XCTAssertEqual(notificationTitle(n, held: ready), RECOVERY_HOLD_TITLE)
        XCTAssertEqual(ready.banner, RECOVERY_ESCROW_COPY.banner_recovery_ready)
        // An older server: a release time alone is a reset hold.
        let reset = heldNotice(try me(#""reset_hold_release_at":"2026-11-09T14:00:00Z","#))
        XCTAssertEqual(reset.kind, "reset")
        XCTAssertEqual(notificationTitle(n, held: reset), RESET_HOLD_TITLE)
    }

    func testASupplyAlertRowNamesTheItemAndThePersonButNeverADate() throws {
        let low = try supplyAlert("supply_low", regimenKind: "medication")
        XCTAssertEqual(notificationTitle(low), "Metformin is running low")
        XCTAssertEqual(notificationTitle(try supplyAlert("supply_out", regimenKind: "medication")), "Metformin has run out")
        var unnamed = low
        unnamed.title = nil
        XCTAssertEqual(notificationTitle(unnamed), "A medication is running low")
        XCTAssertEqual(supplyAlertSubtitle(low), "Alex · • unread")
        XCTAssertFalse(supplyAlertSubtitle(low).contains("2026"))
        XCTAssertFalse(supplyAlertSubtitle(low).contains("Nov"))
    }

    func testASupplyAlertOnTheLockScreenNamesNoItemNoDateAndOffersNoTakenAction() throws {
        for (kind, title) in [("supply_low", "Supply running low"), ("supply_out", "Supply ran out")] {
            let note = try supplyAlert(kind, regimenKind: "medication")
            XCTAssertEqual(Reminders.title(for: note), title, kind)
            XCTAssertEqual(Reminders.body(for: note), "Open DossierMD to see it.", kind)
            for lockArmed in [false, true] {
                let request = Reminders.notificationRequest(note, familyId: "family-1", lockArmed: lockArmed, ownerStamp: "owner")
                XCTAssertEqual(request.content.title, title, kind)
                XCTAssertEqual(request.content.body, "Open DossierMD to see it.", kind)
                XCTAssertFalse(request.content.title.contains("Metformin"), kind)
                XCTAssertFalse(request.content.body.contains("Alex"), kind)
                // No ✓ Taken: the action needs event_type "supplement", which an alert never carries.
                XCTAssertEqual(request.content.categoryIdentifier, "", kind)
                XCTAssertNil(request.content.userInfo["supplement_id"], kind)
            }
        }
    }

    // Twin of Android NotificationRoutesTest / web NotificationsBell.test.tsx.
    func testAccountSecurityNoticesOpenSecurityWithFixedNamelessCopy() throws {
        for (kind, title) in [("session_reuse", SESSION_REUSE_TITLE), ("twofa_enable", TWOFA_ENABLED_TITLE),
                              ("twofa_disable", TWOFA_DISABLED_TITLE), ("twofa_reissue", TWOFA_REISSUE_TITLE),
                              ("emergency_changed", EMERGENCY_CHANGED_TITLE)] {
            let json = #"{"id":"notice","kind":"\#(kind)","member_name":"Alex","due_on":"2026-11-02"}"#
            let note = try JSONDecoder().decode(NotificationOut.self, from: Data(json.utf8))
            XCTAssertEqual(notificationActionRoute(note), kind == "emergency_changed" ? "connections" : "security", kind)
            XCTAssertEqual(Reminders.title(for: note), title, kind)
            XCTAssertEqual(Reminders.body(for: note), securityNoticeCopy(kind)?.body, kind)
            XCTAssertFalse(Reminders.body(for: note).contains("Alex"), kind)
            let armed = reminderDeliveryText(lockArmed: true, kind: kind, title: title, body: Reminders.body(for: note))
            XCTAssertEqual(armed.title, title, kind)
            XCTAssertEqual(armed.body, Reminders.body(for: note), kind)
        }
    }
}
