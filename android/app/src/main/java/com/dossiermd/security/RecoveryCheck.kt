package com.dossiermd.security

import com.dossiermd.data.ApiService
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * "Check your recovery phrase": whether the phrase opens the family's current keys. It is checked
 * HERE, against the family's recovery wrap, and never sent. Twins: web `lib/opaqueAccount.ts`
 * `checkRecoveryPhrase` ↔ iOS `Security/RecoveryCheck.swift`.
 */
suspend fun checkRecoveryPhrase(api: ApiService, familyId: String, phrase: String): Boolean {
    val wrap = api.recoveryPhraseWrap(familyId)
    val wrapped = TnoCrypto.b64uDecode(wrap.recovery_wrapped)
    require(wrapped.size == TnoCrypto.RECOVERY_WRAP_V4_LEN && wrapped[0] == 0x04.toByte()) {
        "invalid v4 recovery wrap blob"
    }
    // Argon2id: off the main thread.
    return withContext(Dispatchers.Default) {
        val bundle = try {
            TnoCrypto.unwrapRecoveryV4(phrase, familyId, wrapped)
        } catch (e: Exception) {
            return@withContext false
        }
        // A phrase that opens a stale wrap would not restore this family's keys: not "correct".
        val valid = vaultSeedMatches(bundle, wrap.pub_vault)
        bundle.fill(0)
        valid
    }
}
