import SwiftUI
import XCTest
import CoreGraphics
import UIKit
@testable import DossierMD

// Twins: web SettingsPage.test.tsx / SettingsShell.test.tsx ↔ Android SettingsSectionsTest.
@MainActor final class SettingsSectionsTests: XCTestCase {
    func testEverySectionOpensAndReturns() async throws {
        for width in [CGFloat(390), CGFloat(1024)] {
            let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [], width: width, largeText: true)
            defer { h.close() }
            if width < 600 { try await h.activate("Menu") }
            try await h.activate("Settings")
            for section in SETTINGS_SECTIONS {
                try await h.activate(section.label)
                try await h.assertHeading(section.label)
                try await h.activate("Back to settings")
            }
            XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
        }
    }
    func testDirtyProfileRejectsShellExit() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Profile")
        try await h.edit("Display name", value: "Draft name")
        try await h.activate("Menu"); try await h.activate("Dashboard")
        try await h.activate("Keep editing")
        try await h.assertText("Unsaved changes")
        XCTAssertFalse(h.recordedMethods.contains("PATCH"))
    }
    func testIntimacyHistoryProtectsTheProfileDraftThroughTheRealShell() async throws {
        try await assertIntimacyHistoryProtectsDraft(section: "Profile", field: "Display name")
    }
    func testIntimacyHistoryProtectsTheFamilyDraftThroughTheRealShell() async throws {
        try await assertIntimacyHistoryProtectsDraft(section: "Family & access", field: "Family name")
    }
    private func assertIntimacyHistoryProtectsDraft(section: String, field: String) async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        RecoveryURLProtocol.route("/cycle-logs", .init(body: "[]"))
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate(section)
        try await h.edit(field, value: "Unsaved draft")
        func viewHistory() async throws {
            try await h.activate("Add"); try await h.activate("Intimacy")
            try await h.activate("View intimacy history")
        }
        try await viewHistory()
        try await h.activate("Keep editing")
        try await h.assertFieldValue(field, "Unsaved draft")
        try await h.assertAbsent("Your logged intimacy days.")
        try await viewHistory()
        try await h.activate("Discard changes")
        try await h.assertText("Your logged intimacy days.")
        try await h.assertAbsent("Unsaved changes")
        h.assertSelectedPerson("member-1")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }
    func testFamilySaveRequiresManagementAndConfirmation() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Family & access")
        try await h.edit("Family name", value: "New family")
        RecoveryURLProtocol.route("/units/family-1", .init(status: 503, body: "{}"))
        try await h.activate("Save family")
        try await h.assertText("Couldn't save. Try again.")
        try await h.assertText("Unsaved changes")
        let patch = try XCTUnwrap(h.requests.first { $0.httpMethod == "PATCH" })
        XCTAssertEqual(try JSONSerialization.jsonObject(with: h.body(patch)) as? [String: String], ["name": "New family"])
    }
    func testRemoteProfileRetainsDirtyDraft() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Profile")
        try await h.edit("Display name", value: "Draft name")
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Remote name")))
        _ = try await h.vm.refreshProfile()
        try await h.assertText("Your account changed elsewhere. Review your changes before saving.")
        try await h.assertText("Unsaved changes")
        XCTAssertFalse(h.recordedMethods.contains("PATCH"))
    }
    func testAdvancedShowsMedicalCodeExplanation() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Advanced")
        try await h.assertText("Codes identify conditions and tests consistently. Most people can leave this unchanged.")
        // The card's title and its chip group share the name; the chips are the control.
        try await h.assertText("ICD-10")
    }
    func testPlanHasNoExternalPurchaseAction() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Plan")
        try await h.assertText("Plan & limits")
        for label in ["Upgrade", "Manage billing", "Checkout"] { try await h.assertAbsent(label) }
    }
    func testAccountDeletionRemainsReachable() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Security & privacy")
        try await h.assertText("Close my account…")
        try await h.assertText("Sign out")
        XCTAssertFalse(h.recordedMethods.contains("POST"))
    }
    func testFamilySaveConfirmsOnlyTheMatchingFamilyAndDisablesReadOnlyEditing() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Family & access")
        try await h.edit("Family name", value: " New family ")
        XCTAssertFalse(h.recordedMethods.contains("PATCH"))
        RecoveryURLProtocol.route("/units/family-1", .init(body: #"{"id":"family-1","name":"New family","role":"owner"}"#))
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Sam Rivera").replacingOccurrences(of: #""name":"Family""#, with: #""name":"New family""#)))
        try await h.activate("Save family"); try await h.assertText("Saved")
        try await h.assertAbsent("Unsaved changes")
        let patch = try XCTUnwrap(h.requests.first { $0.httpMethod == "PATCH" })
        XCTAssertEqual(try JSONSerialization.jsonObject(with: h.body(patch)) as? [String: String], ["name": "New family"])
        h.close()
        let viewer = try await SettingsShellHarness.open(usageCase: "family", hidden: [], role: "viewer")
        defer { viewer.close() }
        try await viewer.activate("Menu"); try await viewer.activate("Settings"); try await viewer.activate("Family & access")
        try await viewer.assertText("Only a family owner or admin can change the family name.")
        XCTAssertFalse(viewer.recordedMethods.contains("PATCH"))
    }
    func testLegacyEmailHelpActionOpensTheExistingCardWithoutWriting() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Help")
        try await h.edit("Search help", value: "Forward emails")
        try await h.activate("Forward emails into DossierMD")
        try await h.activate("Settings → Email in")
        try await h.assertText(EMAIL_IN_CONSENT_LABEL)
        try await h.assertDisabled(EMAIL_IN_ENABLE_LABEL)
        try await h.assertHeading("Email in")
        try await h.activate("Back to settings")
        try await h.assertText("Notifications & reminders")
        h.assertSelectedPerson("member-1")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }
    func testReceivingOffSettingsKeepsManagementAndOwnedInboxReachable() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [], operatorFlags: ["email_in": false])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings")
        try await h.activate("Notifications & reminders")
        try await h.assertHeading("Email in")
        try await h.assertText(EMAIL_IN_UNAVAILABLE_NOTE)
        try await h.assertAbsent(EMAIL_IN_ENABLE_LABEL)
        XCTAssertTrue(h.requests.contains { $0.url?.path.hasSuffix("/inbound-address") == true })
        try await h.activate("Open Inbox")
        try await h.assertHeading("Inbox")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
        h.assertSelectedPerson("member-1")
    }
    func testReadOnlyEmailAliasKeepsSectionHeadingWithoutReadingTheAddress() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [], role: "viewer")
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Help")
        try await h.edit("Search help", value: "Forward emails")
        try await h.activate("Forward emails into DossierMD")
        try await h.activate("Settings → Email in")
        try await h.assertHeading("Notifications & reminders")
        try await h.assertAbsent("Email in")
        try await h.assertAbsent(EMAIL_IN_ENABLE_LABEL)
        XCTAssertFalse(h.requests.contains { $0.url?.path.hasSuffix("/inbound-address") == true })
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }
    func testAdvancedKeepsExistingApiKeysReachableWhenCreationIsOff() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [], operatorFlags: ["public_api": false])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Advanced")
        try await h.activate("API keys")
        try await h.assertHeading("API keys")
        try await h.assertAbsent("Create API key")
        // The harness holds the shell's scene phase inactive, so whether the screen counts as shown
        // depends on which of its two visibility reports lands last. Report it shown.
        let scene = try XCTUnwrap(h.window.windowScene)
        NotificationCenter.default.post(name: UIScene.didActivateNotification, object: scene)
        try await waitUntil { h.requests.contains { $0.url?.path.hasSuffix("/api-tokens") == true } }
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }
    private func policy(terms: String?, privacy: String?) -> AccountPolicyOut {
        AccountPolicyOut(minimum_age: 18, terms_version: "1", privacy_version: "1", health_consent_version: "1",
                         age_statement: "Age", terms_statement: "Terms statement", health_consent_statement: "Health",
                         terms_url: terms, privacy_url: privacy)
    }
    func testSettingsShowsTheServersPrivacyPolicyAndTerms() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        let served = policy(terms: "https://health.example/terms", privacy: "https://health.example/privacy")
        RecoveryURLProtocol.route("/auth/account-policy", .init(body: String(decoding: try JSONEncoder().encode(served), as: UTF8.self)))
        try await h.activate("Menu"); try await h.activate("Settings")
        try await h.assertText("Privacy policy")
        try await h.assertText("Terms")
    }
    func testLegalLinksOpenTheirAddresses() async throws {
        var opened: [String] = []
        let host = DecimalFormHost(LegalLinks(policy: policy(terms: "https://health.example/terms", privacy: "https://health.example/privacy"))
            .environment(\.openURL, OpenURLAction { opened.append($0.absoluteString); return .handled }))
        defer { host.close() }
        for label in ["Privacy policy", "Terms"] {
            func row() -> NSObject? { host.accessibleObjects.first { $0.accessibilityLabel == label } }
            try await host.waitFor { row() != nil }
            XCTAssertTrue(try XCTUnwrap(row()).accessibilityActivate())
        }
        XCTAssertEqual(opened, ["https://health.example/privacy", "https://health.example/terms"])
    }
    func testABlankLegalAddressHasNoRowAndNoneHasNoGroup() async throws {
        func assertRows(_ policy: AccountPolicyOut?, _ expected: [String]) async throws {
            let host = DecimalFormHost(VStack { Text("Above"); LegalLinks(policy: policy) })
            defer { host.close() }
            func labels() -> [String] { host.accessibleObjects.compactMap(\.accessibilityLabel) }
            try await host.waitFor { (["Above"] + expected).allSatisfy(labels().contains) }
            XCTAssertEqual(["Privacy policy", "Terms"].filter(labels().contains), expected)
        }
        try await assertRows(policy(terms: "", privacy: "https://health.example/privacy"), ["Privacy policy"])
        try await assertRows(policy(terms: "https://health.example/terms", privacy: "http://health.example/privacy"), ["Terms"])
        try await assertRows(policy(terms: nil, privacy: nil), [])
        try await assertRows(nil, [])
    }
    func testBoundedArgumentsAndLegacyEmailAlias() {
        XCTAssertEqual(settingsSectionForArg("email-in")?.id, "notifications")
        XCTAssertNil(settingsSectionForArg("../../security"))
        XCTAssertNil(settingsSectionForArg(nil))
    }
    func testDraftGuardStayAndDiscard() {
        let guardState = SettingsDraftGuard()
        var left = false
        guardState.dirty = true
        guardState.requestLeave { left = true }
        XCTAssertFalse(left)
        guardState.stay(); XCTAssertTrue(guardState.dirty)
        guardState.requestLeave { left = true }
        guardState.discardAndLeave()
        XCTAssertTrue(left); XCTAssertFalse(guardState.dirty)
    }
}
