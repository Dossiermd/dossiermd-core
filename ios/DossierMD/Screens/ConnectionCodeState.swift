import Foundation
import Combine

// TWIN: Android ui/ConnectionCodeState.kt; web ConnectionsPage.tsx in-memory issue owner.
// Screen-local only: never a repository/vault/queue or preferences payload.
@MainActor
final class ConnectionCodeState: ObservableObject {
    private var owner: String?
    private var generation = 0
    @Published private(set) var issued: ConnectionCodeIssued?

    func begin(owner: String) -> Int {
        if self.owner != owner { clear() }
        self.owner = owner
        generation += 1
        return generation
    }
    func isCurrent(owner: String, generation: Int) -> Bool { self.owner == owner && self.generation == generation }
    func publish(owner: String, generation: Int, issued: ConnectionCodeIssued) -> Bool {
        guard isCurrent(owner: owner, generation: generation), let expiry = isoMillis(issued.expires_at),
              expiry > Int64(Date().timeIntervalSince1970 * 1000) else { return false }
        self.issued = issued
        return true
    }
    func expire() { issued = nil }
    /// The display timer of `shown`. A replacement that arrived meanwhile stays.
    func expire(_ shown: ConnectionCodeIssued) { if issued?.code == shown.code { expire() } }
    func clear() { generation += 1; owner = nil; expire() }
}
