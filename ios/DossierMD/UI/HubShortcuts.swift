import SwiftUI
import UIKit

// Twin: android/app/src/main/java/com/dossiermd/ui/HubShortcuts.kt.
// IDs are opaque; never parse them as hub keys.
func toggledFavoriteHubs(_ ids: [String], _ id: String, aliases: [String] = []) -> [String] {
    var seen = Set<String>()
    let pinned = ids.contains(id) || ids.contains { aliases.contains($0) }
    let next = pinned ? ids.filter { $0 != id && !aliases.contains($0) } : ids + [id]
    return Array(next.filter { seen.insert($0).inserted }.prefix(50))
}

// Server hubs replace client diagnosis matching. Legacy record pins remain readable during migration.
func pinnedHubs(_ ids: [String], _ hubs: [HubSummaryOut], aliases: [String: String] = [:]) -> [HubSummaryOut] {
    var seen = Set<String>()
    return ids.compactMap { id in hubs.first { $0.id == (aliases[id] ?? id) || (aliases[id] == nil && $0.record_id == id) } }
        .filter { !$0.hidden && seen.insert($0.id).inserted }
}

/// Launcher labels leave the app: a linked record's privacy must be KNOWN before publishing.
func launcherHubs(_ ids: [String], _ hubs: [HubSummaryOut], _ records: [RecordOut], _ limit: Int, aliases: [String: String] = [:]) -> [HubSummaryOut] {
    Array(pinnedHubs(ids, hubs, aliases: aliases).filter { hub in
        !hub.inherited_private && (hub.record_id == nil || records.first { $0.id == hub.record_id }?.exclude_from_processing == false)
    }.prefix(max(0, min(limit, 4))))
}

struct HubFavoriteSnapshot {
    let hubs: [HubSummaryOut]
    let aliases: [String: String]
    /// Stars whose hub this device can't tell, because it has no private key.
    var needKey: Set<String> = []
    /// Stars whose hub is gone.
    var removed: Set<String> = []
}

/// TWIN: web lib/useHubs.ts and Android ui/HubShortcuts.kt HUB_STAR_NEEDS_KEY.
let HUB_STAR_NEEDS_KEY =
    "This shortcut can't be changed here, because this device doesn't have the key for private entries."

private let HUB_STAR_NOT_LOADED = "Couldn't load this shortcut's hub."

/// The stars that may stand for any hub of this condition: until one is told, its hub is unknown.
func starsOfCondition<Ids: Collection>(_ ids: Ids, _ recordId: String?) -> [String] where Ids.Element == String {
    guard let recordId else { return [] }
    return ids.filter { $0 == recordId || $0.hasPrefix("r:\(recordId):") }
}

/// A5 redirects a customised virtual id to its new UUID. Resolve only unmatched virtual pins;
/// ordinary stale ids stay omitted. Legacy record aliases and redirects share the same toggle.
/// `condition`: the list may leave out this condition's hub, so its own pin is asked for too.
func resolveHubFavorites(_ api: ApiService, _ familyId: String, _ ids: [String], _ hubs: [HubSummaryOut], condition: String? = nil) async throws -> HubFavoriteSnapshot {
    var aliases: [String: String] = [:]
    var needKey: Set<String> = []
    var removed: Set<String> = []
    for id in Set(ids) {
        try Task.checkCancellation()
        if let match = hubs.first(where: { $0.id == id || $0.record_id == id }) {
            // Identity mappings replace an older redirect when a customised hub is reverted.
            aliases[id] = match.id
        } else if id.hasPrefix("r:") || id == condition, isAllowedPendingRoute(hubRoute(id)) {
            do {
                aliases[id] = try await api.hub(familyId, id).id
            } catch let error as ApiError where error.status == 404 {
                // The condition or hub was removed.
                removed.insert(id)
            } catch let error as ApiError where error.status == 428 && errorDetailCode(error) == "vault_private_key_required" {
                // The hub is private and this device has no private key (one that holds it has
                // already sent it): the star stays saved as it is.
                needKey.insert(id)
            }
        }
    }
    return HubFavoriteSnapshot(hubs: hubs, aliases: aliases, needKey: needKey, removed: removed)
}

func readFamilyHubs(_ repo: DossierMDRepository, _ familyId: String) async throws -> [HubSummaryOut] {
    let members = try await repo.api.members(familyId)
    var hubs: [HubSummaryOut] = []
    for member in members where member.linked_unit_name == nil {
        hubs += try await repo.api.memberHubs(familyId, member.id)
    }
    return hubs
}

