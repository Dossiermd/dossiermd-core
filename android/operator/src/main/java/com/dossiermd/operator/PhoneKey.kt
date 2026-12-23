package com.dossiermd.operator

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyInfo
import android.security.keystore.KeyProperties
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricManager.Authenticators.BIOMETRIC_STRONG
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import androidx.lifecycle.LifecycleDestroyedException
import androidx.lifecycle.withResumed
import com.dossiermd.BuildConfig
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.Signature
import java.security.UnrecoverableKeyException
import java.security.interfaces.ECPublicKey
import java.security.spec.ECGenParameterSpec
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.suspendCancellableCoroutine

/** Something about this phone stops the step; [message] says it to the operator. */
class PhoneException(message: String) : Exception(message)

/** The phone's signing keys, one for each pairing. */
interface PhoneKeys {
    /** A new key. Throws [PhoneException] when this phone can't protect one. */
    fun create(alias: String): ECPublicKey

    /** A signature that the fingerprint must still release, or null when the key is gone for good:
     *  Android drops it when a fingerprint is added. */
    fun signature(alias: String): Signature?

    fun delete(alias: String)
}

/** Shows the fingerprint prompt for one [Signature]. Null when the operator cancelled it. */
fun interface FingerprintPrompt {
    suspend fun release(signature: Signature, title: String, subtitle: String): Signature?
}

/**
 * Keys in the Android Keystore. Each use needs a fingerprint (or a face as strong as one) at that
 * moment. A screen-lock PIN doesn't count, and a newly added fingerprint ends the key.
 */
object KeystorePhoneKeys : PhoneKeys {
    private const val KEYSTORE = "AndroidKeyStore"

    private fun store() = KeyStore.getInstance(KEYSTORE).apply { load(null) }

    override fun create(alias: String): ECPublicKey {
        val public = try {
            generate(alias, strongBox = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P)
        } catch (_: Exception) {
            // No StrongBox chip, or it failed: the phone's ordinary secure hardware.
            delete(alias)
            generate(alias, strongBox = false)
        }
        // An emulator has no secure hardware, so a debug build pairs without it.
        if (!inSecureHardware(alias) && !BuildConfig.DEBUG) {
            delete(alias)
            throw PhoneException("This phone can't keep the key in secure hardware, so it can't be paired.")
        }
        return public
    }

    private fun generate(alias: String, strongBox: Boolean): ECPublicKey {
        val spec = KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            .setDigests(KeyProperties.DIGEST_SHA256)
            .setUserAuthenticationRequired(true)
            .setInvalidatedByBiometricEnrollment(true)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            spec.setUserAuthenticationParameters(0, KeyProperties.AUTH_BIOMETRIC_STRONG)
        } else {
            @Suppress("DEPRECATION")
            spec.setUserAuthenticationValidityDurationSeconds(-1)
        }
        if (strongBox && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) spec.setIsStrongBoxBacked(true)
        return KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, KEYSTORE)
            .apply { initialize(spec.build()) }.generateKeyPair().public as ECPublicKey
    }

    private fun inSecureHardware(alias: String): Boolean {
        val key = store().getKey(alias, null) as PrivateKey
        val info = KeyFactory.getInstance(key.algorithm, KEYSTORE).getKeySpec(key, KeyInfo::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            return info.securityLevel in setOf(
                KeyProperties.SECURITY_LEVEL_TRUSTED_ENVIRONMENT,
                KeyProperties.SECURITY_LEVEL_STRONGBOX,
                KeyProperties.SECURITY_LEVEL_UNKNOWN_SECURE,
            )
        }
        @Suppress("DEPRECATION")
        return info.isInsideSecureHardware
    }

    override fun signature(alias: String): Signature? {
        return try {
            val key = store().getKey(alias, null) as? PrivateKey ?: return null
            Signature.getInstance("SHA256withECDSA").apply { initSign(key) }
        } catch (_: android.security.keystore.KeyPermanentlyInvalidatedException) {
            null
        } catch (e: UnrecoverableKeyException) {
            // Loading an invalidated key throws this without a cause. A Keystore fault has one.
            if (e.cause == null) null else throw e
        }
    }

    override fun delete(alias: String) {
        runCatching { store().deleteEntry(alias) }
    }
}

/** Why this phone can't be paired now, or null when it can. */
fun fingerprintProblem(context: Context): String? =
    when (BiometricManager.from(context).canAuthenticate(BIOMETRIC_STRONG)) {
        BiometricManager.BIOMETRIC_SUCCESS -> null
        BiometricManager.BIOMETRIC_ERROR_NONE_ENROLLED ->
            "Add a fingerprint in your phone's settings first, then pair this phone."
        else -> "This app needs a phone with a fingerprint reader or strong face unlock."
    }

/** The system's fingerprint prompt over [this] activity. It waits until the activity is in front,
 *  because Android drops a prompt asked for behind another app without an answer. */
fun FragmentActivity.fingerprintPrompt() = FingerprintPrompt { signature, title, subtitle ->
    try {
        withResumed { }
    } catch (_: LifecycleDestroyedException) {
        return@FingerprintPrompt null
    }
    suspendCancellableCoroutine { done ->
        val prompt = BiometricPrompt(
            this,
            ContextCompat.getMainExecutor(this),
            object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                    if (done.isActive) done.resume(result.cryptoObject?.signature)
                }

                override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                    if (!done.isActive) return
                    when (errorCode) {
                        BiometricPrompt.ERROR_NEGATIVE_BUTTON,
                        BiometricPrompt.ERROR_USER_CANCELED,
                        BiometricPrompt.ERROR_CANCELED,
                        -> done.resume(null)
                        else -> done.resumeWithException(PhoneException(errString.toString()))
                    }
                }
            },
        )
        done.invokeOnCancellation { runOnUiThread { prompt.cancelAuthentication() } }
        prompt.authenticate(
            BiometricPrompt.PromptInfo.Builder()
                .setTitle(title)
                .setSubtitle(subtitle)
                .setNegativeButtonText("Cancel")
                .setAllowedAuthenticators(BIOMETRIC_STRONG)
                .build(),
            BiometricPrompt.CryptoObject(signature),
        )
    }
}
