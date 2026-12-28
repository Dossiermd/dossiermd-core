package com.dossiermd.security

import com.dossiermd.data.OpaqueChangePasswordFinishIn
import com.dossiermd.data.OpaqueChangePasswordStartOut
import com.dossiermd.data.OpaqueProofStartOut
import com.dossiermd.data.OpaqueRebindRequest
import com.dossiermd.data.VaultKeysOut
import com.google.gson.JsonObject
import com.google.gson.JsonPrimitive
import java.util.Locale

/**
 * Account ceremonies for a login whose password is never sent: the proof of the current password
 * that rides a sensitive request, the password change and the email change.
 *
 * Rules every function here keeps:
 * - The password is an input to an exchange run on this device. Nothing built here carries it.
 * - A wrong password is found on the device, from the server's answer, and reads exactly as the
 *   server's own refusal ([WRONG_CURRENT_PASSWORD]), so the forms' copy is unchanged.
 *
 * TWIN: web lib/opaqueAccount.ts (`opaqueReauthProof`, `passwordProofFields`,
 * `changeOpaquePassword`, `opaqueEmailChangeFields`) ↔ iOS Security/OpaqueAccount.swift. The wire
 * contract is `app/api/opaque_auth.py`.
 */
object OpaqueAccount {
    /** The server's own words for a wrong current password; the forms already map them. */
    const val WRONG_CURRENT_PASSWORD = "current password is incorrect"

    /** A Secret Key account: the app cannot ask for the Secret Key mid-form yet, so nothing is sent. */
    const val SECRET_KEY_UNAVAILABLE =
        "This account uses a Secret Key, which the app can't ask for here yet. Use the DossierMD web app to do this."

    /** Byte-identical to web `PASSWORD_CHANGE_NOT_PREPARED` / `EMAIL_CHANGE_NOT_PREPARED`. */
    const val PASSWORD_CHANGE_NOT_PREPARED =
        "We couldn't prepare the change on this device, so your password hasn't changed. Try again."
    const val EMAIL_CHANGE_NOT_PREPARED =
        "We couldn't prepare the change on this device, so your email hasn't changed. Try again."

    /** The two requests whose schema refuses an empty password field beside a proof: the field is
     *  left out there (web `passwordProofFields(..., { omit: true })`). */
    private val OMIT_PASSWORD_PATHS = listOf("/auth/step-up", "/auth/reset-hold")

    /** The account-password fields a re-auth body carries at its top level. */
    val PROVEN_PASSWORD_FIELDS = listOf("password", "current_password")

    private val SPENT_AT_START_FIELDS = listOf("preauth_nonce", "attempt_grant")

    /** The current password was wrong: found here, before the protected request was sent. */
    class WrongPasswordException : Exception(WRONG_CURRENT_PASSWORD)

    /** Refused before anything protected was sent; [message] is the copy to show. */
    class Refusal(message: String) : Exception(message)

    /** One proof, good for one request and five minutes. Never logged. */
    class Proof(val ceremonyId: String, val ke3: String) {
        override fun toString() = "Proof([redacted])"
    }

    private fun identity(email: String) = email.trim().lowercase(Locale.ROOT)

    /**
     * Prove [password] for ONE sensitive request without sending it: [start] posts `{ke1}` to
     * `POST /auth/opaque/reauth/start` and returns its answer; the request then carries the
     * returned pair where it carried the password.
     */
    fun reauthProof(email: String, password: String, secretKey: String?, start: (ke1: String) -> OpaqueProofStartOut): Proof {
        val (proof, muk) = reauthProofAndKey(email, password, secretKey, start)
        TnoCrypto.zeroize(muk)
        return proof
    }

    /** [reauthProof], keeping the password-derived key that opens this login's own keys. The
     *  caller zeroizes it. TWIN: web `currentPasswordKey` (lib/api.ts). */
    internal inline fun reauthProofAndKey(
        email: String,
        password: String,
        secretKey: String?,
        start: (ke1: String) -> OpaqueProofStartOut,
    ): Pair<Proof, ByteArray> {
        val state = TnoCrypto.opaqueClientStartLogin(password = password, userIdentity = identity(email), secretKey = secretKey)
        val started = start(TnoCrypto.b64uEncode(state.ke1))
        val finished = try {
            TnoCrypto.opaqueClientFinishLogin(state, TnoCrypto.b64uDecode(started.ke2))
        } catch (_: IllegalArgumentException) {
            throw WrongPasswordException()
        }
        TnoCrypto.zeroize(finished.sessionKey)
        TnoCrypto.zeroize(finished.exportKey)
        val proof = Proof(started.ceremony_id, TnoCrypto.b64uEncode(finished.ke3)).also { TnoCrypto.zeroize(finished.ke3) }
        return proof to finished.muk
    }

