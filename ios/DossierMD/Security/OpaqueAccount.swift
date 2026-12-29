import Foundation

/// Account ceremonies for a login whose password is never sent: the proof of the current password
/// that rides a sensitive request, the password change and the email change.
///
/// Rules every function here keeps:
/// - The password is an input to an exchange run on this device. Nothing built here carries it.
/// - A wrong password is found on the device, from the server's answer, and reads exactly as the
///   server's own refusal (`wrongCurrentPassword`), so the forms' copy is unchanged.
///
/// TWIN: Android security/OpaqueAccount.kt ↔ web lib/opaqueAccount.ts (`opaqueReauthProof`,
/// `passwordProofFields`, `changeOpaquePassword`, `opaqueEmailChangeFields`). The wire contract is
/// `app/api/opaque_auth.py`.
enum OpaqueAccount {
    /// The server's own words for a wrong current password; the forms already map them.
    static let wrongCurrentPassword = "current password is incorrect"

    /// A Secret Key account: the app cannot ask for the Secret Key mid-form yet, so nothing is sent.
    static let secretKeyUnavailable =
        "This account uses a Secret Key, which the app can't ask for here yet. Use the DossierMD web app to do this."

    /// Byte-identical to web `PASSWORD_CHANGE_NOT_PREPARED` / `EMAIL_CHANGE_NOT_PREPARED`.
    static let passwordChangeNotPrepared =
        "We couldn't prepare the change on this device, so your password hasn't changed. Try again."
    static let emailChangeNotPrepared =
        "We couldn't prepare the change on this device, so your email hasn't changed. Try again."

    /// The account-password fields a re-auth body carries at its top level.
    static let provenPasswordFields = ["password", "current_password"]

