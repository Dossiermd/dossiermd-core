import SwiftUI

// Port of the Android `load(key) { … }` helper (ui/Screens.kt): screens hold a
// LoadState and re-fetch whenever the key changes. `nil`-style loading is the
// `.loading` case; `Result` maps to `.loaded`/`.failed`.

enum LoadState<T> {
    case loading
    case loaded(T)
    case failed(String)

    var value: T? { if case .loaded(let v) = self { return v }; return nil }
    var error: String? { if case .failed(let e) = self { return e }; return nil }
    var isLoading: Bool { if case .loading = self { return true }; return false }
}

// TWIN: Android ui/design/ReadFact.kt `map` / `zipKnown`: derive only from a read that landed.
extension LoadState {
    func map<U>(_ transform: (T) -> U) -> LoadState<U> {
        switch self {
        case .loading: return .loading
        case .failed(let message): return .failed(message)
        case .loaded(let value): return .loaded(transform(value))
        }
    }
}

/// Both reads, or no answer. A failure outranks a pending read: the pair can no longer be known.
func zipKnown<A, B>(_ a: LoadState<A>, _ b: LoadState<B>) -> LoadState<(A, B)> {
    if let error = a.error ?? b.error { return .failed(error) }
    guard let first = a.value, let second = b.value else { return .loading }
    return .loaded((first, second))
}

// TWIN: Android key(familyId, memberId) { load(...) }. A changed owner is unknown until
// that owner's read starts; never seed a capture projection from the previous owner's value.
func scopedRead<T>(_ state: LoadState<T>, readScope: String?, owner: String) -> LoadState<T> {
    readScope == owner ? state : .loading
}

extension LoadState {
    /// What a screen read that never answered settles as.
    static var timedOutMessage: String { readFailureMessage(ReadFailure(kind: .connection)) }

    /// ONE screen read, bounded by `deadline` and settled into a state — the twin of Android
    /// `boundedRead` (ui/Screens.kt). nil when the operation or caller was cancelled: an unreadable gate or leaving the screen is not
    /// a failure to report, so the view keeps whatever it had.
    ///
    /// Nothing else bounds the read. URLSession's 10 s request timeout is an inactivity timer, so a
    /// network that associates but never routes (or trickles bytes) held the screen on its skeleton
    /// with no error and no retry. A vaulted read settles well inside this bound, because
    /// `OfflineFallbackApi`'s own attempt (`OfflinePolicy.vaultAttemptDeadline`) is shorter; this
    /// outer bound is for everything else, and for work that ignores cancellation, which
    /// `withDeadline` abandons rather than awaits.
    ///
    /// Behind the app lock (`HiddenShell`) a read waits for the unlock, and one the lock refused is
    /// read again then: its failure is not an answer for the screen to come back to.
    static func bounded(
        within deadline: TimeInterval = OfflinePolicy.readDeadline,
        _ operation: @escaping () async throws -> T
    ) async -> LoadState<T>? {
        do {
            try await HiddenShell.awaitShown()
            guard let value = try await OfflinePolicy.withDeadline(deadline, { try await operation() }) else {
                return Task.isCancelled ? nil : .failed(timedOutMessage)
            }
            return Task.isCancelled ? nil : .loaded(value)
        } catch is CancellationError {
            return nil
        } catch where isAppLocked(error) {
            guard await HiddenShell.pauseForLock() else { return nil }
            return await bounded(within: deadline, operation)
        } catch {
            return Task.isCancelled ? nil : .failed(friendlyError(error))
        }
    }
}

extension LoadState {
    // TWIN: Android load's optional inFlight state. A refresh retains display values while
    // write gates can observe the request's activity independently of its last success.
    @MainActor
    static func tracked(_ operation: @escaping () async throws -> T,
                        into publish: (LoadState<T>) -> Void, inFlight: (Bool) -> Void) async {
        inFlight(true)
        defer {
            // A cancelled older task must not clear the replacement read's activity.
            if !Task.isCancelled { inFlight(false) }
        }
        if let settled = await bounded(operation) { publish(settled) }
    }
}

extension View {
    /// `@State var x: LoadState<T> = .loading` + `.loadTask(id: key, into: $x) { … }`.
    /// Re-runs when `id` changes (Kotlin `load(key)` parity); errors surface their
    /// backend detail via `httpDetail` where available.
    func loadTask<T, ID: Equatable>(
        id: ID,
        into state: Binding<LoadState<T>>,
        inFlight: Binding<Bool>? = nil,
        _ operation: @escaping () async throws -> T
    ) -> some View {
        modifier(RecoveryLoadModifier(id: id, state: state, inFlight: inFlight, operation: operation))
    }
}

