package com.dossiermd.data.offline

import java.security.SecureRandom
import javax.crypto.AEADBadTagException
import javax.crypto.Cipher
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Pure crypto for the offline vault: seal/open a byte blob with
 * AES-256-GCM, framed `version (1 byte) || nonce (12 bytes) || ciphertext+tag`.
 *
 * The version byte names the key (the envelope — see [VaultDataKey]):
 * - [VERSION] (2): sealed under the software vault data key. Every blob written now.
 * - [KEYSTORE_VERSION] (1): sealed directly under the Keystore key — blobs written before F1, and
 *   the wrapped VDK itself (`vault.key`). Still read, never written for a blob: a v1 file becomes
 *   v2 the next time it is written, so there is no bulk migration.
 *
 * The GCM AAD binds every blob to `"offline:<userId>:<familyId>:<dataset>"` — the server-side
 * AAD convention applied client-side — so a file copied between accounts, families, or datasets
 * fails decryption by design. Keys are *parameters* (the Keystore key [VaultKey] and the VDK in
 * the app, plain software keys in tests), so the whole framing + AAD path is exercised on the JVM
 * in `OfflineVaultCodecTest` without a device — the [com.dossiermd.data.PinLock] pattern.
 */
object VaultCodec {
    /** Framing version of every blob sealed now: under the vault data key. A future scheme change
     *  bumps this and dual-reads — the crypto-agility rule from app/security/envelope.py. */
    const val VERSION: Byte = 2
    /** Framing version of a blob sealed directly under the Keystore key (pre-F1 blobs, and the
     *  wrapped VDK). */
    const val KEYSTORE_VERSION: Byte = 1
    private const val IV_LEN = 12
    private const val GCM_TAG_BITS = 128
    /** The shortest frame that can be a sealed blob: version + nonce + tag. Anything shorter is
     *  malformed, never a cipher error — some providers throw a non-auth exception for it. */
    internal const val MIN_FRAME_BYTES = 1 + IV_LEN + GCM_TAG_BITS / 8

    // Only used to keep SecureRandom warm on class init; GCM nonces come from the provider (below).
    @Suppress("unused")
    private val rng = SecureRandom()

    /** The context string a blob is bound to. [familyId] is empty for user-scoped blobs
     *  (the write queue), giving AAD `"offline:<userId>::queue"`. */
    fun aad(userId: String, familyId: String, dataset: String): ByteArray =
        "offline:$userId:$familyId:$dataset".toByteArray(Charsets.UTF_8)

    /** Whether [blob] was framed by a newer build than one that knows [known]: not damaged, so never
     *  offered for deletion ([OfflineQueue.discardUnreadable]). */
    internal fun isNewer(blob: ByteArray, known: Byte): Boolean = blob.isNotEmpty() && blob[0] > known

    /** Seal [plaintext] under the vault data key [key], bound to [aad]. Returns `2 || nonce || ct`. */
    fun seal(key: SecretKey, plaintext: ByteArray, aad: ByteArray): ByteArray =
        sealWith(VERSION, key, plaintext, aad)

    internal fun sealWith(version: Byte, key: SecretKey, plaintext: ByteArray, aad: ByteArray): ByteArray {
        // ENCRYPT_MODE init without an explicit IV makes the provider mint a fresh random
        // nonce per call (read back via cipher.iv) — and it's mandatory for an AndroidKeyStore
        // key, which refuses caller-supplied IVs (randomized-encryption enforcement). The
        // software VDK takes the same path, so both versions share one framing.
        val cipher = Cipher.getInstance("AES/GCM/NoPadding") // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection
        cipher.init(Cipher.ENCRYPT_MODE, key)
        cipher.updateAAD(aad)
        val iv = cipher.iv
        check(iv.size == IV_LEN) { "unexpected GCM nonce length ${iv.size}" }
        val ct = cipher.doFinal(plaintext)
        return byteArrayOf(version) + iv + ct
    }

