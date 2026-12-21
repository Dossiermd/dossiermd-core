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
    val served = api.recoveryPhraseWrap(familyId).recovery_wrapped
        ?: return api.verifyRecoveryPhrase(familyId, RecoveryVerifyRequest(phrase))
    val wrapped = TnoCrypto.b64uDecode(served)
    require(wrapped.size == TnoCrypto.RECOVERY_WRAP_V4_LEN && wrapped[0] == 0x04.toByte()) {
        "invalid v4 recovery wrap blob"
    }
    // Argon2id: off the main thread.
    return withContext(Dispatchers.Default) {
        try {
            TnoCrypto.unwrapRecoveryV4(phrase, familyId, wrapped).fill(0)
            RecoveryVerifyResponse(valid = true, well_formed = true)
        } catch (e: Exception) {
            RecoveryVerifyResponse(valid = false, well_formed = true)
        }
    }
}
