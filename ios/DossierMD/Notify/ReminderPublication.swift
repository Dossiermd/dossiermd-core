import Foundation
import UserNotifications

// TWIN: Android notify/ReminderPublication.kt. Ownership is a
// session generation plus adopted scope, never the bearer strings rotated by refresh.
struct ReminderScope: Equatable, Sendable {
    let userId: String
    let familyId: String
}

struct ReminderLease: Equatable, Sendable {
    let identity: TokenStore.ReminderIdentity
    let scope: ReminderScope
    let teardownGeneration: UInt64
    let localPHIGeneration: UInt64
    let requestOwnerStamp: String
    fileprivate let issuer: UUID
}

enum ReminderActionOwner: Sendable {
    case bound(ReminderLease)
    case unbound(identity: TokenStore.ReminderIdentity, teardownGeneration: UInt64)
    case rejected
}

/// Cancellation never abandons an accepted OS add. This barrier is completed only by its
/// publication, after the last callback's cleanup and final shade/shown clear.
final class ReminderRetirement: @unchecked Sendable {
    fileprivate let lock: NSRecursiveLock
    fileprivate var finished = false
    fileprivate var waiting: [CheckedContinuation<Void, Never>] = []

    fileprivate init(lock: NSRecursiveLock) { self.lock = lock }
    var isFinished: Bool { lock.lock(); defer { lock.unlock() }; return finished }

    func finish() async {
        await withCheckedContinuation { continuation in
            lock.lock()
            if finished { lock.unlock(); continuation.resume() }
            else { waiting.append(continuation); lock.unlock() }
        }
    }
}

struct ReminderDelivery: Sendable {
    var add: @Sendable (UNNotificationRequest, @escaping @Sendable (Error?) -> Void) -> Void
    var remove: @Sendable ([String]) -> Void
    var clear: @Sendable () -> Void
    var deliveredRequests: @Sendable (@escaping @Sendable ([UNNotificationRequest]) -> Void) -> Void
    var pendingRequests: @Sendable (@escaping @Sendable ([UNNotificationRequest]) -> Void) -> Void
    /// Optional delivery observer for deterministic contention fixtures; never controls admission.
    var waitingForSameId: (@Sendable (String) -> Void)? = nil

    static let system = ReminderDelivery(
        add: { UNUserNotificationCenter.current().add($0, withCompletionHandler: $1) },
        remove: {
            let center = UNUserNotificationCenter.current()
            center.removeDeliveredNotifications(withIdentifiers: $0)
            center.removePendingNotificationRequests(withIdentifiers: $0)
        },
        clear: { Reminders.clearShade() },
        deliveredRequests: { completion in
            UNUserNotificationCenter.current().getDeliveredNotifications { completion($0.map(\.request)) }
        },
        pendingRequests: { UNUserNotificationCenter.current().getPendingNotificationRequests(completionHandler: $0) }
    )
}

/// All state, including callback settlement, shares TokenStore's recursive mutation lock.
/// No lock is held across an await. Lock order: session/publication -> LocalPHI.
final class ReminderPublication: @unchecked Sendable {
    private weak var tokens: TokenStore?
    private let sessionLock: NSRecursiveLock
    private let delivery: ReminderDelivery
    private let issuer = UUID()
    private var scope: ReminderScope?
    private var ownerStamp: String?
    private var teardownGeneration: UInt64 = 0
    private var additions: [String: Addition] = [:]
    private var retirement: ReminderRetirement?
    private var polls: [String: Task<Void, Never>] = [:]
    private var coldStartEligible = true

    var currentRetirement: ReminderRetirement? {
        sessionLock.lock(); defer { sessionLock.unlock() }
        return retirement
    }

    // Access only under sessionLock, including after removal from additions.
    private final class Addition: @unchecked Sendable {
        let id = UUID()
        var result: Bool?
        var waiting: [CheckedContinuation<Bool, Never>] = []
    }

    init(tokens: TokenStore, sessionLock: NSRecursiveLock, delivery: ReminderDelivery) {
        self.tokens = tokens
        self.sessionLock = sessionLock
        self.delivery = delivery
    }

