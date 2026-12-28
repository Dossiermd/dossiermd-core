import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

/// The app lock covers the screen the person was on instead of throwing it away: after the unlock the
/// same screen, back stack and typed text are there. While it is up nothing beneath can be seen, read
/// out or reached, and a duress PIN or a sign-out removes it before anything else is shown.
/// TWIN: Android ui/AppLockKeepsPlaceTest.kt.
@MainActor final class AppLockKeepsPlaceTests: XCTestCase {
    private let duress = "135790"
    private let field = "Search or jump to…"
    private let typed = "headache since noon"
    private var h: SettingsShellHarness!

    override func setUp() async throws {
        executionTimeAllowance = 600 // several waits of up to `pinWait`
        h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        h.vm.enablePinLock(VMFixture.pin, duress)
        try await waitUntil(timeout: pinWait) { self.h.vm.pinLockEnabled }
        h.vm.setLockTimeout(0)
    }

    override func tearDown() async throws {
        PendingAdd.shared.target = nil
        PendingOAuth.shared.clear()
        h?.close(); h = nil
        await RecoveryURLProtocol.cancelAll()
    }

    private var cover: UIWindow? {
        h.window.windowScene?.windows.first { $0.windowLevel == AppLockCoverAnchor.level && !$0.isHidden }
    }

    private func show<V: View>(_ view: V) {
        h.window.rootViewController = UIHostingController(rootView: view.environment(\.scenePhase, .inactive))
        h.window.layoutIfNeeded()
    }

    /// The real root, on the Search page with something typed.
    private func openSearch() async throws {
        show(AppRoot().environmentObject(h.vm))
        try await waitUntil { !self.h.visibleLabels().isEmpty }
        h.go("search")
        try await h.edit(field, value: typed)
        try await h.assertFieldValue(field, typed)
    }

    private func lock(file: StaticString = #filePath, line: UInt = #line) {
        h.vm.onAppBackgrounded()
        h.vm.onAppForegrounded()
        XCTAssertTrue(h.vm.locked, file: file, line: line)
        // At once, not a frame later.
        XCTAssertNotNil(cover, "nothing covers the screens", file: file, line: line)
        XCTAssertTrue(HiddenShell.hidden, file: file, line: line)
    }

    private func enter(_ pin: String) async throws {
        h.vm.unlockWithPin(pin)
        try await waitUntil(timeout: pinWait) { !self.h.vm.locked && !self.h.vm.unlocking && !HiddenShell.hidden }
    }

    /// What the app's window still held at the exact moment a cover came off it.
    private final class LiftWatch { var lifts = 0, leaked = false, token: NSObjectProtocol? }
    private func watchLift() -> LiftWatch {
        let watch = LiftWatch()
        watch.token = NotificationCenter.default.addObserver(
            forName: UIWindow.didBecomeHiddenNotification, object: nil, queue: nil
        ) { [weak self, weak watch] note in
            let window = note.object as? UIWindow
            MainActor.assumeIsolated {
                guard let self, let watch, window?.windowLevel == AppLockCoverAnchor.level else { return }
                watch.lifts += 1
                if self.holds(self.typed, self.h.window) { watch.leaked = true }
            }
        }
        addTeardownBlock { @MainActor in
            if let token = watch.token { NotificationCenter.default.removeObserver(token) }
        }
        return watch
    }

    private func assertOnlyTheLockIsExposed(file: StaticString = #filePath, line: UInt = #line) async throws {
        let cover = try XCTUnwrap(cover, file: file, line: line)
        try await waitUntil(file: file, line: line) { AccessibilityTree.labels(cover).contains("DossierMD is locked") }
        XCTAssertTrue(cover.isKeyWindow, file: file, line: line)
        XCTAssertTrue(cover.accessibilityViewIsModal, file: file, line: line)
        XCTAssertEqual(cover.frame, cover.windowScene?.coordinateSpace.bounds, file: file, line: line)
        h.window.makeKey()
        XCTAssertTrue(cover.isKeyWindow, "a hidden field can take the keyboard back", file: file, line: line)
        XCTAssertGreaterThan(cover.windowLevel.rawValue, UIWindow.Level.alert.rawValue, file: file, line: line)
        // The app switcher's cover stays on top of the lock screen.
        XCTAssertLessThan(cover.windowLevel.rawValue, UIWindow.Level.alert.rawValue + 1, file: file, line: line)
        XCTAssertTrue(h.window.accessibilityElementsHidden, file: file, line: line)
        XCTAssertFalse(h.window.isUserInteractionEnabled, file: file, line: line)
        XCTAssertNil(firstResponder(h.window), "the keyboard still types into a hidden field", file: file, line: line)
    }

