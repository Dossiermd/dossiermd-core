import Foundation

// Password reset for a login whose password is never sent to the server.
// TWIN: web `web/src/lib/opaqueAccount.ts` `startOpaqueReset` / `bundleMatchesVault` and
// `vaultCustody.ts` `buildOpaqueCredential` / `sealFamilyKeyToMember`. Used with an opened reset
// link (`Screens/ResetPasswordScreen.swift`) and by the 72-hour recovery's finish
// (`Data/RecoveryEscrowDevice.swift`).

/// The reset's authority: the mailed link's token, or a released 72-hour recovery's grant.
enum ResetAuthority {
    case resetToken(String)
    case recoveryGrant(String)

    var reset_token: String? { if case .resetToken(let t) = self { return t }; return nil }
    var recovery_grant: String? { if case .recoveryGrant(let g) = self { return g }; return nil }
}

/// TWIN: web `opaqueAccount.ts` `RECOVERY_PHRASE_MISMATCH` (also its copy for a released bundle
/// that does not match the family's published vault key).
let RECOVERY_PHRASE_MISMATCH = "That recovery phrase doesn't match this family."

/// A thrown sentence that is the user's copy as-is (the web screens show `err.message`).
struct OpaqueResetRefusal: Error, LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

/// Whether a recovered bundle's vault seed is the one behind the family's published vault key.
/// TWIN: web `opaqueAccount.ts` `bundleMatchesVault`.
func bundleMatchesVault(_ bundle: Data, _ family: ResetFamilyOut) -> Bool {
    vaultSeedMatches(bundle, family.pub_vault)
}

/// This family's key bundle, opened on the device with its recovery phrase (Argon2id: call it off the
/// main thread). TWIN: web `recoverFamilyBundleFromPhrase`.
func recoverFamilyBundleFromPhrase(_ family: ResetFamilyOut, _ phrase: String) throws -> Data {
    guard let served = family.recovery_wrapped, let wrapped = try? TnoCrypto.b64uDecode(served),
          let bundle = try? TnoCrypto.unwrapRecoveryKeyV4(recoveryKey: phrase, familyId: family.family_id, blob: wrapped),
          bundleMatchesVault(bundle, family)
    else { throw OpaqueResetRefusal(message: RECOVERY_PHRASE_MISMATCH) }
    return bundle
}

/// Whether a bundle's vault seed derives `pubVault` (base64url); false when there is none.
func vaultSeedMatches(_ bundle: Data, _ pubVault: String?) -> Bool {
    guard let pubVault, bundle.count == 64 || bundle.count == 128,
          let published = try? TnoCrypto.b64uDecode(pubVault) else { return false }
    let raw = Data(bundle)
    let seed = Data(raw[32..<64])
    guard let kp = try? TnoCrypto.xwingKeygenDerand(seed) else { return false }
    return TnoCrypto.constantTimeEqual(kp.publicKey, published)
}

/// A reset in progress: a whole new credential built here for the new password (the old
/// password-derived key is lost with the old password, so the key pair is new). It lives in this
/// object's memory only; `discard` ends it. TWIN: web `OpaqueResetCeremony`.
final class OpaqueResetCeremony {
    let families: [ResetFamilyOut]
    private let api: ApiService
    private let email: String
    private let authority: ResetAuthority
    private let started: OpaqueResetStartOut
    private var credential: Credential?

    fileprivate struct Credential {
        let registrationRecord: Data
        let pubUserKem: Data
        let pubUserSign: Data
        let wrappedUserKeys: Data
        let wrappedVkJournal: Data
        let ed25519Seed: Data
    }

    fileprivate init(api: ApiService, email: String, authority: ResetAuthority, started: OpaqueResetStartOut, credential: Credential) {
        self.api = api
        self.email = email
        self.authority = authority
        self.started = started
        self.credential = credential
        self.families = started.families
    }

    /// Wipe the keys built for this reset; nothing of it was sent.
    func discard() { credential = nil }

    /// Recover each family's key with its typed phrase (family id → phrase), then finish.
    func finish(phrases: [String: String]) async throws -> OpaqueResetOut {
        var bundles: [String: Data] = [:]
        for family in families {
            let phrase = phrases[family.family_id] ?? ""
            if phrase.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { continue }
            bundles[family.family_id] = try recoverFamilyBundleFromPhrase(family, phrase)
        }
        return try await finish(bundles)
    }

