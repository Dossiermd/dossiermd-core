import Foundation
import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// TWIN: web inbox.test.ts ↔ Android ui.EmailInSettingsTest.
final class EmailInConsentTests: XCTestCase {
    func testConsentRequiresEveryInputAndFreezesThePair() throws {
        let fingerprint = String(repeating: "a", count: 64)
        for version in [nil, "", " "] as [String?] {
            XCTAssertNil(processorConsentAction(action: "enable", version: version, fingerprint: fingerprint, previousAddressId: nil, setupAvailable: true, agreed: true, busy: false))
        }
        for digest in [nil, "", String(repeating: "a", count: 63), String(repeating: "A", count: 64), String(repeating: "g", count: 64)] as [String?] {
            XCTAssertFalse(canSubmitProcessorConsent(version: "v1", fingerprint: digest, setupAvailable: true, agreed: true, busy: false))
        }
        for (available, agreed, busy) in [(false, true, false), (true, false, false), (true, true, true)] {
            XCTAssertNil(processorConsentAction(action: "enable", version: "v1", fingerprint: fingerprint, previousAddressId: nil, setupAvailable: available, agreed: agreed, busy: busy))
        }
        XCTAssertNil(processorConsentAction(action: "rotate", version: "v1", fingerprint: fingerprint, previousAddressId: nil, setupAvailable: true, agreed: true, busy: false))
        let body = try XCTUnwrap(processorConsentAction(action: "rotate", version: "v1", fingerprint: fingerprint, previousAddressId: "old-id", setupAvailable: true, agreed: true, busy: false))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
        XCTAssertEqual(json["previous_address_id"] as? String, "old-id")
        let receipt = try XCTUnwrap(json["processor_consent"] as? [String: Any])
        XCTAssertEqual(receipt["version"] as? String, "v1")
        XCTAssertEqual(receipt["fingerprint"] as? String, fingerprint)
        XCTAssertEqual(receipt["accepted"] as? Bool, true)
    }

    func testCopyAndSenderExplanationsMatchWebAndAndroid() {
        XCTAssertEqual(EMAIL_IN_CONSENT_LABEL, "I agree to this US processing of emails I choose to forward, including health information.")
        XCTAssertEqual(EMAIL_IN_SELF_HOSTED_CONSENT_LABEL, "I agree to the email processing described above, including health information.")
        XCTAssertEqual(EMAIL_IN_ENABLE_LABEL, "Agree and turn on Email-in")
        XCTAssertEqual(EMAIL_IN_NOT_NOW, "Not now")
        XCTAssertEqual(EMAIL_IN_SENDERS_NOTE, "Confirmed and accepted senders can be processed automatically when sender checks pass. Other emails wait for your approval.")
        XCTAssertEqual(EMAIL_IN_PAUSED_NOTE, "Email-in is paused until you review the current email-processing policy. Your existing Inbox items are still available.")
        XCTAssertEqual(EMAIL_IN_PROCESSING_PAUSED_NOTE, "Email-in processing is paused. Your existing Inbox items are still available.")
        XCTAssertEqual(EMAIL_IN_FORWARDING_CHANGED_NOTE, "Your forwarding address has changed. Update any forwarding rules to use your new address.")
        XCTAssertEqual(EMAIL_IN_UNAVAILABLE_NOTE, "Email-in receiving is unavailable on this deployment. Your existing Inbox items are still available.")
        XCTAssertEqual(EMAIL_IN_SETUP_OFF_NOTE, "Turn on Email-in to get your forwarding address, then add the address you will forward from.")
        XCTAssertEqual(trustedSenderExplanation(origin: "own", confirmed: false, address: "maya+lab@example.test"), "Check maya+lab@example.test for a confirmation email and open its link. Until confirmed, emails from this sender wait for your approval.")
        XCTAssertEqual(trustedSenderExplanation(origin: "own", confirmed: true, address: "unused"), "Emails from this confirmed address can be processed automatically when sender checks pass.")
        for confirmed in [true, false] {
            XCTAssertEqual(trustedSenderExplanation(origin: "accepted", confirmed: confirmed, address: "unused"), "You chose to accept this sender. Emails can be processed automatically when sender checks pass.")
        }
    }

