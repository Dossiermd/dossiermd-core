package com.dossiermd.data

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import java.util.Locale

/** Why this phone has no usable key for a family: an owner still has to share it with this login, or
 *  the copy sealed to this login does not open. */
enum class FamilyKeyBlock { WAITING, UNREADABLE }

/**
 * A family's keys changed and this phone still holds the old ones. The phone keeps no private key
 * after an unlock, so only the password opens the new copy; signing out instead would delete the
 * entries waiting to be sent. Raised by `AuthInterceptor` from the server's 428
 * `vault_key_epoch_mismatch`, answered by [DossierMDRepository.unlockVaultInPlace] and settled by
 * whatever stores the new keys (`VaultCustody.putBundles`). Memory only.
 *
 * The dialog opens by itself once per change; after "Not now" the banner stays. A family whose key
 * no password can open ([blockOf]) raises neither: its pages say so instead (`ui/FamilyKeyGate.kt`),
 * and only the person asking to try again opens the dialog for it.
 * TWIN: iOS Data/VaultUnlockPrompt.swift. Copy: `ui/KeyChangeCopy.kt`.
 */
object VaultUnlockPrompt {
    /** Each family waiting for its new keys, with the key epoch it needs. */
    private var waiting by mutableStateOf<Map<String, Int>>(emptyMap())
    private var blocked by mutableStateOf<Map<String, Pair<FamilyKeyBlock, Int>>>(emptyMap())
    var open by mutableStateOf(false)
        private set

    /** A family whose new keys this phone needs, or null. One password opens every family's. */
    val familyId: String? get() = waiting.keys.firstOrNull()

    /** Why [family]'s records can't be opened here, or null. */
    fun blockOf(family: String): FamilyKeyBlock? = blocked[id(family)]?.first

    /** The need for [family]'s keys of [epoch] is on screen already: asking the server again adds nothing. */
    fun knows(family: String, epoch: Int): Boolean =
        maxOf(waiting[id(family)] ?: 0, blocked[id(family)]?.second ?: 0) >= epoch

    /** The key epoch [family]'s prompt waits for, or null when nothing is asked for it. */
    fun needed(family: String): Int? = waiting[id(family)]

    private fun id(family: String) = family.lowercase(Locale.ROOT)

    /** [asked] = the person wants to try, also a copy that did not open before. [quietly] = the
     *  banner only: after a restart nothing says whether that copy opens. */
    @Synchronized
    fun raise(family: String, neededEpoch: Int, asked: Boolean = false, quietly: Boolean = false) {
        // The owner's phone made the new keys itself and is about to take them up.
        if (FamilyKeyChange.pending?.let { !it.done && id(it.familyId) == id(family) } == true) return
        if (!asked && knows(family, neededEpoch)) return
        // Newer keys than the ones that didn't open may open.
        if (!asked) blocked = blocked - id(family)
        // First, so the dialog answers for the family that was asked about.
        waiting = mapOf(id(family) to maxOf(neededEpoch, waiting[id(family)] ?: 0)) + (waiting - id(family))
        if (!quietly) open = true
        // The new keys may have come in since the caller looked.
        com.dossiermd.security.VaultCustody.heldKeyEpoch(family)?.let { held(family, it) }
    }

    fun show() { open = familyId != null }

    @Synchronized
    fun later() {
        open = false
        waiting = waiting - blocked.keys
    }

    /** What an `auth/vault-keys` answer says about families this login still waits for. A family it
     *  no longer seals a key for is not unreadable any more. TWIN: web `notePendingFamilyKeys`. */
    @Synchronized
    fun note(vaultKeys: VaultKeysOut) {
        val pending = vaultKeys.pending_family_keys.orEmpty().filter { it.code == "awaiting_family_key" }
            .associate { id(it.family_id) to (FamilyKeyBlock.WAITING to it.key_epoch) }
        val sealed = vaultKeys.family_keys.orEmpty().map { id(it.family_id) }.toSet()
        blocked = blocked.filter { (family, block) -> block.first == FamilyKeyBlock.UNREADABLE && family in sealed } + pending
        drop { it in pending }
    }

    /** The copy of [family]'s keys of [epoch] that is sealed to this login did not open. The
     *  dialog that just tried it stays, to say so; one that answered for another family does not. */
    @Synchronized
    fun unreadable(family: String, epoch: Int) {
        blocked = blocked + (id(family) to (FamilyKeyBlock.UNREADABLE to epoch))
        if (!open || familyId != id(family)) drop { it == id(family) }
    }

    /** This phone now holds [family]'s keys of [epoch], however it got them. */
    @Synchronized
    fun held(family: String, epoch: Int) {
        if ((blocked[id(family)]?.second ?: Int.MAX_VALUE) <= epoch) blocked = blocked - id(family)
        if ((waiting[id(family)] ?: return) <= epoch) drop { it == id(family) }
    }

    /** The live list of the login's families: one it left needs no keys any more. */
    @Synchronized
    fun keepOnly(families: Collection<String>) {
        val current = families.map(::id).toSet()
        blocked = blocked.filterKeys { it in current }
        drop { it !in current }
    }

    private fun drop(gone: (String) -> Boolean) {
        waiting = waiting.filterKeys { !gone(it) }
        if (waiting.isEmpty()) open = false
    }

    /** The login ended. */
    @Synchronized
    fun clear() {
        blocked = emptyMap()
        drop { true }
    }
}