    /** Open a [VERSION] blob sealed under [key]; null when the version byte is anything else, the
     *  AAD doesn't match, or the blob was tampered with (GCM auth failure). Never throws — like
     *  [com.dossiermd.data.PinLock.open], trial decryption is the only verification path. */
    fun open(key: SecretKey, blob: ByteArray, aad: ByteArray): ByteArray? =
        runCatching { openStrict(VERSION, key, blob, aad) }.getOrNull()

    /** The vault's dual-read: a [KEYSTORE_VERSION] blob opens under [keystoreKey], a [VERSION]
     *  blob under [dataKey]. Null ONLY for a malformed frame, an unknown version byte, or a GCM
     *  auth failure ([AEADBadTagException] — an AAD mismatch, a tampered blob, a key that was lost
     *  and regenerated), so a bad blob reads as "no snapshot", never as garbage. Anything else
     *  THROWS: the key fetch failing (the Keystore unavailable) and a non-auth cipher error alike —
     *  on a StrongBox key `cipher.init`/`doFinal` can fail transiently (ProviderException,
     *  InvalidKeyException, IllegalBlockSizeException) when the secure element is out of operation
     *  slots. [OfflineQueue] must tell "cannot open now" from "nothing there": before the final
     *  review this collapsed a cipher error to null, a v1 `queue.bin` loaded as empty for the
     *  process, and the next enqueue sealed `[new]` over the unsent entries. The snapshot read
     *  ([OfflineVault.read]) catches the throw itself and reads it as "no snapshot".
     *
     *  The [KEYSTORE_VERSION] open — key fetch and decrypt — is serialized PROCESS-WIDE on
     *  [legacyLock]. Since F2 the reads no longer queue behind one monitor, so the first launch
     *  after the F1 upgrade (every blob still v1) would put a dozen StrongBox decrypts in flight at
     *  once — exactly what exhausts the secure element's operation slots and produces the transient
     *  errors above. The legacy path keeps its pre-F2 one-at-a-time behaviour; the [VERSION] path
     *  runs in the software provider and stays concurrent. The VDK's own unwrap ([VaultDataKey])
     *  is not under this lock: it is single-flight already, and making it wait out a 21 s legacy
     *  decrypt would stall every v2 read behind it. */
    fun open(
        blob: ByteArray,
        aad: ByteArray,
        keystoreKey: () -> SecretKey,
        dataKey: () -> SecretKey,
    ): ByteArray? {
        // Shorter than nonce + tag cannot be a sealed blob at all: malformed, not a cipher error.
        if (blob.size < MIN_FRAME_BYTES) return null
        return when (blob[0]) {
            KEYSTORE_VERSION -> synchronized(legacyLock) {
                authFailureIsNull { openStrict(KEYSTORE_VERSION, keystoreKey(), blob, aad) }
            }
            VERSION -> {
                val key = dataKey()
                authFailureIsNull { openStrict(VERSION, key, blob, aad) }
            }
            else -> null
        }
    }

    /** See [open]: one lock for every Keystore-key blob decrypt in the process. A leaf — only the
     *  key provider and the cipher run under it. */
    private val legacyLock = Any()

    private inline fun authFailureIsNull(block: () -> ByteArray?): ByteArray? =
        try { block() } catch (_: AEADBadTagException) { null }

    /** Open a [version] blob, THROWING on a cipher failure ([javax.crypto.AEADBadTagException]
     *  for an auth failure) so [VaultDataKey] can tell a wrong key from a Keystore error. Null
     *  only for a malformed frame or a different version. */
    internal fun openStrict(version: Byte, key: SecretKey, blob: ByteArray, aad: ByteArray): ByteArray? {
        if (blob.size <= 1 + IV_LEN || blob[0] != version) return null
        val iv = blob.copyOfRange(1, 1 + IV_LEN)
        val ct = blob.copyOfRange(1 + IV_LEN, blob.size)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding") // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection
        cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(GCM_TAG_BITS, iv)) // nosemgrep: kotlin.lang.security.gcm-detection.gcm-detection
        cipher.updateAAD(aad)
        return cipher.doFinal(ct)
    }
}