    private func firstResponder(_ view: UIView) -> UIView? {
        view.isFirstResponder ? view : view.subviews.lazy.compactMap(firstResponder).first
    }

    func testTypedTextAndTheScreenAreThereAfterTheUnlock() async throws {
        try await openSearch()
        let epoch = h.fixture.tokens.formEpoch()
        let sweep = OfflineState.shared.recoveryVersion
        lock()
        try await assertOnlyTheLockIsExposed()

        try await enter(VMFixture.pin)
        XCTAssertNil(cover)
        XCTAssertFalse(h.window.accessibilityElementsHidden)
        XCTAssertTrue(h.window.isUserInteractionEnabled)
        try await h.assertFieldValue(field, typed)
        XCTAssertEqual(h.fixture.tokens.formEpoch(), epoch, "forms and drafts are keyed on this")
        XCTAssertGreaterThan(OfflineState.shared.recoveryVersion, sweep, "the screens show what they read before the lock")
    }

    func testHiddenScreensAskNothingUntilTheUnlock() async throws {
        try await openSearch()
        try await waitUntil { RecoveryURLProtocol.count("/search") > 0 }
        lock()
        // What was already on the wire may still be counted.
        try await Task.sleep(nanoseconds: 300_000_000)
        let before = h.requests.count
        // What a recovery sweep does to every mounted read.
        OfflineState.shared.refreshAfterUnlock()
        try await Task.sleep(nanoseconds: 1_000_000_000)
        XCTAssertEqual(h.requests.dropFirst(before).compactMap { $0.url?.path }, [], "a hidden screen read the server")

        try await enter(VMFixture.pin)
        try await h.assertFieldValue(field, typed)
    }

    func testARequestBehindTheLockIsRefusedOnTheDevice() async throws {
        try await openSearch()
        lock()
        let before = RecoveryURLProtocol.count("/notifications")
        do {
            _ = try await h.fixture.repository.api.notifications("family-1")
            XCTFail("a request left the phone behind the lock")
        } catch {
            XCTAssertTrue(isAppLocked(error), "\(error)")
            XCTAssertEqual(friendlyWriteError(error, "fallback"), APP_LOCKED_WRITE_MESSAGE)
        }
        XCTAssertEqual(RecoveryURLProtocol.count("/notifications"), before)
        XCTAssertFalse(OfflineState.shared.offline, "a lock is not an outage")
    }

    func testANotificationWaitsForTheUnlock() async throws {
        try await openSearch()
        lock()
        PendingNav.shared.route = "measurements"
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertEqual(PendingNav.shared.route, "measurements", "held for the unlock")
        try await assertOnlyTheLockIsExposed()

        try await enter(VMFixture.pin)
        try await waitUntil { PendingNav.shared.route == nil }
        try await waitUntil { !self.h.containsText(self.field) }
    }

    func testADuressPinRemovesTheHiddenScreensAndWhatWasPending() async throws {
        try await openSearch()
        lock()
        PendingNav.shared.route = "measurements"
        PendingAdd.shared.target = "event"
        // The screens must be gone in the same moment the lock lifts, not some frames later.
        let watch = watchLift()
        try await enter(duress)
        guard case .LoggedOut = h.vm.auth else { return XCTFail("duress did not open the decoy") }
        XCTAssertEqual(watch.lifts, 1)
        XCTAssertFalse(watch.leaked, "the lock lifted over the real screens")
        XCTAssertFalse(holds(typed, h.window))
        XCTAssertNil(PendingNav.shared.route)
        XCTAssertNil(PendingAdd.shared.target)
    }

