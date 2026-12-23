import Foundation

// TWIN: Android OfflineQueue.sendMutex. A capture's first attempt and replay share a lease.
actor CaptureSender {
    private var busy = false
    private var waiting: [CheckedContinuation<Void, Never>] = []
    /// Takes the lease only if nobody has it. TWIN: Android `sendMutex.tryLock`.
    func tryAcquire() -> Bool {
        if busy { return false }
        busy = true
        return true
    }
    func acquire() async {
        if !busy { busy = true; return }
        await withCheckedContinuation { waiting.append($0) }
    }
    func release() {
        if waiting.isEmpty { busy = false } else { waiting.removeFirst().resume() }
    }
}