/// Paged shortcut read, like Android readFamilyRecords; hub screens use the vault-capable repo.api.
@MainActor func readHubShortcutRecords(_ repo: DossierMDRepository, _ familyId: String, admission: (() throws -> Void)? = nil) async throws -> [RecordOut] {
    try Task.checkCancellation()
    try admission?()
    if OfflineState.shared.offline { return try await repo.api.records(familyId) }
    do {
        guard let records = try await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, {
            try await collectAllRecords(pageSize: 500, admission: admission, leftOutAnswers: { PrivateOmitted.shared.answers("records", nil) }, readPage: { limit, offset in
                try await repo.rawApi.records(familyId, limit: limit, offset: offset)
            })
        }) else { throw URLError(.timedOut) }
        try Task.checkCancellation()
        return records
    } catch {
        if Task.isCancelled || error is CancellationError || (error as? URLError)?.code == .cancelled {
            throw CancellationError()
        }
        guard !OfflinePolicy.isSessionRejected(error), OfflinePolicy.isUnreachable(error) else { throw error }
        try admission?()
        return try await repo.api.records(familyId)
    }
}

/// Foreground selectors use the accepted owner at every page; the background launcher retains
/// its independent feature/live-session admission below.
@MainActor func readHubShortcutRecords(_ repo: DossierMDRepository, _ familyId: String,
    currentSession: @escaping () -> Session?) async throws -> [RecordOut] {
    guard let session = currentSession(), session.activeFamilyId == familyId else { throw CancellationError() }
    try session.assertCurrentRead(currentSession: currentSession)
    let records = try await readHubShortcutRecords(repo, familyId, admission: {
        try session.assertCurrentRead(currentSession: currentSession)
    })
    try session.assertCurrentRead(currentSession: currentSession)
    return records
}

/// Whole-list writes share one busy guard and receipt across the header and every list row.
@MainActor final class HubShortcutFavorites: ObservableObject {
    static let shared = HubShortcutFavorites()
    @Published private(set) var ids: [String] = []
    @Published private(set) var busy = false
    @Published private(set) var error: String?
    @Published private var resolvedAliases: [String: String] = [:]
    @Published private var pinsNeedingKey: Set<String> = []
    private var aliasesFamilyId: String?
    private var userId: String?
    private var generation = 0
    private var readRevision = 0
    private var hasReceipt = false
    private var writeSessionEpoch = 0

    @discardableResult func sync(_ session: Session) -> Bool {
        if userId != session.me.id { clear(); userId = session.me.id }
        if aliasesFamilyId != session.activeFamilyId {
            resolvedAliases = [:]
            pinsNeedingKey = []
            aliasesFamilyId = session.activeFamilyId
        }
        // An in-flight recovery may have read /me before our PATCH. Keep its receipt until a
        // read STARTED after the stale publication confirms the current list (Android twin).
        if hasReceipt && session.me.favorite_hubs != ids { return true }
        if busy { return false }
        ids = session.me.favorite_hubs
        return false
    }

    func favorites(_ session: Session) -> [String] {
        userId == session.me.id ? ids : session.me.favorite_hubs
    }

    func aliases(_ session: Session) -> [String: String] {
        userId == session.me.id && aliasesFamilyId == session.activeFamilyId ? resolvedAliases : [:]
    }

    /// Saved stars whose hub this device can't tell without the private key.
    func needKey(_ session: Session) -> Set<String> {
        userId == session.me.id && aliasesFamilyId == session.activeFamilyId ? pinsNeedingKey.intersection(ids) : []
    }

    /// A star needs the key until the server answers for it: a read that didn't ask changes nothing.
    func rememberAliases(_ aliases: [String: String], _ session: Session, epoch: Int,
        needKey: Set<String> = [], removed: Set<String> = []) {
        guard userId == session.me.id, aliasesFamilyId == session.activeFamilyId,
              epoch == HubLauncherShortcuts.sessionEpoch() else { return }
        resolvedAliases = resolvedAliases.filter { !needKey.contains($0.key) }
            .merging(aliases, uniquingKeysWith: { _, new in new })
        pinsNeedingKey = pinsNeedingKey.subtracting(aliases.keys).subtracting(removed).union(needKey)
    }

    func clear() {
        generation += 1; readRevision += 1; hasReceipt = false
        userId = nil; ids = []; busy = false; error = nil
        resolvedAliases = [:]; pinsNeedingKey = []; aliasesFamilyId = nil
    }

    func begin(_ session: Session) -> Int? {
        if userId != session.me.id { sync(session) }
        guard !busy else { return nil }
        generation += 1; busy = true; error = nil
        writeSessionEpoch = HubLauncherShortcuts.sessionEpoch()
        return generation
    }