    /** The password field [body] carries for a re-auth, or null when it carries none. */
    fun passwordIn(body: JsonObject): String? = PROVEN_PASSWORD_FIELDS.firstNotNullOfOrNull { name ->
        body.get(name)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString?.takeIf { it.isNotEmpty() }
    }

    /**
     * [body] with its password replaced by [proof]: the field is sent EMPTY (the schemas that
     * require it accept `""` beside a proof) or, for step-up and cancelling a held reset, left out.
     * A mailed code's grant is left out too: the start of the proof spent it.
     */
    fun provenBody(body: JsonObject, path: String, proof: Proof): JsonObject {
        val out = body.deepCopy()
        val omit = OMIT_PASSWORD_PATHS.any { path.endsWith(it) }
        for (name in PROVEN_PASSWORD_FIELDS) {
            if (!out.has(name)) continue
            if (omit) out.remove(name) else out.add(name, JsonPrimitive(""))
        }
        SPENT_AT_START_FIELDS.forEach(out::remove)
        out.addProperty("opaque_ceremony_id", proof.ceremonyId)
        out.addProperty("opaque_ke3", proof.ke3)
        return out
    }

    /** The private keys a login holds, opened with its password-derived key [muk]. */
    internal class UserKeys(val xwingSeed: ByteArray, val edSeed: ByteArray, val vkJournal: ByteArray) {
        fun wipe() { TnoCrypto.zeroize(xwingSeed); TnoCrypto.zeroize(edSeed); TnoCrypto.zeroize(vkJournal) }
    }

    internal fun openUserKeys(vaultKeys: VaultKeysOut, muk: ByteArray): UserKeys {
        val wrapped = requireNotNull(vaultKeys.wrapped_user_keys) { "No user key bundle" }
        val (xwing, ed) = TnoCrypto.unwrapUserPrivateBundle(muk, TnoCrypto.b64uDecode(wrapped), vaultKeys.user_id)
        val journal = vaultKeys.wrapped_vk_journal?.takeIf { it.isNotBlank() }
            ?.let { TnoCrypto.unwrapVkJournal(muk, TnoCrypto.b64uDecode(it), vaultKeys.user_id) }
            ?: TnoCrypto.deriveFallbackVkJournal(xwing, vaultKeys.user_id)
        return UserKeys(xwing, ed, journal)
    }

    /** The login record rebuilt for [password] under [email], the SAME keys wrapped again. */
    class Credential(val record: String, val wrappedUserKeys: String, val wrappedVkJournal: String, val muk: ByteArray) {
        override fun toString() = "Credential([redacted])"
    }

    private fun rebuild(
        vaultKeys: VaultKeysOut,
        oldMuk: ByteArray,
        password: String,
        email: String,
        secretKey: String?,
        blindScalar: java.math.BigInteger,
        evaluatedElement: String,
        serverPublicKey: String,
    ): Credential {
        val keys = openUserKeys(vaultKeys, oldMuk)
        try {
            val (record, muk) = TnoCrypto.opaqueClientFinishRegistration(
                password = password,
                blindScalar = blindScalar,
                evaluatedElement = TnoCrypto.b64uDecode(evaluatedElement),
                serverPublicKey = TnoCrypto.b64uDecode(serverPublicKey),
                userIdentity = identity(email),
                secretKey = secretKey,
            )
            return Credential(
                record = TnoCrypto.b64uEncode(record),
                wrappedUserKeys = TnoCrypto.b64uEncode(TnoCrypto.wrapUserPrivateBundle(muk, keys.xwingSeed, keys.edSeed, vaultKeys.user_id)),
                wrappedVkJournal = TnoCrypto.b64uEncode(TnoCrypto.wrapVkJournal(muk, keys.vkJournal, vaultKeys.user_id)),
                muk = muk,
            )
        } finally {
            keys.wipe()
        }
    }

