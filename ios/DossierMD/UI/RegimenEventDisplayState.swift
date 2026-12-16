import Foundation
import Combine

// TWIN: web useRegimenEventDisplay.ts / Android ui/RegimenEventDisplayState.kt.
// Repository identity participates in the key; no role or selected header person is authority.
// A retired read stays retired across scope round trips; only current denials reach the owner boundary.
// SupplementsRefresh advances refreshRevision (web's supplements invalidation / Android adapter subscription).
struct RegimenDisplayScope: Hashable {
    var repository: ObjectIdentifier
    var userId: String
    var familyId: String
    var selfMemberId: String?
    var generation: Int
    var unlocked: Bool
    var countsOnly: Bool
    var refreshRevision = 0
    var canRead: Bool { unlocked && !countsOnly && !(selfMemberId ?? "").isEmpty }
}

/// Mounted memory only. Call load from .task(id: scope including refreshRevision + retry), clear on disappearance,
/// and pass the CURRENT scope to display/failed so the first render already withholds old data.
/// The owner observes TokenStore.sessionBoundaryChanged on main, scoped to its repo.tokens.
@MainActor final class RegimenEventDisplayState: ObservableObject {
    private var owner: RegimenDisplayScope?
    private var request = 0
    @Published private var rows: [SupplementOut] = []
    @Published private var error = false

    func begin(_ scope: RegimenDisplayScope) -> Int {
        clear()
        owner = scope
        return request
    }
    func clear() { request += 1; owner = nil; rows = []; error = false }
    func settle(_ scope: RegimenDisplayScope, _ attempt: Int, _ result: ReadOutcome<[SupplementOut]>,
                onAuthorizationError: (Error) -> Bool) {
        guard owner == scope, request == attempt, scope.canRead else { return }
        if case .failed(let failure) = result, OfflinePolicy.isSessionRejected(failure) {
            clear()
            _ = onAuthorizationError(failure)
            return
        }
        switch result {
        case .loaded(let values): rows = values.filter { $0.member_id == scope.selfMemberId }; error = false
        case .failed: rows = []; error = true
        case .cancelled: break
        }
    }
    func failed(_ scope: RegimenDisplayScope) -> Bool { owner == scope && scope.canRead && error }
    func display(_ event: EventOut, _ scope: RegimenDisplayScope) -> RegimenEventDisplay {
        let item = owner == scope && scope.canRead
            ? rows.first { $0.id == event.supplement_id && $0.member_id == event.member_id } : nil
        return regimenEventDisplay(event, item, scope.selfMemberId, scope.unlocked, scope.countsOnly)
    }

    /// The caller must route denials to its protected-content authorization boundary.
    func load(_ repo: DossierMDRepository, _ scope: RegimenDisplayScope,
              onAuthorizationError: (Error) -> Bool) async {
        let attempt = begin(scope)
        guard scope.canRead, scope.repository == ObjectIdentifier(repo),
              repo.tokens.displayGeneration() == scope.generation else { return }
        // Known offline, no request is started; titles stay neutral. TWIN: Android rememberRegimenEventDisplay.
        let knownOffline = await MainActor.run { OfflineState.shared.shortCircuit }
        let result: ReadOutcome<[SupplementOut]> = knownOffline
            ? .failed(URLError(.notConnectedToInternet))
            : await boundedRead { [repo] in
                try await repo.rawApi.supplements(scope.familyId, memberId: scope.selfMemberId, includeInactive: true)
            }
        guard !Task.isCancelled, repo.tokens.displayGeneration() == scope.generation,
              SupplementsRefresh.shared.version == scope.refreshRevision else { return }
        settle(scope, attempt, result, onAuthorizationError: onAuthorizationError)
    }
}