private struct RecoveryLoadKey<ID: Equatable>: Equatable {
    let id: ID
    let recoveryVersion: Int
}

/// Refresh the mounted read, not the editor subtree. A normal identity/key change keeps
/// the original loading behavior; return-online retains old data until the live read lands.
private struct RecoveryLoadModifier<T, ID: Equatable>: ViewModifier {
    let id: ID
    let state: Binding<LoadState<T>>
    let inFlight: Binding<Bool>?
    let operation: () async throws -> T
    @ObservedObject private var offline = OfflineState.shared
    @State private var previousKey: RecoveryLoadKey<ID>?
    @State private var openList = OpenList()

    func body(content: Content) -> some View {
        let key = RecoveryLoadKey(id: id, recoveryVersion: offline.recoveryVersion)
        content.task(id: key) {
            guard (try? await HiddenShell.awaitShown()) != nil else { return }
            if previousKey?.id != id { state.wrappedValue = .loading }
            previousKey = key
            // nil: the view left (or the key moved on) — keep whatever state we had.
            let begun = PrivateOmitted.shared.begin(openList)
            await LoadState<T>.tracked(operation, into: {
                state.wrappedValue = $0
                PrivateOmitted.shared.answered(openList, begun)
            }, inFlight: { inFlight?.wrappedValue = $0 })
        }
        .onAppear { PrivateOmitted.shared.cover(openList, false) }
        .onDisappear { PrivateOmitted.shared.cover(openList, true) }
    }
}

/// One user-facing error string (Android screens show `e.message` / `httpDetail`).
func friendlyError(_ error: Error) -> String {
    // A read-budget 422 reads in its exact copy wherever it lands (UI/ReadBudgetMessages.swift).
    if let budget = readBudgetMessage(error) { return budget }
    if let api = error as? ApiError, let detail = api.detail { return detail }
    // No answer at all reads as Android's connection line, never URLSession's own sentence.
    if OfflinePolicy.isTransportFailure(error) { return readFailureMessage(readFailure(error)) }
    return (error as NSError).localizedDescription
}

