import CryptoKit
import XCTest
@testable import DossierMD

/// Security-core tests for the offline vault. [VaultCodec] and
/// [OfflineVault] take an injected key + base dir, so the whole framing/AAD/file path — the
/// part that must never be wrong — runs here with a software AES key, no Keychain. Twin of
/// android OfflineVaultCodecTest.kt; follows the [PinLockTests] pattern.
final class OfflineVaultCodecTests: XCTestCase {
    private var tmp: URL!

    // Fixed software key: the codec doesn't care where the key comes from (the app injects
    // the Keychain-held key via VaultKey).
    private let key = SymmetricKey(data: Data((0 ..< 32).map { UInt8($0) }))
    private let otherKey = SymmetricKey(data: Data((0 ..< 32).map { UInt8($0 + 1) }))

    private let aad = VaultCodec.aad("user-1", "family-1", "members")
    private let payload = Data(#"[{"id":"m1","display_name":"Ada"}]"#.utf8)

    override func setUpWithError() throws {
        tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("vault-test-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: tmp)
    }

    // --- codec --------------------------------------------------------------------------

    func testSealOpenRoundTrips() {
        let blob = VaultCodec.seal(key, payload, aad)
        XCTAssertEqual(payload, VaultCodec.open(key, blob, aad))
    }

    func testVersionByteLeadsTheBlob() {
        let blob = VaultCodec.seal(key, payload, aad)
        XCTAssertEqual(VaultCodec.VERSION, blob.first)
        // An unknown version must refuse to decrypt (dual-read is a deliberate future change).
        var bumped = blob
        bumped[bumped.startIndex] = 2
        XCTAssertNil(VaultCodec.open(key, bumped, aad))
    }

    func testAadMismatchFailsDecryption() {
        let blob = VaultCodec.seal(key, payload, aad)
        // A blob moved between users, families, or datasets must fail its GCM auth check.
        XCTAssertNil(VaultCodec.open(key, blob, VaultCodec.aad("user-2", "family-1", "members")))
        XCTAssertNil(VaultCodec.open(key, blob, VaultCodec.aad("user-1", "family-2", "members")))
        XCTAssertNil(VaultCodec.open(key, blob, VaultCodec.aad("user-1", "family-1", "records")))
    }

    func testTamperedCiphertextFailsDecryption() {
        let blob = VaultCodec.seal(key, payload, aad)
        var flipped = blob
        flipped[flipped.index(before: flipped.endIndex)] ^= 0x01
        XCTAssertNil(VaultCodec.open(key, flipped, aad))
        // Nonce tamper too (byte 1..12 is the nonce).
        var nonceFlip = blob
        nonceFlip[nonceFlip.index(nonceFlip.startIndex, offsetBy: 4)] ^= 0x01
        XCTAssertNil(VaultCodec.open(key, nonceFlip, aad))
        // And a wrong key.
        XCTAssertNil(VaultCodec.open(otherKey, blob, aad))
    }

    func testFreshNoncePerSeal() {
        // Two seals of the same payload differ (no equality oracle), yet both open.
        let a = VaultCodec.seal(key, payload, aad)
        let b = VaultCodec.seal(key, payload, aad)
        XCTAssertNotEqual(a, b)
        XCTAssertEqual(payload, VaultCodec.open(key, a, aad))
        XCTAssertEqual(payload, VaultCodec.open(key, b, aad))
    }

    func testMalformedBlobOpensToNilNotCrash() {
        XCTAssertNil(VaultCodec.open(key, Data(), aad))
        XCTAssertNil(VaultCodec.open(key, Data([VaultCodec.VERSION]), aad))
        XCTAssertNil(VaultCodec.open(key, Data(repeating: VaultCodec.VERSION, count: 13), aad))
    }

    // --- vault files --------------------------------------------------------------------

    private func vault() -> OfflineVault {
        OfflineVault(baseDir: tmp) { [key] in key }
    }

    func testVaultWriteReadRoundTripsWithSyncedAt() {
        let v = vault()
        v.setActiveScope("user-1", "family-1")
        let before = Int64(Date().timeIntervalSince1970 * 1000)
        v.write("user-1", "family-1", "members", #"[{"id":"m1"}]"#)
        let read = v.read("user-1", "family-1", "members")
        XCTAssertNotNil(read)
        XCTAssertEqual(#"[{"id":"m1"}]"#, read?.json)
        XCTAssertTrue(read!.syncedAt >= before, "manifest synced_at should be stamped")
        // A dataset that was never written reads as absent.
        XCTAssertNil(v.read("user-1", "family-1", "records"))
    }

    func testVaultRewriteReplacesAtomically() throws {
        let v = vault()
        v.setActiveScope("user-1", "family-1")
        v.write("user-1", "family-1", "members", "old")
        v.write("user-1", "family-1", "members", "new")
        XCTAssertEqual("new", v.read("user-1", "family-1", "members")?.json)
        // No stray temp file left behind.
        let dir = tmp.appendingPathComponent("user-1").appendingPathComponent("family-1")
        let leftovers = try FileManager.default.contentsOfDirectory(atPath: dir.path)
        XCTAssertTrue(leftovers.allSatisfy { !$0.hasSuffix(".tmp") })
    }

    func testFileCopiedBetweenUsersIsUnreadable() throws {
        let v = vault()
        v.setActiveScope("user-1", "family-1")
        v.write("user-1", "family-1", "members", "secret")
        // Simulate an attacker (or bug) copying the blob into another user's vault dir.
        let src = tmp.appendingPathComponent("user-1").appendingPathComponent("family-1")
            .appendingPathComponent("members.bin")
        let dst = tmp.appendingPathComponent("user-2").appendingPathComponent("family-1")
            .appendingPathComponent("members.bin")
        try FileManager.default.createDirectory(
            at: dst.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        try FileManager.default.copyItem(at: src, to: dst)
        XCTAssertNil(v.read("user-2", "family-1", "members"),
                     "cross-user copy must fail its AAD binding")
    }

    func testWipeRemovesOneUserAndWipeAllRemovesEverything() {
        let v = vault()
        v.setActiveScope("user-2", "family-9")
        v.write("user-2", "family-9", "members", "b")
        v.setActiveScope("user-1", "family-1")
        v.write("user-1", "family-1", "members", "a")
        v.wipe("user-1")
        XCTAssertNil(v.read("user-1", "family-1", "members"))
        XCTAssertNotNil(v.read("user-2", "family-9", "members"))
        XCTAssertNil(v.activeScope(), "wiping the active user clears the scope marker")
        v.wipeAll()
        XCTAssertNil(v.read("user-2", "family-9", "members"))
        XCTAssertFalse(FileManager.default.fileExists(atPath: tmp.path)
            && !((try? FileManager.default.contentsOfDirectory(atPath: tmp.path)) ?? []).isEmpty)
    }

    func testActiveScopeSurvivesReinstantiation() {
        vault().setActiveScope("user-1", "family-1")
        let scope = vault().activeScope()
        XCTAssertEqual("user-1", scope?.user)
        XCTAssertEqual("family-1", scope?.family)
    }
}
