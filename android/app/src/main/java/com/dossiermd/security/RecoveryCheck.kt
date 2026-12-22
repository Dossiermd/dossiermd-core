package com.dossiermd.security

import com.dossiermd.data.ApiService
import com.dossiermd.data.RecoveryVerifyRequest
import com.dossiermd.data.RecoveryVerifyResponse
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * "Check your recovery phrase". A zero-standing-key family's phrase is checked HERE, against the
 * family's recovery wrap, and never sent; only a legacy family (no wrap served) asks the server,
 * which already holds that family's key. Twins: web `lib/opaqueAccount.ts` `checkRecoveryPhrase`
 * ↔ iOS `Security/RecoveryCheck.swift`.
 */
suspend fun checkRecoveryPhrase(api: ApiService, familyId: String, phrase: String): RecoveryVerifyResponse {
    val wrap = api.recoveryPhraseWrap(familyId)
    val served = wrap.recovery_wrapped
        ?: return api.verifyRecoveryPhrase(familyId, RecoveryVerifyRequest(phrase))
    val wrapped = TnoCrypto.b64uDecode(served)
    require(wrapped.size == TnoCrypto.RECOVERY_WRAP_V4_LEN && wrapped[0] == 0x04.toByte()) {
        "invalid v4 recovery wrap blob"
    }
    // Argon2id: off the main thread.
    return withContext(Dispatchers.Default) {
        val bundle = try {
            TnoCrypto.unwrapRecoveryV4(phrase, familyId, wrapped)
        } catch (e: Exception) {
            return@withContext RecoveryVerifyResponse(valid = false, well_formed = true)
        }
        // A phrase that opens a stale wrap would not restore this family's keys: not "correct".
        val valid = vaultSeedMatches(bundle, wrap.pub_vault)
        bundle.fill(0)
        RecoveryVerifyResponse(valid = valid, well_formed = true)
    }
}
