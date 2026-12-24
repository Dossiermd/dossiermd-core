import Foundation
@testable import DossierMD

/// Where a password change is sent; what it answers is what these tests are about.
let CHANGE_PASSWORD_PATH = "/auth/opaque/change-password/finish"

/// Requests, password changes and email changes that are already proven, so a test covers how they are
/// sent without an OPAQUE server. `TnoCryptoTwinTests` covers the exchange itself.
/// TWIN: Android PreparedChanges.kt.
extension ApiService {
    @discardableResult
    func provingPasswords() -> Self {
        preparedProofForTest = OpaqueAccount.Proof(ceremonyId: "reauth-1", ke3: "AA")
        return self
    }
}

extension DossierMDRepository {
    func changePasswordForTest(deadline: TimeInterval = OfflinePolicy.formWriteDeadline) async throws {
        preparedPasswordChangeForTest = (
            VaultKeysOut(user_id: "user-1", has_secret_key: false, vault_epoch: [:]),
            OpaqueChangePasswordFinishIn(ceremony_id: "change-1", ke3: "AA", cred_version: 1,
                                         opaque_record: "AA", wrapped_user_keys: "AA"),
            OpaqueAccount.Credential(record: "AA", wrappedUserKeys: "AA", wrappedVkJournal: "AA", muk: Data(count: 32))
        )
        try await changeOpaquePassword(
            email: "robert@example.com", current: "the-current-one", next: "a-new-password-123", deadline: deadline
        ) { SecondFactor(totpCode: nil, passkey: nil) }
    }
}
