package com.dossiermd.data

import java.security.SecureRandom
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

/**
 * Digits a NEW app-lock PIN must have.
 *
 * PIN verification is pure trial decryption — no server round trip; the only limit is the
 * device's own wrong-PIN wait ([PinAttemptStore]). Each wrong guess costs two PBKDF2 derivations
 * (~0.2–0.6 s), which puts an exhaustive sweep of the 4-digit space at roughly 1–3 hours through
 * the app's own UI on an unrooted phone: a border check, a partner overnight, a repair desk. Six
 * digits multiplies that by 100×. It is the mitigation the reproductive-privacy design already
 * names, and the cheapest half of the fix by a wide margin.
 *
 * **SETUP only.** The unlock screen's own gate stays at [PIN_MIN_UNLOCK_DIGITS], or every PIN set
 * before this change becomes untypable. Prompting existing users to lengthen theirs is a recorded
 * follow-up. Biometric needs none of this — that path is hardware-rate-limited.
 *
 * iOS twin: `PIN_MIN_DIGITS` in `ios/DossierMD/App/MainViewModel.swift`.
 */
const val PIN_MIN_DIGITS = 6

/** What the UNLOCK screen accepts, kept at 4 so an existing PIN still opens the app. */
const val PIN_MIN_UNLOCK_DIGITS = 4

/**
 * PIN app-lock with a **duress PIN** that opens an empty / logged-out decoy state.
 *
 * Unlike [AppLock] (biometric, hardware Keystore), this derives an AES-256-GCM key from a
 * *typed PIN* via PBKDF2-HMAC-SHA256. A typed secret is what makes a duress mode possible at
 * all — a fingerprint can't encode "which" of two secrets was given, and a coercer can hold a
 * finger to a sensor. So PIN-lock mode is deliberately PIN-only (no biometric shortcut).
 *
 * ### Threat model / indistinguishability
 * - **No "duress configured" flag is ever stored.** Two sealed blobs always exist on disk — the
 *   real one and a duress one. When the user sets NO duress PIN, the duress blob is sealed under
 *   a random, unrecoverable PIN ([sealFillerDuress]), so the on-disk artifact set is *identical*
 *   whether or not duress is armed. A forensic examiner can't tell duress is configured.
 * - **Verification is trial decryption only** (the GCM auth tag), never a stored hash of either
 *   PIN — so there is no verifier to compare against. Real PIN → the real payload (the refresh
 *   token); duress PIN → the fixed sentinel; anything else → WRONG. Real is checked first.
 * - **Duress never touches the real secret.** The real refresh token stays sealed and intact when
 *   duress fires, so the real PIN still recovers the account later (relaunch → PIN screen).
 *
 * - **Offline guessing needs this device.** Each blob is sealed again under a non-exportable
 *   Keystore key ([outer], installed at app start as [KeystorePinWrap]), so a copy of the
 *   preferences file cannot be brute-forced off the phone: every guess must go through this
 *   device's Keystore. Through the lock screen, [PinAttemptStore] adds a growing wait. Both
 *   matter for the claim above: someone who could try every PIN against the blobs would learn
 *   the real PIN and whether a duress PIN opens.
 *
 * Pure JVM (PBKDF2 + AES-GCM + java.util.Base64, minSdk 26) — no Android APIs — so the whole
 * security core is exercised on the JVM in `PinLockTest` without a device ([outer] stays
 * [PinBlobWrap.None] there).
 */
object PinLock {
    /** The outer seal over every blob; the app installs [KeystorePinWrap] in `DossierMDApp`. */
    @Volatile var outer: PinBlobWrap = PinBlobWrap.None

    // OWASP-2023 floor for PBKDF2-HMAC-SHA256. It's a one-off cost per unlock (~100-300ms on a
    // phone) that also slows brute force against the on-disk blob.
    private const val ITERATIONS = 210_000
    private const val KEY_BITS = 256
    private const val GCM_TAG_BITS = 128
    private const val SALT_LEN = 16
    private const val IV_LEN = 12
    // Fixed marker sealed under the duress PIN; decrypting it back proves "this is the duress PIN".
    private val DURESS_SENTINEL = "dm.duress.sentinel.v1".toByteArray(Charsets.UTF_8)

