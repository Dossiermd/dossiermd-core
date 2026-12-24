import SwiftUI
import UIKit

// The app lock covers the signed-in screens, it does not remove them: they keep the page, the scroll
// position, typed text and an open sheet, and come back at the unlock. Sheets, alerts, menus and
// pickers are drawn in the same window as the screen that opened them, so ONE window above it hides
// them all. TWIN: Android ui/HiddenShell.kt `LockableShell` + ui/design/AppWindows.kt.

/// Placed behind AppRoot's content, so every window of the app has its own cover.
struct AppLockCover: UIViewRepresentable {
    let vm: MainViewModel
    /// Whether AppRoot draws the signed-in screens in this same update.
    let showsShell: Bool

    func makeUIView(context: Context) -> AppLockCoverAnchor { AppLockCoverAnchor(vm: vm) }

    func updateUIView(_ view: AppLockCoverAnchor, context: Context) {
        view.showsShell = showsShell
        view.sync()
    }

    static func dismantleUIView(_ view: AppLockCoverAnchor, coordinator: ()) { view.hide() }
}

final class AppLockCoverAnchor: UIView {
    /// Above everything the app opens, under the app switcher's cover (App/ScenePrivacyCover.swift).
    static let level = UIWindow.Level(rawValue: UIWindow.Level.alert.rawValue + 0.5)

    var showsShell = false
    var covering: Bool { cover != nil }
    private(set) var cover: UIWindow?
    private weak var covered: UIWindow?
    /// The last window this view was in: UIKit takes the view out of it while a full-screen page
    /// (a scan, the workout editor) covers the shell, and the lock must cover that page.
    private weak var home: UIWindow?
    private var keptAwake = false
    private var keyTaken: NSObjectProtocol?
    private let vm: MainViewModel

    init(vm: MainViewModel) {
        self.vm = vm
        super.init(frame: .zero)
        isUserInteractionEnabled = false
        isAccessibilityElement = false
        vm.lockCovers.add(self)
        HiddenShell.track(self)
    }

    @available(*, unavailable) required init?(coder: NSCoder) { nil }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        if let window { home = window }
        sync()
    }

    /// Called the moment the lock changes (`MainViewModel.locked`), not a frame later, and after each
    /// AppRoot update.
    func sync() {
        if vm.locked, vm.lockedOverShell { show() } else if cover != nil { lift() }
    }

    private func show() {
        guard cover == nil, let window = window ?? home, let scene = window.windowScene else { return }
        let content = UIHostingController(rootView: AppLockCoverContent().environmentObject(vm))
        content.view.backgroundColor = UIColor(Color.brandBackground)
        let cover = UIWindow(windowScene: scene)
        cover.windowLevel = Self.level
        cover.rootViewController = content
        cover.accessibilityViewIsModal = true
        self.cover = cover
        covered = window
        // Closes the keyboard, then takes touch, VoiceOver and the hardware keyboard away.
        window.endEditing(true)
        window.isUserInteractionEnabled = false
        window.accessibilityElementsHidden = true
        // A live workout keeps the screen on; the lock screen doesn't.
        keptAwake = UIApplication.shared.isIdleTimerDisabled
        UIApplication.shared.isIdleTimerDisabled = false
        cover.makeKeyAndVisible()
        // An answer that lands behind the lock can focus a hidden field: typing stays with the lock.
        keyTaken = NotificationCenter.default.addObserver(
            forName: UIWindow.didBecomeKeyNotification, object: window, queue: .main
        ) { [weak window, weak cover] _ in
            MainActor.assumeIsolated {
                window?.endEditing(true)
                cover?.makeKey()
            }
        }
    }

    /// After an unlock the same screens are still there. After a duress PIN or a sign-out they, and
    /// any sheet they had open, must be gone first.
    private func lift() {
        if showsShell {
            // AppRoot has not dropped the screens yet: its next update calls `sync` again.
            guard case .LoggedIn = vm.auth else { return }
        } else if let root = covered?.rootViewController, let sheet = root.presentedViewController {
            if !sheet.isBeingDismissed { root.dismiss(animated: false) }
            Task { [weak self] in
                try? await Task.sleep(nanoseconds: 50_000_000)
                self?.sync()
            }
            return
        }
        hide()
    }

    func hide() {
        guard let cover else { return }
        self.cover = nil
        if let keyTaken { NotificationCenter.default.removeObserver(keyTaken) }
        keyTaken = nil
        if showsShell, keptAwake { UIApplication.shared.isIdleTimerDisabled = true }
        covered?.isUserInteractionEnabled = true
        covered?.accessibilityElementsHidden = false
        covered?.makeKey()
        cover.isHidden = true
        cover.windowScene = nil
        UIAccessibility.post(notification: .screenChanged, argument: nil)
    }
}

private struct AppLockCoverContent: View {
    @EnvironmentObject var vm: MainViewModel
    @ObservedObject private var clientUpgrade = ClientUpgradeState.shared
    @ObservedObject private var pendingReset = PendingReset.shared

    /// A reset link stands on the sign-in cover, which is dark in both themes (as in AppRoot).
    private var showsCover: Bool { !clientUpgrade.blocksApp && pendingReset.link != nil }

    var body: some View {
        ZStack {
            Color.brandBackground.ignoresSafeArea()
            AppGates { LockScreen() }
        }
        .environment(\.overAppLock, true)
        .dossierMDTheme(mode: showsCover ? .DARK : vm.themeMode, accent: vm.accent, highContrast: vm.highContrast)
    }
}
