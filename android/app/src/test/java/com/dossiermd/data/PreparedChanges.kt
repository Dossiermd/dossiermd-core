package com.dossiermd.data

import com.dossiermd.security.OpaqueAccount
import com.dossiermd.ui.SecondFactor

/** Where a password change is sent; what it answers is what these tests are about. */
internal const val CHANGE_PASSWORD_PATH = "auth/opaque/change-password/finish"

/** Hands this repository a password change and an email change that are already built, so a test
 *  covers how they are sent without an OPAQUE server. OpaquePasswordProofTest runs the exchange
 *  itself. TWIN: iOS PreparedChanges.swift. */
internal fun DossierMDRepository.prepareChanges(): DossierMDRepository = apply {
    preparedPasswordChange = {
        VaultKeysOut(user_id = "user-1", has_secret_key = false, vault_epoch = emptyMap()) to (
            OpaqueChangePasswordFinishIn(ceremony_id = "change-1", ke3 = "AA", cred_version = 1,
                opaque_record = "AA", wrapped_user_keys = "AA") to
                OpaqueAccount.Credential("AA", "AA", "AA", ByteArray(32))
            )
    }
    preparedEmailChange = { OpaqueAccount.EmailChange(OpaqueAccount.Proof("reauth-1", "AA"), OpaqueRebindRequest(1, "AA", "AA")) }
}

internal suspend fun DossierMDRepository.changePasswordForTest() =
    prepareChanges().changeOpaquePassword("robert@example.com", "the-current-one", "a-new-password-123") { SecondFactor(null, null) }
