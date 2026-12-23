import XCTest
@testable import DossierMD

/// The shell half of the bad-network rules: the counted sign-out confirmation
/// the disclaimer gate that could not recover from a failed acknowledgement, the sign-in
/// form's Cancel and the offline banner's Retry.
///
/// The copy is pinned byte-for-byte against Android `AuthScreens.kt` (`SignOutConfirmDialog` and the
/// lock screen's password confirm). The tripwires pin that the screens still call the view-model
/// half, which is tested on its own (UnlockTests, SignInDeadlineTests, OfflineRecoveryTests):
/// dropping any of these calls compiles and brings its bug back.
final class SignOutCopyTests: XCTestCase {
    // MARK: - Copy

    func testNothingQueuedAsksNothing() {
        XCTAssertNil(signOutConfirmCopy(count: 0))
        XCTAssertNil(signOutConfirmCopy(count: -1))
    }

    func testTheCountedCopyMatchesAndroid() {
        XCTAssertEqual(
            signOutConfirmCopy(count: 1),
            "1 entry saved on this device has not been sent yet. Signing out deletes it."
        )
        XCTAssertEqual(
            signOutConfirmCopy(count: 2),
            "2 entries saved on this device have not been sent yet. Signing out deletes them."
        )
        XCTAssertEqual(
            signOutConfirmCopy(count: 37),
            "37 entries saved on this device have not been sent yet. Signing out deletes them."
        )
    }

    /// What opening the queue found, in every sign-out confirm: a queue that cannot be opened is never
    /// "nothing waiting", and an entry this build cannot read counts.
    func testTheCopyFollowsWhatTheQueueHolds() {
        XCTAssertNil(signOutConfirmCopy(.empty))
        XCTAssertEqual(signOutConfirmCopy(.cannotOpen()), QUEUE_CANNOT_OPEN_SIGN_OUT)
        XCTAssertEqual(signOutConfirmCopy(.cannotOpen(damage: .file)), QUEUE_CANNOT_OPEN_SIGN_OUT)
        XCTAssertEqual(
            signOutConfirmCopy(.entries([], unreadable: [UnreadableEntry(kind: nil, capturedAtEpochMs: nil)])),
            "1 entry saved on this device has not been sent yet. Signing out deletes it."
        )
    }

    /// A sign-out that holds the entries says so. TWIN: Android UnreachableSignOutTest.theKeptCopy.
    func testTheKeptCopyMatchesAndroid() {
        XCTAssertNil(signOutKeptCopy(count: 0))
        XCTAssertEqual(signOutKeptCopy(count: 1), "1 entry saved on this device has not been sent yet. It stays here, encrypted, and is sent when you sign in again.")
        XCTAssertEqual(signOutKeptCopy(count: 37), "37 entries saved on this device have not been sent yet. They stay here, encrypted, and are sent when you sign in again.")
        let unknown = "Some entries saved on this device may not have been sent yet. They stay here, encrypted, for when you sign in again."
        XCTAssertEqual(signOutKeptCopy(count: nil), unknown)
        XCTAssertEqual(signOutConfirmCopy(.cannotOpen(), kept: true), unknown)
        XCTAssertNil(signOutConfirmCopy(.empty, kept: true))
    }

    // MARK: - Tripwires

    /// A 204 password change ended this phone's sign-in: the dialog signs out through the shared
    /// confirm, so entries waiting to be sent are never deleted without asking.
    /// Twin: Android ChangePasswordSessionTest.
    func testAPasswordChangeWithoutTokensAsksBeforeSigningOut() throws {
        let dialogs = try source("Screens/AccountDialogs.swift")
        XCTAssertTrue(dialogs.contains("catch is PasswordChangedWithoutTokens"))
        XCTAssertTrue(dialogs.contains(".signOutConfirm($askSignOut) { onSignInAgain() }"))
        XCTAssertTrue(try source("Screens/SecurityScreen.swift")
            .contains("vm.logout(message: PASSWORD_CHANGED_SIGN_IN_AGAIN)"))
    }

