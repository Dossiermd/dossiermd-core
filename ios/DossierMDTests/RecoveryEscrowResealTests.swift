import XCTest
@testable import DossierMD

// TWIN: Android `CustodyHardeningTest.anOutOfDateRecoveryCopyIsSealedAgainUnderThePinnedKey` ↔ web
// `vaultCustody.test.ts` "resealStaleRecoveryCopies". An email change marks a family's 72-hour
// recovery copy out of date; the next unlock seals it again under the current address.
final class RecoveryEscrowResealTests: XCTestCase {
    private let family = "11111111-2222-4333-8444-5555555555b1"

    private func keys(stale: Bool) -> VaultKeysOut {
        VaultKeysOut(
            user_id: "00000000-0000-4000-8000-0000000000f3",
            has_secret_key: false,
            family_keys: [
                FamilyMemberKeyOut(
                    family_id: family,
                    key_epoch: 1,
                    strict_tno: false,
                    recovery_escrow_active: true,
                    recovery_escrow_stale: stale,
                    wrapped_vk: ""
                ),
            ],
            vault_epoch: [:]
        )
    }

    func testNothingIsAskedOrSentWhenNoCopyIsOutOfDate() async {
        var asked = false
        var sent: [StrictTnoIn] = []
        let n = await VaultCustody.resealStaleRecoveryCopies(
            keys(stale: false),
            baseURL: URL(string: "https://reseal.example.test/")!,
            email: { "new@example.test" },
            pubRecovery: { asked = true; return nil },
            send: { sent.append($0) }
        )
        XCTAssertEqual(n, 0)
        XCTAssertFalse(asked)
        XCTAssertTrue(sent.isEmpty)
    }

    func testNothingIsSentForAnUnpinnedKeyOrAFamilyThisDeviceHasNotOpened() async throws {
        defer { VaultCustody.clearAll(); VaultCustody.resetPinsForTest() }
        VaultCustody.clearAll(); VaultCustody.resetPinsForTest()
        let url = URL(string: "https://reseal.example.test/")!
        let issuer = try TnoCrypto.ed25519PublicKeyFromSeed(Data((0..<32).map { UInt8($0 + 41) }))
        let pinned = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 51) })).publicKey
        let other = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 52) })).publicKey
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(url), issuerPublicKey: issuer, pubRecovery: pinned)
        var sent: [StrictTnoIn] = []
        for key in [other, pinned] {
            let n = await VaultCustody.resealStaleRecoveryCopies(
                keys(stale: true),
                baseURL: url,
                email: { "new@example.test" },
                pubRecovery: { TnoCrypto.b64uEncode(key) },
                send: { sent.append($0) }
            )
            XCTAssertEqual(n, 0)
        }
        XCTAssertTrue(sent.isEmpty)
    }
}
