package com.dossiermd.data

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.KeyStore
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Seals each PIN blob under a non-exportable AES key in the Android Keystore, needing no user
 * authentication (the PIN itself is the authentication). A copy of the blobs taken off the
 * phone cannot be opened, so PIN guessing must run on this device. Format: "k1:b64(iv):b64(ct)".
 * See [PinLock].
 */
object KeystorePinWrap : PinBlobWrap {
    private const val KEY_ALIAS = "dm_pin_blob_wrap_v1"
    private const val KEYSTORE = "AndroidKeyStore"
    private const val PREFIX = "k1:"

    private fun key(): SecretKey {
        val store = KeyStore.getInstance(KEYSTORE).apply { load(null) }
        (store.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        val spec = KeyGenParameterSpec.Builder(KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).apply { init(spec) }.generateKey()
    }

    override fun wrap(blob: String): String {
        // The Keystore mints a fresh random IV for every encryption.
        val cipher = Cipher.getInstance("AES/GCM/NoPadding") // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val ct = cipher.doFinal(blob.toByteArray(Charsets.UTF_8))
        return PREFIX + b64(cipher.iv) + ":" + b64(ct)
    }

    override fun unwrap(blob: String): String? = runCatching {
        require(blob.startsWith(PREFIX))
        val p = blob.removePrefix(PREFIX).split(":")
        require(p.size == 2)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding") // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, b64d(p[0]))) // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection
        String(cipher.doFinal(b64d(p[1])), Charsets.UTF_8)
    }.getOrNull()

    private fun b64(b: ByteArray): String = Base64.getEncoder().withoutPadding().encodeToString(b)
    private fun b64d(s: String): ByteArray = Base64.getDecoder().decode(s)
}
