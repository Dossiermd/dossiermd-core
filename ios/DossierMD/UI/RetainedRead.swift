import Foundation
import SwiftUI

// Twins: Android ui/Screens.kt RetainedRead/loadRetained ↔ web readPresentation/ReadSection/currentRead.
struct RetainedRead<T> {
    private var revoked = false
    var owner: String?
    var generation = 0
    var result: LoadState<T> = .loading
    var current: LoadState<T> = .loading
    var failure: ReadFailure?
    var loading = false
    var attemptedAt: Int64?
    var succeededAt: Int64?
    // Legacy display adapters receive fixed copy only; typed failure remains the authority.
    var refreshError: String? {
        guard case .loaded = result else { return nil }
        return failure.map(readFailureMessage)
    }

    func visible(for identity: String) -> Self { owner == identity ? self : Self() }
    mutating func begin(at: Int64) { current = .loading; loading = true; attemptedAt = at }
    mutating func accept(_ outcome: ReadOutcome<T>, at: Int64, observation: ReadObservation? = nil) {
        let fixedError = "This information couldn't be loaded. Try again."
        let failed: ReadFailure?
        switch outcome {
        case .cancelled: return
        case .failed(let error):
            if error is CancellationError || (error as? URLError)?.code == .cancelled { return }
            failed = readFailure(error); current = .failed(fixedError)
        case .loaded(let value):
            failed = observation?.failure
            current = failed == nil ? .loaded(value) : .failed(fixedError)
        }
        loading = false
        failure = failed
        attemptedAt = attemptedAt ?? at
        // A failed retry or vault fallback cannot release a denial; only live success can.
        if failed?.kind == .denied || failed?.kind == .removed { revoked = true }
        else if failed == nil { revoked = false }
        if revoked {
            result = .failed(fixedError); succeededAt = nil
        } else if case .loaded(let value) = outcome {
            if failed == nil { result = .loaded(value); succeededAt = at }
            else if case .loaded = result { /* Keep the existing, possibly newer baseline. */ }
            else { result = .loaded(value); succeededAt = observation?.syncedAt }
        } else if case .loading = result {
            result = .failed(fixedError)
        }
    }
}

extension View {
    func retainedLoadTask<T: Sendable, ID: Equatable>(
        identity: String, id: ID, into state: Binding<RetainedRead<T>>,
        now: @escaping () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) },
        _ operation: @escaping @Sendable () async throws -> T
    ) -> some View {
        modifier(RetainedLoadModifier(identity: identity, id: id, state: state, now: now, operation: operation))
    }

    // Compatibility for the existing opt-in callers.
    func retainedLoadTask<T: Sendable, ID: Equatable>(
        identity: String, id: ID, into state: Binding<LoadState<T>>,
        refreshError: Binding<String?>, _ operation: @escaping @Sendable () async throws -> T
    ) -> some View {
        modifier(LegacyRetainedLoadModifier(identity: identity, id: id, display: state,
            refreshError: refreshError, operation: operation))
    }
}

private struct RetainedKey<ID: Equatable>: Equatable {
    let identity: String
    let id: ID
    let recovery: Int
}

private struct RetainedLoadModifier<T: Sendable, ID: Equatable>: ViewModifier {
    let identity: String
    let id: ID
    let state: Binding<RetainedRead<T>>
    let now: () -> Int64
    let operation: @Sendable () async throws -> T
    @ObservedObject private var offline = OfflineState.shared
    @State private var openList = OpenList()

    func body(content: Content) -> some View {
        content.task(id: RetainedKey(identity: identity, id: id, recovery: offline.recoveryVersion)) {
            var next = state.wrappedValue.visible(for: identity)
            next.owner = identity
            next.generation += 1
            let generation = next.generation
            next.begin(at: now())
            let begun = PrivateOmitted.shared.begin(openList)
            state.wrappedValue = next
            let outcome = await boundedRead { try await withReadObservation(operation) }
            guard !Task.isCancelled, state.wrappedValue.owner == identity,
                  state.wrappedValue.generation == generation else { return }
            switch outcome {
            case .cancelled: return
            case .failed(let error): state.wrappedValue.accept(.failed(error), at: now())
            case .loaded(let read):
                state.wrappedValue.accept(.loaded(read.value), at: now(), observation: read.observation)
            }
            // A failed read keeps the earlier rows.
            if state.wrappedValue.refreshError == nil { PrivateOmitted.shared.answered(openList, begun) }
        }
        .onAppear { PrivateOmitted.shared.cover(openList, false) }
        .onDisappear { PrivateOmitted.shared.cover(openList, true) }
    }
}

private struct LegacyRetainedLoadModifier<T: Sendable, ID: Equatable>: ViewModifier {
    let identity: String
    let id: ID
    let display: Binding<LoadState<T>>
    let refreshError: Binding<String?>
    let operation: @Sendable () async throws -> T
    @State private var read = RetainedRead<T>()

    func body(content: Content) -> some View {
        content.retainedLoadTask(identity: identity, id: id, into: $read, operation)
            .onChange(of: read.generation) { _, _ in publish() }
            .onChange(of: read.loading) { _, _ in publish() }
    }
    private func publish() {
        let visible = read.visible(for: identity)
        display.wrappedValue = visible.result
        refreshError.wrappedValue = visible.refreshError
    }
}
