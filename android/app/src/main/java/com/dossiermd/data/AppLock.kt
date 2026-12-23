package com.dossiermd.data

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyPermanentlyInvalidatedException
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import java.security.KeyStore
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * Biometric app-lock crypto — fingerprint/face unlock that is genuinely secure, not
 * just a screen over the data.
 *
 * The session's long-lived **refresh token** is encrypted at rest under an AES-256-GCM
 * key that lives in the Android Keystore (hardware-backed / StrongBox where available)
 * and is gated on **`setUserAuthenticationRequired(true)`** — so the ciphertext can only
 * be decrypted after a successful, *cryptographically bound* BiometricPrompt
 * (`CryptoObject`). No plaintext token is ever written to disk while the lock is on, and
 * the key is invalidated if the device's biometrics are re-enrolled
 * (`setInvalidatedByBiometricEnrollment`), forcing a fresh password sign-in.
 *
 * This mirrors the server's own envelope model (a wrapping key gates a data secret),
 * just on-device. See [TokenStore] for how the in-memory plaintext is held for the live
 * process (so OkHttp and the reminder worker keep working) and wiped on lock.
 */
object AppLock {
    private const val KEY_ALIAS = "mm_app_lock_v1"
    private const val KEYSTORE = "AndroidKeyStore"
    private const val TRANSFORMATION =
        "${KeyProperties.KEY_ALGORITHM_AES}/${KeyProperties.BLOCK_MODE_GCM}/${KeyProperties.ENCRYPTION_PADDING_NONE}"
    private const val GCM_TAG_BITS = 128

    /** Whether this device can do a strong (Class 3) biometric — the only kind that can
     *  back a Keystore CryptoObject. Class 2 (weak) face unlock can't, so we treat it as
     *  unavailable for the lock. */
    enum class Capability { AVAILABLE, NONE_ENROLLED, NO_HARDWARE }

