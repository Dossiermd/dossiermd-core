package com.dossiermd.security

import com.dossiermd.data.ApiService
import com.dossiermd.data.OpaqueResetFinishIn
import com.dossiermd.data.OpaqueResetOut
import com.dossiermd.data.OpaqueResetStartIn
import com.dossiermd.data.ResetFamilyKeyIn
import com.dossiermd.data.ResetFamilyOut
import java.security.SecureRandom
import java.util.Locale

/**
 * Password reset for a login whose password is never sent (`/auth/opaque/reset/start|finish`).
 * TWIN: web `lib/opaqueAccount.ts` `startOpaqueReset` + `bundleMatchesVault` (and
 * `vaultCustody.ts` `buildOpaqueCredential` / `sealFamilyKeyToMember`). Its authority is
 * the mailed link's `reset_token` (`ui/ResetPasswordScreen.kt`) or a released 72-hour recovery's
 * `recovery_grant`. The new password is blinded here
 * and is an input to the exchange only: no request carries it.
 */
class OpaqueResetCeremony internal constructor(
    val families: List<ResetFamilyOut>,
    private val finishWith: suspend (Map<String, ByteArray>) -> OpaqueResetOut,
    private val wipe: () -> Unit,
) {
    private var spent = false

    /** Finish with the family key bundles recovered (family id → raw 64- or 128-byte bundle). */
    suspend fun finish(bundles: Map<String, ByteArray>): OpaqueResetOut {
        check(!spent) { "This reset has ended. Start again." }
        val out = finishWith(bundles)
        discard()
        return out
    }

    fun discard() {
        if (!spent) {
            spent = true
            wipe()
        }
    }
}

/** TWIN: web `RECOVERY_PHRASE_MISMATCH`. */
const val RECOVERY_PHRASE_MISMATCH = "That recovery phrase doesn't match this family."

/** A recovered bundle that does not open this family's published vault key. */
class ResetBundleMismatchException(message: String) : SecurityException(message)

/** Whether a recovered bundle's vault seed is the one behind the family's published vault key. */
fun bundleMatchesVault(bundle: ByteArray, family: ResetFamilyOut): Boolean =
    vaultSeedMatches(bundle, family.pub_vault)

/** This family's key bundle, opened on the device with its recovery phrase (Argon2id: call it off
 *  the main thread). TWIN: web `recoverFamilyBundleFromPhrase`. */
fun recoverFamilyBundleFromPhrase(family: ResetFamilyOut, phrase: String): ByteArray {
    val bundle = try {
        TnoCrypto.unwrapRecoveryV4(phrase, family.family_id, TnoCrypto.b64uDecode(family.recovery_wrapped.orEmpty()))
    } catch (_: Exception) {
        throw ResetBundleMismatchException(RECOVERY_PHRASE_MISMATCH)
    }
    if (!bundleMatchesVault(bundle, family)) {
        bundle.fill(0)
        throw ResetBundleMismatchException(RECOVERY_PHRASE_MISMATCH)
    }
    return bundle
}

/** Whether a bundle's vault seed derives [pubVault] (base64url); false when there is none. */
fun vaultSeedMatches(bundle: ByteArray, pubVault: String?): Boolean {
    val pub = pubVault ?: return false
    if (bundle.size != 64 && bundle.size != 128) return false
    val seed = bundle.copyOfRange(32, 64)
    return try {
        val kp = TnoCrypto.xwingKeygenDerand(seed)
        try {
            TnoCrypto.constantTimeEqual(kp.publicKey, TnoCrypto.b64uDecode(pub))
        } finally {
            kp.zeroize()
        }
    } catch (_: Exception) {
        false
    } finally {
        seed.fill(0)
    }
}

/**
 * Blind [newPassword], ask `POST /auth/opaque/reset/start` with exactly one authority, and build a
 * whole new credential here (the old password-derived key is gone, so the key pair is new). The
 * ceremony lives in memory only. [verifyServer] runs first and must throw to refuse.
 */
