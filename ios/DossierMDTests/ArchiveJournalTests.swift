import XCTest
@testable import DossierMD

/// `Data/ArchiveJournal.swift` on `tests/fixtures/archive_journal_v1.json`. TWINS: web
/// `archiveJournal.test.ts`, Android `ArchiveJournalTest.kt`.
final class ArchiveJournalTests: XCTestCase {
    private struct Fixture: Decodable {
        let family_id: String
        let user_id: String
        let vk_journal: Data
        let zip: Data
        let words: [String: String]
        let unopened: Int
    }

    private var fixture: Fixture!
    private let data = "data/journal_entries.json"
    private let shards = ["viewer/data/journal_entries-000.js", "viewer/data/journal_entries-001.js"]

    override func setUpWithError() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "archive_journal_v1", withExtension: "json"))
        fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        VaultCustody.storeJournalKey(fixture.user_id, vkJournal: fixture.vk_journal)
    }

    override func tearDown() { VaultCustody.clearAll() }

    private func add(_ zip: Data, userId: String? = nil) throws -> (zip: Data, unopened: Int?) {
        var file = zip
        let unopened = try addJournalWords(&file, familyId: fixture.family_id, userId: userId ?? fixture.user_id)
        return (file, unopened)
    }

    private struct Member { let name: String; let crc: UInt32; let bytes: Data; let method: Int }

    /// A reader of its own: each member as the directory lists it, its header saying the same.
    private func members(_ file: Data) throws -> [Member] {
        let zip = [UInt8](file)
        func number(_ at: Int, _ count: Int) -> Int { (0..<count).reduce(0) { $0 + Int(zip[at + $1]) << (8 * $1) } }
        let end = zip.count - 22
        var at = number(end + 16, 4)
        XCTAssertEqual(end, at + number(end + 12, 4))
        return try (0..<number(end + 10, 2)).map { _ in
            XCTAssertEqual(0x0201_4b50, number(at, 4))
            let (name, local) = (number(at + 28, 2), number(at + 42, 4))
            XCTAssertEqual(0x0403_4b50, number(local, 4))
            XCTAssertEqual(Array(zip[(at + 16)..<(at + 28)]), Array(zip[(local + 14)..<(local + 26)]))
            let start = local + 30 + number(local + 26, 2) + number(local + 28, 2)
            let member = Member(
                name: try XCTUnwrap(String(bytes: zip[(at + 46)..<(at + 46 + name)], encoding: .utf8)), crc: UInt32(number(at + 16, 4)),
                bytes: Data(zip[start..<(start + number(at + 20, 4))]), method: number(at + 10, 2)
            )
            at += 46 + name + number(at + 30, 2) + number(at + 32, 2)
            return member
        }
    }

    private func crc32(_ bytes: Data) -> UInt32 {
        ~bytes.reduce(~UInt32(0)) { crc, byte in
            (0..<8).reduce(crc ^ UInt32(byte)) { value, _ in value & 1 == 1 ? (value >> 1) ^ 0xedb8_8320 : value >> 1 }
        }
    }

    private func rows(_ json: Data) throws -> [NSDictionary] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: json) as? [NSDictionary])
    }

    private func delivered(_ shard: Data) throws -> [NSDictionary] {
        let script = String(decoding: shard, as: UTF8.self)
        let from = try XCTUnwrap(script.range(of: "{\"rows\":")).lowerBound
        let part = try JSONSerialization.jsonObject(with: Data(script[from...].dropLast(3).utf8)) as? NSDictionary
        return try XCTUnwrap(part?["rows"] as? [NSDictionary])
    }

    func testTheAuthorsOwnWordsAndNobodyElsesGoInTheDataAndTheViewersCopy() throws {
        let (out, unopened) = try add(fixture.zip, userId: fixture.user_id.uppercased())
        XCTAssertEqual(fixture.unopened, unopened)
        let (before, after) = (try members(fixture.zip), try members(out))
        XCTAssertEqual(before.map(\.name), after.map(\.name))
        func bytes(_ list: [Member], _ name: String) throws -> Data { try XCTUnwrap(list.first { $0.name == name }).bytes }
        let expected: [NSDictionary] = try rows(bytes(before, data)).map { row in
            guard let id = row["id"] as? String, let words = fixture.words[id],
                  let copy = row.mutableCopy() as? NSMutableDictionary else { return row }
            copy["text"] = words
            return copy
        }
        XCTAssertEqual(expected, try rows(bytes(after, data)))
        XCTAssertEqual(expected, try shards.flatMap { try delivered(bytes(after, $0)) })
        for (old, new) in zip(before, after) {
            if new.name == data || shards.contains(new.name) {
                XCTAssertEqual(crc32(new.bytes), new.crc, new.name)
                XCTAssertTrue(new.bytes.allSatisfy { $0 == 0x0a || (0x20...0x7e).contains($0) }, new.name)
                XCTAssertFalse(new.name != data && new.bytes.contains(0x3c), new.name)
            } else {
                XCTAssertEqual(old.bytes, new.bytes, new.name)
                XCTAssertEqual(old.crc, new.crc, new.name)
            }
        }
    }

    func testTheWordsAreTakenOutAgainBeforeAnImport() async throws {
        let before = try members(fixture.zip)
        for passphrase in ["", "correct horse"] {
            var download = ArchiveDownload(data: fixture.zip)
            _ = try await finishArchive(
                &download, familyId: fixture.family_id, userId: fixture.user_id, passphrase: passphrase.isEmpty ? nil : passphrase
            )
            var file = download.data
            try await archiveForImport(&file, passphrase: passphrase)
            for (old, new) in zip(before, try members(file)) {
                XCTAssertEqual(old.name, new.name)
                if new.name == data {
                    XCTAssertEqual(try rows(old.bytes), try rows(new.bytes))
                } else if shards.contains(new.name) {
                    XCTAssertEqual(try delivered(Data(String(decoding: old.bytes, as: UTF8.self).replacingOccurrences(of: "<\\!--", with: "<!--").utf8)), try delivered(new.bytes))
                }
            }
        }
    }

    func testAFileWithNoSuchWordsIsSentAsItIs() async throws {
        var file: Data = fixture.zip
        try await archiveForImport(&file, passphrase: "")
        XCTAssertEqual(fixture.zip, file)
    }

    func testAZipAnotherProgramPackedAgainIsRefused() async throws {
        // A comment behind the end record is enough for a ZIP this can't change.
        let again = fixture.zip + Data("again".utf8)
        var file = again
        do {
            try await archiveForImport(&file, passphrase: "")
            XCTFail("sent with the words in it")
        } catch let error as RepositoryError {
            XCTAssertEqual(ARCHIVE_WORDS_STAY, error.message)
        }
    }

    func testWithoutTheJournalKeyTheArchiveStaysAsItCame() throws {
        VaultCustody.clearAll()
        let (out, unopened) = try add(fixture.zip)
        XCTAssertEqual(3, unopened)
        XCTAssertEqual(fixture.zip, out)
    }

    func testNothingChangesForSomeoneWithNoSealedEntries() throws {
        let (out, unopened) = try add(fixture.zip, userId: "99999999-9999-4999-8999-999999999999")
        XCTAssertEqual(0, unopened)
        XCTAssertEqual(fixture.zip, out)
    }

    func testAFileItCannotChangeIsSavedAsItCame() throws {
        let zip: Data = fixture.zip
        let end = zip.count - 22
        let directory = (0..<4).reduce(0) { $0 + Int(zip[end + 16 + $1]) << (8 * $1) }
        let journal = try XCTUnwrap(zip.range(of: Data(data.utf8), in: directory..<zip.count)).lowerBound - 46
        let json = try XCTUnwrap(zip.range(of: Data("[\n".utf8))).lowerBound
        func patched(_ at: Int, _ bytes: [UInt8]) -> Data {
            var copy = zip
            copy.replaceSubrange(at..<(at + bytes.count), with: bytes)
            return copy
        }
        let files: [String: Data] = [
            "not a ZIP": Data("file".utf8),
            "empty": Data(),
            "cut short": Data(zip.dropLast()),
            "with a comment": zip + Data([1]),
            "with more members than its end record can count": patched(end + 10, [0xff, 0xff]),
            "with a compressed journal": patched(journal + 10, [8, 0]),
            "with a journal that runs past the directory": patched(journal + 24, [0xff, 0xff, 0, 0]),
            "with a member beyond the end": patched(directory + 42, [0xff, 0xff, 0xff, 0xff]),
            "whose journal is not JSON": patched(json, [0x78]),
        ]
        for (name, file) in files {
            let (out, unopened) = try add(file)
            XCTAssertNil(unopened, name)
            XCTAssertEqual(file, out, name)
        }
    }

    /// What both downloads do to an archive before the share sheet gets it.
    func testAFinishedArchiveHoldsTheWordsAndIsProtectedWithAPassphrase() async throws {
        let words = Data("Walked by the lake.".utf8)
        var plain = ArchiveDownload(data: fixture.zip)
        let note = try await finishArchive(&plain, familyId: fixture.family_id, userId: fixture.user_id, passphrase: nil)
        XCTAssertNotNil(plain.data.range(of: words))
        XCTAssertEqual(journalWordsNote(fixture.unopened), note)
        var sealed = ArchiveDownload(data: fixture.zip, unreadableDays: 1)
        let both = try await finishArchive(&sealed, familyId: fixture.family_id, userId: fixture.user_id, passphrase: "correct horse")
        XCTAssertEqual([leftOutDaysNote(1), journalWordsNote(fixture.unopened)].compactMap { $0 }.joined(separator: " "), both)
        XCTAssertTrue(sealed.data.starts(with: Data("DMARC1\0\0".utf8)))
        XCTAssertNil(sealed.data.range(of: words))
    }

    func testTheNoteSaysPlainlyWhichWordsAreNotInTheFile() {
        XCTAssertNil(journalWordsNote(0))
        XCTAssertEqual("The words of 1 journal entry could not be opened on this device, so they are not in this file.", journalWordsNote(1))
        XCTAssertEqual("The words of 2 journal entries could not be opened on this device, so they are not in this file.", journalWordsNote(2))
        XCTAssertEqual("The words of your journal could not be added to this file.", journalWordsNote(nil))
    }

    func testTheNoteCountsTheDamagedDaysTheServerLeftOut() {
        XCTAssertNil(leftOutDaysNote(nil))
        XCTAssertNil(leftOutDaysNote(0))
        XCTAssertEqual("1 damaged journal or cycle day could not be opened, so it is not in this file. The README in the file says which day.", leftOutDaysNote(1))
        XCTAssertEqual("2 damaged journal or cycle days could not be opened, so they are not in this file. The README in the file lists them.", leftOutDaysNote(2))
    }
}
