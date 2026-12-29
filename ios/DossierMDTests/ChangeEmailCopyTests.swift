import SwiftUI
import XCTest
@testable import DossierMD

/// Change email and the reissue dialog's in-flight lock.
///
/// A change-email commits before it answers, so a lost answer says nothing about whether the address
/// changed — "check your password" sent people back to a password that was fine. And the success path
/// signs out, which deletes the unsent queue, so the dialog carries the sign-out warning. The reissue
/// dialog must not close mid-flight: a phrase that lands in a closed sheet is the only copy lost.
/// TWIN: Android ui/Screens.kt `ChangeEmailDialog` (same strings).
final class ChangeEmailCopyTests: XCTestCase {
    private static func json(_ status: Int, _ detail: String = "refused") -> ApiError {
        .http(status: status, body: #"{"detail":"\#(detail)"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
    }

    private static func html(_ status: Int) -> ApiError {
        .http(status: status, body: "<html>blocked</html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil)
    }

    private static let unconfirmed =
        "We couldn't confirm the change. If you get signed out, sign in with your new email; otherwise try again."

    func testALostChangeEmailAnswerNeverBlamesThePassword() {
        let lost: [Error] = [
            URLError(.timedOut), URLError(.notConnectedToInternet), Self.html(503), Self.json(500), Self.json(503),
        ]
        for error in lost {
            XCTAssertEqual(Self.unconfirmed, changeEmailFailureMessage(error), "\(error)")
        }
    }

    func testAWrongPasswordStillSaysSo() {
        XCTAssertEqual(
            "Couldn't change email — check your password, or it may be in use.",
            changeEmailFailureMessage(Self.json(403, "current password is incorrect"))
        )
    }

    /// Dropping any of these compiles and brings its bug back: the email dialog blames the password
    /// or signs out over unsent entries unwarned; the reissue sheet closes mid-flight.
    func testTheScreensWireTheChangeEmailAndReissueFixes() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let calls: [String: [String]] = [
            "AccountDialogs.swift": [
                "self.error = changeEmailFailureMessage(error)",
                "ErrorText(unsentWarning)",
            ],
            "SecurityScreen.swift": [
                "unsentWarning = await vm.signOutQueueLine()",
                "unsentWarning: unsentWarning",
                ".interactiveDismissDisabled(busy)",
                "Button(\"Cancel\") { ownerCode.clear(); onDismiss() }\n                            .disabled(busy)",
            ],
        ]
        for (name, needed) in calls {
            let source = try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
            for call in needed {
                XCTAssertTrue(source.contains(call), "\(name) no longer has `\(call)`")
            }
        }
    }
}

/// Another device can replace a waiting email change while its code dialog is open here.
/// TWIN: Android ChangeEmailSessionTest `anOpenCodeDialogFollowsAChangeFromAnotherDevice`.
@MainActor final class ChangeEmailFollowsTests: XCTestCase {
    private struct Live: View {
        @ObservedObject var vm: MainViewModel
        var body: some View {
            if case .LoggedIn(let session) = vm.auth { SecurityScreen(vm: vm, session: session) }
        }
    }

    private static func me(_ extra: String) -> String {
        String(RecoveryURLProtocol.me("Email").dropLast()) + ", \(extra)}"
    }
    private static func waiting(_ email: String) -> String { me(#""pending_email":"\#(email)""#) }
    private static func changeCopy(_ email: String) -> String { changeCodeSentCopy(email) }

    /// A signed-in Security screen whose `/me` is `first`.
    private func open(_ first: String) async throws -> (VMFixture, MainViewModel, DecimalFormHost<Live>) {
        RecoveryURLProtocol.reset()
        RecoveryURLProtocol.route("/me", .init(body: first))
        let fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        for _ in 0..<1500 {
            if case .LoggedIn = vm.auth { break }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        return (fixture, vm, DecimalFormHost(Live(vm: vm), inScene: true))
    }

    private func finish(_ fixture: VMFixture, _ vm: MainViewModel, _ host: DecimalFormHost<Live>) {
        host.close(); vm.onAppBackgrounded(); fixture.tearDown(); RecoveryURLProtocol.reset()
    }

    private func shows(_ host: DecimalFormHost<Live>, _ text: String) -> Bool {
        host.accessibleObjects.contains { $0.accessibilityLabel == text }
    }

    func testAnOpenCodeDialogNamesTheNewAddressAndDropsTheTypedCode() async throws {
        let (fixture, vm, host) = try await open(Self.waiting("b@example.com"))
        defer { finish(fixture, vm, host) }
        try await host.reveal("Enter code")
        try await host.activate("Enter code")
        try await host.waitFor { self.shows(host, Self.changeCopy("b@example.com")) }
        try await host.paste("012345", into: try host.field("Code"))

        RecoveryURLProtocol.route("/me", .init(body: Self.waiting("c@example.com")))
        _ = try await vm.refreshProfile()

        try await host.waitFor { self.shows(host, Self.changeCopy("c@example.com")) }
        XCTAssertFalse(shows(host, Self.changeCopy("b@example.com")))
        XCTAssertEqual(try host.field("Code").text ?? "", "")
    }

    func testAnOpenVerifySheetTurnsIntoTheChangeFromAnotherDevice() async throws {
        let (fixture, vm, host) = try await open(Self.me(#""email_status":"unverified""#))
        defer { finish(fixture, vm, host) }
        try await host.reveal("Verify")
        try await host.activate("Verify")
        try await host.waitFor { self.shows(host, codeSentCopy("test@example.com")) }

        RecoveryURLProtocol.route("/me", .init(body: Self.me(#""email_status":"unverified","pending_email":"c@example.com""#)))
        _ = try await vm.refreshProfile()

        try await host.waitFor { self.shows(host, Self.changeCopy("c@example.com")) }
        XCTAssertFalse(shows(host, codeSentCopy("test@example.com")))

        // That change ended: the sheet asks for the verify code again.
        RecoveryURLProtocol.route("/me", .init(body: Self.me(#""email_status":"unverified""#)))
        _ = try await vm.refreshProfile()
        try await host.waitFor { self.shows(host, codeSentCopy("test@example.com")) }
    }

    /// Closing the dialog reads `/me` anew: a read already under way may still name the old address.
    func testClosingTheDialogNeverWaitsForAnOlderRead() async throws {
        let (fixture, vm, host) = try await open(Self.waiting("b@example.com"))
        defer { finish(fixture, vm, host) }
        try await host.reveal("Enter code")
        try await host.activate("Enter code")
        try await host.waitFor { self.shows(host, Self.changeCopy("b@example.com")) }
        let older = RecoveryResponseGate()
        RecoveryURLProtocol.route("/me", .init(body: Self.waiting("b@example.com"), gate: older))
        vm.onAppForegrounded() // a reload does nothing in the background
        vm.reloadSession()
        try await host.waitFor { older.isPending }

        RecoveryURLProtocol.route("/me", .init(body: Self.waiting("c@example.com")))
        try await host.activate("Cancel")
        func pending() -> String? {
            if case .LoggedIn(let session) = vm.auth { return session.me.pending_email }
            return nil
        }
        try await host.waitFor { pending() == "c@example.com" }
        older.release()
        try await Task.sleep(nanoseconds: 200_000_000)
        XCTAssertEqual(pending(), "c@example.com")
    }
}
