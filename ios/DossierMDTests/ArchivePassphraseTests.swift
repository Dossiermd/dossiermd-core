import CryptoKit
import XCTest
@testable import DossierMD

/// `Data/ArchivePassphrase.swift` on `tests/fixtures/archive_unlock_v1.json`. TWINS: web
/// `archivePassphrase.test.ts`, Android `ArchivePassphraseTest.kt`.
final class ArchivePassphraseTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Archive: Decodable { let name: String; let typed: String; let key_text: String; let wrapped: String }
        struct Size: Decodable { let plain_bytes: Int; let wrapped_sha256: String }
        let archives: [Archive]
        let too_short: [String]
        let long_enough: [String]
        let salt: String
        let nonce_prefix: String
        let zip: Data
        let size_key: String
        let sizes: [Size]
    }

    private func fixture() throws -> Fixture {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "archive_unlock_v1", withExtension: "json"))
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
    }

    func testCharactersAreCountedAsTheServerCountsThem() throws {
        let fixture = try fixture()
        for typed in fixture.too_short { XCTAssertTrue(archivePassphraseTooShort(typed), typed) }
        for typed in fixture.long_enough + [""] { XCTAssertFalse(archivePassphraseTooShort(typed), typed) }
    }

    func testAPassphraseIsAcceptedAndReadAsTheServerDoes() throws {
        let fixture = try fixture()
        for archive in fixture.archives {
            XCTAssertTrue(archivePassphraseAccepted(archive.typed), archive.name)
            // By scalar: Swift calls differently composed letters equal.
            XCTAssertEqual(Array(archive.key_text.unicodeScalars), Array(canonicalPassphrase(archive.typed).unicodeScalars), archive.name)
        }
        let smile = "\u{1F600}"
        for typed in fixture.long_enough + [String(repeating: smile, count: 256)] { XCTAssertTrue(archivePassphraseAccepted(typed), typed) }
        let refused = [String(repeating: smile, count: 257), "abcd\0efgh", "abcd\tefgh", "abcd\nefgh", "abcdefgh\u{378}"]
        for typed in fixture.too_short + refused { XCTAssertFalse(archivePassphraseAccepted(typed), typed) }
    }

    private func hex(_ text: String) -> Data {
        let digits = Array(text)
        return Data(stride(from: 0, to: digits.count, by: 2).map { UInt8(String(digits[$0...($0 + 1)]), radix: 16)! })
    }

    func testProtectingMakesTheFileTheUnlockPageOpens() throws {
        let fixture = try fixture()
        let archive = try XCTUnwrap(fixture.archives.first)
        var out = fixture.zip
        try protectArchive(&out, passphrase: archive.typed, random: { self.hex($0 == 16 ? fixture.salt : fixture.nonce_prefix) })
        XCTAssertEqual(archive.wrapped, out.base64EncodedString())
    }

    func testFramesOfEverySizeMatchTheServer() throws {
        let fixture = try fixture()
        for size in fixture.sizes {
            var out = Data((0..<size.plain_bytes).map { UInt8($0 % 251) })
            try protectArchive(
                &out, passphrase: "", random: { self.hex($0 == 16 ? fixture.salt : fixture.nonce_prefix) },
                derive: { _, _ in self.hex(fixture.size_key) }
            )
            XCTAssertEqual(size.wrapped_sha256, SHA256.hash(data: out).map { String(format: "%02x", $0) }.joined(), "\(size.plain_bytes)")
            try openProtectedArchive(&out, passphrase: "any", derive: { _, _ in self.hex(fixture.size_key) })
            XCTAssertEqual(Data((0..<size.plain_bytes).map { UInt8($0 % 251) }), out, "\(size.plain_bytes)")
        }
    }

    func testOpeningTakesTheRightPassphraseAndAWholeFile() throws {
        let fixture = try fixture()
        let archive = try XCTUnwrap(fixture.archives.first)
        let wrapped = try XCTUnwrap(Data(base64Encoded: archive.wrapped))
        func opened(_ bytes: Data, _ typed: String) throws -> Data {
            var file = bytes
            try openProtectedArchive(&file, passphrase: typed)
            return file
        }
        XCTAssertEqual(fixture.zip, try opened(wrapped, archive.typed))
        XCTAssertEqual(fixture.zip, try opened(fixture.zip, ""))
        func refusal(_ bytes: Data, _ typed: String) -> String? {
            do { _ = try opened(bytes, typed); return nil } catch { return (error as? RepositoryError)?.message }
        }
        XCTAssertEqual("archive_passphrase_required", refusal(wrapped, ""))
        XCTAssertEqual("archive_passphrase_incorrect", refusal(wrapped, "not this one"))
        for bytes in [Data(wrapped.prefix(28)), Data(wrapped.dropLast()), wrapped + Data([1])] {
            XCTAssertEqual("archive_passphrase_incorrect", refusal(bytes, archive.typed))
        }
    }
}
