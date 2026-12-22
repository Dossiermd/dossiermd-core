import Foundation

/// "Check your recovery phrase". A zero-standing-key family's phrase is checked HERE, against
/// the family's recovery wrap, and never sent; only a legacy family (no wrap served) asks the
/// server, which already holds that family's key. Twins: web `lib/opaqueAccount.ts`
/// `checkRecoveryPhrase` ↔ Android `security/RecoveryCheck.kt`.
func checkRecoveryPhrase(api: ApiService, familyId: String, phrase: String) async throws -> RecoveryVerifyResponse {
    let wrap = try await api.recoveryPhraseWrap(familyId)
    guard let served = wrap.recovery_wrapped else {
        return try await api.verifyRecoveryPhrase(familyId, RecoveryVerifyRequest(phrase: phrase))
    }
    let wrapped = try TnoCrypto.b64uDecode(served)
    guard wrapped.count == TnoCrypto.recoveryWrapV4BlobLen, wrapped.first == TnoCrypto.recoveryWrapV4Version else {
        throw TnoCryptoError.invalidInput("invalid v4 recovery wrap blob")
    }
    // Argon2id: off the main actor.
    let pubVault = wrap.pub_vault
    let valid = await Task.detached { () -> Bool in
        guard var bundle = try? TnoCrypto.unwrapRecoveryKeyV4(recoveryKey: phrase, familyId: familyId, blob: wrapped) else {
            return false
        }
        // A phrase that opens a stale wrap would not restore this family's keys: not "correct".
        let matches = vaultSeedMatches(bundle, pubVault)
        bundle.resetBytes(in: 0..<bundle.count)
        return matches
    }.value
    return RecoveryVerifyResponse(valid: valid, well_formed: true)
}