    /// The wrong-password refusal, shaped as the server's own 400.
    static var wrongPasswordError: ApiError {
        .http(status: 400, body: #"{"detail":"current password is incorrect"}"#, contentType: "application/json")
    }

    /// Refused before anything protected was sent; the message is the copy to show.
    struct Refusal: Error, LocalizedError {
        let message: String
        var errorDescription: String? { message }
    }

    /// One proof, good for one request and five minutes. Never logged.
    struct Proof: CustomStringConvertible {
        let ceremonyId: String
        let ke3: String
        var description: String { "Proof([redacted])" }
    }

    private static func identity(_ email: String) -> String {
        email.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    /// Prove `password` for ONE sensitive request without sending it: `start` posts `{ke1}` to
    /// `POST /auth/opaque/reauth/start`; the request then carries the returned pair where it
    /// carried the password.
    static func reauthProof(
        email: String, password: String, secretKey: String?,
        start: (String) async throws -> OpaqueProofStartOut
    ) async throws -> Proof {
        try await reauthProofAndKey(email: email, password: password, secretKey: secretKey, start: start).proof
    }

    /// The client's first message. Tests replay one recorded exchange, so only they fix its randomness.
    static func startLogin(email: String, password: String, secretKey: String?) throws -> TnoCrypto.OpaqueClientLoginState {
        #if DEBUG
        let fixed = DossierMDRepository.opaqueLoginRandomnessForTest
        #else
        let fixed: (blind: TnoCrypto.BigUInt, nonce: Data, ephPriv: TnoCrypto.BigUInt)? = nil
        #endif
        return try TnoCrypto.opaqueClientStartLogin(
            password: password,
            userIdentity: email,
            secretKey: secretKey,
            detBlind: fixed?.blind,
            detNonce: fixed?.nonce,
            detEphPriv: fixed?.ephPriv
        )
    }

    /// `reauthProof` with the unlock key the password also gives, for a change that opens this
    /// login's own keys on the device. TWIN: Android `reauthProofAndKey`.
    static func reauthProofAndKey(
        email: String, password: String, secretKey: String?,
        start: (String) async throws -> OpaqueProofStartOut
    ) async throws -> (proof: Proof, muk: Data) {
        let state = try startLogin(email: identity(email), password: password, secretKey: secretKey)
        let started = try await start(TnoCrypto.b64uEncode(state.ke1))
        guard let finished = try? TnoCrypto.opaqueClientFinishLogin(state, ke2: try TnoCrypto.b64uDecode(started.ke2)) else {
            throw wrongPasswordError
        }
        return (Proof(ceremonyId: started.ceremony_id, ke3: TnoCrypto.b64uEncode(finished.ke3)), finished.muk)
    }

    /// This login's private keys (the key-opening seed and the signing seed), opened with `muk`.
    static func openUserKeys(_ vaultKeys: VaultKeysOut, muk: Data) throws -> (xwingSeed: Data, edSeed: Data) {
        guard let wrapped = vaultKeys.wrapped_user_keys, !wrapped.isEmpty else {
            throw TnoCryptoError.invalidInput("No user key bundle")
        }
        let keys = try TnoCrypto.unwrapUserPrivateBundle(
            muk: muk, wrapped: try TnoCrypto.b64uDecode(wrapped), userId: vaultKeys.user_id)
        return (keys.xwingSeed, keys.ed25519Seed)
    }

    /// The encoded `body` with its password replaced by `proof`: the field is sent EMPTY (the
    /// schemas that require it accept `""` beside a proof) or, when `omit`, left out (step-up and
    /// cancelling a held reset, whose schemas refuse an empty one). A mailed code's grant is left
    /// out too: the start of the proof spent it.
    static func provenBody(_ body: Data, proof: Proof, omit: Bool) throws -> Data {
        guard var object = try JSONSerialization.jsonObject(with: body) as? [String: Any] else {
            throw Refusal(message: passwordChangeNotPrepared)
        }
        for name in provenPasswordFields where object[name] != nil {
            if omit { object.removeValue(forKey: name) } else { object[name] = "" }
        }
        for name in ["preauth_nonce", "attempt_grant"] { object.removeValue(forKey: name) }
        object["opaque_ceremony_id"] = proof.ceremonyId
        object["opaque_ke3"] = proof.ke3
        return try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
    }

    /// The login record rebuilt for `password` under `email`, the SAME keys wrapped again.
    struct Credential {
        let record: String
        let wrappedUserKeys: String
        let wrappedVkJournal: String
        let muk: Data
    }

    private static func rebuild(
        vaultKeys: VaultKeysOut, oldMuk: Data, password: String, email: String, secretKey: String?,
        blindScalar: TnoCrypto.BigUInt, evaluatedElement: String, serverPublicKey: String
    ) throws -> Credential {
        guard let wrapped = vaultKeys.wrapped_user_keys, !wrapped.isEmpty else {
            throw TnoCryptoError.invalidInput("No user key bundle")
        }
        let (xwing, ed) = try TnoCrypto.unwrapUserPrivateBundle(muk: oldMuk, wrapped: try TnoCrypto.b64uDecode(wrapped), userId: vaultKeys.user_id)
        let journal: Data
        if let wj = vaultKeys.wrapped_vk_journal, !wj.isEmpty {
            journal = try TnoCrypto.unwrapVkJournal(muk: oldMuk, wrapped: try TnoCrypto.b64uDecode(wj), userId: vaultKeys.user_id)
        } else {
            journal = try TnoCrypto.deriveFallbackVkJournal(xwingSeed: xwing, userId: vaultKeys.user_id)
        }
        let (record, muk) = try TnoCrypto.opaqueClientFinishRegistration(
            password: password,
            blindScalar: blindScalar,
            evaluatedElement: try TnoCrypto.b64uDecode(evaluatedElement),
            serverPublicKey: try TnoCrypto.b64uDecode(serverPublicKey),
            userIdentity: identity(email),
            secretKey: secretKey
        )
        return Credential(
            record: TnoCrypto.b64uEncode(record),
            wrappedUserKeys: TnoCrypto.b64uEncode(try TnoCrypto.wrapUserPrivateBundle(muk: muk, xwingSeed: xwing, ed25519Seed: ed, userId: vaultKeys.user_id)),
            wrappedVkJournal: TnoCrypto.b64uEncode(try TnoCrypto.wrapVkJournal(muk: muk, vkJournal: journal, userId: vaultKeys.user_id)),
            muk: muk
        )
    }

    /// The change-password finish of such a login: `start` posts the current password's `ke1` and
    /// the NEW password blinded to `/auth/opaque/change-password/start`; the record and the key
    /// wraps are rebuilt here. A wrong current password throws `wrongPasswordError`; anything else
    /// that fails before the finish is built throws `Refusal(passwordChangeNotPrepared)`.
    static func changePasswordFinish(
        email: String, currentPassword: String, newPassword: String, secretKey: String?, vaultKeys: VaultKeysOut,
        start: (String, String) async throws -> OpaqueChangePasswordStartOut
    ) async throws -> (OpaqueChangePasswordFinishIn, Credential) {
        let state = try TnoCrypto.opaqueClientStartLogin(password: currentPassword, userIdentity: identity(email), secretKey: secretKey)
        let (blindScalar, blinded) = try TnoCrypto.oprfBlindRandom(password: newPassword, secretKey: secretKey)
        let started = try await start(TnoCrypto.b64uEncode(state.ke1), TnoCrypto.b64uEncode(blinded))
        guard let finished = try? TnoCrypto.opaqueClientFinishLogin(state, ke2: try TnoCrypto.b64uDecode(started.ke2)) else {
            throw wrongPasswordError
        }
        guard let credential = try? rebuild(
            vaultKeys: vaultKeys, oldMuk: finished.muk, password: newPassword, email: email, secretKey: secretKey,
            blindScalar: blindScalar, evaluatedElement: started.evaluated_element, serverPublicKey: started.server_public_key
        ) else { throw Refusal(message: passwordChangeNotPrepared) }
        let finish = OpaqueChangePasswordFinishIn(
            ceremony_id: started.ceremony_id,
            ke3: TnoCrypto.b64uEncode(finished.ke3),
            cred_version: started.cred_version,
            opaque_record: credential.record,
            wrapped_user_keys: credential.wrappedUserKeys,
            wrapped_vk_journal: credential.wrappedVkJournal
        )
        return (finish, credential)
    }

    /// The change-email fields of such a login: one `POST /auth/opaque/reauth/start` with the
    /// password blinded proves the current password and returns the next-version evaluation; the
    /// record is rebuilt here under `newEmail` (already in its stored form, `storedEmail`).
    static func emailChange(
        email: String, newEmail: String, password: String, secretKey: String?, vaultKeys: VaultKeysOut,
        start: (String, String) async throws -> OpaqueProofStartOut
    ) async throws -> (Proof, OpaqueRebindRequest) {
        let state = try TnoCrypto.opaqueClientStartLogin(password: password, userIdentity: identity(email), secretKey: secretKey)
        let (blindScalar, blinded) = try TnoCrypto.oprfBlindRandom(password: password, secretKey: secretKey)
        let started = try await start(TnoCrypto.b64uEncode(state.ke1), TnoCrypto.b64uEncode(blinded))
        guard let finished = try? TnoCrypto.opaqueClientFinishLogin(state, ke2: try TnoCrypto.b64uDecode(started.ke2)) else {
            throw wrongPasswordError
        }
        guard let version = started.cred_version, let evaluated = started.evaluated_element,
              let serverKey = started.server_public_key,
              let credential = try? rebuild(
                  vaultKeys: vaultKeys, oldMuk: finished.muk, password: password, email: newEmail, secretKey: secretKey,
                  blindScalar: blindScalar, evaluatedElement: evaluated, serverPublicKey: serverKey
              )
        else { throw Refusal(message: emailChangeNotPrepared) }
        return (
            Proof(ceremonyId: started.ceremony_id, ke3: TnoCrypto.b64uEncode(finished.ke3)),
            OpaqueRebindRequest(cred_version: version, opaque_record: credential.record,
                                wrapped_user_keys: credential.wrappedUserKeys, wrapped_vk_journal: credential.wrappedVkJournal)
        )
    }

    /// The address as the server stores it (trimmed, NFC, lowercased): a rebound record is built
    /// for exactly that, and the server refuses one sent in any other form.
    static func storedEmail(_ email: String) -> String {
        email.trimmingCharacters(in: .whitespacesAndNewlines).precomposedStringWithCanonicalMapping.lowercased()
    }
}
