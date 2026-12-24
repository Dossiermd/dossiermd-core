import Foundation
import XCTest
@testable import DossierMD

/// What a stubbed server needs to answer the sign-in the app now performs: the server-key pin
/// check (`GET /auth/vault-epoch`), the OPAQUE exchange (`/auth/opaque/login/start` then
/// `/finish`) and the key bundle read (`GET /auth/vault-keys`). Nothing here stubs the legacy
/// `/auth/login`, which the app no longer calls.
///
/// A stub cannot run the server half of OPAQUE, so the client's randomness is fixed
/// (`DossierMDRepository.opaqueLoginRandomnessForTest`, DEBUG builds only) to the recorded
/// transcript of tests/fixtures/tno_crypto_vectors_v1.json (`opaque_rfc9807_v2.argon2id`): that
/// transcript's KE2 is then a valid answer to the KE1 the app sends for `email` / `password` /
/// `secretKey`, and to no other credentials — a different password fails the KE2 check on the
/// device, exactly as a wrong password does against a real server.
enum OpaqueLoginStub {
    private final class BundleAnchor {}

    private struct Vectors: Decodable {
        struct Case: Decodable {
            let password: String
            let secret_key: String?
            let user_identity: String
            let login_blind: String
            let client_nonce: String
            let client_eph_priv: String
            let ke2: String
            let user_id: String
        }
        struct Opaque: Decodable { let argon2id: Case }
        let opaque_rfc9807_v2: Opaque
    }

    private static let lock = NSLock()
    private static var loaded: Vectors.Case?
    private static var epochJson = "{}"

    private static func vectors() throws -> Vectors.Case {
        lock.lock(); defer { lock.unlock() }
        if let loaded { return loaded }
        let url = try XCTUnwrap(Bundle(for: BundleAnchor.self).url(forResource: "tno_crypto_vectors_v1", withExtension: "json"))
        let parsed = try JSONDecoder().decode(Vectors.self, from: Data(contentsOf: url)).opaque_rfc9807_v2.argon2id
        loaded = parsed
        return parsed
    }

    /// The only credentials the stubbed exchange accepts.
    static var email: String { (try? vectors().user_identity) ?? "" }
    static var password: String { (try? vectors().password) ?? "" }
    static var secretKey: String? { try? vectors().secret_key }

    /// Pin a throwaway issuer for `baseURL` (as a person confirming a first-use fingerprint would),
    /// sign a current epoch with it, and fix the client's OPAQUE randomness to the recorded
    /// transcript. Call before the sign-in; `disarm()` afterwards.
    /// `epochOffsetSec` moves the epoch's window away from this device's clock (a wrong device clock).
    static func arm(baseURL: URL = Network.baseURL, epochOffsetSec: Int64 = 0) throws {
        let recorded = try vectors()
        let issuerSeed = Data((0..<32).map { UInt8($0 + 101) })
        let issuerPub = try TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        let epochPk = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 + 131) })).publicKey
        let now = UInt64(Int64(Date().timeIntervalSince1970) + epochOffsetSec)
        let issued = now - 60, expires = now + 3540
        let kid = "eplogin000000001"
        var issuedBe = issued.bigEndian, expiresBe = expires.bigEndian
        let message = Data("dm-grant-epoch-v1|".utf8) + Data(kid.utf8)
            + Data(bytes: &issuedBe, count: 8) + Data(bytes: &expiresBe, count: 8) + epochPk
        let signature = try TnoCrypto.ed25519Sign(issuerSeed, message)
        let epoch: [String: Any] = [
            "kid": kid,
            "issued_at": issued,
            "expires_at": expires,
            "public_key": TnoCrypto.b64uEncode(epochPk),
            "issuer_public_key": TnoCrypto.b64uEncode(issuerPub),
            "signature": TnoCrypto.b64uEncode(signature),
        ]
        let encoded = String(decoding: try JSONSerialization.data(withJSONObject: epoch, options: [.sortedKeys]), as: UTF8.self)
        VaultCustody.resetPinsForTest()
        try VaultCustody.confirmServerKeyPin(
            origin: VaultCustody.canonicalOrigin(baseURL), issuerPublicKey: issuerPub, pubRecovery: nil
        )
        lock.lock(); epochJson = encoded; lock.unlock()
        DossierMDRepository.opaqueLoginRandomnessForTest = (
            blind: TnoCrypto.BigUInt(hex: recorded.login_blind),
            nonce: try TnoCrypto.hexToBytes(recorded.client_nonce),
            ephPriv: TnoCrypto.BigUInt(hex: recorded.client_eph_priv)
        )
    }

    static func disarm() {
        DossierMDRepository.opaqueLoginRandomnessForTest = nil
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
    }

    private static var epoch: String { lock.lock(); defer { lock.unlock() }; return epochJson }

    /// `GET /auth/vault-epoch`.
    static var vaultEpochBody: String {
        #"{"epoch":\#(epoch),"pub_recovery":null,"recovery_escrow_enabled":false,"tno_mode":"enforce"}"#
    }

    /// `POST /auth/opaque/login/start`: the recorded KE2.
    static var loginStartBody: String {
        let ke2 = (try? TnoCrypto.b64uEncode(TnoCrypto.hexToBytes(vectors().ke2))) ?? ""
        return #"{"ceremony_id":"ceremony-login-1","ke2":"\#(ke2)"}"#
    }

    /// `GET /auth/vault-keys`: an account with no family keys yet (nothing to unwrap).
    static var vaultKeysBody: String {
        let userId = (try? vectors().user_id) ?? ""
        return #"{"user_id":"\#(userId)","has_secret_key":true,"vault_epoch":\#(epoch)}"#
    }
}

extension MainViewModel {
    /// `login` with the one set of credentials the stubbed OPAQUE exchange accepts.
    func loginStubbed() {
        login(OpaqueLoginStub.email, OpaqueLoginStub.password, secretKey: OpaqueLoginStub.secretKey)
    }
}

extension DossierMDRepository {
    /// `login` with the one set of credentials the stubbed OPAQUE exchange accepts.
    func loginStubbed() async throws -> LoginOutcome {
        try await login(email: OpaqueLoginStub.email, password: OpaqueLoginStub.password, secretKey: OpaqueLoginStub.secretKey)
    }
}