    /** Which of the two configured PINs a typed PIN matched (or neither). */
    enum class Result { REAL, DURESS, WRONG }

    private val rng = SecureRandom()

    private fun deriveKey(pin: String, salt: ByteArray): SecretKeySpec {
        val spec = PBEKeySpec(pin.toCharArray(), salt, ITERATIONS, KEY_BITS)
        val bytes = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256").generateSecret(spec).encoded
        return SecretKeySpec(bytes, "AES")
    }

    /** Seal [plaintext] under a key derived from [pin]. Self-contained: "b64(salt):b64(iv):b64(ct)"
     *  (each blob carries its own random salt + IV, so no separate salt storage is needed). */
    fun seal(pin: String, plaintext: ByteArray): String {
        val salt = ByteArray(SALT_LEN).also { rng.nextBytes(it) }
        // IV reuse is impossible here: ENCRYPT_MODE init without an explicit IV makes the
        // provider mint a fresh random IV per call (read back via cipher.iv below), and the
        // fresh random salt derives a fresh key per blob besides.
        val cipher = Cipher.getInstance("AES/GCM/NoPadding") // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection
        cipher.init(Cipher.ENCRYPT_MODE, deriveKey(pin, salt))
        val iv = cipher.iv
        val ct = cipher.doFinal(plaintext)
        return outer.wrap("${b64(salt)}:${b64(iv)}:${b64(ct)}")
    }

    /** Trial-decrypt [blob] with [pin]; null if the PIN is wrong (GCM auth fails) or the blob is
     *  malformed. This is the ONLY verification path — there is no stored PIN hash. */
    fun open(pin: String, blob: String): ByteArray? = runCatching {
        val p = (outer.unwrap(blob) ?: error("outer seal")).split(":")
        require(p.size == 3) { "malformed blob" }
        val salt = b64d(p[0])
        val iv = b64d(p[1])
        require(iv.size == IV_LEN) { "bad iv" }
        val ct = b64d(p[2])
        val cipher = Cipher.getInstance("AES/GCM/NoPadding") // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection
        cipher.init(Cipher.DECRYPT_MODE, deriveKey(pin, salt), GCMParameterSpec(GCM_TAG_BITS, iv)) // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection
        cipher.doFinal(ct)
    }.getOrNull()

    /** Seal the duress sentinel under [pin] (the user's chosen duress PIN). */
    fun sealDuress(pin: String): String = seal(pin, DURESS_SENTINEL)

    /** A filler duress blob for when NO duress PIN is set — sealed under a random 24-byte PIN
     *  nobody can type, so it can never open, yet the on-disk artifact is indistinguishable from a
     *  real duress blob. */
    fun sealFillerDuress(): String =
        sealDuress(b64(ByteArray(24).also { rng.nextBytes(it) }))

    /**
     * Classify a typed [pin] against the real + duress sealed blobs. Returns REAL + the decrypted
     * real payload (the refresh token bytes), DURESS (open the decoy), or WRONG. **Real is checked
     * first** so a PIN that (astronomically improbably) opened both still logs the user in for real.
     */
    fun classify(pin: String, realBlob: String, duressBlob: String): Pair<Result, ByteArray?> {
        open(pin, realBlob)?.let { return Result.REAL to it }
        if (open(pin, duressBlob)?.let { it.contentEquals(DURESS_SENTINEL) } == true) {
            return Result.DURESS to null
        }
        return Result.WRONG to null
    }

    private fun b64(b: ByteArray): String = Base64.getEncoder().withoutPadding().encodeToString(b)
    private fun b64d(s: String): ByteArray = Base64.getDecoder().decode(s)
}

/** A second seal over a PIN blob. [unwrap] returns null when [blob] does not open. */
interface PinBlobWrap {
    fun wrap(blob: String): String
    fun unwrap(blob: String): String?

    object None : PinBlobWrap {
        override fun wrap(blob: String) = blob
        override fun unwrap(blob: String) = blob
    }
}
