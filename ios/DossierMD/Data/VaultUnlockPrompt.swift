import Combine
import Foundation

/// A family's keys changed and this phone still holds the old ones. The phone keeps no private key
/// after an unlock, so only the password opens the new copy; signing out instead would delete the
/// entries waiting to be sent. Raised by `ApiService` from the server's 428
/// `vault_key_epoch_mismatch`, answered by `DossierMDRepository.unlockVaultInPlace` and settled by
/// whatever stores the new keys (`VaultCustody.storeBundles`). Memory only.
///
/// The sheet opens by itself once per change; after "Not now" the banner stays. Called from any
/// thread. TWIN: Android data/VaultUnlockPrompt.kt. Copy: `UI/KeyChangeCopy.swift`.
final class VaultUnlockPrompt: ObservableObject, @unchecked Sendable {
    static let shared = VaultUnlockPrompt()

    private let lock = NSLock()
    /// Each family waiting for its new keys, with the key epoch it needs.
    private var waiting: [String: Int] = [:]
    private var opened = false

    /// A family whose new keys this phone needs, or nil. One password opens every family's.
    var familyId: String? { lock.withLock { waiting.keys.min() } }
    var open: Bool { lock.withLock { opened } }

    func raise(_ family: String, neededEpoch: Int) {
        // The owner's phone made the new keys itself and is about to take them up.
        if let own = FamilyKeyChange.shared.pending, !own.done, own.familyId.lowercased() == family.lowercased() { return }
        update {
            if let known = waiting[family.lowercased()], known >= neededEpoch { return }
            waiting[family.lowercased()] = neededEpoch
            opened = true
        }
        // The new keys may have come in since the caller looked.
        if let now = VaultCustody.heldKeyEpoch(family) { held(family, epoch: now) }
    }

    func show() { update { opened = !waiting.isEmpty } }
    func later() { update { opened = false } }

    /// This phone now holds `family`'s keys of `epoch`, however it got them.
    func held(_ family: String, epoch: Int) {
        update {
            guard let needed = waiting[family.lowercased()], needed <= epoch else { return }
            drop { $0 == family.lowercased() }
        }
    }

    /// The live list of the login's families: one it left needs no keys any more.
    func keepOnly(_ families: [String]) {
        let current = Set(families.map { $0.lowercased() })
        update { drop { !current.contains($0) } }
    }

    /// The login ended.
    func clear() { update { drop { _ in true } } }

    private func drop(_ gone: (String) -> Bool) {
        waiting = waiting.filter { !gone($0.key) }
        if waiting.isEmpty { opened = false }
    }

    private func update(_ change: () -> Void) {
        let changed = lock.withLock {
            let before = (waiting, opened)
            change()
            return before != (waiting, opened)
        }
        if changed { announceChange(objectWillChange) }
    }
}

/// Tell the views to read a lock-guarded model again. On the main thread, where they are drawn.
func announceChange(_ publisher: ObservableObjectPublisher) {
    if Thread.isMainThread { publisher.send() } else { DispatchQueue.main.async { publisher.send() } }
}
