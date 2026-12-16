import XCTest
@testable import DossierMD

/// The key-commitment twin: `Security/KeyCommitment.swift` ↔ `app/security/key_commitment.py` ↔
/// web `lib/keyCommitment.ts` ↔ Android `security/KeyCommitment.kt`. Every suite reads the ONE
/// fixture `tests/fixtures/key_commitments_v1.json` (a test-bundle resource in `ios/project.yml`).
final class KeyCommitmentTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Vector: Decodable {
            let family_id: String
            let epoch: Int
            let dk_standard: String
            let dk_private: String
            let kc_std: String
            let kc_priv: String
        }
        let version: Int
        let vectors: [Vector]
    }

    private func fixture() throws -> Fixture {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "key_commitments_v1", withExtension: "json"))
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
    }

    func testEveryFixtureVectorMatchesBothSlots() throws {
        let f = try fixture()
        XCTAssertEqual(f.version, 1)
        XCTAssertFalse(f.vectors.isEmpty)
        for v in f.vectors {
            let dkStd = try TnoCrypto.hexToBytes(v.dk_standard)
            let dkPriv = try TnoCrypto.hexToBytes(v.dk_private)
            let kcStd = try KeyCommitment.commitStandard(dkStd, familyId: v.family_id, epoch: v.epoch)
            let kcPriv = try KeyCommitment.commitPrivate(dkPriv, familyId: v.family_id, epoch: v.epoch)
            XCTAssertEqual(TnoCrypto.bytesToHex(kcStd), v.kc_std, "kc_std \(v.family_id) epoch \(v.epoch)")
            XCTAssertEqual(TnoCrypto.bytesToHex(kcPriv), v.kc_priv, "kc_priv \(v.family_id) epoch \(v.epoch)")
            XCTAssertEqual(kcStd.count, KeyCommitment.commitmentLen)
        }
    }

    func testTheTwoSlotsAreDomainSeparated() throws {
        let v = try XCTUnwrap(try fixture().vectors.first)
        let key = try TnoCrypto.hexToBytes(v.dk_standard)
        XCTAssertNotEqual(
            try KeyCommitment.commitStandard(key, familyId: v.family_id, epoch: v.epoch),
            try KeyCommitment.commitPrivate(key, familyId: v.family_id, epoch: v.epoch)
        )
    }

    func testRefusesAWrongKeyLengthEpochOrFamilyId() throws {
        let fid = "6f1c2a3e-8b4d-4c5e-9f60-7a8b9c0d1e2f"
        let key = Data(repeating: 7, count: 32)
        XCTAssertThrowsError(try KeyCommitment.commitStandard(Data(repeating: 7, count: 31), familyId: fid, epoch: 1))
        XCTAssertThrowsError(try KeyCommitment.commitPrivate(Data(repeating: 7, count: 33), familyId: fid, epoch: 1))
        XCTAssertThrowsError(try KeyCommitment.commitStandard(key, familyId: fid, epoch: 0))
        XCTAssertThrowsError(try KeyCommitment.commitStandard(key, familyId: fid, epoch: 65_536))
        XCTAssertThrowsError(try KeyCommitment.commitStandard(key, familyId: "not-a-uuid", epoch: 1))
        XCTAssertNoThrow(try KeyCommitment.commitStandard(key, familyId: fid, epoch: 65_535))
    }
}