    func bind(_ scope: ReminderScope, identity: TokenStore.ReminderIdentity) -> Bool {
        sessionLock.lock(); defer { sessionLock.unlock() }
        guard tokens?.reminderAdoptionIdentity() == identity,
              retirement == nil || retirement?.isFinished == true,
              self.scope == nil || self.scope == scope else { return false }
        // A retired add must finish cleaning up before another owner can publish its id.
        guard additions.isEmpty else { return self.scope == scope }
        if self.scope == nil {
            coldStartEligible = false
            retirement = nil
            self.scope = scope
            ownerStamp = UUID().uuidString
        }
        return true
    }

    func capture() -> ReminderLease? {
        sessionLock.lock(); defer { sessionLock.unlock() }
        guard retirement == nil, let identity = tokens?.reminderIdentity(), let scope, let ownerStamp else { return nil }
        return ReminderLease(identity: identity, scope: scope, teardownGeneration: teardownGeneration,
                             localPHIGeneration: LocalPHI.generation, requestOwnerStamp: ownerStamp, issuer: issuer)
    }

    func isCurrent(_ lease: ReminderLease) -> Bool {
        sessionLock.lock(); defer { sessionLock.unlock() }
        return retirement == nil && lease.issuer == issuer && tokens?.reminderIdentity() == lease.identity
            && scope == lease.scope && ownerStamp == lease.requestOwnerStamp
            && teardownGeneration == lease.teardownGeneration && LocalPHI.generation == lease.localPHIGeneration
    }

    /// Generation changes fence old work but retain the scope/stamp for passive lock-setting edits.
    func invalidateIdentity() {
        sessionLock.lock(); defer { sessionLock.unlock() }
        teardownGeneration &+= 1
    }

    /// Token boundaries join an already-started UI retirement, including a finished barrier
    /// retained until adoption. Never introduce a second clear owner after a suspension.
    func retireIdentity() { _ = retire() }

    func retire() -> ReminderRetirement {
        sessionLock.lock()
        if let retirement { sessionLock.unlock(); return retirement }
        coldStartEligible = false
        invalidateIdentity()
        scope = nil
        ownerStamp = nil
        let retirement = ReminderRetirement(lock: sessionLock)
        self.retirement = retirement
        // Task.cancel is thread-safe and never waits on Main. The MainActor runner also
        // discards its coalesced rerun when it observes cancellation.
        polls.values.forEach { $0.cancel() }
        polls.removeAll()
        tokens?.clearShownNotificationIds()
        delivery.clear()
        // With no accepted add, the initial clear is also the final clear (exactly one).
        if additions.isEmpty { retirement.finished = true }
        sessionLock.unlock()
        return retirement
    }

    func registerPoll(_ task: Task<Void, Never>, lease: ReminderLease) {
        sessionLock.lock(); defer { sessionLock.unlock() }
        if isCurrent(lease) { polls[lease.requestOwnerStamp] = task } else { task.cancel() }
    }

    /// A cold locked UI has joined an earlier, already-completed lock. Its next duress or
    /// password exit is a separate lifecycle event. No scope or action eligibility is opened.
    func acknowledgeLockedRestore() {
        sessionLock.lock(); defer { sessionLock.unlock() }
        if tokens?.reminderIdentity() == nil, scope == nil, retirement?.isFinished == true {
            retirement = nil
        }
    }

    func captureActionOwner(familyId: String, ownerStamp: String?) -> ReminderActionOwner {
        sessionLock.lock(); defer { sessionLock.unlock() }
        if let lease = capture() {
            guard familyId == lease.scope.familyId, ownerStamp == lease.requestOwnerStamp else { return .rejected }
            return .bound(lease)
        }
        guard coldStartEligible, retirement == nil, scope == nil,
              let identity = tokens?.reminderIdentity(), identity == tokens?.coldStartReminderIdentity else { return .rejected }
        return .unbound(identity: identity, teardownGeneration: teardownGeneration)
    }

    func isCurrent(_ owner: ReminderActionOwner) -> Bool {
        sessionLock.lock(); defer { sessionLock.unlock() }
        switch owner {
        case .bound(let lease): return isCurrent(lease)
        case .unbound(let identity, let generation):
            return coldStartEligible && retirement == nil && scope == nil && generation == teardownGeneration
                && identity == tokens?.coldStartReminderIdentity && tokens?.reminderIdentity() == identity
        case .rejected: return false
        }
    }

