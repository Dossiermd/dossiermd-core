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
        view.noteShell()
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
    /// The signed-in pages the cover went over: UIKit holds a page stack beside `ShellMark`, not in it.
    private let pages = NSHashTable<UINavigationController>.weakObjects()
    private var lifting = false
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
        pages.removeAllObjects()
        noteShell()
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
        if showsShell, case .LoggedIn = vm.auth { return hide() }
        // Never from inside AppRoot's update: UIKit can still hold the screens it just dropped.
        guard !lifting else { return }
        noteShell()
        lifting = true
        Task { [weak self] in
            while let self, self.cover != nil, !(self.vm.locked && self.vm.lockedOverShell) {
                var signedIn = false
                if self.showsShell, case .LoggedIn = self.vm.auth { signedIn = true }
                if signedIn || self.screensAreGone() { self.hide(); break }
                try? await Task.sleep(nanoseconds: 16_000_000)
            }
            self?.lifting = false
        }
    }

    /// Asks the window itself, not `showsShell`, which only says what AppRoot last asked for.
    private func screensAreGone() -> Bool {
        guard let root = covered?.rootViewController else { return true }
        if let sheet = root.presentedViewController {
            if !sheet.isBeingDismissed { root.dismiss(animated: false) }
            return false
        }
        root.view.setNeedsLayout()
        root.view.layoutIfNeeded()
        let held: [UIView] = ShellMarkView.all.allObjects + pages.allObjects.compactMap(\.viewIfLoaded)
        return !held.contains { $0.isDescendant(of: root.view) }
    }

    /// Again before AppRoot drops the shell: a resized window can have built a new page stack
    /// behind the lock.
    func noteShell() {
        guard cover != nil, showsShell, let root = covered?.rootViewController else { return }
        notePages(root)
    }

    private func notePages(_ controller: UIViewController) {
        if let page = controller as? UINavigationController { pages.add(page) }
        controller.children.forEach(notePages)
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

/// Placed behind the signed-in screens: its view is in the window for as long as UIKit holds them.
struct ShellMark: UIViewRepresentable {
    func makeUIView(context: Context) -> ShellMarkView { ShellMarkView() }
    func updateUIView(_ view: ShellMarkView, context: Context) {}
}

final class ShellMarkView: UIView {
    static let all = NSHashTable<ShellMarkView>.weakObjects()

    init() {
        super.init(frame: .zero)
        isUserInteractionEnabled = false
        isAccessibilityElement = false
        Self.all.add(self)
    }

    @available(*, unavailable) required init?(coder: NSCoder) { nil }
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
