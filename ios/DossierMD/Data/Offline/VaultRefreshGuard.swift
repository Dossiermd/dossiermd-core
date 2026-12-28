import Foundation

/// TWIN: Android VaultRefreshGuard. Invalidation waits for current disk publication before
/// logout wipes the vault; delayed recovery writes can never recreate the wiped snapshot.
/// [VaultSync.refresh] publishes through two of them, the caller's own `publication` and the
/// sign-in's `epoch`, and they may be the same guard.
final class VaultRefreshGuard: @unchecked Sendable {
    // Re-entrant, like the JVM monitor the Android twin's @Synchronized takes. With a plain NSLock,
    // one guard passed as both `publication` and `epoch` would deadlock on its own nested publish,
    // and every later cancel(), logout's included, would wait behind it forever.
    private let lock = NSRecursiveLock()
    private var valid = true

    var active: Bool {
        lock.lock()
        defer { lock.unlock() }
        return valid
    }

    func cancel() {
        lock.lock()
        valid = false
        lock.unlock()
    }

    func publish(_ write: () throws -> Void) rethrows {
        lock.lock()
        defer { lock.unlock() }
        if valid { try write() }
    }
}