    func confirm(_ ticket: Int, _ me: Me) -> Bool {
        guard ticket == generation, userId == me.id,
              writeSessionEpoch == HubLauncherShortcuts.sessionEpoch() else { return false }
        ids = me.favorite_hubs; hasReceipt = true; readRevision += 1
        return true
    }

    func finish(_ ticket: Int) { if ticket == generation { busy = false } }

    func refresh(_ repo: DossierMDRepository, _ session: Session) async {
        guard !busy, !OfflineState.shared.offline else { return }
        readRevision += 1
        let ticket = readRevision
        let epoch = HubLauncherShortcuts.sessionEpoch()
        guard let me = try? await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, { try await repo.rawApi.me() }),
              ticket == readRevision, !busy, userId == session.me.id, me.id == userId,
              epoch == HubLauncherShortcuts.sessionEpoch() else { return }
        ids = me.favorite_hubs
    }

    func toggle(_ repo: DossierMDRepository, _ session: Session, _ recordId: String, aliases: [String] = [], onProfileUpdated: () -> Void) async {
        guard !OfflineState.shared.offline, let ticket = begin(session) else { return }
        let next = toggledFavoriteHubs(ids, recordId, aliases: aliases)
        defer { finish(ticket) }
        do {
            let me = try await boundedFormWrite { try await repo.api.updateProfile(ProfileUpdate(favorite_hubs: next)) }
            guard confirm(ticket, me) else { return }
            finish(ticket)
            onProfileUpdated()
            await HubLauncherShortcuts.rebuild(repo, session, ids: me.favorite_hubs)
        } catch {
            if ticket == generation { self.error = formWriteFailureMessage(error, "Could not update shortcuts.") }
        }
    }
}

/// Why the star didn't work, and whether trying the read again can help.
struct ShortcutProblem: Equatable {
    let message: String
    var retry: (() -> Void)? = nil
    static func == (a: ShortcutProblem, b: ShortcutProblem) -> Bool { a.message == b.message }
}

struct FavoriteHubButton: View {
    let repo: DossierMDRepository
    let session: Session
    let recordId: String
    var legacyRecordId: String? = nil
    var memberId: String? = nil
    /// Takes the message out of the button, for a page whose header has no room for a sentence.
    /// TWIN: Android `onProblem`.
    var onProblem: ((ShortcutProblem?) -> Void)? = nil
    @EnvironmentObject private var vm: MainViewModel
    @ObservedObject private var shortcuts = HubShortcutFavorites.shared
    @ObservedObject private var connection = OfflineState.shared
    @State private var aliasRead: LoadState<[String]> = .loading
    @State private var retry = 0
    @State private var told: String?

    private var aliases: [String] {
        shortcuts.aliases(session).filter { $0.value == recordId }.map(\.key)
    }

    private var unresolved: [String] {
        let mappings = shortcuts.aliases(session), needKey = shortcuts.needKey(session)
        return starsOfCondition(shortcuts.favorites(session), legacyRecordId)
            .filter { $0 != recordId && mappings[$0] == nil && !needKey.contains($0) }
    }

    // A star that was asked for and is still unresolved was removed: it holds nothing back.
    private var waiting: Bool { !Set(unresolved).isSubset(of: aliasRead.value ?? []) }
    private var failed: Bool { waiting && aliasRead.error != nil }

    private var problem: ShortcutProblem? {
        if let error = shortcuts.error { return ShortcutProblem(message: error) }
        return failed ? ShortcutProblem(message: HUB_STAR_NOT_LOADED, retry: { retry += 1 }) : nil
    }