// TWIN: Android foreground read admission / web useFeatureReadGate. The live owner is
// provided by MainViewModel, never by a closure capturing the rendered Session.
private struct CurrentFeatureSessionKey: EnvironmentKey {
    static let defaultValue: () -> Session? = { nil }
}
extension EnvironmentValues {
    var currentFeatureSession: () -> Session? {
        get { self[CurrentFeatureSessionKey.self] }
        set { self[CurrentFeatureSessionKey.self] = newValue }
    }
}
extension Session {
    func permitsRead(_ flags: [String] = []) -> Bool {
        (flags.isEmpty ? flagResolution != .pending : flagResolution == .resolved) && flags.allSatisfy { flag($0) }
    }
    var featureReadKey: String { featureReadKey(featureFlags.keys.sorted()) }
    // Refresh activity and unrelated flag answers are not a new read/editor scope.
    // Twin: Android rememberFeatureReadOwner / web useFeatureReadGate.
    func featureReadKey(_ flags: [String]) -> String {
        let visible = flags.map { "\($0)=\(flag($0))" }.joined(separator: ",")
        let ready = flags.isEmpty ? flagResolution != .pending : flags.allSatisfy { flag($0) }
        return "\(me.id)|\(sessionEpoch)|\(activeFamilyId)|\(ready)|\(visible)|\(me.hidden_features.sorted())|\(featureFlagsLive)|\(role)"
    }
    func permitsCurrentRead(_ flags: [String] = [], currentSession: () -> Session?) -> Bool {
        guard !Task.isCancelled, permitsRead(flags), let current = currentSession() else { return false }
        return current.featureReadKey(flags) == featureReadKey(flags) && current.permitsRead(flags)
    }
    func assertCurrentRead(_ flags: [String] = [], currentSession: () -> Session?) throws {
        guard permitsCurrentRead(flags, currentSession: currentSession) else { throw CancellationError() }
    }
    // Call before transport; after await use assertCurrentRead so an admitted save
    // can publish through a same-scope availability error.
    func assertCurrentWrite(_ flags: [String], currentSession: () -> Session?) throws {
        try assertCurrentRead(flags, currentSession: currentSession)
        guard canEdit, featureFlagsLive, let current = currentSession(), !current.featureFlagsError else { throw CancellationError() }
    }
}
extension View {
    func loadTask<T, ID: Equatable>(id: ID, session: Session, flags: [String] = [],
        currentSession: (() -> Session?)? = nil, into state: Binding<LoadState<T>>,
        inFlight: Binding<Bool>? = nil, _ operation: @escaping @MainActor () async throws -> T) -> some View {
        modifier(FeatureLoadModifier(id: id, session: session, flags: flags,
            suppliedCurrentSession: currentSession, state: state, inFlight: inFlight, operation: operation))
    }
}
private struct FeatureLoadKey<ID: Equatable>: Equatable {
    let id: ID
    let scope: String
    let recovery: Int
}
private struct FeatureLoadModifier<T, ID: Equatable>: ViewModifier {
    let id: ID
    let session: Session?
    let flags: [String]
    let suppliedCurrentSession: (() -> Session?)?
    let state: Binding<LoadState<T>>
    let inFlight: Binding<Bool>?
    let operation: @MainActor () async throws -> T
    @Environment(\.currentFeatureSession) private var acceptedSession
    @ObservedObject private var offline = OfflineState.shared
    @State private var ticket = UUID()
    @State private var previousKey: FeatureLoadKey<ID>?
    @State private var openList = OpenList()
    func body(content: Content) -> some View {
        let current = suppliedCurrentSession ?? acceptedSession
        let key = FeatureLoadKey(id: id, scope: session?.featureReadKey(flags) ?? "unavailable", recovery: offline.recoveryVersion)
        content.task(id: key) {
            guard (try? await HiddenShell.awaitShown()) != nil else { return }
            let request = UUID(); ticket = request
            if previousKey?.scope != key.scope || previousKey?.id != id { state.wrappedValue = .loading }
            previousKey = key
            guard let session, session.permitsCurrentRead(flags, currentSession: current) else {
                state.wrappedValue = .loading; inFlight?.wrappedValue = false
                PrivateOmitted.shared.answered(openList, PrivateOmitted.shared.begin(openList))
                return
            }
            inFlight?.wrappedValue = true
            let begun = PrivateOmitted.shared.begin(openList)
            let settled = await LoadState<T>.bounded {
                try await MainActor.run { try session.assertCurrentRead(flags, currentSession: current) }
                return try await operation()
            }
            guard ticket == request, session.permitsCurrentRead(flags, currentSession: current) else { return }
            inFlight?.wrappedValue = false
            if let settled {
                state.wrappedValue = settled
                PrivateOmitted.shared.answered(openList, begun)
            }
        }
        .onAppear { PrivateOmitted.shared.cover(openList, false) }
        .onDisappear {
            ticket = UUID()
            PrivateOmitted.shared.cover(openList, true)
        }
    }
}

// Editors such as report/hub selectors keep their existing family-only public signature.
// Their foreground read still needs the accepted session; an absent owner does no work.
extension View {
    func loadTask<T, ID: Equatable>(id: ID, familyId: String, flags: [String] = [],
        into state: Binding<LoadState<T>>, _ operation: @escaping @MainActor () async throws -> T) -> some View {
        modifier(FamilyFeatureLoadModifier(id: id, familyId: familyId, flags: flags, state: state, operation: operation))
    }
}
private struct FamilyFeatureLoadModifier<T, ID: Equatable>: ViewModifier {
    let id: ID
    let familyId: String
    let flags: [String]
    let state: Binding<LoadState<T>>
    let operation: @MainActor () async throws -> T
    @Environment(\.currentFeatureSession) private var currentSession
    func body(content: Content) -> some View {
        content.modifier(FeatureLoadModifier(id: id,
            session: currentSession().flatMap { $0.activeFamilyId == familyId ? $0 : nil },
            flags: flags, suppliedCurrentSession: currentSession, state: state, inFlight: nil, operation: operation))
    }
}

private struct RefreshFeatureAvailabilityKey: EnvironmentKey {
    static let defaultValue: () -> Void = {}
}
extension EnvironmentValues {
    var refreshFeatureAvailability: () -> Void {
        get { self[RefreshFeatureAvailabilityKey.self] }
        set { self[RefreshFeatureAvailabilityKey.self] = newValue }
    }
}

// Twin: web FeatureAvailabilityNotice / Android FeatureAvailabilityNotice.
struct FeatureAvailabilityNotice: View {
    let session: Session
    @Environment(\.refreshFeatureAvailability) private var retry
    var body: some View {
        if session.featureFlagsError {
            VStack(alignment: .leading) {
                MutedText("Couldn't check whether this page is available. Try again.")
                Button("Try again", action: retry).buttonStyle(.bordered)
            }
        }
    }
}