    func deliveredRequests() async -> [UNNotificationRequest] {
        await withCheckedContinuation { continuation in
            delivery.deliveredRequests { continuation.resume(returning: $0) }
        }
    }

    func pendingRequests() async -> [UNNotificationRequest] {
        await withCheckedContinuation { continuation in
            delivery.pendingRequests { continuation.resume(returning: $0) }
        }
    }

    func shownNotificationIds(lease: ReminderLease) -> Set<String>? {
        sessionLock.lock(); defer { sessionLock.unlock() }
        guard isCurrent(lease) else { return nil }
        return tokens?.shownNotificationIds()
    }

    private enum Submission {
        case refused
        case waiting(Addition)
        case submitted(Addition)
    }

    func publish(_ request: UNNotificationRequest, lease: ReminderLease, recordShown: Bool) async -> Bool {
        while !Task.isCancelled {
            switch submit(request, lease: lease, recordShown: recordShown) {
            case .refused: return false
            case .waiting(let earlier):
                _ = await completion(of: earlier)
                // Ownership and dedupe are checked again after the earlier same-id cleanup.
            case .submitted(let addition):
                return await completion(of: addition)
            }
        }
        return false
    }

    private func submit(_ request: UNNotificationRequest, lease: ReminderLease, recordShown: Bool) -> Submission {
        sessionLock.lock(); defer { sessionLock.unlock() }
        guard let tokens, isCurrent(lease) else { return .refused }
        if let stamp = request.content.userInfo["mm_reminder_owner"] as? String,
           stamp != lease.requestOwnerStamp { return .refused }
        if let earlier = additions[request.identifier] {
            delivery.waitingForSameId?(request.identifier)
            return .waiting(earlier)
        }
        if recordShown && tokens.shownNotificationIds().contains(request.identifier) { return .refused }
        let addition = Addition()
        do {
            try LocalPHI.withGeneration(lease.localPHIGeneration) {
                additions[request.identifier] = addition
                // Keep the store alive until acceptance settles, even if the caller cancels.
                delivery.add(request) { [self, tokens] error in
                    settle(addition, request: request, lease: lease, recordShown: recordShown, tokens: tokens, error: error)
                }
            }
        } catch { return .refused }
        return .submitted(addition)
    }

    private func completion(of addition: Addition) async -> Bool {
        await withCheckedContinuation { continuation in
            wait(for: addition, continuation: continuation)
        }
    }

    private func wait(for addition: Addition, continuation: CheckedContinuation<Bool, Never>) {
        sessionLock.lock()
        if let result = addition.result {
            sessionLock.unlock()
            continuation.resume(returning: result)
        } else {
            addition.waiting.append(continuation)
            sessionLock.unlock()
        }
    }

    private func settle(_ addition: Addition, request: UNNotificationRequest, lease: ReminderLease,
                        recordShown: Bool, tokens: TokenStore, error: Error?) {
        sessionLock.lock()
        guard additions[request.identifier]?.id == addition.id else { sessionLock.unlock(); return }
        var accepted = false
        if error == nil, isCurrent(lease) {
            do {
                try LocalPHI.withGeneration(lease.localPHIGeneration) {
                    if recordShown { tokens.addShownNotificationIds([request.identifier]) }
                    accepted = true
                }
            } catch { /* LocalPHI retired after the ownership check. */ }
        }
        if !isCurrent(lease) || (error == nil && !accepted) {
            delivery.remove([request.identifier])
        }
        // Same-id work cannot submit until late cleanup is complete.
        additions.removeValue(forKey: request.identifier)
        addition.result = accepted
        let waiting = addition.waiting
        addition.waiting.removeAll()
        var drained: [CheckedContinuation<Void, Never>] = []
        if additions.isEmpty, let retirement, !retirement.finished {
            // Admission stays closed through both clears. No old callback can clear a
            // newly adopted owner's same-ID request: binding is impossible before here.
            delivery.clear()
            tokens.clearShownNotificationIds()
            retirement.finished = true
            drained = retirement.waiting
            retirement.waiting.removeAll()
        }
        sessionLock.unlock()
        waiting.forEach { $0.resume(returning: accepted) }
        drained.forEach { $0.resume() }
    }
}