    func testUsePasswordInsteadRemovesTheHiddenScreens() async throws {
        try await openSearch()
        lock()
        let watch = watchLift()
        h.vm.signInWithPassword()
        XCTAssertFalse(h.vm.keepsShellBehindLock)
        try await waitUntil { if case .LoggedOut = self.h.vm.auth { return !HiddenShell.hidden }; return false }
        XCTAssertEqual(watch.lifts, 1)
        XCTAssertFalse(watch.leaked, "the lock lifted over the hidden screens")
        XCTAssertFalse(holds(typed, h.window))
    }

    /// AppRoot has dropped the screens, but UIKit hasn't let go of them yet.
    func testTheCoverStaysWhileTheWindowStillHoldsTheScreens() async throws {
        let root = UIViewController(), mark = ShellMarkView(), text = UITextField()
        let page = UINavigationController(rootViewController: UIViewController())
        text.text = typed
        page.view.addSubview(text)
        let anchor = AppLockCoverAnchor(vm: h.vm)
        root.addChild(page)
        root.view.addSubview(page.view)
        page.didMove(toParent: root)
        root.view.addSubview(mark)
        root.view.addSubview(anchor)
        h.window.rootViewController = root
        h.window.layoutIfNeeded()
        anchor.showsShell = true
        lock()
        anchor.showsShell = false
        h.vm.signInWithPassword()
        try await waitUntil { if case .LoggedOut = self.h.vm.auth { return !self.h.vm.locked }; return false }
        func assertCovered(_ message: String) async throws {
            for _ in 0 ..< 10 {
                try await Task.sleep(nanoseconds: 20_000_000)
                XCTAssertNotNil(cover, message)
            }
        }
        try await assertCovered("the lock lifted over screens that are still there")
        // The two need not go together.
        mark.removeFromSuperview()
        try await assertCovered("the lock lifted over a page that is still there")
        root.view.addSubview(mark)
        page.willMove(toParent: nil)
        page.view.removeFromSuperview()
        page.removeFromParent()
        try await assertCovered("the lock lifted before the rest of the screens had gone")
        mark.removeFromSuperview()
        try await waitUntil { self.cover == nil }
        XCTAssertTrue(h.window.isUserInteractionEnabled)
    }

    private func holds(_ text: String, _ view: UIView) -> Bool {
        (view as? UITextField)?.text == text || view.subviews.contains { holds(text, $0) }
    }

    func testAColdStartBehindTheLockKeepsNoShell() async throws {
        let cold = MainViewModel(repo: h.fixture.repository, startBackgroundWork: false)
        XCTAssertFalse(cold.keepsShellBehindLock)
    }

    // --- the cover over an open sheet ------------------------------------------------------------

    private final class ProbeModel: ObservableObject { @Published var phrase: String?; var fullScreen = false }
    private struct Probe: View {
        @ObservedObject var vm: MainViewModel
        @ObservedObject var model: ProbeModel
        private var signedIn: Bool { if case .LoggedIn = vm.auth { return true } else { return false } }

        var body: some View {
            Group {
                if signedIn {
                    Text("Page")
                        .sheet(isPresented: .constant(!model.fullScreen)) { ProbeForm(model: model) }
                        .fullScreenCover(isPresented: .constant(model.fullScreen)) { ProbeForm(model: model) }
                }
                else { Text("Sign in") }
            }
            .background { AppLockCover(vm: vm, showsShell: signedIn) }
        }
    }
    private struct ProbeForm: View {
        @ObservedObject var model: ProbeModel
        @State private var note = ""
        @UntilLock private var password = ""

        var body: some View {
            VStack {
                TextField("Note", text: $note)
                SecureField("Password", text: $password)
                if let phrase = model.phrase { Text(phrase) }
            }
        }
    }