    var body: some View {
        let favorite = !Set(shortcuts.favorites(session)).isDisjoint(with: Set([recordId] + aliases))
        // Unstarring removes only the ids known to be this hub, so it never needs the key.
        let needsKey = !favorite && !starsOfCondition(shortcuts.needKey(session), legacyRecordId).isEmpty
        VStack {
            Button {
                if failed {
                    // With `onProblem` the page already says so.
                    if onProblem == nil { told = HUB_STAR_NOT_LOADED } else { retry += 1 }
                    return
                }
                if needsKey {
                    told = HUB_STAR_NEEDS_KEY
                    retry += 1
                    return
                }
                Task { await shortcuts.toggle(repo, session, recordId, aliases: aliases, onProfileUpdated: { vm.reloadSession() }) }
            } label: {
                Image(systemName: favorite ? "star.fill" : "star")
                    .frame(minWidth: 44, minHeight: 44)
            }
            .buttonStyle(.plain)
            .disabled(shortcuts.busy || connection.offline || (waiting && !failed))
            .accessibilityLabel(failed ? "Try again to load shortcuts" : needsKey ? HUB_STAR_NEEDS_KEY : favorite ? "Remove from shortcuts" : "Add to shortcuts")
            // An alert: in a hub's row there is no room beside the title.
            .alert(told ?? "", isPresented: Binding(get: { told != nil }, set: { if !$0 { told = nil } })) {
                if told == HUB_STAR_NOT_LOADED { Button("Try again") { retry += 1 } }
                Button("Close", role: .cancel) {}
            }
            .accessibilityAddTraits(favorite ? .isSelected : [])
            if onProblem == nil, let error = shortcuts.error { MutedText(error) }
        }
        .onChange(of: problem, initial: true) { _, now in onProblem?(now) }
        .loadTask(id: "\(session.me.id)|\(session.activeFamilyId)|\(legacyRecordId ?? "")|\(memberId ?? "")|\(shortcuts.favorites(session))|\(unresolved)|\(retry)|\(connection.offline)|hub-pin-alias", into: $aliasRead) {
            // A tap asks again for the stars that needed the key: it may have arrived since.
            let pins = retry == 0 ? unresolved : unresolved + starsOfCondition(shortcuts.needKey(session), legacyRecordId)
            guard !pins.isEmpty, let memberId else { return [] }
            let epoch = HubLauncherShortcuts.sessionEpoch()
            let list = try await repo.api.memberHubs(session.activeFamilyId, memberId)
            let resolved = try await resolveHubFavorites(repo.api, session.activeFamilyId, pins, list, condition: legacyRecordId)
            try Task.checkCancellation()
            await MainActor.run { shortcuts.rememberAliases(resolved.aliases, session, epoch: epoch, needKey: resolved.needKey, removed: resolved.removed) }
            return pins.filter { !resolved.needKey.contains($0) }
        }
    }
}

/// One publication fence with teardown: a records read finishing after sign-out cannot restore PHI.
enum HubLauncherShortcuts {
    private static let lock = NSLock()
    private static var revision = 0
    private static var teardownRevision = 0

    static func sessionEpoch() -> Int {
        lock.lock(); defer { lock.unlock() }
        return teardownRevision
    }

    private static func nextRevision() -> Int {
        lock.lock(); defer { lock.unlock() }
        revision += 1
        return revision
    }

    private static func isCurrent(_ ticket: Int) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return ticket == revision
    }

    @MainActor @discardableResult private static func publish(_ items: [UIApplicationShortcutItem], _ ticket: Int) -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard ticket == revision else { return false }
        UIApplication.shared.shortcutItems = items
        return true
    }

    static func clear() {
        lock.lock(); teardownRevision += 1; lock.unlock()
        let ticket = nextRevision()
        DispatchQueue.main.async {
            if publish([], ticket) { HubShortcutFavorites.shared.clear() }
        }
    }

    @MainActor static func removeLabels() { publish([], nextRevision()) }

    @MainActor static func rebuild(_ repo: DossierMDRepository, _ session: Session, ids: [String]? = nil) async {
        let ticket = nextRevision()
        publish([], ticket)
        let ids = ids ?? session.me.favorite_hubs
        guard session.flag("condition_hubs"), !ids.isEmpty else { return }
        let epoch = sessionEpoch()
        guard let snapshot = try? await OfflinePolicy.withDeadline(OfflinePolicy.readDeadline, {
            let hubs = try await readFamilyHubs(repo, session.activeFamilyId)
            let resolved = try await resolveHubFavorites(repo.api, session.activeFamilyId, ids, hubs)
            let records = try await readHubShortcutRecords(repo, session.activeFamilyId)
            return (resolved, records)
        }), !Task.isCancelled else { return }
        guard isCurrent(ticket) else { return } // A newer read has said more (Android twin).
        HubShortcutFavorites.shared.rememberAliases(snapshot.0.aliases, session, epoch: epoch, needKey: snapshot.0.needKey, removed: snapshot.0.removed)
        let items = launcherHubs(ids, snapshot.0.hubs, snapshot.1, 4, aliases: snapshot.0.aliases).map { hub in
            UIApplicationShortcutItem(type: "hub", localizedTitle: hub.title,
                localizedSubtitle: nil, icon: UIApplicationShortcutIcon(type: .favorite),
                userInfo: ["route": hubRoute(hub.id) as NSString])
        }
        publish(items, ticket)
    }
}

@MainActor final class HubShortcutsRefresh: ObservableObject {
    static let shared = HubShortcutsRefresh()
    @Published var version = 0
    func bump() { version += 1 }
}

func hubShortcutRoute(_ type: String, _ route: String?) -> String? {
    guard type == "hub", let route,
          !route.contains("?"), isAllowedPendingRoute(route),
          route.hasPrefix("condition/") || route.hasPrefix(HUB_ROUTE_PREFIX) else { return nil }
    return route
}
