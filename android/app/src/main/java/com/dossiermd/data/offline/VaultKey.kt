package com.dossiermd.data.offline

import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.KeyStore
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey

/**
 * The device-local key the offline vault is sealed under: a
 * non-exportable AES-256 key in the Android Keystore (StrongBox where available, TEE
 * otherwise) — mirroring [com.dossiermd.data.CgmCrypto].
 *
 * Deliberately NOT `setUserAuthenticationRequired`: background workers (vault refresh, queue
 * replay) must seal/open unattended; the UI-level App-Lock/PIN still gates the screens. The
 * ciphertext on disk is useless without this device's secure element — an OS backup or a copied
 * file can never be opened elsewhere, which is also why the vault is excluded from cloud backup.
 */
object VaultKey {
    private const val KEY_ALIAS = "mm-offline-vault"
    private const val KEYSTORE = "AndroidKeyStore"

    private fun keyStore(): KeyStore = KeyStore.getInstance(KEYSTORE).apply { load(null) }


    private fun keySpec(strongBox: Boolean): KeyGenParameterSpec {
        val builder = KeyGenParameterSpec.Builder(
            KEY_ALIAS,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            // Explicit: headless sync/replay must use the key with no live biometric prompt.
            .setUserAuthenticationRequired(false)
        if (strongBox && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            builder.setIsStrongBoxBacked(true)
        }
        return builder.build()
    }

    private fun createKey(): SecretKey =
        try {
            KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).run {
                init(keySpec(strongBox = true)); generateKey()
            }
        } catch (e: Exception) {
            // No secure element (or StrongBox provisioning failed) → retry TEE-backed.
            runCatching { keyStore().deleteEntry(KEY_ALIAS) }
            KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).run {
                init(keySpec(strongBox = false)); generateKey()
            }
        }

    /** The vault key, created on first use and ONLY then ([openOrCreateDeviceKey]): a Keystore
     *  that cannot be read, or an alias whose key does not load, throws and creates nothing.
     *  Generating under an alias REPLACES the key there, which would orphan the vault and the
     *  unsent queue. Synchronized so two first callers cannot both create. */
    @Synchronized
    fun get(): SecretKey = openOrCreateDeviceKey(
        aliasPresent = { keyStore().containsAlias(KEY_ALIAS) },
        read = { keyStore().getKey(KEY_ALIAS, null) as? SecretKey },
        create = ::createKey,
    )

    /** Destroy the key (logout / account close / duress wipe) — every vault blob on disk
     *  becomes permanently unreadable even before the files themselves are deleted. */
    fun delete() {
        runCatching { keyStore().deleteEntry(KEY_ALIAS) }
    }
}

/** The device key is in the Keystore's listing, or the listing could not be read, and the key
 *  could not be had. "Cannot open", never "absent": nothing is created. */
class DeviceKeyUnavailableException(cause: Throwable? = null) :
    java.security.GeneralSecurityException("The device key cannot be opened right now", cause)

/**
 * The ONE rule for a device key that guards stored data: create it only when it provably does not
 * exist. [aliasPresent] throwing, or a present alias whose [read] throws or returns nothing, is
 * [DeviceKeyUnavailableException] and never reaches [create]. An absent alias is not proof on its own:
 * since Android 12 `containsAlias` answers false for ANY Keystore error, while `getKey` returns null
 * only for a key that is not there and throws otherwise, so [read] has to agree. Pure, so it is
 * tested without a Keystore. TWIN: iOS Data/Offline/VaultKey.swift.
 */
internal fun <K : Any> openOrCreateDeviceKey(aliasPresent: () -> Boolean, read: () -> K?, create: () -> K): K {
    val present = try { aliasPresent() } catch (error: Exception) { throw DeviceKeyUnavailableException(error) }
    val key = try { read() } catch (error: Exception) { throw DeviceKeyUnavailableException(error) }
    return key ?: if (present) throw DeviceKeyUnavailableException() else create()
}

/** Whether a Keystore key exists. An alias reported absent is checked with [read], which throws for a
 *  Keystore that did not answer (see [openOrCreateDeviceKey]); the error reaches the caller. */
internal fun deviceKeyPresent(aliasPresent: () -> Boolean, read: () -> Any?): Boolean = aliasPresent() || read() != null
