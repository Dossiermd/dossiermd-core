package com.dossiermd.data

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/**
 * A family's keys changed and this phone still holds the old ones. The phone keeps no private key
 * after an unlock, so only the password opens the new copy; signing out instead would delete the
 * entries waiting to be sent. Raised by `AuthInterceptor` from the server's 428
 * `vault_key_epoch_mismatch`, answered by [DossierMDRepository.unlockVaultInPlace]. Memory only.
 *
 * The dialog opens by itself once per change; after "Not now" the banner stays.
 * TWIN: iOS Data/VaultUnlockPrompt.swift. Copy: `ui/KeyChangeCopy.kt`.
 */
object VaultUnlockPrompt {
    /** The family whose new keys this phone needs, or null. */
    var familyId by mutableStateOf<String?>(null)
        private set
    var open by mutableStateOf(false)
        private set
    private val asked = mutableSetOf<String>()

    @Synchronized
    fun raise(family: String) {
        // The owner's phone made the new keys itself and is about to take them up.
        if (FamilyKeyChange.pending?.let { !it.done && it.familyId.equals(family, ignoreCase = true) } == true) return
        if (familyId != null) return
        familyId = family
        if (asked.add(family)) open = true
    }

    fun show() { open = familyId != null }
    fun later() { open = false }

    /** The new keys are open: a later change asks again. */
    @Synchronized
    fun opened() {
        familyId?.let { asked.remove(it) }
        familyId = null
        open = false
    }

    /** The login ended. */
    @Synchronized
    fun clear() {
        asked.clear()
        familyId = null
        open = false
    }
}
