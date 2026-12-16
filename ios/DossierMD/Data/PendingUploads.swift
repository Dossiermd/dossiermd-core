import Foundation

/// The uploader's in-memory local copy of a file still being virus-checked, so they can open what
/// they just uploaded. Never persisted; cleared on sign-out (`MainViewModel` `onSessionEnding`).
/// Twin: web lib/pendingUploads.ts ↔ android data/PendingUploads.kt — caps identical:
/// 25 MB per file, 100 MB in total, oldest evicted first.
let PENDING_UPLOAD_MAX_BYTES = 25 * 1024 * 1024
let PENDING_UPLOADS_TOTAL_BYTES = 100 * 1024 * 1024

final class PendingUploads: @unchecked Sendable {
    static let shared = PendingUploads()

    private struct Entry {
        let bytes: Data
        let contentType: String
    }

    private let lock = NSLock()
    private var entries: [String: Entry] = [:]
    private var order: [String] = []  // oldest first

    /// False when the file exceeds the per-file cap (nothing is stored).
    @discardableResult
    func put(_ id: String, bytes: Data, contentType: String) -> Bool {
        if bytes.count > PENDING_UPLOAD_MAX_BYTES { return false }
        lock.lock(); defer { lock.unlock() }
        remove(id)
        var total = bytes.count + entries.values.reduce(0) { $0 + $1.bytes.count }
        while total > PENDING_UPLOADS_TOTAL_BYTES, let oldest = order.first {
            total -= entries[oldest]?.bytes.count ?? 0
            remove(oldest)
        }
        entries[id] = Entry(bytes: bytes, contentType: contentType)
        order.append(id)
        return true
    }

    func get(_ id: String) -> (bytes: Data, contentType: String)? {
        lock.lock(); defer { lock.unlock() }
        guard let e = entries[id] else { return nil }
        return (e.bytes, e.contentType)
    }

    func evict(_ id: String) {
        lock.lock(); defer { lock.unlock() }
        remove(id)
    }

    func clear() {
        lock.lock(); defer { lock.unlock() }
        entries.removeAll()
        order.removeAll()
    }

    // Caller holds the lock.
    private func remove(_ id: String) {
        entries[id] = nil
        order.removeAll { $0 == id }
    }
}
