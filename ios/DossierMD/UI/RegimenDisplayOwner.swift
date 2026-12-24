import SwiftUI
import Combine

// TWIN: Android RegimenDisplayOwner / web RegimenEventDisplay provider.
private struct RegimenEventDisplayKey: EnvironmentKey {
    static let defaultValue: (EventOut) -> RegimenEventDisplay = { RegimenEventDisplay(title: $0.title, keptPrivate: false) }
}
private struct RegimenDisplayFeedbackKey: EnvironmentKey {
    static let defaultValue: (failed: Bool, retry: () -> Void) = (false, {})
}
extension EnvironmentValues {
    var regimenDisplay: (EventOut) -> RegimenEventDisplay {
        get { self[RegimenEventDisplayKey.self] }
        set { self[RegimenEventDisplayKey.self] = newValue }
    }
    fileprivate var regimenDisplayFeedback: (failed: Bool, retry: () -> Void) {
        get { self[RegimenDisplayFeedbackKey.self] }
        set { self[RegimenDisplayFeedbackKey.self] = newValue }
    }
}

// TWIN: Android ui/RegimenDisplayOwner.kt RegimenDisplayFeedback. Call with the rows actually
// rendered, after person/date/section filters; an unrelated offline screen needs no warning.
struct RegimenDisplayFeedback: View {
    @Environment(\.regimenDisplayFeedback) private var read
    let hasLinkedRegimen: Bool
    var body: some View {
        if hasLinkedRegimen && read.failed {
            Text("Couldn't load private reminder details.")
            Button("Retry", action: read.retry)
        }
    }
}
private struct RegimenDisplayTask: Hashable {
    let scope: RegimenDisplayScope
    let retry: Int
    let boundary: Int
}

/// The mounted owner handles authorization refusal; transient failure stays neutral with Retry.
@MainActor struct RegimenDisplayOwner<Content: View>: View {
    let repo: DossierMDRepository
    let session: Session
    var unlocked = true
    var countsOnly = false
    @ViewBuilder let content: (@escaping (EventOut) -> RegimenEventDisplay) -> Content
    @StateObject private var read = RegimenEventDisplayState()
    @ObservedObject private var supplementsRefresh = SupplementsRefresh.shared
    @State private var boundary = 0
    @State private var retry = 0
    @State private var denied: RegimenDisplayScope?
    /// By login, so an app lock keeps the page's place.
    private var scope: RegimenDisplayScope {
        RegimenDisplayScope(repository: ObjectIdentifier(repo), userId: session.me.id,
            familyId: session.activeFamilyId, selfMemberId: session.selfMemberId,
            generation: repo.tokens.formEpoch(), unlocked: true, countsOnly: countsOnly)
    }
    /// The private read itself is dropped at the lock and made again after it.
    private var readScope: RegimenDisplayScope {
        var current = scope
        current.generation = repo.tokens.displayGeneration()
        current.unlocked = unlocked
        current.refreshRevision = supplementsRefresh.version
        return current
    }
    var body: some View {
        let owner = scope
        let request = readScope
        let display: (EventOut) -> RegimenEventDisplay = { event in read.display(event, readScope) }
        Group {
            if denied == owner {
                VStack {
                    Text("Access to this record was rejected. Retry before showing protected health data again.")
                    Button("Retry") { denied = nil; read.clear(); retry += 1 }
                }
            } else {
                VStack(spacing: 0) {
                    content(display).environment(\.regimenDisplay, display).id(owner)
                        .environment(\.regimenDisplayFeedback, (read.failed(request), { read.clear(); retry += 1 }))
                }
            }
        }
        // Refresh the read without remounting the agenda or dismissing its open detail.
        .task(id: RegimenDisplayTask(scope: request, retry: retry, boundary: boundary)) {
            await read.load(repo, request, onAuthorizationError: { error in
                let rejected = OfflinePolicy.isSessionRejected(error)
                if rejected { denied = owner }
                return rejected
            })
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens)
            .receive(on: DispatchQueue.main)) { _ in read.clear(); denied = nil; boundary += 1 }
        .onDisappear { read.clear() }
    }
}

/// Existing canonical row chrome, with the same display value for its spoken and visible title.
struct RegimenEventRow: View {
    @Environment(\.regimenDisplay) private var display
    let event: EventOut
    let subtitle: String
    var onClick: (() -> Void)? = nil
    var body: some View {
        let value = display(event)
        RowItem(title: value.title,
            subtitle: [subtitle, value.keptPrivate ? "Kept private" : ""].filter { !$0.isEmpty }.joined(separator: " · "),
            onClick: onClick)
    }
}