    fun capability(context: Context): Capability =
        when (BiometricManager.from(context).canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_STRONG)) {
            BiometricManager.BIOMETRIC_SUCCESS -> Capability.AVAILABLE
            BiometricManager.BIOMETRIC_ERROR_NONE_ENROLLED -> Capability.NONE_ENROLLED
            else -> Capability.NO_HARDWARE
        }

    fun isAvailable(context: Context) = capability(context) == Capability.AVAILABLE

    // --- Keystore key lifecycle ---

    private fun keyStore(): KeyStore = KeyStore.getInstance(KEYSTORE).apply { load(null) }

    private fun existingKey(): SecretKey? =
        runCatching { (keyStore().getKey(KEY_ALIAS, null) as? SecretKey) }.getOrNull()

    /** Throws when the Keystore cannot say, so the lock counts as armed ([TokenStore.lockArmed]). */
    internal fun keyExistsChecked(): Boolean = com.dossiermd.data.offline.deviceKeyPresent(
        aliasPresent = { keyStore().containsAlias(KEY_ALIAS) },
        read = { keyStore().getKey(KEY_ALIAS, null) },
    )

    fun keyExists(): Boolean = runCatching { keyStore().containsAlias(KEY_ALIAS) }.getOrDefault(false)

    private fun keySpec(strongBox: Boolean): KeyGenParameterSpec {
        val builder = KeyGenParameterSpec.Builder(
            KEY_ALIAS,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .setUserAuthenticationRequired(true)
            // Re-enrolling a fingerprint/face invalidates the key — the encrypted token
            // becomes undecryptable and we fall back to a password sign-in. This is the
            // intended security property (a newly added biometric can't silently unlock).
            .setInvalidatedByBiometricEnrollment(true)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            // 0s validity → every cryptographic use needs a fresh auth (CryptoObject).
            builder.setUserAuthenticationParameters(0, KeyProperties.AUTH_BIOMETRIC_STRONG)
        } else {
            @Suppress("DEPRECATION")
            builder.setUserAuthenticationValidityDurationSeconds(-1)
        }
        // Prefer the tamper-resistant StrongBox secure element when the device has one;
        // fall back to TEE-backed software on devices without it (see [createKey]).
        if (strongBox && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            builder.setIsStrongBoxBacked(true)
        }
        return builder.build()
    }

    private fun createKey(): SecretKey {
        return try {
            KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).run {
                init(keySpec(strongBox = true)); generateKey()
            }
        } catch (e: Exception) {
            // StrongBoxUnavailableException (or any StrongBox provisioning failure) → retry
            // without StrongBox so the lock still works on devices that lack a secure element.
            runCatching { keyStore().deleteEntry(KEY_ALIAS) }
            KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE).run {
                init(keySpec(strongBox = false)); generateKey()
            }
        }
    }

    fun deleteKey() {
        runCatching { keyStore().deleteEntry(KEY_ALIAS) }
    }

    /** A cipher ready to ENCRYPT (creates the key if needed). Pass to [authenticate];
     *  the IV is generated by the Keystore and read back from the authed cipher. */
    fun encryptCipher(): Cipher {
        val key = existingKey() ?: createKey()
        return Cipher.getInstance(TRANSFORMATION).apply { init(Cipher.ENCRYPT_MODE, key) }
    }

    /** A cipher ready to DECRYPT the blob with [iv]. Throws
     *  [KeyPermanentlyInvalidatedException] if biometrics changed (caller must re-auth via
     *  password), or [IllegalStateException] if the key is gone. */
    fun decryptCipher(iv: ByteArray): Cipher {
        val key = existingKey() ?: throw IllegalStateException("app-lock key missing")
        return Cipher.getInstance(TRANSFORMATION).apply {
            // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection -- decrypt with the IV the Keystore randomly generated at encrypt time (see encryptCipher); no IV reuse.
            init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(GCM_TAG_BITS, iv))
        }
    }

    fun isKeyInvalidated(e: Throwable): Boolean =
        e is KeyPermanentlyInvalidatedException ||
            e.cause is KeyPermanentlyInvalidatedException

    // --- Blob (IV + ciphertext) encoding for DataStore ---

    /** Encode the authed encrypt-cipher's IV with its ciphertext into one "iv:ct" string.
     *  Base64 NO_WRAP never emits ':', so it's a safe delimiter. */
    fun seal(cipher: Cipher, plaintext: ByteArray): String {
        val iv = cipher.iv ?: throw IllegalStateException("cipher has no IV")
        val ct = cipher.doFinal(plaintext)
        return Base64.encodeToString(iv, Base64.NO_WRAP) + ":" +
            Base64.encodeToString(ct, Base64.NO_WRAP)
    }

    private fun parts(blob: String): Pair<String, String> {
        val p = blob.split(":", limit = 2)
        require(p.size == 2 && p[0].isNotEmpty() && p[1].isNotEmpty()) { "malformed sealed blob" }
        return p[0] to p[1]
    }

    /** The IV the Keystore cipher needs for [blob]: a v1 blob's own, a v2 blob's wrap IV. */
    fun ivOf(blob: String): ByteArray =
        b64(if (isV2(blob)) v2Parts(blob)[0] else parts(blob).first)

    /** Decrypt a v1 blob with an already-authenticated decrypt cipher. */
    fun open(cipher: Cipher, blob: String): ByteArray =
        cipher.doFinal(Base64.decode(parts(blob).second, Base64.NO_WRAP))

    // --- v2: the two-layer envelope ---
    //
    // The Keystore key above wants a fresh BiometricPrompt for EVERY use, so a v1 blob could never
    // be re-sealed silently: it kept the arming day's refresh token, which expires 30 days later
    // and which a password change revokes at once, and the next unlock signed out and wiped the
    // offline vault and the unsent queue. v2 puts a random 32-byte data key K between the two:
    //   "v2:" + b64(wrapIv) + ":" + b64(KeystoreGCM(K)) + ":" + b64(dataIv) + ":" + b64(GCM_K(refresh))
    // An unlock's one prompt unwraps K, TokenStore holds K beside the live tokens while unlocked,
    // and every rotation re-seals under K with a fresh data IV; the Keystore wrap never changes.
    // The Keystore key itself is unchanged, so re-enrolled biometrics still void the blob. A v1
    // blob ("iv:ct", no prefix) migrates after its unlock, at the cost of one more prompt
    // (MainViewModel.migrateBiometricLock). iOS needs no envelope: its Keychain releases the key.

    private const val V2_PREFIX = "v2:"
    private const val DATA_TRANSFORMATION = "AES/GCM/NoPadding"
    private const val DATA_KEY_BYTES = 32
    private const val DATA_IV_BYTES = 12
    private val V2_AAD = "dossiermd:app-lock:v2".toByteArray()
    private val random = SecureRandom()

    fun isV2(blob: String): Boolean = blob.startsWith(V2_PREFIX)

    private fun b64(s: String): ByteArray = Base64.decode(s, Base64.NO_WRAP)
    private fun b64(b: ByteArray): String = Base64.encodeToString(b, Base64.NO_WRAP)

    /** wrapIv, wrapped K, dataIv, ciphertext. Never [parts] on a v2 blob: it splits at the prefix. */
    private fun v2Parts(blob: String): List<String> {
        val p = blob.removePrefix(V2_PREFIX).split(":")
        require(isV2(blob) && p.size == 4 && p.all { it.isNotEmpty() }) { "malformed sealed blob" }
        return p
    }

    private fun dataCipher(mode: Int, dataKey: ByteArray, iv: ByteArray): Cipher =
        Cipher.getInstance(DATA_TRANSFORMATION).apply {
            // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection -- every seal draws a fresh random 12-byte IV (sealV2/resealV2); decrypt reuses the blob's own.
            init(mode, SecretKeySpec(dataKey, "AES"), GCMParameterSpec(GCM_TAG_BITS, iv))
            updateAAD(V2_AAD)
        }

    private fun sealUnder(dataKey: ByteArray, refresh: ByteArray): Pair<ByteArray, ByteArray> {
        val iv = ByteArray(DATA_IV_BYTES).also(random::nextBytes)
        return iv to dataCipher(Cipher.ENCRYPT_MODE, dataKey, iv).doFinal(refresh)
    }

    /** A v2 blob opened: the refresh token, and K for the caller to hand to TokenStore. */
    class OpenedV2(val refresh: ByteArray, val dataKey: ByteArray)

    /** Open a v2 blob with an already-authenticated decrypt cipher (built from [ivOf]). */
    fun openV2(authed: Cipher, blob: String): OpenedV2 {
        val p = v2Parts(blob)
        val dataKey = authed.doFinal(b64(p[1]))
        return try {
            OpenedV2(dataCipher(Cipher.DECRYPT_MODE, dataKey, b64(p[2])).doFinal(b64(p[3])), dataKey)
        } catch (e: Exception) {
            dataKey.fill(0)
            throw e
        }
    }

    /** A v2 blob sealed: the blob, and K for the caller to hand to TokenStore. */
    class SealedV2(val blob: String, val dataKey: ByteArray)

    /** Seal [refresh] under a fresh random K, and wrap K with an authenticated ENCRYPT cipher. */
    fun sealV2(authedEncrypt: Cipher, refresh: ByteArray): SealedV2 {
        val dataKey = ByteArray(DATA_KEY_BYTES).also(random::nextBytes)
        try {
            // Read before doFinal, as [seal] does: the Keystore generates the IV at init.
            val wrapIv = authedEncrypt.iv ?: throw IllegalStateException("cipher has no IV")
            val wrapped = authedEncrypt.doFinal(dataKey)
            val (dataIv, ct) = sealUnder(dataKey, refresh)
            return SealedV2(V2_PREFIX + b64(wrapIv) + ":" + b64(wrapped) + ":" + b64(dataIv) + ":" + b64(ct), dataKey)
        } catch (e: Exception) {
            dataKey.fill(0)
            throw e
        }
    }

    /**
     * Re-seal [refresh] under the held K with no prompt, keeping [current]'s Keystore wrap and
     * drawing a new data IV. Null unless K opens [current], so a key from another arming (or a v1
     * blob, which has no K) can never replace the blob with one the next unlock cannot open.
     */
    // TWIN: iOS AppLock.open(key:). Read a possibly committed journal after an ambiguous write.
    internal fun openV2WithKey(dataKey: ByteArray, current: String): ByteArray? = try {
        val p = v2Parts(current)
        dataCipher(Cipher.DECRYPT_MODE, dataKey, b64(p[2])).doFinal(b64(p[3]))
    } catch (_: Exception) { null }

    fun resealV2(dataKey: ByteArray, current: String, refresh: ByteArray): String? {
        if (!isV2(current)) return null
        return try {
            val p = v2Parts(current)
            dataCipher(Cipher.DECRYPT_MODE, dataKey, b64(p[2])).doFinal(b64(p[3])).fill(0)
            val (dataIv, ct) = sealUnder(dataKey, refresh)
            V2_PREFIX + p[0] + ":" + p[1] + ":" + b64(dataIv) + ":" + b64(ct)
        } catch (_: Exception) {
            null
        }
    }

    // --- BiometricPrompt ---

    /**
     * Show the system fingerprint/face prompt bound to [cipher]. On success the *authed*
     * cipher (now usable for one crypto op) comes back via [onSuccess]. [onError] fires for
     * terminal outcomes (incl. the "Use password" negative button — code
     * [BiometricPrompt.ERROR_NEGATIVE_BUTTON]); [onFailed] for a non-terminal bad read
     * (the prompt stays open for a retry).
     */
    fun authenticate(
        activity: FragmentActivity,
        cipher: Cipher,
        title: String,
        subtitle: String,
        negativeText: String,
        onSuccess: (Cipher) -> Unit,
        onError: (Int, CharSequence) -> Unit,
        onFailed: () -> Unit,
    ) {
        val prompt = BiometricPrompt(
            activity,
            ContextCompat.getMainExecutor(activity),
            object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                    val authed = result.cryptoObject?.cipher
                    if (authed != null) onSuccess(authed) else onError(-1, "No secure cipher")
                }

                override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                    onError(errorCode, errString)
                }

                override fun onAuthenticationFailed() {
                    onFailed()
                }
            },
        )
        val info = BiometricPrompt.PromptInfo.Builder()
            .setTitle(title)
            .setSubtitle(subtitle)
            .setNegativeButtonText(negativeText)
            .setAllowedAuthenticators(BiometricManager.Authenticators.BIOMETRIC_STRONG)
            .setConfirmationRequired(false)
            .build()
        prompt.authenticate(info, BiometricPrompt.CryptoObject(cipher))
    }
}
