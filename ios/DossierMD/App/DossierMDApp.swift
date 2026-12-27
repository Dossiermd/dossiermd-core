import SwiftUI

@main
struct DossierMDApp: App {
    // ↔ Android MainActivity recents rule: the delegate installs scene privacy at connection.
    @UIApplicationDelegateAdaptor(HubShortcutsAppDelegate.self) private var appDelegate
    @StateObject private var vm = MainViewModel()
    @Environment(\.scenePhase) private var scenePhase
    @ObservedObject private var recordsRefresh = RecordExplanationsRefresh.shared
    @ObservedObject private var shortcutsRefresh = HubShortcutsRefresh.shared
    @State private var shortcutSessionVersion = 0

    init() {
        // Background-only launches have Keychain session proof only when no app lock is armed.
        let repository = MainViewModel.sharedRepository
        let tokens = repository.tokens
        let credentials = tokens.loadFlags()
        let armed = tokens.biometricEnabled() || tokens.pinLockEnabled()
        WidgetRefresh.setLockState(lockArmed: armed,
                                   hasSession: widgetSessionOnLaunch(lockArmed: armed, hasTokens: repository.hasSession()),
                                   pinLock: tokens.pinLockEnabled())
        // Register the BGTaskScheduler handlers + notification category/delegate. MUST run before
        // the app finishes launching (BGTaskScheduler contract); the handlers resolve the shared
        // repository lazily (MainViewModel.init wires it via Reminders.configure).
        Reminders.registerBackgroundTasks()
        // Arm HealthKit background delivery for glucose. Here, not on a screen's appearance: a
        // HealthKit background launch calls the observer's handler DURING launch, and `@StateObject`
        // is lazy — a query registered from the view tree would never exist in a process iOS woke
        // just to deliver a reading. It resolves the repository lazily, like the BG task handlers.
        GlucoseObserver.start(credentials: credentials)
        // Watch the network path so the Data & background settings ("Sync only on Wi-Fi") can be
        // answered synchronously (Data/NetworkStatus.swift). Here for the same reason as the
        // observer above: a HealthKit background launch runs init and then syncs, so the policy
        // check needs an answer in every process launch, not just the ones with a view tree.
        NetworkStatus.shared.start()
    }

    @ObservedObject private var hubsRefresh = HubsRefresh.shared

    var body: some Scene {
        let session: Session? = { if case .LoggedIn(let session) = vm.auth { return session }; return nil }()
        let shortcutKey = session.map {
            [$0.me.id, $0.activeFamilyId, String($0.flag("condition_hubs")),
             String(recordsRefresh.version), String(hubsRefresh.layout), String(shortcutsRefresh.version), String(shortcutSessionVersion),
             String(vm.launcherShortcutsAllowed)] + $0.me.favorite_hubs
        } ?? []
        WindowGroup {
            AppRoot()
                .environmentObject(vm)
                .onReceive(vm.$auth) { auth in
                    switch auth {
                    case .LoggedIn(let session):
                        HubShortcutFavorites.shared.sync(session)
                        shortcutSessionVersion += 1
                    case .LoggedOut: HubLauncherShortcuts.clear()
                    case .Loading: break
                    }
                }
                .task(id: shortcutKey) {
                    // Nothing while the lock is up or the locked app is away.
                    if let session, vm.launcherShortcutsAllowed {
                        let favorites = HubShortcutFavorites.shared
                        if favorites.sync(session) {
                            HubLauncherShortcuts.removeLabels()
                            await favorites.refresh(vm.repo, session)
                        }
                        await HubLauncherShortcuts.rebuild(vm.repo, session, ids: favorites.favorites(session))
                    }
                }
                .onOpenURL { url in
                    // dossiermd://oauth-callback?code=…&state=… — the OAuth wearable
                    // connect redirect (parity with MainActivity's intent handling).
                    if let cb = PendingOAuth.callback(from: url) { PendingOAuth.shared.deliver(cb.code, cb.state) }
                    // A password-reset link from the email (universal link, ios/project.yml).
                    if let link = resetLinkFromUrl(url.absoluteString) { PendingReset.shared.open(link) }
                }
        }
        .onChange(of: scenePhase) { _, phase in
            // Auto-lock parity: Android observes ProcessLifecycleOwner ON_STOP/ON_START.
            switch phase {
            case .background:
                AppFront.lockDecided = false
                vm.onAppBackgrounded()
            case .active:
                HubShortcutsRefresh.shared.bump()
                vm.onAppForegrounded()
                AppFront.lockDecided = true
            default: break
            }
        }
    }
}
