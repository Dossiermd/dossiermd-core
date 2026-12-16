import Foundation

// Per-epoch key commitments for a `tno_v3` family (design section 5.2). The server holds no
// family key, so the device that makes a family's keys sends a commitment to each slot at
// sign-up; the server later checks every key bundle against them without learning a key.
//
//     kc = HMAC-SHA256(HKDF-SHA256(key, salt = none, info = label, L = 32), fid || epoch)
//
// `label` is `dm-kc-v1|std` (dk_standard) or `dm-kc-v1|priv` (dk_private), `fid` the family id
// as 16 raw UUID bytes (RFC 4122 order) and `epoch` an unsigned 16-bit big-endian number.
// HKDF with no salt uses HashLen zero bytes (RFC 5869), which HMAC treats exactly like the
// empty salt `TnoCrypto.hkdfSha256` passes.
//
// TWIN: app/security/key_commitment.py (`commit_standard`/`commit_private`, the reference) ↔
// web `web/src/lib/keyCommitment.ts` ↔ Android
// `android/app/src/main/java/com/dossiermd/security/KeyCommitment.kt`. All read
// `tests/fixtures/key_commitments_v1.json` (KeyCommitmentTests.swift here).
//
// SECURITY: the keys and the commitments live in memory only; never log either.
enum KeyCommitment {
    static let commitmentLen = 32
    private static let keyLen = 32
    private static let labelStandard = Data("dm-kc-v1|std".utf8)
    private static let labelPrivate = Data("dm-kc-v1|priv".utf8)

    /// The commitment to a family's standard-slot key at `epoch`.
    static func commitStandard(_ dkStandard: Data, familyId: String, epoch: Int) throws -> Data {
        try commit(label: labelStandard, key: dkStandard, familyId: familyId, epoch: epoch)
    }

    /// The commitment to a family's private-slot key at `epoch`.
    static func commitPrivate(_ dkPrivate: Data, familyId: String, epoch: Int) throws -> Data {
        try commit(label: labelPrivate, key: dkPrivate, familyId: familyId, epoch: epoch)
    }

    private static func commit(label: Data, key: Data, familyId: String, epoch: Int) throws -> Data {
        guard key.count == keyLen else { throw TnoCryptoError.invalidInput("a family key is 32 bytes") }
        guard (1...0xFFFF).contains(epoch) else {
            throw TnoCryptoError.invalidInput("key epoch must fit an unsigned 16-bit number, from 1")
        }
        guard let uuid = UUID(uuidString: familyId) else {
            throw TnoCryptoError.invalidInput("bad family id")
        }
        let fid = withUnsafeBytes(of: uuid.uuid) { Data($0) }
        let message = fid + Data([UInt8((epoch >> 8) & 0xFF), UInt8(epoch & 0xFF)])
        let macKey = TnoCrypto.hkdfSha256(ikm: key, salt: nil, info: label, length: 32)
        return TnoCrypto.hmacSha256(key: macKey, data: message)
    }
}
