import XCTest
@testable import DossierMD

/// The author's words leave readable only after their own yes on this device, and are sealed again
/// when the journal is private. TWIN: web JournalVisibilityCard.test.tsx, Android JournalShareTest.
/// The screen's part is in JournalConflictTests (`testAServerThatSaysShared…`).
@MainActor final class JournalShareTests: XCTestCase {
    override func setUp() async throws { VaultCustody.storeJournalKey("user-1", vkJournal: Data(repeating: 9, count: 32)) }
    override func tearDown() async throws { VaultCustody.clearAll(); JournalShareAgreement.clear() }

    private func row(_ i: Int, sealed: Bool, author: String = "user-1") throws -> JournalEntryOut {
        let date = LocalDate.now().minusDays(i).description
        var fields: [String: Any] = ["id": "e\(i)", "member_id": "m1", "entry_date": date, "text": sealed ? "" : "words \(i)",
                                     "tags": [String](), "record_ids": [String](), "updated_at": "r\(i)"]
        if sealed {
            fields["encrypted_text"] = try XCTUnwrap(VaultCustody.encryptJournalText(authorUserId: "user-1", entryDateIso: date, plaintext: "words \(i)"))
            fields["author_user_id"] = author
        }
        return try JSONDecoder().decode(JournalEntryOut.self, from: JSONSerialization.data(withJSONObject: fields))
    }

    private func change(_ rows: [JournalEntryOut], _ visibility: String, agreed: Bool) async throws -> [[JournalWordsItem]] {
        var batches: [[JournalWordsItem]] = []
        try await changeJournalWords(
            familyId: "f1", memberId: "m1", userId: "user-1", visibility: visibility,
            readPage: { before, limit in Array(rows.filter { before == nil || $0.entry_date < before! }.prefix(limit)) },
            save: { batches.append($0) }, agreed: { agreed }, onProgress: { _, _ in }
        )
        return batches
    }

    func testEveryDayIsSharedOldestFirstInSmallBatches() async throws {
        let rows = try (0..<230).map { try row($0, sealed: true) }
        let batches = try await change(rows, "family", agreed: true)
        XCTAssertEqual(batches.flatMap { $0 }.count, 230)
        XCTAssertTrue(batches.allSatisfy { $0.count <= 25 })
        XCTAssertEqual(batches.first?.first?.id, "e229")
        XCTAssertEqual(batches.first?.first?.text, "words 229")
        XCTAssertNil(batches.first?.first?.encrypted_text)
        XCTAssertEqual(batches.last?.last?.id, "e0")
    }

    func testNothingIsSharedWithoutTheAgreementOrForAnotherAuthor() async throws {
        let refused = try await change([try row(1, sealed: true)], "family", agreed: false)
        XCTAssertTrue(refused.isEmpty)
        var theirs = try row(1, sealed: true, author: "user-2")
        XCTAssertEqual(unreadableNote(theirs, "user-1"), WORDS_NOT_SHARED_NOTE)
        XCTAssertEqual(unreadableNote(try row(1, sealed: true), "user-1"), SEALED_PROSE_NOTE)
        theirs.text = "x"
        XCTAssertTrue(journalWordsToChange([theirs], "user-1", "family").isEmpty)
    }

    func testPrivateWordsAreSealedSoThatTheyOpenAgain() async throws {
        let entry = try row(1, sealed: false)
        let batches = try await change([entry], "private", agreed: false)
        let item = try XCTUnwrap(batches.first?.first)
        XCTAssertNil(item.text)
        XCTAssertEqual(VaultCustody.decryptJournalText(authorUserId: "user-1", entryDateIso: entry.entry_date,
                                                       encryptedTextB64: try XCTUnwrap(item.encrypted_text)), "words 1")
        VaultCustody.lockInMemory()
        do {
            _ = try await change([entry], "private", agreed: false)
            XCTFail("a plain copy is never replaced by nothing")
        } catch is JournalWordsNotSealed {}
    }

    func testWordsInTheWrongFormAreNoticedWithoutTheKey() throws {
        XCTAssertTrue(journalWordsNeedKey([try row(1, sealed: false)], "user-1", "private"))
        XCTAssertFalse(journalWordsNeedKey([try row(1, sealed: false)], "user-1", "family"))
        XCTAssertTrue(journalWordsNeedKey([try row(1, sealed: true)], "user-1", "family"))
        XCTAssertFalse(journalWordsNeedKey([try row(1, sealed: true, author: "user-2")], "user-1", "family"))
        XCTAssertFalse(journalWordsNeedKey([try row(1, sealed: true)], "user-1", "private"))
    }

    func testTheAgreementIsPerPersonAndEndsWithTheSession() {
        JournalShareAgreement.set("user-1", "f1", "m1", true)
        XCTAssertTrue(JournalShareAgreement.given("user-1", "f1", "m1"))
        XCTAssertFalse(JournalShareAgreement.given("user-2", "f1", "m1"))
        XCTAssertFalse(JournalShareAgreement.given("user-1", "f2", "m1"))
        JournalShareAgreement.clear()
        XCTAssertFalse(JournalShareAgreement.given("user-1", "f1", "m1"))
    }

    // Byte-identical with web journal.ts and Android JournalShareCopy.
    func testTheCopy() {
        XCTAssertEqual(JournalShareCopy.title("Doe family"), "Share your journal with Doe family?")
        XCTAssertEqual(JournalShareCopy.body("Doe family"), "Everyone in Doe family will be able to read what you wrote on every day, and can keep a copy. You can make it private again, but words they have already read can't be taken back. Backups made while it is shared keep the words too.")
        XCTAssertEqual(JournalShareCopy.CONFIRM, "Share my journal")
        XCTAssertEqual(JournalShareCopy.NOT_SHARED, "The words of some entries aren't shared from this device yet, so your family can't read them.")
        XCTAssertEqual(JournalShareCopy.SHARE_HERE, "Share the words")
        XCTAssertEqual(JournalShareCopy.NOT_LOCKED, "Some entries aren't locked with your own key again yet.")
        XCTAssertEqual(JournalShareCopy.LOCK_HERE, "Finish making it private")
        XCTAssertEqual(JournalShareCopy.FAILED, "Not every entry could be changed. Try again.")
        XCTAssertEqual(JournalShareCopy.NO_KEY, "This device can't open your journal's words, so it can't share or lock them. Open the journal on a device that can.")
        XCTAssertEqual(WORDS_NOT_SHARED_NOTE, "The words of this entry aren't shared yet. They appear once the author opens the journal on the device they shared it from.")
    }
}