    private func openSheet(_ model: ProbeModel) async throws {
        show(Probe(vm: h.vm, model: model))
        try await h.edit("Note", value: typed)
        try await h.edit("Password", value: "correct horse")
        try await h.assertFieldValue("Password", "correct horse")
    }

    func testAnOpenSheetKeepsItsTextLosesItsPasswordAndShowsALateResult() async throws {
        let model = ProbeModel()
        try await openSheet(model)
        let sheet = try XCTUnwrap(h.window.rootViewController?.presentedViewController)
        lock()
        try await assertOnlyTheLockIsExposed()
        XCTAssertTrue(sheet.view.window === h.window, "the sheet is in a window the lock does not cover")
        model.phrase = "arrived during the lock"

        try await enter(VMFixture.pin)
        XCTAssertTrue(h.window.rootViewController?.presentedViewController === sheet)
        try await h.assertFieldValue("Note", typed)
        try await h.assertFieldValue("Password", "")
        try await h.assertText("arrived during the lock")
    }

    func testADuressPinClosesAnOpenSheetBeforeTheLockLifts() async throws {
        try await assertDuressCloses(ProbeModel())
    }

    func testADuressPinClosesAFullScreenPageBeforeTheLockLifts() async throws {
        let model = ProbeModel()
        model.fullScreen = true
        try await assertDuressCloses(model)
    }

    private func assertDuressCloses(_ model: ProbeModel) async throws {
        try await openSheet(model)
        lock()
        h.vm.unlockWithPin(duress)
        try await waitUntil(timeout: pinWait) { self.cover == nil }
        XCTAssertNil(h.window.rootViewController?.presentedViewController)
        XCTAssertFalse(holds(typed, h.window))
    }

    /// UIKit takes the shell out of the window while a full-screen page (a scan, the workout editor) is up.
    func testAFullScreenPageIsCoveredToo() async throws {
        let model = ProbeModel()
        model.fullScreen = true
        show(Probe(vm: h.vm, model: model))
        try await h.edit("Note", value: typed)
        let page = try XCTUnwrap(h.window.rootViewController?.presentedViewController)
        // The presentation ends some frames after its fields appear.
        try await waitUntil { !page.isBeingPresented }
        lock()
        try await assertOnlyTheLockIsExposed()

        try await enter(VMFixture.pin)
        XCTAssertTrue(h.window.rootViewController?.presentedViewController === page)
        try await h.assertFieldValue("Note", typed)
    }

    /// The leave and move-out forms open from the root, not from their page.
    func testTheLeaveFormWaitsBehindTheLock() async throws {
        show(AppRoot().environmentObject(h.vm))
        h.vm.leavingFamily = LeaveFamilyDraft(familyId: "family-1", familyName: "Family")
        try await waitUntil { self.h.window.rootViewController?.presentedViewController?.isBeingPresented == false }
        let form = h.window.rootViewController?.presentedViewController
        lock()
        try await assertOnlyTheLockIsExposed()
        XCTAssertTrue(h.window.rootViewController?.presentedViewController === form)

        try await enter(VMFixture.pin)
        XCTAssertTrue(h.window.rootViewController?.presentedViewController === form, "the form closed at the lock")
        lock()
        try await enter(duress)
        XCTAssertNil(h.window.rootViewController?.presentedViewController)
        XCTAssertNil(h.vm.leavingFamily)
    }

    /// The answer can land just before the unlock, so the sheet must not be closing by then.
    func testALeaveAnswerBehindTheLockKeepsItsPhraseForTheUnlock() async throws {
        show(AppRoot().environmentObject(h.vm))
        guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("not signed in") }
        h.vm.leavingFamily = LeaveFamilyDraft(familyId: "family-1", familyName: "Family")
        try await waitUntil { self.h.window.rootViewController?.presentedViewController?.isBeingPresented == false }
        let sheet = h.window.rootViewController?.presentedViewController
        lock()
        h.vm.acceptLeave(AcceptedLeave(userId: session.me.id, familyId: "family-1", familyName: "Family",
                                       result: LeaveFamilyOut(copy_family_id: "family-2", recovery_code: "SYNTHETIC TEST PHRASE"),
                                       onDismiss: {}, unconfirmed: true))
        XCTAssertNil(h.vm.leavingFamily)
        try await assertOnlyTheLockIsExposed()
        XCTAssertTrue(h.window.rootViewController?.presentedViewController === sheet)
        XCTAssertEqual(sheet?.isBeingDismissed, false)