suspend fun startOpaqueReset(
    api: ApiService,
    email: String,
    newPassword: String,
    resetToken: String? = null,
    recoveryGrant: String? = null,
    verifyServer: suspend () -> Unit,
): OpaqueResetCeremony {
    require((resetToken == null) != (recoveryGrant == null)) { "exactly one reset authority" }
    verifyServer()
    val identity = email.trim().lowercase(Locale.ROOT)
    val (blindScalar, blinded) = TnoCrypto.oprfBlind(newPassword)
    val started = api.opaqueResetStart(
        OpaqueResetStartIn(
            email = identity,
            blinded_element = TnoCrypto.b64uEncode(blinded),
            reset_token = resetToken,
            recovery_grant = recoveryGrant,
        ),
    )
    val (record, muk) = TnoCrypto.opaqueClientFinishRegistration(
        password = newPassword,
        blindScalar = blindScalar,
        evaluatedElement = TnoCrypto.b64uDecode(started.evaluated_element),
        serverPublicKey = TnoCrypto.b64uDecode(started.server_public_key),
        userIdentity = identity,
    )
    val rng = SecureRandom()
    val xwingSeed = ByteArray(32).also(rng::nextBytes)
    val edSeed = ByteArray(32).also(rng::nextBytes)
    val vkJournal = ByteArray(32).also(rng::nextBytes)
    val wipe = {
        muk.fill(0)
        xwingSeed.fill(0)
        edSeed.fill(0)
        vkJournal.fill(0)
    }
    try {
        val userId = started.user_id
        val kp = TnoCrypto.xwingKeygenDerand(xwingSeed)
        val pubUserKem = kp.publicKey.copyOf()
        kp.zeroize()
        val edPub = TnoCrypto.ed25519PublicKeyFromSeed(edSeed)
        val wrappedUser = TnoCrypto.wrapUserPrivateBundle(muk, xwingSeed, edSeed, userId)
        val wrappedJournal = TnoCrypto.wrapVkJournal(muk, vkJournal, userId)
        return OpaqueResetCeremony(started.families, finishWith = { bundles ->
            val familyKeys = started.families.mapNotNull { family ->
                val bundle = bundles[family.family_id] ?: return@mapNotNull null
                val challenge = family.possession_challenge
                if (challenge == null || !bundleMatchesVault(bundle, family)) {
                    throw ResetBundleMismatchException(RECOVERY_PHRASE_MISMATCH)
                }
                val aad = "fmk:v3:${family.family_id}:$userId:${family.key_epoch}".toByteArray(Charsets.UTF_8)
                val wrappedVk = TnoCrypto.wrapKeyToXwing(pubUserKem, bundle, aad)
                val signature = TnoCrypto.ed25519Sign(
                    edSeed,
                    TnoCrypto.concat("dm-fmk-sig-v3|".toByteArray(Charsets.UTF_8), aad, "|".toByteArray(Charsets.UTF_8), wrappedVk),
                )
                val seed = bundle.copyOfRange(32, 64)
                val proof = try {
                    TnoCrypto.resetPossessionProof(
                        possessionChallenge = TnoCrypto.b64uDecode(challenge),
                        privVaultSeed = seed,
                        familyId = family.family_id,
                        userId = userId,
                        keyEpoch = family.key_epoch,
                        pubUserKem = pubUserKem,
                        wrappedVk = wrappedVk,
                    )
                } finally {
                    seed.fill(0)
                }
                ResetFamilyKeyIn(
                    family_id = family.family_id,
                    key_epoch = family.key_epoch,
                    wrapped_vk = TnoCrypto.b64uEncode(wrappedVk),
                    signature = TnoCrypto.b64uEncode(signature),
                    possession_proof = TnoCrypto.b64uEncode(proof),
                )
            }
            api.opaqueResetFinish(
                OpaqueResetFinishIn(
                    ceremony_id = started.ceremony_id,
                    email = identity,
                    cred_version = started.cred_version,
                    opaque_record = TnoCrypto.b64uEncode(record),
                    has_secret_key = false,
                    pub_user_kem = TnoCrypto.b64uEncode(pubUserKem),
                    pub_user_sign = TnoCrypto.b64uEncode(edPub),
                    wrapped_user_keys = TnoCrypto.b64uEncode(wrappedUser),
                    wrapped_vk_journal = TnoCrypto.b64uEncode(wrappedJournal),
                    family_keys = familyKeys,
                    reset_token = resetToken,
                    recovery_grant = recoveryGrant,
                ),
            )
        }, wipe = wipe)
    } catch (e: Throwable) {
        wipe()
        throw e
    }
}
