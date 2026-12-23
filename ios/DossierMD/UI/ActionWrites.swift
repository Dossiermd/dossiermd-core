import Combine
import SwiftUI

/// The one-tap writes of a screen or card (a confirmed delete, "End now", a pinned metric): each is
/// bounded like a form write, a failure stays on screen with its reason and "Try again", and the
/// list refreshes only once the server has answered. A form keeps its own `CreateSubmit` instead.
/// Twin: Android `FormWriteState.run` around the same actions (ui/FormWriteState.kt).
@MainActor final class ActionWrites: ObservableObject {
    struct Failure: Identifiable {
        let id: String
        let message: String
        /// Nil when the same request could only be refused again.
        let retry: (@MainActor () -> Void)?
    }

    @Published private(set) var failures: [Failure] = []
    @Published private var inFlight: Set<String> = []
    private var generation = 0
    private var person: AnyCancellable?

    init() {
        // Another person is on screen: their page never shows, or retries, the last person's failure.
        person = ActivePerson.shared.$memberId.removeDuplicates().dropFirst().sink { [weak self] _ in
            guard let self else { return }
            generation += 1
            inFlight = []
            failures = []
        }
    }

    func busy(_ id: String) -> Bool { inFlight.contains(id) }

    /// [id] names the action and its target, so a second tap on the same one is ignored while it is
    /// sent, and another row's action is never dropped. With [deleting], DossierMD's own 404 means the
    /// record is already gone, which is what was asked for, unless it says the feature is no longer
    /// open to this person. [onDone] reads again, and runs once DossierMD has answered that the
    /// record changed: also after a refusal that means the row on screen is out of date. It does not
    /// run after no answer: with the connection down that read fails too and would take the rows off
    /// the screen. [onLanded] runs only when the write landed. [canRetry] is false for a failure that
    /// "Try again" could only repeat.
    func run(_ id: String, _ failure: String, deleting: Bool = false,
             deadline: TimeInterval = OfflinePolicy.formWriteDeadline,
             canRetry: @escaping (Error) -> Bool = { _ in true },
             _ write: @escaping @Sendable () async throws -> Void,
             onLanded: @escaping @MainActor () -> Void = {},
             onDone: @escaping @MainActor () -> Void) {
        guard inFlight.insert(id).inserted else { return }
        failures.removeAll { $0.id == id }
        let started = generation
        Task { @MainActor in
            var refused: Error?
            do { try await boundedFormWrite(deadline: deadline, write) } catch { refused = error }
            if started == generation { inFlight.remove(id) }
            if deleting, let error = refused, OfflinePolicy.isApiRejection(error, statusCodes: [404]),
               policyDeniedMessage((error as? ApiError)?.detail) == nil { refused = nil }
            guard let error = refused else { onLanded(); onDone(); return }
            guard started == generation else { return }
            if OfflinePolicy.isApiRejection(error, statusCodes: [403, 404, 409, 410]) { onDone() }
            let retry: @MainActor () -> Void = { [weak self] in
                self?.run(id, failure, deleting: deleting, deadline: deadline, canRetry: canRetry, write, onLanded: onLanded, onDone: onDone)
            }
            failures.append(Failure(id: id, message: formWriteFailureMessage(error, failure),
                                    retry: canRetry(error) ? retry : nil))
        }
    }

    static let FAVORITE = "favorite"

    /// Pins or unpins a metric; the star waits on `busy(FAVORITE)`, then follows the server.
    // TWIN: Android ui/MeasurementsScreen.kt favoriteWrite.
    func setFavorite(_ repo: DossierMDRepository, _ familyId: String, _ body: MetricRangeFavorite, onDone: @escaping @MainActor () -> Void) {
        run(Self.FAVORITE, "Could not update pinned metric. Try again.", {
            _ = try await repo.api.setMetricFavorite(familyId, body)
        }, onDone: onDone)
    }

    func dismiss(_ id: String) { failures.removeAll { $0.id == id } }
}

/// The failures of [writes], inside the card whose action failed.
struct ActionWriteErrors: View {
    @ObservedObject var writes: ActionWrites

    var body: some View {
        ForEach(writes.failures) { failure in
            HStack(alignment: .top, spacing: 12) {
                FormActionMessage(error: failure.message, onRetry: failure.retry, retryLabel: "Try again")
                    .frame(maxWidth: .infinity, alignment: .leading)
                Button("Dismiss") { writes.dismiss(failure.id) }.frame(minHeight: 44)
            }
        }
    }
}

private struct ActionWriteBar: View {
    @ObservedObject var writes: ActionWrites

    var body: some View {
        if !writes.failures.isEmpty {
            VStack(alignment: .leading, spacing: 8) { ActionWriteErrors(writes: writes) }
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
                .background(Color.brandCard)
        }
    }
}

extension View {
    /// The failures of [writes], pinned under a whole screen so a row far down the list still says so.
    func actionWriteErrors(_ writes: ActionWrites) -> some View {
        safeAreaInset(edge: .bottom, spacing: 0) {
            ActionWriteBar(writes: writes)
        }
    }
}
