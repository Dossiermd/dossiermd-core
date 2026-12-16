package com.dossiermd.security

import java.nio.ByteBuffer
import java.util.Locale
import java.util.UUID
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * Per-epoch key commitments for `tno_v3` families, sent at sign-up as `kc_std` / `kc_priv`.
 *
 *     kc = HMAC-SHA256(HKDF-SHA256(key, salt = none, info = label, L = 32), fid ‖ epoch)
 *
 * `label` is `dm-kc-v1|std` for dk_standard and `dm-kc-v1|priv` for dk_private, `fid` the family
 * id as 16 raw UUID bytes and `epoch` a big-endian u16 (1..65535). A commitment lets the server
 * tell a family's real keys from other keys at the same epoch without ever holding a key.
 *
 * TWIN: server `app/security/key_commitment.py` (`commit_standard`/`commit_private`) ↔ web
 * `web/src/lib/keyCommitment.ts` ↔ iOS `ios/DossierMD/Security/KeyCommitment.swift`. All read
 * the vectors in `tests/fixtures/key_commitments_v1.json` (Android: `KeyCommitmentTest.kt`).
 */
object KeyCommitment {
    const val COMMITMENT_LEN = 32
    private const val KEY_LEN = 32
    private val LABEL_STANDARD = "dm-kc-v1|std".toByteArray(Charsets.US_ASCII)
    private val LABEL_PRIVATE = "dm-kc-v1|priv".toByteArray(Charsets.US_ASCII)

    /** The commitment to a family's standard-slot key at [epoch]. */
    fun commitStandard(dkStandard: ByteArray, familyId: String, epoch: Int): ByteArray =
        commit(LABEL_STANDARD, dkStandard, familyId, epoch)

    /** The commitment to a family's private-slot key at [epoch]. */
    fun commitPrivate(dkPrivate: ByteArray, familyId: String, epoch: Int): ByteArray =
        commit(LABEL_PRIVATE, dkPrivate, familyId, epoch)

    private fun commit(label: ByteArray, key: ByteArray, familyId: String, epoch: Int): ByteArray {
        require(key.size == KEY_LEN) { "a family key is 32 bytes" }
        require(epoch in 1..0xFFFF) { "key epoch must fit an unsigned 16-bit number, from 1" }
        // Salt null = HashLen zero bytes (RFC 5869), as Python's HKDF(salt=None).
        val macKey = TnoCrypto.hkdfSha256(key, null, label, 32)
        try {
            val message = ByteBuffer.allocate(18)
                .put(uuidBytes(familyId))
                .putShort(epoch.toShort())
                .array()
            val mac = Mac.getInstance("HmacSHA256")
            mac.init(SecretKeySpec(macKey, "HmacSHA256"))
            return mac.doFinal(message)
        } finally {
            TnoCrypto.zeroize(macKey)
        }
    }

    /** RFC 4122 byte order of a canonical UUID string; anything else is refused. */
    private fun uuidBytes(id: String): ByteArray {
        val canonical = id.trim().lowercase(Locale.ROOT)
        val uuid = UUID.fromString(canonical)
        require(uuid.toString() == canonical) { "invalid family id" }
        return ByteBuffer.allocate(16)
            .putLong(uuid.mostSignificantBits)
            .putLong(uuid.leastSignificantBits)
            .array()
    }
}
