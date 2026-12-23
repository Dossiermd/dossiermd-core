import XCTest
@testable import DossierMD

/// `Data/ArchivePassphrase.swift` on `tests/fixtures/archive_unlock_v1.json`. TWINS: web
/// `archivePassphrase.test.ts`, Android `ArchivePassphraseTest.kt`.
final class ArchivePassphraseTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Archive: Decodable { let name: String; let typed: String; let header: String }
        let archives: [Archive]
        let too_short: [String]
        let long_enough: [String]
    }

    private func fixture() throws -> Fixture {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "archive_unlock_v1", withExtension: "json"))
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
    }

    func testEveryPassphraseBecomesAHeaderValue() throws {
        let archives = try fixture().archives
        XCTAssertFalse(archives.isEmpty)
        for archive in archives {
            XCTAssertEqual(archive.header, archivePassphraseHeader(archive.typed), archive.name)
        }
    }

    func testCharactersAreCountedAsTheServerCountsThem() throws {
        let fixture = try fixture()
        for typed in fixture.too_short { XCTAssertTrue(archivePassphraseTooShort(typed), typed) }
        for typed in fixture.long_enough + [""] { XCTAssertFalse(archivePassphraseTooShort(typed), typed) }
    }
}
