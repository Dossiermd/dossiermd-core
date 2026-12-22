import SwiftUI

// One visible-screen read owner; twins: web DeveloperPage ↔ Android ApiKeysScreen.
// Expansion starts a new usage read; mutations invalidate the list on all three clients.
@MainActor
final class ApiKeysUsageReads: ObservableObject {
    let identity: String
    @Published private(set) var tokens = RetainedRead<[ApiTokenOut]>()
    @Published private(set) var usage: [String: RetainedRead<ApiUsageOut>] = [:]
    @Published private(set) var expanded: Set<String> = []
    @Published private(set) var rejected = false
    @Published private(set) var acknowledgedRevokes: Set<String> = []
    private let loadTokens: () async throws -> [ApiTokenOut]
    private let loadUsage: (String) async throws -> ApiUsageOut
    private var visible = false
    private var retired = false
    private var generation = 0
    @Published private(set) var pollGeneration = 0
    private var inFlight: Task<Void, Never>?
    private var refreshPollEpoch: Int?
    private var refreshQueued = false

    init(identity: String, loadTokens: @escaping () async throws -> [ApiTokenOut],
         loadUsage: @escaping (String) async throws -> ApiUsageOut) {
        self.identity = identity
        self.loadTokens = loadTokens
        self.loadUsage = loadUsage
    }
    @discardableResult
    func setVisible(_ value: Bool) -> Bool {
        let changed = visible != value
        if changed { pollGeneration += 1 }
        visible = value
        if !value { generation += 1; inFlight?.cancel(); inFlight = nil; refreshQueued = false; refreshPollEpoch = nil }
        return changed
    }
    func setExpanded(_ id: String, open: Bool) {
        let wasPolling = !expanded.isEmpty
        if open {
            if expanded.insert(id).inserted && inFlight != nil { refreshQueued = true }
        } else { expanded.remove(id) }
        if wasPolling != !expanded.isEmpty { pollGeneration += 1 }
    }
    func acknowledgeRevoke(_ id: String) {
        acknowledgedRevokes.insert(id)
        expanded.remove(id)
        if expanded.isEmpty { pollGeneration += 1 }
        usage.removeValue(forKey: id)
    }
    func retire() {
        retired = true
        setVisible(false)
        tokens = RetainedRead()
        usage = [:]
        expanded = []
        acknowledgedRevokes = []
    }
    /// One bounded read as a `ReadOutcome` for `RetainedRead.accept`: a deadline is a
    /// transport failure (unreachable), the caller's cancellation is `.cancelled`.
    private func settled<T>(_ operation: @escaping () async throws -> T) async -> ReadOutcome<T> {
        var thrown: Error?
        let result = await LoadState<T>.bounded {
            do { return try await operation() }
            catch {
                if OfflinePolicy.isSessionRejected(error) {
                    self.retire()
                    self.rejected = true
                    self.tokens.result = .failed("Access to API keys was rejected.")
                }
                thrown = error
                throw error
            }
        }
        switch result {
        case nil: return .cancelled
        case .loaded(let value)?: return .loaded(value)
        default: return .failed(thrown ?? URLError(.timedOut))
        }
    }
    private func nowMs() -> Int64 { Int64(Date().timeIntervalSince1970 * 1000) }
    private func canRefresh(_ epoch: Int) -> Bool {
        !Task.isCancelled && !retired && generation == epoch && visible &&
            (refreshPollEpoch == nil || (refreshPollEpoch == pollGeneration && !expanded.isEmpty))
    }
    func refresh(afterMutation: Bool = false, pollEpoch: Int? = nil) async {
        guard visible, !retired else { return }
        if let inFlight {
            // A manual/focus/mutation refresh still reads the list with Usage closed.
            if pollEpoch == nil { refreshPollEpoch = nil }
            if afterMutation { refreshQueued = true }
            await inFlight.value
            return
        }
        let epoch = generation
        refreshPollEpoch = pollEpoch
        let task = Task { @MainActor in
            defer {
                if generation == epoch { inFlight = nil; refreshQueued = false; refreshPollEpoch = nil }
            }
            guard canRefresh(epoch) else { return }
            repeat {
                refreshQueued = false
                let next = await settled {
                    // The bounded-read worker is queued too; fence at the endpoint.
                    guard self.canRefresh(epoch) else { throw CancellationError() }
                    return try await self.loadTokens()
                }
                guard canRefresh(epoch) else { return }
                tokens.accept(next, at: nowMs())
                if let rows = tokens.result.value {
                    let active = Set(rows.filter { $0.revoked_at == nil && !acknowledgedRevokes.contains($0.id) }.map(\.id))
                    expanded.formIntersection(active)
                    usage = usage.filter { active.contains($0.key) }
                }
                for id in expanded.sorted() {
                    guard expanded.contains(id) else { continue }
                    let next = await settled {
                        guard self.canRefresh(epoch), self.expanded.contains(id) else { throw CancellationError() }
                        return try await self.loadUsage(id)
                    }
                    guard canRefresh(epoch) else { return }
                    if expanded.contains(id) {
                        var retained = usage[id] ?? RetainedRead()
                        retained.accept(next, at: nowMs())
                        usage[id] = retained
                    }
                }
            } while refreshQueued
        }
        inFlight = task
        await task.value
    }
    func poll(sleep: @escaping (UInt64) async throws -> Void) async {
        // TWIN: Android cancels pending frame publication; web retires its interval
        // at the event. Keep the epoch through queued/bounded reads as well as sleep.
        let epoch = pollGeneration
        while epoch == pollGeneration && visible && !retired && !expanded.isEmpty && !Task.isCancelled {
            do { try await sleep(apiUsageRefreshNanoseconds) } catch { return }
            guard epoch == pollGeneration, visible, !retired, !expanded.isEmpty, !Task.isCancelled else { return }
            await refresh(pollEpoch: epoch)
        }
    }
}