    func testOldServerCannotGrantConsentAndPausedCountsDecode() throws {
        let old = try JSONDecoder().decode(InboundAddressOut.self, from: Data(#"{"enabled":true,"address":"legacy@example.test"}"#.utf8))
        XCTAssertFalse(old.setup_available)
        XCTAssertFalse(old.consent_current)
        XCTAssertNil(old.processor_policy)
        XCTAssertFalse(canSubmitProcessorConsent(version: nil, fingerprint: nil, setupAvailable: old.setup_available, agreed: true, busy: false))
        XCTAssertEqual(inboxSection("policy_paused"), "paused")
        XCTAssertEqual(sectionLabel("paused"), "Processing paused")
        XCTAssertEqual(SECTION_ORDER, ["ready", "held", "failed", "paused", "processing"])
        let counts = try JSONDecoder().decode(InboxCountsOut.self, from: Data(#"{"ready":1,"held":2,"failed":3,"processing":9,"paused":4}"#.utf8))
        XCTAssertEqual(inboxAttentionCount(counts), 10)
        XCTAssertTrue(canDiscardInboxItem("policy_paused", editable: true))
        XCTAssertFalse(canDiscardInboxItem("policy_paused", editable: false))
    }
    // Same real-view accessibility harness used by PatientFormattingDisplayTests.
    @MainActor private func session(_ id: String = "user-1", receiving: Bool = true, role: String = "owner") throws -> Session {
        var me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Consent fixture").utf8))
        me.id = id
        return Session(me: me, activeFamilyId: "family-1", selfMemberId: nil, featureFlags: ["email_in": receiving], role: role, flagResolution: .resolved)
    }

    private func address(enabled: Bool = false, available: Bool = true, stale: Bool = false,
                         fingerprint: String = String(repeating: "a", count: 64), id: String = "address-a") throws -> String {
        let policy: [String: Any] = ["version": "2026-10-19-postmark-us-r7-v1", "processor": "postmark", "processing_region": "us", "retention_days": 7, "disclosure": "Email-in uses Postmark in the United States. Emails and attachments you forward are received and processed there before reaching your DossierMD region. Postmark retains a separate copy for 7 days. Turning Email-in off here does not remove that copy.", "privacy_url": "https://dossiermd.com/privacy#email-in-processor", "fingerprint": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]
        var displayed = policy
        displayed["fingerprint"] = fingerprint
        let body: [String: Any] = ["enabled": enabled, "setup_available": available,
            "consent_current": enabled, "consent_required": !enabled,
            "address": enabled ? "forward@example.test" as Any : NSNull(),
            "address_id": enabled || stale ? id as Any : NSNull(),
            "processor_policy": displayed, "processor_disclosure": displayed["disclosure"]!, "attachments_scanned": false]
        return String(decoding: try JSONSerialization.data(withJSONObject: body), as: UTF8.self)
    }

    @MainActor private func view(_ fixture: VMFixture, _ session: Session) -> AnyView {
        AnyView(ScrollView { EmailInSettings(repo: fixture.repository, session: session, onOpenHelp: {}, onOpenInbox: {}) })
    }
    @MainActor private func mount(_ view: AnyView) -> (UIHostingController<AnyView>, UIWindow) {
        let host = UIHostingController(rootView: view)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 840, height: 2000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        return (host, window)
    }
    @MainActor private func elements(_ root: NSObject, _ label: String) -> [NSObject] {
        var seen = Set<ObjectIdentifier>()
        var result: [NSObject] = []
        func find(_ object: NSObject) {
            guard seen.insert(ObjectIdentifier(object)).inserted else { return }
            if object.accessibilityLabel == label { result.append(object) }
            if let view = object as? UIView { view.layoutIfNeeded(); view.subviews.forEach(find) }
            if let children = object.accessibilityElements { children.compactMap { $0 as? NSObject }.forEach(find) }
            let count = object.accessibilityElementCount()
            if count > 0 && count < 500 {
                for index in 0..<count { if let child = object.accessibilityElement(at: index) as? NSObject { find(child) } }
            }
        }
        find(root)
        return result
    }
    @MainActor private func button(_ root: NSObject, _ label: String) -> NSObject? {
        elements(root, label).last { $0.accessibilityTraits.contains(.button) }
    }
    @MainActor private func tap(_ element: NSObject) {
        if let control = element as? UISwitch { control.setOn(!control.isOn, animated: false); control.sendActions(for: .valueChanged) }
        else if let control = element as? UIButton { control.sendActions(for: .touchUpInside) }
        else { _ = element.accessibilityActivate() }
    }
    private func posts() -> [URLRequest] { RecoveryURLProtocol.requests().filter { $0.httpMethod == "POST" } }
    private func requestBody(_ request: URLRequest) throws -> [String: Any] {
        var data = request.httpBody
        if data == nil, let stream = request.httpBodyStream {
            stream.open(); defer { stream.close() }
            var bytes = [UInt8](repeating: 0, count: 4096)
            var output = Data()
            while stream.hasBytesAvailable {
                let count = stream.read(&bytes, maxLength: bytes.count)
                if count <= 0 { break }; output.append(contentsOf: bytes.prefix(count))
            }
            data = output
        }
        return try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(data)) as? [String: Any])
    }
    @MainActor private func prepare() -> VMFixture {
        RecoveryURLProtocol.reset()
        OfflineState.shared.markOnline()
        let fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        RecoveryURLProtocol.route("/me/trusted-senders", .init(body: "[]"))
        return fixture
    }

    @MainActor func testRealViewRequiresChoiceThenSendsTheDisplayedPair() async throws {
        let fixture = prepare()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/me/inbound-address", .init(body: try address()), .init(body: try address(enabled: true)))
        let (_, window) = mount(view(fixture, try session()))
        defer { window.isHidden = true }
        try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL) != nil }
        XCTAssertTrue(try XCTUnwrap(button(window, EMAIL_IN_ENABLE_LABEL)).accessibilityTraits.contains(.notEnabled))
        XCTAssertFalse(elements(window, "Email-processing policy").isEmpty)
        XCTAssertTrue(posts().isEmpty)
        tap(try XCTUnwrap(elements(window, EMAIL_IN_CONSENT_LABEL).first))
        try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL)?.accessibilityTraits.contains(.notEnabled) == false }
        tap(try XCTUnwrap(button(window, EMAIL_IN_ENABLE_LABEL)))
        try await waitUntil { self.button(window, "Copy Your address") != nil }
        XCTAssertEqual(posts().count, 1)
        let body = try requestBody(XCTUnwrap(posts().first))
        let receipt = try XCTUnwrap(body["processor_consent"] as? [String: Any])
        XCTAssertEqual(body["action"] as? String, "enable")
        XCTAssertEqual(receipt["version"] as? String, "2026-10-19-postmark-us-r7-v1")
        XCTAssertEqual(receipt["fingerprint"] as? String, String(repeating: "a", count: 64))
        XCTAssertEqual(receipt["accepted"] as? Bool, true)
    }

    @MainActor func testConsentIsOneLabelledCheckboxWithAFullRowTouchTarget() async throws {
        let fixture = prepare()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/me/inbound-address", .init(body: try address()))
        let (_, window) = mount(view(fixture, try session()))
        defer { window.isHidden = true }
        try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL) != nil }
        func consentControls() -> [NSObject] {
            elements(window, EMAIL_IN_CONSENT_LABEL).filter { $0.isAccessibilityElement }
        }
        XCTAssertEqual(consentControls().count, 1)
        let unchecked = try XCTUnwrap(consentControls().first)
        XCTAssertEqual(unchecked.accessibilityValue, "Unchecked")
        XCTAssertGreaterThanOrEqual(unchecked.accessibilityFrame.height, 48)
        XCTAssertGreaterThan(unchecked.accessibilityFrame.width, 600)
        tap(unchecked)
        try await waitUntil { consentControls().first?.accessibilityValue == "Checked" }
        XCTAssertEqual(consentControls().count, 1)
        XCTAssertFalse(try XCTUnwrap(button(window, EMAIL_IN_ENABLE_LABEL)).accessibilityTraits.contains(.notEnabled))
        tap(try XCTUnwrap(consentControls().first))
        try await waitUntil { consentControls().first?.accessibilityValue == "Unchecked" }
        XCTAssertTrue(try XCTUnwrap(button(window, EMAIL_IN_ENABLE_LABEL)).accessibilityTraits.contains(.notEnabled))
        XCTAssertTrue(posts().isEmpty)
    }

    @MainActor func testViewerHasNoSetupCardOrAddressRead() async throws {
        let fixture = prepare()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        let (_, window) = mount(view(fixture, try session(role: "viewer")))
        defer { window.isHidden = true }
        window.layoutIfNeeded()
        await Task.yield()
        XCTAssertTrue(elements(window, "Email in").isEmpty)
        XCTAssertNil(button(window, EMAIL_IN_ENABLE_LABEL))
        XCTAssertEqual(RecoveryURLProtocol.count("/me/inbound-address"), 0)
        XCTAssertTrue(posts().isEmpty)
    }

    @MainActor func testRealNotNowWritesNothing() async throws {
        let fixture = prepare()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/me/inbound-address", .init(body: try address()))
        let (_, window) = mount(view(fixture, try session()))
        defer { window.isHidden = true }
        try await waitUntil { self.button(window, EMAIL_IN_NOT_NOW) != nil }
        tap(try XCTUnwrap(button(window, EMAIL_IN_NOT_NOW)))
        try await waitUntil { self.elements(window, EMAIL_IN_CONSENT_LABEL).isEmpty }
        XCTAssertTrue(posts().isEmpty)
    }

    @MainActor func testRealFingerprintAndAccountChangesClearAgreement() async throws {
        let fixture = prepare()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/me/inbound-address", .init(body: try address()))
        let (host, window) = mount(view(fixture, try session()))
        defer { window.isHidden = true }
        try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL) != nil }
        tap(try XCTUnwrap(elements(window, EMAIL_IN_CONSENT_LABEL).first))
        try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL)?.accessibilityTraits.contains(.notEnabled) == false }
        RecoveryURLProtocol.route("/me/inbound-address", .init(body: try address(fingerprint: String(repeating: "b", count: 64))))
        OfflineState.shared.markOffline(nil); OfflineState.shared.markOnline()
        try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL)?.accessibilityTraits.contains(.notEnabled) == true }
        tap(try XCTUnwrap(elements(window, EMAIL_IN_CONSENT_LABEL).first))
        try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL)?.accessibilityTraits.contains(.notEnabled) == false }
        try fixture.tokens.save(TokenPair(access_token: "other-access", refresh_token: "other-refresh"))
        host.rootView = view(fixture, try session("user-2"))
        try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL)?.accessibilityTraits.contains(.notEnabled) == true }
        XCTAssertNil(button(window, "Copy Your address"))
        XCTAssertTrue(posts().isEmpty)
    }

    @MainActor func testRealRotateConflictClearsAddressAndRequiresFreshChoice() async throws {
        let fixture = prepare()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/me/inbound-address", .init(body: try address(enabled: true)),
            .init(status: 409, body: #"{"detail":"inbound_processor_consent_required"}"#),
            .init(body: try address(stale: true, fingerprint: String(repeating: "b", count: 64))))
        let (_, window) = mount(view(fixture, try session()))
        defer { window.isHidden = true }
        try await waitUntil { self.button(window, "Get a new address") != nil }
        tap(try XCTUnwrap(button(window, "Get a new address")))
        try await waitUntil { !self.elements(window, "Get a new address?").isEmpty }
        tap(try XCTUnwrap(button(window, "Get a new address")))
        try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL) != nil }
        XCTAssertTrue(try XCTUnwrap(button(window, EMAIL_IN_ENABLE_LABEL)).accessibilityTraits.contains(.notEnabled))
        XCTAssertNil(button(window, "Copy Your address"))
        XCTAssertEqual(posts().count, 1)
        let body = try requestBody(XCTUnwrap(posts().first))
        XCTAssertEqual(body["previous_address_id"] as? String, "address-a")
        XCTAssertEqual((body["processor_consent"] as? [String: Any])?["fingerprint"] as? String, String(repeating: "a", count: 64))
    }

    @MainActor func testUnavailableAndLegacyViewsNeverExposeAnAddress() async throws {
        var missingFingerprint = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(try address(enabled: true).utf8)) as? [String: Any])
        var partialPolicy = try XCTUnwrap(missingFingerprint["processor_policy"] as? [String: Any])
        partialPolicy.removeValue(forKey: "fingerprint")
        missingFingerprint["processor_policy"] = partialPolicy
        let partial = String(decoding: try JSONSerialization.data(withJSONObject: missingFingerprint), as: UTF8.self)
        for body in [try address(enabled: true, available: false), partial, #"{"enabled":true,"address":"legacy@example.test"}"#] {
            let fixture = prepare()
            defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
            RecoveryURLProtocol.route("/me/inbound-address", .init(body: body))
            let (_, window) = mount(view(fixture, try session()))
            defer { window.isHidden = true }
            try await waitUntil { !self.elements(window, EMAIL_IN_UNAVAILABLE_NOTE).isEmpty }
            XCTAssertNil(button(window, "Copy Your address"))
            XCTAssertNil(button(window, EMAIL_IN_ENABLE_LABEL))
            XCTAssertNotNil(button(window, "Open Inbox"))
            XCTAssertTrue(posts().isEmpty)
        }
    }


    @MainActor func testLateConsentCannotPublishIntoAnotherAccountOrPolicy() async throws {
        for replaceAccount in [false, true] {
            let fixture = prepare()
            let gate = RecoveryResponseGate()
            defer { gate.release(); fixture.tearDown(); RecoveryURLProtocol.reset() }
            RecoveryURLProtocol.route("/me/inbound-address", .init(body: try address()),
                .init(body: try address(enabled: true), gate: gate))
            let (host, window) = mount(view(fixture, try session()))
            defer { window.isHidden = true }
            try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL) != nil }
            tap(try XCTUnwrap(elements(window, EMAIL_IN_CONSENT_LABEL).first))
            try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL)?.accessibilityTraits.contains(.notEnabled) == false }
            tap(try XCTUnwrap(button(window, EMAIL_IN_ENABLE_LABEL)))
            try await waitUntil { gate.isPending }
            RecoveryURLProtocol.route("/me/inbound-address", .init(body: try address(fingerprint: String(repeating: "b", count: 64))))
            if replaceAccount {
                try fixture.tokens.save(TokenPair(access_token: "next-access", refresh_token: "next-refresh"))
                host.rootView = view(fixture, try session("user-2"))
            } else {
                OfflineState.shared.markOffline(nil); OfflineState.shared.markOnline()
            }
            try await waitUntil { RecoveryURLProtocol.count("/me/inbound-address") >= 3 }
            gate.release()
            if !replaceAccount { try await waitUntil { RecoveryURLProtocol.count("/me/inbound-address") >= 4 } }
            try await Task.sleep(for: .milliseconds(100)) // drain the released old-account completion
            try await waitUntil { self.button(window, EMAIL_IN_ENABLE_LABEL)?.accessibilityTraits.contains(.notEnabled) == true }
            XCTAssertNil(button(window, "Copy Your address"))
            XCTAssertTrue(elements(window, "forward@example.test").isEmpty)
            XCTAssertEqual(posts().count, 1)
        }
    }

    @MainActor func testLostRotateRecoversWithGetWithoutReplayingWrite() async throws {
        let fixture = prepare()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/me/inbound-address", .init(body: try address(enabled: true)),
            .init(failure: .networkConnectionLost), .init(body: try address(enabled: true, id: "address-b")))
        let (_, window) = mount(view(fixture, try session()))
        defer { window.isHidden = true }
        try await waitUntil { self.button(window, "Get a new address") != nil }
        tap(try XCTUnwrap(button(window, "Get a new address")))
        try await waitUntil { !self.elements(window, "Get a new address?").isEmpty }
        tap(try XCTUnwrap(button(window, "Get a new address")))
        try await waitUntil { !self.elements(window, EMAIL_IN_FORWARDING_CHANGED_NOTE).isEmpty }
        XCTAssertNotNil(button(window, "Copy Your address"))
        XCTAssertEqual(posts().count, 1)
        XCTAssertEqual(RecoveryURLProtocol.count("/me/inbound-address"), 3)
    }

    @MainActor func testReceivingOffKeepsSenderExplanationsAndRevocation() async throws {
        let fixture = prepare()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/me/inbound-address", .init(body: try address(enabled: true, available: false)))
        RecoveryURLProtocol.route("/me/trusted-senders", .init(body: #"[{"id":"pending","address":"maya+lab@example.test","origin":"own","confirmed":false},{"id":"confirmed","address":"confirmed@example.test","origin":"own","confirmed":true},{"id":"accepted","address":"accepted@example.test","origin":"accepted","confirmed":false}]"#), .init(body: "[]"))
        RecoveryURLProtocol.route("/me/trusted-senders/pending", .init(status: 204))
        let (_, window) = mount(view(fixture, try session(receiving: false)))
        defer { window.isHidden = true }
        try await waitUntil { self.button(window, "Remove maya+lab@example.test") != nil }
        for (origin, confirmed, sender) in [("own", false, "maya+lab@example.test"), ("own", true, "confirmed@example.test"), ("accepted", false, "accepted@example.test")] {
            XCTAssertFalse(elements(window, trustedSenderExplanation(origin: origin, confirmed: confirmed, address: sender)).isEmpty)
        }
        XCTAssertNotNil(button(window, "Open Inbox"))
        XCTAssertNil(button(window, EMAIL_IN_ENABLE_LABEL))
        XCTAssertNil(button(window, "Copy Your address"))
        tap(try XCTUnwrap(button(window, "Remove maya+lab@example.test")))
        try await waitUntil { RecoveryURLProtocol.requests().contains { $0.httpMethod == "DELETE" && $0.url?.path.hasSuffix("/trusted-senders/pending") == true } }
        XCTAssertTrue(posts().isEmpty)
    }

    @MainActor func testPausedHistoryHasNoProcessingActionsAndCanBeDiscardedWithReceivingOff() async throws {
        let fixture = prepare()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/families/family-1/inbox/paused", .init(body: #"{"id":"paused","status":"policy_paused","received_at":"2026-10-19T12:00:00Z","expires_at":"2099-10-31T12:00:00Z","body_text":"Existing forwarded email","parts":[],"proposals":[]}"#))
        RecoveryURLProtocol.route("/families/family-1/members", .init(body: "[]"))
        RecoveryURLProtocol.route("/families/family-1/usage", .init(status: 503))
        RecoveryURLProtocol.route("/families/family-1/inbox/paused/discard", .init(status: 204))
        var done = false
        let (_, window) = mount(AnyView(InboxItemScreen(repo: fixture.repository, session: try session(receiving: false), itemId: "paused", onDone: { done = true })))
        defer { window.isHidden = true }
        try await waitUntil { !self.elements(window, EMAIL_IN_PROCESSING_PAUSED_NOTE).isEmpty }
        for label in ["Reading this email…", "Accept", "Always accept from this sender", "Try again", "File"] {
            XCTAssertTrue(elements(window, label).isEmpty, label)
        }
        XCTAssertFalse(elements(window, "Existing forwarded email").isEmpty)
        let reads = RecoveryURLProtocol.count("/families/family-1/inbox/paused")
        try await Task.sleep(for: .seconds(6))
        XCTAssertEqual(RecoveryURLProtocol.count("/families/family-1/inbox/paused"), reads)
        tap(try XCTUnwrap(button(window, "Discard")))
        try await waitUntil { !self.elements(window, "Discard this email?").isEmpty }
        tap(try XCTUnwrap(button(window, "Discard")))
        try await waitUntil { done }
        XCTAssertEqual(posts().count, 1)
        XCTAssertTrue(try XCTUnwrap(posts().first?.url?.path).hasSuffix("/paused/discard"))
    }

}
