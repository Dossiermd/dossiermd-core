import Foundation

/// "Check your recovery phrase": whether the phrase opens the family's current keys. It is checked
/// HERE, against the family's recovery wrap, and never sent. Twins: web `lib/opaqueAccount.ts`
/// `checkRecoveryPhrase` ↔ Android `security/RecoveryCheck.kt`.
func checkRecoveryPhrase(api: ApiService, familyId: String, phrase: String) async throws -> Bool {
    let wrap = try await api.recoveryPhraseWrap(familyId)
    let wrapped = try TnoCrypto.b64uDecode(wrap.recovery_wrapped)
    guard wrapped.count == TnoCrypto.recoveryWrapV4BlobLen, wrapped.first == TnoCrypto.recoveryWrapV4Version else {
        throw TnoCryptoError.invalidInput("invalid v4 recovery wrap blob")
    }
    // Argon2id: off the main actor.
    let pubVault = wrap.pub_vault
    return await Task.detached { () -> Bool in
        guard var bundle = try? TnoCrypto.unwrapRecoveryKeyV4(recoveryKey: phrase, familyId: familyId, blob: wrapped) else {
            return false
        }
        // A phrase that opens a stale wrap would not restore this family's keys: not "correct".
        let matches = vaultSeedMatches(bundle, pubVault)
        bundle.resetBytes(in: 0..<bundle.count)
        return matches
    }.value
}
