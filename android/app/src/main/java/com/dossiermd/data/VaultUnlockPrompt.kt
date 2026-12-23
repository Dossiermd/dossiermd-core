package com.dossiermd.data

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import java.util.Locale

/**
 * A family's keys changed and this phone still holds the old ones. The phone keeps no private key
 * after an unlock, so only the password opens the new copy; signing out instead would delete the
 * entries waiting to be sent. Raised by `AuthInterceptor` from the server's 428
 * `vault_key_epoch_mismatch`, answered by [DossierMDRepository.unlockVaultInPlace] and settled by
 * whatever stores the new keys (`VaultCustody.putBundles`). Memory only.
 *
 * The dialog opens by itself once per change; after "Not now" the banner stays.
 * TWIN: iOS Data/VaultUnlockPrompt.swift. Copy: `ui/KeyChangeCopy.kt`.
 */
object VaultUnlockPrompt {
    /** Each family waiting for its new keys, with the key epoch it needs. */
    private var waiting by mutableStateOf<Map<String, Int>>(emptyMap())
    var open by mutableStateOf(false)
        private set

    /** A family whose new keys this phone needs, or null. One password opens every family's. */
    val familyId: String? get() = waiting.keys.firstOrNull()

    private fun id(family: String) = family.lowercase(Locale.ROOT)

    @Synchronized
    fun raise(family: String, neededEpoch: Int) {
        // The owner's phone made the new keys itself and is about to take them up.
        if (FamilyKeyChange.pending?.let { !it.done && id(it.familyId) == id(family) } == true) return
        val known = waiting[id(family)]
        if (known != null && known >= neededEpoch) return
        waiting = waiting + (id(family) to neededEpoch)
        open = true
        // The new keys may have come in since the caller looked.
        com.dossiermd.security.VaultCustody.heldKeyEpoch(family)?.let { held(family, it) }
    }

    fun show() { open = familyId != null }
    fun later() { open = false }

    /** This phone now holds [family]'s keys of [epoch], however it got them. */
    @Synchronized
    fun held(family: String, epoch: Int) {
        if ((waiting[id(family)] ?: return) <= epoch) drop { it == id(family) }
    }

    /** The live list of the login's families: one it left needs no keys any more. */
    @Synchronized
    fun keepOnly(families: Collection<String>) {
        val current = families.map(::id).toSet()
        drop { it !in current }
    }

    private fun drop(gone: (String) -> Boolean) {
        waiting = waiting.filterKeys { !gone(it) }
        if (waiting.isEmpty()) open = false
    }

    /** The login ended. */
    @Synchronized
    fun clear() = drop { true }
}
