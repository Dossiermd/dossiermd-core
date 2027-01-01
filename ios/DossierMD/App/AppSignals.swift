import SwiftUI
import UIKit

// Process-level one-shot signals — ports of the Android AppRoot.kt singletons
// (same names, same semantics). Each is a tiny @MainActor ObservableObject
// exposed via `.shared`; screens observe with @ObservedObject.

/// Deep-link target set by a system notification or a hub shortcut.
/// Consumed by MainShell, then cleared.
@MainActor final class PendingNav: ObservableObject {
    static let shared = PendingNav()
    @Published private var destination: String?
    var route: String? {
        get { destination }
        set { destination = newValue.flatMap { pendingNavDestination($0) } }
    }
    #if DEBUG
    /// Tests only: a route the shell opens the way its own menus do. The `route` allowlist
    /// guards payloads that arrive from outside the app (notifications, links) and stays as is.
    @Published var inAppRoute: String?
    #endif
}

/// The due doses to show: a "due" row on Home (`item`), or every dose the person has a reminder for.
struct DueDoseTarget: Identifiable, Equatable {
    let familyId: String
    let memberId: String
    var item: SupplementOut? = nil
    /// Each tap is its own target, so one that lands while the sheet is open shows a fresh one.
    let id = UUID()
}

/// Set by a tapped dose reminder or a due row on Home. The shell opens `DueDoseSheet` for it once the
/// app is unlocked. TWIN: Android ui/DueDoseSheet.kt `PendingDose`.
@MainActor final class PendingDose: ObservableObject {
    static let shared = PendingDose()
    @Published var target: DueDoseTarget?
}

/// Whether the app lock has been decided since the app last came back from the background. The scene
/// turns active before `DossierMDApp` hears of it and locks, so an active scene alone is not enough
/// to open something over the app. Written only by DossierMDApp.
@MainActor enum AppFront {
    static var lockDecided = true
}

@MainActor final class HubShortcutsAppDelegate: NSObject, UIApplicationDelegate {
    func application(_ application: UIApplication, configurationForConnecting session: UISceneSession,
                     options: UIScene.ConnectionOptions) -> UISceneConfiguration {
        let configuration = UISceneConfiguration(name: nil, sessionRole: session.role)
        configuration.delegateClass = HubShortcutsSceneDelegate.self
        return configuration
    }
}

@MainActor final class HubShortcutsSceneDelegate: NSObject, UIWindowSceneDelegate {
    // Cold launch: the action arrives before the view tree and is retained until MainShell appears.
    func scene(_ scene: UIScene, willConnectTo session: UISceneSession, options: UIScene.ConnectionOptions) {
        // Privacy must be armed before SwiftUI attaches, including a background scene connection.
        if let windowScene = scene as? UIWindowScene {
            ScenePrivacyCoverController.install(for: windowScene)
        }
        if let item = options.shortcutItem { _ = deliver(item) }
    }

    func windowScene(_ windowScene: UIWindowScene, performActionFor shortcutItem: UIApplicationShortcutItem,
                     completionHandler: @escaping (Bool) -> Void) {
        completionHandler(deliver(shortcutItem))
    }

    private func deliver(_ item: UIApplicationShortcutItem) -> Bool {
        guard let route = hubShortcutRoute(item.type, item.userInfo?["route"] as? String) else { return false }
        PendingNav.shared.route = route
        return true
    }
}

/// OAuth wearable connect: code+state handed back to the dossiermd:// scheme,
/// plus the pending connect that survives the browser round-trip. A callback is taken only while
/// a connect this login began is pending, and only the login that began it finishes it.
/// TWIN: Android ui/AppRoot.kt `PendingOAuth` (`owner`, `begin`, `deliver`, `clear`).
@MainActor final class PendingOAuth: ObservableObject {
    static let shared = PendingOAuth()
    @Published var code: String?
    @Published var state: String?
    var familyId: String?
    var provider: String?
    var memberId: String?
    private(set) var ownerUserId: String?

