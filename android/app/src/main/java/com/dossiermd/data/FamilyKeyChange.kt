package com.dossiermd.data

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import java.security.SecureRandom

/**
 * An owner changes the family's keys, usually after somebody who held them has left.
 *
 * This phone makes the new keys, the new recovery phrase and one sealed copy for every member who
 * holds the current keys; the server re-encrypts in a background job (`app/services/key_change.py`).
 * All or nothing: until the attempt is `done`, the old keys and the old phrase are the family's. So
 * the new phrase is held in memory and shown only then. The network half is
 * [DossierMDRepository.requestFamilyKeyChange].
 * TWIN: web lib/familyKeyChange.ts ↔ iOS Data/FamilyKeyChange.swift.
 */
object FamilyKeyChange {
    const val FLAG = "family_key_change"
    const val POLL_MS = 3_000L
    /** A request whose answer was lost may still arrive at the server. */
    const val LOST_ANSWER_GRACE_MS = 60_000L
    /**
     * The server refuses the status read (the role or the feature is gone), but the change may
     * still be running.
     */
    const val REFUSED_READS_MS = 60 * 60_000L

    /** What only this phone knows until the attempt has ended. */
    class Pending internal constructor(
        val familyId: String,
        val attemptId: String,
        val recoveryPhrase: String,
        /** From then on the phrase is the family's. */
        val done: Boolean,
        internal val userId: String,
        internal val bundle: TnoCrypto.VaultKeyBundle,
    ) {
        internal fun finished() = Pending(familyId, attemptId, recoveryPhrase, true, userId, bundle)

        /** Whether the family's keys in [keys] are the ones this phone made. */
        internal fun isUsed(keys: VaultKeysOut): Boolean =
            keys.family_keys.orEmpty().firstOrNull { it.family_id == familyId }?.pub_vault ==
                TnoCrypto.b64uEncode(TnoCrypto.xwingKeygenDerand(bundle.privVaultSeed!!).publicKey)

        override fun toString() = "Pending([redacted])"
    }

    /** Another owner changed the keys: this phone has to open the current ones first. */
    class OldKeysException : Exception(com.dossiermd.ui.KeyChangeCopy.PROMPT_BANNER)

    /** This phone's last attempt ended without a change, and why. */
    data class Ended(val familyId: String, val message: String)

    var pending by mutableStateOf<Pending?>(null)
        private set
    var ended by mutableStateOf<Ended?>(null)
        private set

    @Synchronized
    internal fun publish(next: Pending?, why: Ended? = null) {
        pending?.let { if (it.bundle !== next?.bundle) VaultCustody.wipeBundle(it.bundle) }
        pending = next
        ended = why
    }

    /** Moves on only from [from]: a sign-out in between has already dropped it. */
    @Synchronized
    internal fun advance(from: Pending, next: Pending?, why: Ended? = null): Boolean {
        if (pending !== from) return false
        publish(next, why)
        return true
    }

    /** The phrase was saved, or the login is over. */
    fun forget() = publish(null)

    private val rng = SecureRandom()
    private fun random32() = ByteArray(32).also { rng.nextBytes(it) }
    private fun ascii(text: String) = text.toByteArray(Charsets.US_ASCII)

    /** Everything the request carries besides the proof and [FamilyKeyChangeIn.new_keys]. */
    class Made internal constructor(
        val copies: List<KeyChangeMemberCopy>,
        val pubVaultSig: String,
        val pubVaultPrivateSig: String,
        val recoveryWrapped: String,
        val recoveryHsmWrapped: String?,
        val bundle: TnoCrypto.VaultKeyBundle,
        val recoveryPhrase: String,
    ) {
        override fun toString() = "Made([redacted])"
    }