        try await enter(VMFixture.pin)
        try await waitUntil { self.h.containsText("Save your recovery phrase") }
        XCTAssertEqual(h.vm.acceptedLeave?.result.recovery_code, "SYNTHETIC TEST PHRASE")
    }

    /// The reset screen stands in front of the lock, so a lock must not start it again.
    func testAnOpenResetLinkStaysWhereItIs() async throws {
        show(AppRoot().environmentObject(h.vm))
        PendingReset.shared.open(ResetLink(token: "synthetic", env: nil))
        defer { PendingReset.shared.close() }
        h.vm.onAppBackgrounded()
        h.vm.onAppForegrounded()
        XCTAssertTrue(h.vm.locked)
        XCTAssertNil(cover)
        XCTAssertFalse(h.vm.keepsShellBehindLock)
        PendingReset.shared.close()
        try await waitUntil { self.h.containsText("DossierMD is locked") }
    }

    // --- secrets, receipts and answers -----------------------------------------------------------

    func testAnAnswerOnItsWayAtTheLockIsNotLost() async throws {
        try await openSearch()
        guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("session missing") }
        let state = SigninLinkState()
        var reply: CheckedContinuation<String, Never>?
        let sent = Task {
            try await state.perform(h.fixture.repository, RecoveryReissueRequest(password: "current", totp_code: nil)) { _ in
                await withCheckedContinuation { reply = $0 }
            }
        }
        try await waitUntil { reply != nil }
        let key = h.vm.apiKeyCreateState(session)
        key.password = "current"
        lock()
        state.clear() // what the code field does at every session boundary
        reply?.resume(returning: "the only copy of a new recovery phrase")
        let answer = try await sent.value
        XCTAssertEqual(answer, "the only copy of a new recovery phrase")
        XCTAssertEqual(key.password, "", "a typed password waited behind the lock")
    }

    /// A button's task outlives its screen: after a duress PIN it must not open the real account's
    /// passkey prompt over the decoy.
    func testNothingOpensOverTheDecoyOrBeforeTheLockIsDecided() async throws {
        try await openSearch()
        let tokens = h.fixture.tokens, login = tokens.formEpoch()
        var opened = 0
        func ask() -> Task<Void, Never> {
            Task { if (try? await HiddenShell.awaitUnlocked(tokens, login: login)) != nil { opened += 1 } }
        }
        AppFront.lockDecided = false
        defer { AppFront.lockDecided = true }
        let early = ask()
        try await Task.sleep(nanoseconds: 200_000_000)
        XCTAssertEqual(opened, 0, "opened before the return to the app decided whether to lock")
        lock()
        AppFront.lockDecided = true
        try await Task.sleep(nanoseconds: 200_000_000)
        XCTAssertEqual(opened, 0, "opened over the lock")
        try await enter(VMFixture.pin)
        await early.value
        XCTAssertEqual(opened, 1)

        lock()
        let late = ask()
        try await enter(duress)
        await late.value
        XCTAssertEqual(opened, 1, "opened over the decoy")
    }

    func testAScreenReadThatMeetsTheLockWaitsForTheUnlock() async throws {
        try await openSearch()
        lock()
        let read = Task { await boundedRead(pinWait) { [repo = self.h.fixture.repository] in try await repo.api.me().id } }
        try await Task.sleep(nanoseconds: 300_000_000)
        try await enter(VMFixture.pin)
        guard case .loaded(let id) = await read.value else { return XCTFail("the read came back with the lock's refusal") }
        XCTAssertEqual(id, "user-1")
    }
}