    /// The callback the provider sends back: `dossiermd://oauth-callback?code=…&state=…`
    /// (the server's `NATIVE_REDIRECT_URI`), else nil. Any other dossiermd:// address is not one.
    nonisolated static func callback(from url: URL) -> (code: String, state: String)? {
        guard url.scheme?.lowercased() == "dossiermd", url.host?.lowercased() == "oauth-callback",
              let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems,
              let code = items.first(where: { $0.name == "code" })?.value, !code.isEmpty,
              let state = items.first(where: { $0.name == "state" })?.value, !state.isEmpty
        else { return nil }
        return (code, state)
    }

    func begin(ownerUserId: String, familyId: String, provider: String, memberId: String) {
        clear()
        self.ownerUserId = ownerUserId
        self.familyId = familyId
        self.provider = provider
        self.memberId = memberId
    }

    /// A callback with no connect pending is dropped, and drops whatever was left.
    func deliver(_ c: String, _ s: String) {
        guard ownerUserId != nil, familyId != nil, provider != nil, memberId != nil else {
            clear()
            return
        }
        code = c
        state = s
    }

    /// Whether the pending result belongs to `userId` (the signed-in login finishing it).
    func belongs(to userId: String) -> Bool { ownerUserId == userId }

    func clearResult() {
        code = nil
        state = nil
    }

    func clear() {
        clearResult()
        familyId = nil
        provider = nil
        memberId = nil
        ownerUserId = nil
    }
}

/// Set by the bottom-bar "＋" quick-add sheet to a key ("food"/"workout"/…);
/// the matching destination screen consumes it via `.consumeQuickAdd` on first
/// appearance to auto-open its add dialog, then clears it. "medication" / "supplement"
/// (quick add's "Medication" and the dose sheet's "Add a new …" links) open
/// SupplementsScreen's add dialog for that kind.
@MainActor final class PendingAdd: ObservableObject {
    static let shared = PendingAdd()
    @Published var target: String?
}

/// The one globally-selected person — picked in the top bar and read by every
/// member-scoped screen. A deep-link `preselectMemberId` still wins; otherwise
/// screens fall back to this, then the signed-in user's own person.
@MainActor final class ActivePerson: ObservableObject {
    static let shared = ActivePerson()
    @Published var memberId: String?
    private(set) var scope: PersonSelectionScope?

    /// Whom the person chose while the login's own person isn't known (`Session.selfUnknown`).
    /// Someone shared from another family only when the saved copy holds nobody else.
    @Published var standInId: String?

    func standIn(_ id: String?) {
        standInId = id
        memberId = id
    }

    func bindScope(_ next: PersonSelectionScope) {
        if scope != next { standIn(nil) }
        scope = next
    }

    func clear() {
        standIn(nil)
        scope = nil
    }
}

/// Whether first-run setup covers the app. It belongs to one account, so it never carries over to the next.
@MainActor final class WelcomeWizard: ObservableObject {
    static let shared = WelcomeWizard()
    @Published private var openFor: String?
    /// The account whose data showed that it was set up before setup recorded it.
    @Published private var inUse: String?

    func markInUse(_ me: Me) { inUse = me.id }
    func isInUse(_ me: Me) -> Bool { inUse == me.id }
    func open(_ me: Me) { openFor = me.id }
    func close() { openFor = nil }
    func isOpen(_ me: Me) -> Bool { openFor == me.id }
}

/// Bumped whenever a person is added/edited/removed so member-derived UI reloads
/// (fold `.version` into `loadTask(id:)` keys).
@MainActor final class MembersRefresh: ObservableObject {
    static let shared = MembersRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}

/// Bumped by membership events/resync; only membership UI observes this signal.
@MainActor final class MembershipsRefresh: ObservableObject {
    static let shared = MembershipsRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}

// Twin: Android ui/AppRoot.kt. All remote refresh effects; person rosters are local-only.
enum RealtimeEffect: Hashable {
    case notifications, supplements, memberships, session, support, documents, inbox, sharing
    case exports, imports, measurements, recordExplanations, hubsLayout, hubsData
}

// Twin: Android ui/AppRoot.kt SharingRefresh.
@MainActor final class SharingRefresh: ObservableObject {
    static let shared = SharingRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}

