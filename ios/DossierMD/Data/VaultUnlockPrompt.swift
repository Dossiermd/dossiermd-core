import Combine
import Foundation

/// Why this phone has no usable key for a family: an owner still has to share it with this login, or
/// the copy sealed to this login does not open.
enum FamilyKeyBlock: Equatable, Sendable { case waiting, unreadable }

/// A family's keys changed and this phone still holds the old ones. The phone keeps no private key
/// after an unlock, so only the password opens the new copy; signing out instead would delete the
/// entries waiting to be sent. Raised by `ApiService` from the server's 428
/// `vault_key_epoch_mismatch`, answered by `DossierMDRepository.unlockVaultInPlace` and settled by
/// whatever stores the new keys (`VaultCustody.storeBundles`). Memory only.
///
/// The sheet opens by itself once per change; after "Not now" the banner stays. A family whose key
/// no password can open (`blockOf`) raises neither: its pages say so instead (`UI/FamilyKeyGate.swift`),
/// and only the person asking to try again opens the sheet for it. Called from any thread.
/// TWIN: Android data/VaultUnlockPrompt.kt. Copy: `UI/KeyChangeCopy.swift`.
final class VaultUnlockPrompt: ObservableObject, @unchecked Sendable {
    static let shared = VaultUnlockPrompt()

    private struct State: Equatable {
        struct Need: Equatable { let family: String; let epoch: Int }
        struct Block: Equatable { let why: FamilyKeyBlock; let epoch: Int }

        /// Each family waiting for its new keys, with the key epoch it needs. The first is asked for.
        var waiting: [Need] = []
        var blocked: [String: Block] = [:]
        var opened = false

        func needed(_ family: String) -> Int? { waiting.first { $0.family == family }?.epoch }
        func knows(_ family: String, _ epoch: Int) -> Bool {
            max(needed(family) ?? 0, blocked[family]?.epoch ?? 0) >= epoch
        }
        mutating func drop(_ gone: (String) -> Bool) {
            waiting.removeAll { gone($0.family) }
            if waiting.isEmpty { opened = false }
        }
    }

    private let lock = NSLock()
    private var state = State()

    /// A family whose new keys this phone needs, or nil. One password opens every family's.
    var familyId: String? { lock.withLock { state.waiting.first?.family } }
    var open: Bool { lock.withLock { state.opened } }

    /// Why `family`'s records can't be opened here, or nil.
    func blockOf(_ family: String) -> FamilyKeyBlock? { lock.withLock { state.blocked[family.lowercased()]?.why } }

    /// The need for `family`'s keys of `epoch` is on screen already: asking the server again adds nothing.
    func knows(_ family: String, epoch: Int) -> Bool { lock.withLock { state.knows(family.lowercased(), epoch) } }

    /// The key epoch `family`'s prompt waits for, or nil when nothing is asked for it.
    func needed(_ family: String) -> Int? { lock.withLock { state.needed(family.lowercased()) } }

    /// `asked` = the person wants to try, also a copy that did not open before. `quietly` = the
    /// banner only: after a restart nothing says whether that copy opens.
    func raise(_ family: String, neededEpoch: Int, asked: Bool = false, quietly: Bool = false) {
        // The owner's phone made the new keys itself and is about to take them up.
        if let own = FamilyKeyChange.shared.pending, !own.done, own.familyId.lowercased() == family.lowercased() { return }
        let id = family.lowercased()
        update { state in
            if !asked {
                if state.knows(id, neededEpoch) { return }
                // Newer keys than the ones that didn't open may open.
                state.blocked[id] = nil
            }
            // First, so the sheet answers for the family that was asked about.
            let need = State.Need(family: id, epoch: max(neededEpoch, state.needed(id) ?? 0))
            state.waiting = [need] + state.waiting.filter { $0.family != id }
            if !quietly { state.opened = true }
        }
        // The new keys may have come in since the caller looked.
        if let now = VaultCustody.heldKeyEpoch(family) { held(family, epoch: now) }
    }

    func show() { update { $0.opened = !$0.waiting.isEmpty } }
    func later() {
        update { state in
            state.opened = false
            let blocked = state.blocked
            state.waiting.removeAll { blocked[$0.family] != nil }
        }
    }

    /// What an `auth/vault-keys` answer says about families this login still waits for. A family it
    /// no longer seals a key for is not unreadable any more. TWIN: web `notePendingFamilyKeys`.
    func note(_ vaultKeys: VaultKeysOut) {
        var pending: [String: State.Block] = [:]
        for family in vaultKeys.pending_family_keys ?? [] where family.code == "awaiting_family_key" {
            pending[family.family_id.lowercased()] = State.Block(why: .waiting, epoch: family.key_epoch)
        }
        let sealed = Set((vaultKeys.family_keys ?? []).map { $0.family_id.lowercased() })
        update { state in
            state.blocked = state.blocked.filter { $0.value.why == .unreadable && sealed.contains($0.key) }
                .merging(pending) { $1 }
            state.drop { pending[$0] != nil }
        }
    }

    /// The copy of `family`'s keys of `epoch` that is sealed to this login did not open. The sheet
    /// that just tried it stays, to say so; one that answered for another family does not.
    func unreadable(_ family: String, epoch: Int) {
        let id = family.lowercased()
        update { state in
            state.blocked[id] = State.Block(why: .unreadable, epoch: epoch)
            if !state.opened || state.waiting.first?.family != id { state.drop { $0 == id } }
        }
    }

    /// This phone now holds `family`'s keys of `epoch`, however it got them.
    func held(_ family: String, epoch: Int) {
        let id = family.lowercased()
        update { state in
            if let block = state.blocked[id], block.epoch <= epoch { state.blocked[id] = nil }
            if let needed = state.needed(id), needed <= epoch { state.drop { $0 == id } }
        }
    }

    /// The live list of the login's families: one it left needs no keys any more.
    func keepOnly(_ families: [String]) {
        let current = Set(families.map { $0.lowercased() })
        update { state in
            state.blocked = state.blocked.filter { current.contains($0.key) }
            state.drop { !current.contains($0) }
        }
    }

    /// The login ended.
    func clear() { update { $0 = State() } }

    private func update(_ change: (inout State) -> Void) {
        let changed = lock.withLock {
            let before = state
            change(&state)
            return before != state
        }
        if changed { announceChange(objectWillChange) }
    }
}

/// Tell the views to read a lock-guarded model again. On the main thread, where they are drawn.
func announceChange(_ publisher: ObservableObjectPublisher) {
    if Thread.isMainThread { publisher.send() } else { DispatchQueue.main.async { publisher.send() } }
}
