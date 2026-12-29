import Foundation
@testable import DossierMD

/// Holds a throwaway set of family keys on this device, as a signed-in member's phone does, so a
/// test can create a sealed link or schedule password. TWIN: Android `storeTestFamilyKeys`.
/// The keys are pinned to a server of their own, so no request in the test carries them.
/// Call `clearTestFamilyKeys()` in `tearDown`.
func storeTestFamilyKeys(_ familyId: String) throws {
    let server = URL(string: "https://sealed-share-fixture.test/")!
    let issuerSeed = Data((0..<32).map { UInt8($0 + 11) })
    let issuer = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
    let epochKey = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 22) })).publicKey
    let now = UInt64(Date().timeIntervalSince1970)
    let kid = "epsealed00000001"
    var issued = (now - 60).bigEndian, expires = (now + 3540).bigEndian
    let message = Data("dm-grant-epoch-v1|".utf8) + Data(kid.utf8)
        + Data(bytes: &issued, count: 8) + Data(bytes: &expires, count: 8) + epochKey
    let epoch = TnoCrypto.SignedGrantEpochWire(
        kid: kid, issuedAt: now - 60, expiresAt: now + 3540,
        publicKeyB64u: TnoCrypto.b64uEncode(epochKey),
        issuerPublicKeyB64u: TnoCrypto.b64uEncode(issuer),
        signatureB64u: TnoCrypto.b64uEncode(try TnoCrypto.ed25519Sign(issuerSeed, message))
    )
    try VaultCustody.confirmServerKeyPin(
        origin: VaultCustody.canonicalOrigin(server), issuerPublicKey: issuer, pubRecovery: nil
    )
    try VaultCustody.storeBundles(
        [TnoCrypto.VaultKeyBundle(
            familyId: familyId, keyEpoch: 1, dkStandard: Data(repeating: 0x33, count: 32), dkPrivate: nil,
            privVaultSeed: Data(repeating: 0x44, count: 32), privVaultPrivateSeed: nil
        )],
        epoch: epoch, appLockEnabled: true, baseURL: server
    )
}

/// Forget the keys and the pin `storeTestFamilyKeys` left on this device.
func clearTestFamilyKeys() {
    VaultCustody.clearAll()
    VaultCustody.resetPinsForTest()
}