func realtimeEffects(_ resource: String) -> Set<RealtimeEffect> {
    var effects: Set<RealtimeEffect> = []
    if ["records", "documents", "shares"].contains(resource) { effects.insert(.sharing) }
    if ["record-explanations", "records", "documents", "lab-panels", "supplements"].contains(resource) { effects.insert(.recordExplanations) }
    // DIY hubs: reload layouts now; coalesce tile data over 2000 ms.
    // Keep the resource's own effect too, including measurements and supplements.
    if let kind = hubRefreshFor(resource) { effects.insert(kind == .LAYOUT ? .hubsLayout : .hubsData) }
    switch resource {
    case "notifications": effects.insert(.notifications)
    case "supplements": effects.insert(.supplements)
    case "memberships": effects.insert(.memberships)
    case "profile", "devices": effects.insert(.session) // Android also refreshes its devices list.
    case "support": effects.insert(.support)
    case "documents": effects.insert(.documents)
    case "inbox": effects.insert(.inbox)
    case "exports": effects.insert(.exports)
    case "import-runs": effects.insert(.imports)
    case "measurements": effects.insert(.measurements)
    default: break
    }
    return effects
}

// Twin: Android ui/AppRoot.kt. Apply the mapped effects through injectable signals.
// Profile refreshes the signed-in role and units, timezone and temperature preferences.
func applyRealtimeEffect(
    _ effect: RealtimeEffect,
    notifications: () -> Void,
    supplements: () -> Void,
    memberships: () -> Void,
    reloadSession: () -> Void,
    support: () -> Void,
    documents: () -> Void,
    inbox: () -> Void,
    exports: () -> Void,
    imports: () -> Void,
    measurements: () -> Void,
    recordExplanations: () -> Void,
    sharing: () -> Void,
    hubs: (HubRefreshKind) -> Void
) {
    switch effect {
    case .notifications: notifications()
    case .supplements: supplements()
    case .memberships: memberships()
    case .session: reloadSession()
    case .support: support()
    case .documents: documents()
    case .inbox: inbox()
    case .exports: exports()
    case .imports: imports()
    case .measurements: measurements()
    case .recordExplanations: recordExplanations()
    case .sharing: sharing()
    case .hubsLayout: hubs(.LAYOUT)
    case .hubsData: hubs(.DATA)
    }
}

/// Bumped when a supplement/medication (or its reminder) changes elsewhere —
/// driven by the backend `supplements` realtime event.
@MainActor final class SupplementsRefresh: ObservableObject {
    static let shared = SupplementsRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}

/// Bumped on the SSE `support` event — refreshes open support screens + the badge.
@MainActor final class SupportRefresh: ObservableObject {
    static let shared = SupportRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}

/// Bumped on the SSE `exports` event — refreshes the background-export jobs list.
@MainActor final class ExportsRefresh: ObservableObject {
    static let shared = ExportsRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}

/// Bumped on the SSE `import-runs` event (and after a local commit) so an open import history
/// reloads. Twin: android `ImportsRefresh` in ui/ImportSection.kt.
@MainActor final class ImportsRefresh: ObservableObject {
    static let shared = ImportsRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}

extension View {
    /// Run `onTrigger` once when the quick-add sheet requested this screen's add
    /// form (port of Android `ConsumeQuickAdd`). A trigger that presents its form claims the shell's
    /// Add launch (`FocusHandoffHost.open`); `inline` says the form is part of the page (Cycle's day
    /// editor), so the arrival heading takes focus instead.
    func consumeQuickAdd(_ key: String, inline: Bool = false, onTrigger: @escaping () -> Void) -> some View {
        modifier(ConsumeQuickAddModifier(key: key, inline: inline, onTrigger: onTrigger))
    }
}

private struct ConsumeQuickAddModifier: ViewModifier {
    let key: String
    let inline: Bool
    let onTrigger: () -> Void
    @ObservedObject private var pending = PendingAdd.shared
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute

    func body(content: Content) -> some View {
        content.onChange(of: pending.target, initial: true) { _, target in
            if target == key {
                pending.target = nil
                onTrigger()
                // Unclaimed by the trigger (declined, or inline): the routed launch ends next turn.
                focusHost?.destinationConsumed(route: focusRoute, inline: inline)
            }
        }
    }
}