    /**
     * The change-password finish of a login whose password is never sent: [start] posts the
     * current password's `ke1` and the NEW password blinded to `/auth/opaque/change-password/start`;
     * the record and the key wraps are rebuilt here. A wrong current password throws
     * [WrongPasswordException]; anything else that fails before the finish is built throws
     * [Refusal] ([PASSWORD_CHANGE_NOT_PREPARED]). The caller sends the finish and zeroizes [Credential.muk].
     */
    fun changePasswordFinish(
        email: String,
        currentPassword: String,
        newPassword: String,
        secretKey: String?,
        vaultKeys: VaultKeysOut,
        start: (ke1: String, blindedElement: String) -> OpaqueChangePasswordStartOut,
    ): Pair<OpaqueChangePasswordFinishIn, Credential> {
        val state = TnoCrypto.opaqueClientStartLogin(password = currentPassword, userIdentity = identity(email), secretKey = secretKey)
        val (blindScalar, blinded) = TnoCrypto.oprfBlind(password = newPassword, secretKey = secretKey)
        val started = start(TnoCrypto.b64uEncode(state.ke1), TnoCrypto.b64uEncode(blinded))
        val finished = try {
            TnoCrypto.opaqueClientFinishLogin(state, TnoCrypto.b64uDecode(started.ke2))
        } catch (_: IllegalArgumentException) {
            throw WrongPasswordException()
        }
        TnoCrypto.zeroize(finished.sessionKey)
        TnoCrypto.zeroize(finished.exportKey)
        try {
            val credential = try {
                rebuild(vaultKeys, finished.muk, newPassword, email, secretKey, blindScalar, started.evaluated_element, started.server_public_key)
            } catch (_: Exception) {
                throw Refusal(PASSWORD_CHANGE_NOT_PREPARED)
            }
            return OpaqueChangePasswordFinishIn(
                ceremony_id = started.ceremony_id,
                ke3 = TnoCrypto.b64uEncode(finished.ke3),
                cred_version = started.cred_version,
                opaque_record = credential.record,
                wrapped_user_keys = credential.wrappedUserKeys,
                wrapped_vk_journal = credential.wrappedVkJournal,
            ) to credential
        } finally {
            TnoCrypto.zeroize(finished.muk)
            TnoCrypto.zeroize(finished.ke3)
        }
    }

    /** What an email change of such a login carries in place of the password. */
    class EmailChange(val proof: Proof, val rebind: OpaqueRebindRequest) {
        override fun toString() = "EmailChange([redacted])"
    }

    /**
     * The change-email fields of a login whose password is never sent: one
     * `POST /auth/opaque/reauth/start` with the password blinded proves the current password and
     * returns the next-version evaluation; the record is rebuilt here under [newEmail] (which must
     * already be in its stored form, [storedEmail]).
     */
    fun emailChange(
        email: String,
        newEmail: String,
        password: String,
        secretKey: String?,
        vaultKeys: VaultKeysOut,
        start: (ke1: String, blindedElement: String) -> OpaqueProofStartOut,
    ): EmailChange {
        val state = TnoCrypto.opaqueClientStartLogin(password = password, userIdentity = identity(email), secretKey = secretKey)
        val (blindScalar, blinded) = TnoCrypto.oprfBlind(password = password, secretKey = secretKey)
        val started = start(TnoCrypto.b64uEncode(state.ke1), TnoCrypto.b64uEncode(blinded))
        val finished = try {
            TnoCrypto.opaqueClientFinishLogin(state, TnoCrypto.b64uDecode(started.ke2))
        } catch (_: IllegalArgumentException) {
            throw WrongPasswordException()
        }
        TnoCrypto.zeroize(finished.sessionKey)
        TnoCrypto.zeroize(finished.exportKey)
        try {
            val version = started.cred_version
            val evaluated = started.evaluated_element
            val serverKey = started.server_public_key
            if (version == null || evaluated == null || serverKey == null) throw Refusal(EMAIL_CHANGE_NOT_PREPARED)
            val credential = try {
                rebuild(vaultKeys, finished.muk, password, newEmail, secretKey, blindScalar, evaluated, serverKey)
            } catch (_: Exception) {
                throw Refusal(EMAIL_CHANGE_NOT_PREPARED)
            }
            TnoCrypto.zeroize(credential.muk)
            return EmailChange(
                Proof(started.ceremony_id, TnoCrypto.b64uEncode(finished.ke3)),
                OpaqueRebindRequest(version, credential.record, credential.wrappedUserKeys, credential.wrappedVkJournal),
            )
        } finally {
            TnoCrypto.zeroize(finished.muk)
            TnoCrypto.zeroize(finished.ke3)
        }
    }

    /** The address as the server stores it (trimmed, NFC, lowercased): a rebound record is built for
     *  exactly that, and the server refuses one sent in any other form. */
    fun storedEmail(email: String): String =
        java.text.Normalizer.normalize(email.trim(), java.text.Normalizer.Form.NFC).lowercase(Locale.ROOT)
}
