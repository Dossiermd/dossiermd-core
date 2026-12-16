package com.dossiermd.data

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import org.json.JSONObject

/**
 * At-rest encryption for the on-device LibreView credentials.
 *
 * The whole point of the on-device CGM path is that the LibreView password never touches our
 * server. To make "never leaves the device" also mean "not readable off the device", the
 * `{email, password}` blob is sealed under a hardware-backed AES-256-GCM key in the Android
 * Keystore (StrongBox where available, TEE otherwise) — mirroring [AppLock].
 *
 * Unlike [AppLock] (whose key is `setUserAuthenticationRequired(true)`, gated on a live
 * BiometricPrompt), this key is **not** user-auth-gated, because the periodic background sync
 * worker must decrypt the credentials *unattended*. It is still a per-device, non-exportable,
 * hardware-bound key: the ciphertext on disk is useless without this device's secure element.
 */
object CgmCrypto {
    private const val KEY_ALIAS = "mm_cgm_key_v1"
    private const val KEYSTORE = "AndroidKeyStore"
    private const val TRANSFORMATION =
        "${KeyProperties.KEY_ALGORITHM_AES}/${KeyProperties.BLOCK_MODE_GCM}/${KeyProperties.ENCRYPTION_PADDING_NONE}"
    private const val GCM_TAG_BITS = 128

    private fun keyStore(): KeyStore = KeyStore.getInstance(KEYSTORE).apply { load(null) }

    private fun existingKey(): SecretKey? =
        runCatching { keyStore().getKey(KEY_ALIAS, null) as? SecretKey }.getOrNull()

    private fun keySpec(strongBox: Boolean): KeyGenParameterSpec {
        val builder = KeyGenParameterSpec.Builder(
            KEY_ALIAS,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
        // Deliberately NOT setUserAuthenticationRequired: the headless CGM sync worker must
        // decrypt without a live biometric prompt (see class doc).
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
            // No secure element (or StrongBox provisioning failed) → retry TEE-backed software.
            runCatching { keyStore().deleteEntry(KEY_ALIAS) }
            KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).run {
                init(keySpec(strongBox = false)); generateKey()
            }
        }

    fun deleteKey() {
        runCatching { keyStore().deleteEntry(KEY_ALIAS) }
    }

    /** Seal [plaintext] into one "iv:ciphertext" string (Base64 NO_WRAP never emits ':'). */
    fun seal(plaintext: ByteArray): String {
        val key = existingKey() ?: createKey()
        val cipher = Cipher.getInstance(TRANSFORMATION).apply { init(Cipher.ENCRYPT_MODE, key) }
        val iv = cipher.iv
        val ct = cipher.doFinal(plaintext)
        return Base64.encodeToString(iv, Base64.NO_WRAP) + ":" + Base64.encodeToString(ct, Base64.NO_WRAP)
    }

    /** Reverse [seal]; returns null if the key is gone or the blob is malformed. */
    fun open(blob: String): ByteArray? {
        val key = existingKey() ?: return null
        val parts = blob.split(":", limit = 2)
        if (parts.size != 2 || parts[0].isEmpty() || parts[1].isEmpty()) return null
        return runCatching {
            val iv = Base64.decode(parts[0], Base64.NO_WRAP)
            val cipher = Cipher.getInstance(TRANSFORMATION).apply {
                // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection -- decrypt with the IV generated at seal time; no reuse.
                init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(GCM_TAG_BITS, iv))
            }
            cipher.doFinal(Base64.decode(parts[1], Base64.NO_WRAP))
        }.getOrNull()
    }
}

/** The LibreView credentials held on-device (never sent to this server). */
data class CgmCredentials(val email: String, val password: String)

/** Seals/opens [CgmCredentials] as a JSON blob under [CgmCrypto]. The sealed string is what
 *  [TokenStore] persists; only this device's Keystore key can reopen it. */
class CgmCredentialStore(@Suppress("unused") private val context: Context) {
    fun seal(creds: CgmCredentials): String {
        val json = JSONObject().put("email", creds.email).put("password", creds.password)
        return CgmCrypto.seal(json.toString().toByteArray())
    }

    fun open(blob: String): CgmCredentials? {
        val bytes = CgmCrypto.open(blob) ?: return null
        return runCatching {
            val json = JSONObject(String(bytes))
            CgmCredentials(json.getString("email"), json.getString("password"))
        }.getOrNull()
    }

    fun clear() = CgmCrypto.deleteKey()
}