    /**
     * New keys for [familyId], made from the signed-in owner's own keys. Checked before they are
     * returned: the owner's copy and the recovery phrase both open them, because after the change
     * nothing else does. [pubRecovery] is where the 72-hour copy is sealed to; null for a family
     * without one.
     */
    fun build(
        familyId: String,
        userId: String,
        email: String,
        keyEpoch: Int,
        roster: List<MemberPublicKeyOut>,
        xwingSeed: ByteArray,
        edSeed: ByteArray,
        pubRecovery: ByteArray?,
    ): Made {
        val vaultSeed = random32()
        val vaultPrivateSeed = random32()
        val bundle = TnoCrypto.VaultKeyBundle(
            familyId = familyId, keyEpoch = keyEpoch,
            dkStandard = random32(), dkPrivate = random32(),
            privVaultSeed = vaultSeed, privVaultPrivateSeed = vaultPrivateSeed,
        )
        val raw = TnoCrypto.concat(bundle.dkStandard, vaultSeed, bundle.dkPrivate!!, vaultPrivateSeed)
        val own = TnoCrypto.xwingKeygenDerand(xwingSeed)
        try {
            fun signVault(seed: ByteArray, slot: Int): String {
                val vault = TnoCrypto.xwingKeygenDerand(seed)
                try {
                    val message = TnoCrypto.concat(ascii("dm-pv-sig-v3|$familyId|$keyEpoch|$slot|"), vault.publicKey)
                    return TnoCrypto.b64uEncode(TnoCrypto.ed25519Sign(edSeed, message))
                } finally {
                    vault.zeroize()
                }
            }
            fun aadFor(user: String) = ascii("fmk:v3:$familyId:$user:$keyEpoch")

            var ownWrap: ByteArray? = null
            val copies = roster.filter { it.has_family_key && !it.pub_user_kem.isNullOrBlank() }.map { member ->
                val recipient = TnoCrypto.b64uDecode(member.pub_user_kem!!)
                val mine = member.user_id == userId
                check(!mine || TnoCrypto.constantTimeEqual(recipient, own.publicKey)) { "own public key mismatch" }
                val aad = aadFor(member.user_id)
                val wrapped = TnoCrypto.wrapKeyToXwing(recipient, raw, aad)
                if (mine) ownWrap = wrapped
                KeyChangeMemberCopy(
                    user_id = member.user_id,
                    sealed_to = TnoCrypto.b64uEncode(TnoCrypto.sha256(recipient)),
                    wrapped_vk = TnoCrypto.b64uEncode(wrapped),
                    signature = TnoCrypto.b64uEncode(
                        TnoCrypto.ed25519Sign(edSeed, TnoCrypto.concat(ascii("dm-fmk-sig-v3|"), aad, ascii("|"), wrapped)),
                    ),
                )
            }

            val phrase = VaultCustody.generateRecoveryPhrase24()
            val recoveryWrapped = TnoCrypto.wrapRecoveryV4(phrase, familyId, raw)
            val opened = listOf(
                TnoCrypto.unwrapKeyFromXwing(own, checkNotNull(ownWrap) { "the owner does not hold the family's keys" }, aadFor(userId)),
                TnoCrypto.unwrapRecoveryV4(phrase, familyId, recoveryWrapped),
            )
            val good = opened.all { TnoCrypto.constantTimeEqual(it, raw) }
            opened.forEach { TnoCrypto.zeroize(it) }
            check(good) { "the new keys did not open again" }

            return Made(
                copies = copies,
                pubVaultSig = signVault(vaultSeed, 1),
                pubVaultPrivateSig = signVault(vaultPrivateSeed, 2),
                recoveryWrapped = TnoCrypto.b64uEncode(recoveryWrapped),
                recoveryHsmWrapped = pubRecovery?.let {
                    TnoCrypto.b64uEncode(
                        TnoCrypto.sealTier1ToRecovery(
                            pubRecovery = it, familyId = familyId, ownerUserId = userId, email = email,
                            dkStandard = bundle.dkStandard, privVaultSeed = vaultSeed,
                        ),
                    )
                },
                bundle = bundle,
                recoveryPhrase = phrase,
            )
        } catch (error: Exception) {
            VaultCustody.wipeBundle(bundle)
            throw error
        } finally {
            TnoCrypto.zeroize(raw)
            own.zeroize()
        }
    }
}