    /// Finish with the family key bundles recovered so far (family id → raw bundle, 64 or 128
    /// bytes). A family left out stays "waiting for a family owner to share access", unless this
    /// login is its only key holder, which the server refuses (`recovery_key_required`).
    func finish(_ bundles: [String: Data]) async throws -> OpaqueResetOut {
        guard let credential else {
            // Same shape as web's local ApiError: a DossierMD-style `reset_unavailable` refusal.
            throw ApiError.http(status: 400,
                                body: #"{"detail":{"code":"reset_unavailable","message":"This reset has ended. Start again."}}"#,
                                contentType: "application/json")
        }
        var familyKeys: [ResetFamilyKeyIn] = []
        for family in started.families {
            guard let bundle = bundles[family.family_id] else { continue }
            guard let challenge = family.possession_challenge, bundleMatchesVault(bundle, family) else {
                throw OpaqueResetRefusal(message: RECOVERY_PHRASE_MISMATCH)
            }
            // sealFamilyKeyToMember: AAD `fmk:v3:<family>:<user>:<epoch>`, signature over
            // `dm-fmk-sig-v3|<aad>|<wrapped>` with the NEW login's signing key.
            let aad = Data("fmk:v3:\(family.family_id):\(started.user_id):\(family.key_epoch)".utf8)
            let wrappedVk = try TnoCrypto.wrapKeyToXwing(recipientPubKey: credential.pubUserKem, secretBytes: bundle, aad: aad)
            let signature = try TnoCrypto.ed25519Sign(
                credential.ed25519Seed, Data("dm-fmk-sig-v3|".utf8) + aad + Data("|".utf8) + wrappedVk
            )
            let raw = Data(bundle)
            let proof = try TnoCrypto.resetPossessionProof(
                possessionChallenge: try TnoCrypto.b64uDecode(challenge),
                privVaultSeed: Data(raw[32..<64]),
                familyId: family.family_id,
                userId: started.user_id,
                keyEpoch: family.key_epoch,
                pubUserKem: credential.pubUserKem,
                wrappedVk: wrappedVk
            )
            familyKeys.append(ResetFamilyKeyIn(
                family_id: family.family_id,
                key_epoch: family.key_epoch,
                wrapped_vk: TnoCrypto.b64uEncode(wrappedVk),
                signature: TnoCrypto.b64uEncode(signature),
                possession_proof: TnoCrypto.b64uEncode(proof)
            ))
        }
        let out = try await api.opaqueResetFinish(OpaqueResetFinishIn(
            ceremony_id: started.ceremony_id,
            email: email,
            cred_version: started.cred_version,
            opaque_record: TnoCrypto.b64uEncode(credential.registrationRecord),
            has_secret_key: false,
            pub_user_kem: TnoCrypto.b64uEncode(credential.pubUserKem),
            pub_user_sign: TnoCrypto.b64uEncode(credential.pubUserSign),
            wrapped_user_keys: TnoCrypto.b64uEncode(credential.wrappedUserKeys),
            wrapped_vk_journal: TnoCrypto.b64uEncode(credential.wrappedVkJournal),
            family_keys: familyKeys,
            reset_token: authority.reset_token,
            recovery_grant: authority.recovery_grant
        ))
        discard()
        return out
    }
}

/// Start a password reset: blind the NEW password, ask `POST /auth/opaque/reset/start`, and
/// build the new credential here. The authority is checked, not spent, until `finish`. The caller
/// has verified the server's keys against the pin first (web `verifyServerKeys`).
/// TWIN: web `opaqueAccount.ts` `startOpaqueReset` + `vaultCustody.ts` `buildOpaqueCredential`.
func startOpaqueReset(api: ApiService, email: String, authority: ResetAuthority, newPassword: String) async throws -> OpaqueResetCeremony {
    let cleanEmail = email.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let (blindScalar, blindedElement) = try TnoCrypto.oprfBlind(password: newPassword)
    let started = try await api.opaqueResetStart(OpaqueResetStartIn(
        email: cleanEmail,
        blinded_element: TnoCrypto.b64uEncode(blindedElement),
        reset_token: authority.reset_token,
        recovery_grant: authority.recovery_grant
    ))
    let (registrationRecord, muk) = try TnoCrypto.opaqueClientFinishRegistration(
        password: newPassword,
        blindScalar: blindScalar,
        evaluatedElement: try TnoCrypto.b64uDecode(started.evaluated_element),
        serverPublicKey: try TnoCrypto.b64uDecode(started.server_public_key),
        userIdentity: cleanEmail
    )
    let xwingSeed = TnoCrypto.randomBytes(32)
    let ed25519Seed = TnoCrypto.randomBytes(32)
    let vkJournal = TnoCrypto.randomBytes(32)
    let kp = try TnoCrypto.xwingKeygenDerand(xwingSeed)
    let credential = OpaqueResetCeremony.Credential(
        registrationRecord: registrationRecord,
        pubUserKem: kp.publicKey,
        pubUserSign: try TnoCrypto.ed25519PublicKeyFromSeed(ed25519Seed),
        wrappedUserKeys: try TnoCrypto.wrapUserPrivateBundle(muk: muk, xwingSeed: xwingSeed, ed25519Seed: ed25519Seed, userId: started.user_id),
        wrappedVkJournal: try TnoCrypto.wrapVkJournal(muk: muk, vkJournal: vkJournal, userId: started.user_id),
        ed25519Seed: ed25519Seed
    )
    return OpaqueResetCeremony(api: api, email: cleanEmail, authority: authority, started: started, credential: credential)
}