    private func source(_ path: String) throws -> String {
        let app = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD")
        return try String(contentsOf: app.appendingPathComponent(path), encoding: .utf8)
    }

    /// Every voluntary sign-out reads the unsent count first. Without it Settings, the unreachable
    /// screen, the PIN lock's "Use password instead" and the biometric confirm deleted queued entries
    /// without a count or a question. The queue is read and the copy chosen in ONE place
    /// (`MainViewModel.signOutQueueLine`); the biometric alert appends the copy to its own message.
    func testEverySignOutSiteReadsTheQueuedCount() throws {
        let settings = try source("Screens/SettingsScreen.swift")
        XCTAssertTrue(
            settings.contains(".signOutConfirm($signOutAsked) { vm.logout() }"),
            "Settings' Sign out no longer asks before deleting unsent entries"
        )
        let root = try source("App/AppRoot.swift")
        XCTAssertTrue(root.contains("let line = await vm.signOutQueueLine(kept: kept)"), "the shared sign-out confirm no longer reads the queue")
        XCTAssertTrue(root.contains("if let line { copy = line } else { signOut() }"), "the shared sign-out confirm no longer asks")
        XCTAssertTrue(root.contains("unsent = await vm.signOutQueueLine()"), "the biometric confirm no longer reads the queue")
        XCTAssertTrue(root.contains("guard let unsent else { return message }"), "the biometric confirm no longer says what it deletes")
        for site in [
            ".signOutConfirm($unreachableSignOut, keepsEntries: { vm.repo.keepsEntriesWhenAbandoned() }) { vm.signOutUnreachable() }",
            ".signOutConfirm($signOutAsked) { vm.logout() }", // DisclaimerGate
            ".signOutConfirm($signOutAsked) { vm.signInWithPassword() }", // PinLockScreen
        ] {
            XCTAssertTrue(root.contains(site), "AppRoot.swift lost the confirmed sign-out \(site)")
        }
        let devices = try source("Screens/SecurityScreen.swift")
        XCTAssertTrue(devices.contains("unsent = await vm.signOutQueueLine()"), "\"Sign out everywhere\" no longer reads the queue")
        XCTAssertTrue(devices.contains("if let unsent { message += "), "\"Sign out everywhere\" no longer says what it deletes")
        XCTAssertFalse(
            root.contains("Button(\"Use password instead\") { vm.signInWithPassword() }"),
            "the PIN lock signs out without asking again"
        )
    }

    /// A swallowed, unbounded acknowledgement that never reset `saving` left a new user behind a
    /// dead, undismissable gate.
    func testTheDisclaimerGateRecoversFromAFailedAcknowledgement() throws {
        let root = try source("App/AppRoot.swift")
        XCTAssertFalse(root.contains("_ = try? await vm.repo.api.updateProfile("), "the acknowledgement's answer is swallowed again")
        XCTAssertTrue(root.contains("defer { saving = false }"), "a failed acknowledgement leaves the gate disabled")
        XCTAssertTrue(root.contains("boundedFormWrite"), "the acknowledgement is unbounded")
        XCTAssertTrue(root.contains("Your acknowledgement could not be confirmed. "), "a failed acknowledgement says nothing")
    }

    /// The sign-in round is bounded, but only Cancel gives the form back at once.
    func testThePasswordFormCanCancelASignIn() throws {
        XCTAssertTrue(try source("App/AppRoot.swift").contains("vm.cancelSignIn()"))
    }

    /// The banner's Retry lifts the exit dwell (OfflineRecoveryTests.testBannerRetryEndsADwellingEpisodeAtOnce).
    func testTheOfflineBannerRetriesThroughRetryOffline() throws {
        XCTAssertTrue(try source("App/MainShell.swift").contains("OfflineBanner(onRetry: vm.retryOffline,"))
    }
}
