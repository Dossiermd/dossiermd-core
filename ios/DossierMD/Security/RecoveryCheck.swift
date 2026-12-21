import Foundation

/// "Check your recovery phrase". A zero-standing-key family's phrase is checked HERE, against
/// the family's recovery wrap, and never sent; only a legacy family (no wrap served) asks the
/// server, which already holds that family's key. Twins: web `lib/opaqueAccount.ts`
/// `checkRecoveryPhrase` ↔ Android `security/RecoveryCheck.kt`.
func checkRecoveryPhrase(api: ApiService, familyId: String, phrase: String) async throws -> RecoveryVerifyResponse {
    guard let served = try await api.recoveryPhraseWrap(familyId).recovery_wrapped else {
        return try await api.verifyRecoveryPhrase(familyId, RecoveryVerifyRequest(phrase: phrase))
    }
    let wrapped = try TnoCrypto.b64uDecode(served)
    guard wrapped.count == TnoCrypto.recoveryWrapV4BlobLen, wrapped.first == TnoCrypto.recoveryWrapV4Version else {
        throw TnoCryptoError.invalidInput("invalid v4 recovery wrap blob")
    }
    // Argon2id: off the main actor.
    let opened = await Task.detached {
        (try? TnoCrypto.unwrapRecoveryKeyV4(recoveryKey: phrase, familyId: familyId, blob: wrapped)) != nil
    }.value
    return RecoveryVerifyResponse(valid: opened, well_formed: true)
}
