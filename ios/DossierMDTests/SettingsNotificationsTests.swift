import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

final class SettingsNotificationsTests: XCTestCase {
    func testWeeklySummaryExistingWireContract() throws {
        for (json, expected) in [("{}", false), (#"{"digest_email_enabled":false}"#, false), (#"{"digest_email_enabled":true}"#, true)] {
            XCTAssertEqual(try JSONDecoder().decode(UsageOut.self, from: Data(json.utf8)).digest_email_enabled, expected)
        }
        let data = try JSONEncoder().encode(UnitUpdate(digest_email_enabled: true))
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(body["digest_email_enabled"] as? Bool, true)
        XCTAssertNil(body["caregiver_digest_enabled"])
    }

    @MainActor func testHostedDigestWaitsForFreshUsageAndKeepsSavedReceipt() async throws {
        let h = try await DigestHarness.open()
        defer { h.close() }
        XCTAssertFalse(h.requests.contains { $0.httpMethod == "PATCH" })
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route("/usage", .init(body: #"{"digest_email_enabled":true}"#, gate: gate))
        try await h.activate("Weekly summary email")
        try await h.wait { gate.isPending }
        XCTAssertNotNil(h.find("Saving…"))
        XCTAssertNil(h.find("Saved"))
        gate.release()
        try await h.wait { h.find("Saved") != nil }
        let writes = h.requests.filter { $0.httpMethod == "PATCH" }
        XCTAssertEqual(writes.count, 1)
        let request = try XCTUnwrap(writes.first)
        XCTAssertTrue(request.url?.path.hasSuffix("/units/family-1") == true)
        let object = try JSONSerialization.jsonObject(with: h.body(request)) as? [String: Bool]
        XCTAssertEqual(object, ["digest_email_enabled": true])
        let patch = try XCTUnwrap(h.requests.firstIndex { $0.httpMethod == "PATCH" })
        XCTAssertTrue(h.requests.dropFirst(patch + 1).contains { $0.url?.path.hasSuffix("/usage") == true })
    }

    @MainActor func testHostedDigestFailureAndMismatchRetainRetry() async throws {
        for reply in [RecoveryURLProtocol.Reply(status: 503, body: #"{"detail":"unavailable"}"#),
                      RecoveryURLProtocol.Reply(body: #"{"digest_email_enabled":false}"#)] {
            let h = try await DigestHarness.open()
            defer { h.close() }
            RecoveryURLProtocol.route("/usage", reply)
            try await h.activate("Weekly summary email")
            try await h.wait { h.find("Retry Weekly summary email: On") != nil }
            XCTAssertNotNil(h.find("Couldn't save. Try again."))
            XCTAssertNil(h.find("Saved"))
            if case .LoggedIn(let session) = h.vm.auth { XCTAssertFalse(session.usage?.digest_email_enabled ?? false) }
            RecoveryURLProtocol.route("/usage", .init(body: #"{"digest_email_enabled":true}"#))
            try await h.activate("Retry Weekly summary email: On")
            try await h.wait { h.find("Saved") != nil }
        }
    }

    @MainActor func testHostedReadOnlyDigestCannotPatch() async throws {
        let h = try await DigestHarness.open(readOnly: true)
        defer { h.close() }
        let toggle = try XCTUnwrap(h.find("Weekly summary email"))
        XCTAssertTrue(toggle.accessibilityTraits.contains(.notEnabled))
        _ = toggle.accessibilityActivate()
        await Task.yield()
        XCTAssertFalse(h.requests.contains { $0.httpMethod == "PATCH" })
    }

    @MainActor func testDifferentFamilyControlsWaitForUsageConfirmation() async throws {
        let h = try await DigestHarness.open()
        defer { h.close() }
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route("/usage",
            .init(body: #"{"digest_email_enabled":true,"hide_past_reminders":true}"#, gate: gate),
            .init(body: #"{"digest_email_enabled":true,"hide_past_reminders":false}"#))
        let first = Task { try await h.vm.saveFamilySetting("family-1", patch: UnitUpdate(digest_email_enabled: true), expected: true) { $0.digest_email_enabled } }
        try await h.wait { gate.isPending }
        var started = false
        let second = Task {
            started = true
            return try await h.vm.saveFamilySetting("family-1", patch: UnitUpdate(hide_past_reminders: false), expected: false) { $0.hide_past_reminders }
        }
        try await h.wait { started }
        XCTAssertEqual(h.requests.filter { $0.httpMethod == "PATCH" }.count, 1)
        gate.release()
        _ = try await first.value; _ = try await second.value
        guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("session retired") }
        XCTAssertTrue(session.usage?.digest_email_enabled == true)
        XCTAssertTrue(session.usage?.hide_past_reminders == false)
    }

    @MainActor func testDigestWaitsForFreshUsageAfterPatchInTheSettingsShell() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Notifications & reminders")
        try await h.assertText("Weekly summary email")
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route("/units/family-1", .init(body: #"{"id":"family-1","name":"Family","role":"owner"}"#))
        RecoveryURLProtocol.route("/usage", .init(body: #"{"digest_email_enabled":true}"#, gate: gate))
        try await h.activate("Weekly summary email")
        try await waitUntil { gate.isPending }
        try await h.assertText("Saving…")
        XCTAssertFalse(h.containsText("Saved"))
        gate.release(); try await h.assertText("Saved")
        let writes = h.requests.filter { $0.httpMethod == "PATCH" }
        XCTAssertEqual(writes.count, 1)
        XCTAssertEqual(try JSONSerialization.jsonObject(with: h.body(try XCTUnwrap(writes.first))) as? [String: Bool], ["digest_email_enabled": true])
        let patch = try XCTUnwrap(h.requests.firstIndex { $0.httpMethod == "PATCH" })
        XCTAssertEqual(h.requests.dropFirst(patch + 1).filter { $0.url?.path.hasSuffix("/usage") == true }.count, 1)
    }
    @MainActor func testDigestUsageFailureRetainsRetryInTheSettingsShell() async throws {
        try await assertShellDigestRejects(.init(status: 503, body: "{}"))
    }
    @MainActor func testDigestMismatchingUsageDoesNotSaySavedInTheSettingsShell() async throws {
        try await assertShellDigestRejects(.init(body: #"{"digest_email_enabled":false}"#))
    }
    @MainActor private func assertShellDigestRejects(_ reply: RecoveryURLProtocol.Reply) async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Notifications & reminders")
        try await h.assertText("Weekly summary email")
        RecoveryURLProtocol.route("/units/family-1", .init(body: #"{"id":"family-1","name":"Family","role":"owner"}"#))
        RecoveryURLProtocol.route("/usage", reply)
        try await h.activate("Weekly summary email")
        try await h.assertText("Retry Weekly summary email: On")
        XCTAssertFalse(h.containsText("Saved"))
    }
    @MainActor func testDigestReadOnlyCannotPatchInTheSettingsShell() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [], role: "viewer")
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Notifications & reminders")
        try await h.assertDisabled("Weekly summary email")
        XCTAssertFalse(h.recordedMethods.contains("PATCH"))
    }
    @MainActor func testDigestFamilySwitchDropsLateConfirmationInTheSettingsShell() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Settings"); try await h.activate("Notifications & reminders")
        try await h.assertText("Weekly summary email")
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route("/units/family-1", .init(body: #"{"id":"family-1","name":"Family","role":"owner"}"#))
        RecoveryURLProtocol.route("/families/family-1/usage", .init(body: #"{"digest_email_enabled":true}"#, gate: gate))
        try await h.activate("Weekly summary email")
        try await waitUntil { gate.isPending }
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("New family").replacingOccurrences(of: "family-1", with: "family-2")))
        RecoveryURLProtocol.route("/families/family-2/usage", .init(body: #"{"digest_email_enabled":false}"#))
        try await h.vm.adoptErasedFamilySession()
        gate.release()
        guard case .LoggedIn(let current) = h.vm.auth else { return XCTFail("Missing current session") }
        XCTAssertEqual(current.activeFamilyId, "family-2")
        XCTAssertFalse(current.usage?.digest_email_enabled ?? false)
        try await h.assertAbsent("Saved")
    }

    // Twins: web SettingsPage.test.tsx leaving Settings ↔ Android SettingsSaveStateTest.
    @MainActor func testRetiringAControlCancelsItsWriteInsideTheSharedFamilyQueue() async throws {
        let h = try await DigestHarness.open()
        defer { h.close() }
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route("/usage",
            .init(body: #"{"digest_email_enabled":true,"hide_past_reminders":true}"#, gate: gate),
            .init(body: #"{"digest_email_enabled":true,"hide_past_reminders":true}"#))
        let first = Task { try await h.vm.saveFamilySetting("family-1", patch: UnitUpdate(digest_email_enabled: true), expected: true) { $0.digest_email_enabled } }
        try await h.wait { gate.isPending }
        let entered = expectation(description: "second control entered the family writer")
        let control = SettingsSaveControl(confirmed: true, current: { true }) { value in
            entered.fulfill()
            return try await h.vm.saveFamilySetting("family-1", patch: UnitUpdate(hide_past_reminders: value), expected: value) { $0.hide_past_reminders }
        }
        control.select(false)
        await fulfillment(of: [entered], timeout: 30)
        control.retire() // The SettingsSaveField onDisappear boundary.
        gate.release()
        _ = try await first.value
        // This sentinel drains the shared queue; the retired middle write must never PATCH.
        _ = try await h.vm.saveFamilySetting("family-1", patch: UnitUpdate(digest_email_enabled: true), expected: true) { $0.digest_email_enabled }
        let writes = h.requests.filter { $0.httpMethod == "PATCH" }
        XCTAssertEqual(writes.count, 2)
        for request in writes {
            XCTAssertEqual(try JSONSerialization.jsonObject(with: h.body(request)) as? [String: Bool], ["digest_email_enabled": true])
        }
        XCTAssertEqual(control.phase, .idle)
    }
}

/// Hosts the current CalendarCard.
@MainActor private final class DigestHarness {
    let fixture: VMFixture
    let vm: MainViewModel
    let window: UIWindow
    init(fixture: VMFixture, vm: MainViewModel, window: UIWindow) { self.fixture = fixture; self.vm = vm; self.window = window }
    var requests: [URLRequest] { RecoveryURLProtocol.requests() }
    static func open(readOnly: Bool = false) async throws -> DigestHarness {
        RecoveryURLProtocol.reset(); RecoveryURLProtocol.configure(status: 200)
        OfflineState.shared.markOnline()
        if readOnly { RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Viewer").replacingOccurrences(of: "\"owner\"", with: "\"viewer\""))) }
        RecoveryURLProtocol.route("/units/family-1", .init(body: #"{"id":"family-1","name":"Family","role":"owner"}"#))
        let fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        let h = DigestHarness(fixture: fixture, vm: vm, window: window)
        try await h.wait { if case .LoggedIn = vm.auth { return true }; return false }
        vm.onAppBackgrounded()
        guard case .LoggedIn(let session) = vm.auth else { throw SettingsQueueError.retired }
        window.rootViewController = UIHostingController(rootView:
            CalendarCard(vm: vm, session: session, usage: .loaded(UsageOut()), manageable: canManage(session), onUnitSaved: {}))
        window.makeKeyAndVisible()
        try await h.wait { h.find("Weekly summary email") != nil }
        return h
    }
    func close() {
        window.isHidden = true; window.rootViewController = nil
        vm.onAppBackgrounded(); fixture.tearDown(); RecoveryURLProtocol.reset(); OfflineState.shared.markOnline()
    }
    func activate(_ label: String) async throws {
        try await wait { self.find(label) != nil }
        XCTAssertTrue(try XCTUnwrap(find(label)).accessibilityActivate())
    }
    func wait(_ condition: () -> Bool) async throws {
        for _ in 0..<1500 { if condition() { return }; try await Task.sleep(nanoseconds: 20_000_000) }
        XCTFail("Settings receipt did not settle")
        throw SettingsQueueError.unconfirmed
    }
    func find(_ label: String) -> NSObject? {
        window.layoutIfNeeded()
        var seen = Set<ObjectIdentifier>()
        func visit(_ object: NSObject) -> NSObject? {
            guard seen.insert(ObjectIdentifier(object)).inserted else { return nil }
            if object.accessibilityLabel == label { return object }
            if let view = object as? UIView {
                for child in view.subviews { if let found = visit(child) { return found } }
            }
            let count = object.accessibilityElementCount()
            if count > 0 && count < 500 {
                for index in 0..<count {
                    if let child = object.accessibilityElement(at: index) as? NSObject, let found = visit(child) { return found }
                }
            }
            return nil
        }
        return visit(window)
    }
    func body(_ request: URLRequest) throws -> Data {
        if let data = request.httpBody { return data }
        let stream = try XCTUnwrap(request.httpBodyStream)
        stream.open(); defer { stream.close() }
        var data = Data(), buffer = [UInt8](repeating: 0, count: 1024)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            if count <= 0 { break }
            data.append(contentsOf: buffer.prefix(count))
        }
        return data
    }
}
