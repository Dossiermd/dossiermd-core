import XCTest
@testable import DossierMD

/// The author's words leave readable only after their own yes on this device, and are sealed again
/// when the journal is private. TWIN: web JournalVisibilityCard.test.tsx, Android JournalShareTest.
/// The screen's part is in JournalConflictTests (`testAServerThatSaysShared…`).
@MainActor final class JournalShareTests: XCTestCase {
    override func setUp() async throws { VaultCustody.storeJournalKey("user-1", vkJournal: Data(repeating: 9, count: 32)) }
    override func tearDown() async throws { VaultCustody.clearAll(); JournalShareAgreement.clear() }

    private func row(_ i: Int, sealed: Bool, author: String = "user-1", family: String = "f1", member: String = "m1") throws -> JournalEntryOut {
        let date = LocalDate.now().minusDays(i).description
        var fields: [String: Any] = ["id": "e\(i)", "member_id": "m1", "entry_date": date, "text": sealed ? "" : "words \(i)",
                                     "tags": [String](), "record_ids": [String](), "updated_at": "r\(i)"]
        if sealed {
            fields["encrypted_text"] = try XCTUnwrap(VaultCustody.encryptJournalText(authorUserId: "user-1", entryDateIso: date, plaintext: "words \(i)", familyId: family, memberId: member))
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

    func testACaregiversPageNamesThePersonNotTheWriter() {
        XCTAssertEqual(journalQuestion(nil), "How was your day?")
        XCTAssertEqual(journalQuestion("Nicole"), "How was Nicole's day?")
        XCTAssertEqual(promptForDate("2026-01-12"), "How did your body feel today?")
        XCTAssertEqual(promptForDate("2026-01-12", about: "Nicole"), "How did Nicole's body feel today?")
        XCTAssertEqual(journalPrivacy(shared: false, own: false), "Caregivers only. Never in reports or shares.")
        XCTAssertEqual(journalPrivacy(shared: false, own: true), "Private to you. Never in reports or shares.")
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

    /// A compromised server can put the author's entry from another journal in this list.
    func testWordsSealedForAnotherJournalAreNeverShared() async throws {
        let rows = [try row(1, sealed: true, family: "f2"), try row(2, sealed: true, member: "m2"), try row(3, sealed: true)]
        let batches = try await change(rows, "family", agreed: true)
        XCTAssertEqual(batches.flatMap { $0 }.map(\.id), ["e3"])
        let leftOut = try await changeJournalWords(
            familyId: "f1", memberId: "m1", userId: "user-1", visibility: "family",
            readPage: { before, _ in before == nil ? rows : [] }, save: { _ in }, agreed: { true }, onProgress: { _, _ in })
        XCTAssertEqual(leftOut.map(\.id), ["e1", "e2"])
        let opened = rows.map { VaultCustody.decryptJournalEntry($0, familyId: "f1", memberId: "m1") }
        XCTAssertEqual(journalWordsFromElsewhere(opened, "user-1").map(\.id), ["e1", "e2"])
        // The server's own claim is not read.
        let claimed = Data(#"{"id":"x","member_id":"m1","entry_date":"2026-09-05","text":"","words_from_here":true}"#.utf8)
        XCTAssertFalse(try JSONDecoder().decode(JournalEntryOut.self, from: claimed).words_from_here)
    }

    /// A mood-only save sends words from another journal back in the same seal, also after a restart.
    func testUnchangedWordsKeepTheirSeal() throws {
        let elsewhere = VaultCustody.decryptJournalEntry(try row(1, sealed: true, family: "f2"), familyId: "f1", memberId: "m1")
        let sealed = try XCTUnwrap(elsewhere.encrypted_text)
        var editor = JournalEditorState()
        editor.seed(elsewhere.draft, "r1")
        editor.mood = 4
        XCTAssertEqual(editor.draft.sealed, sealed)
        let kept = try XCTUnwrap(StoredJournalDraft.of(
            editor.draft, base: "r1", sealAuthor: "user-1", day: elsewhere.entry_date, familyId: "f1", memberId: "m1"))
        XCTAssertEqual(kept.encrypted_text, sealed)
        // Also in the journal of someone without a login, where nothing else is sealed.
        let unclaimed = try XCTUnwrap(StoredJournalDraft.of(
            editor.draft, base: "r1", sealAuthor: nil, day: elsewhere.entry_date, familyId: "f1", memberId: "m1"))
        XCTAssertEqual(unclaimed.encrypted_text, sealed)
        XCTAssertEqual(unclaimed.text, "")
        var restored = JournalEditorState()
        restored.restore(try XCTUnwrap(kept.open("user-1", elsewhere.entry_date)), "r1")
        XCTAssertEqual(restored.draft.sealed, sealed)
        restored.text += " and more"
        XCTAssertNil(restored.draft.sealed)
        // Words written here need no such care.
        XCTAssertNil(VaultCustody.decryptJournalEntry(try row(2, sealed: true), familyId: "f1", memberId: "m1").draft.sealed)
    }

    func testPrivateWordsAreSealedSoThatTheyOpenAgain() async throws {
        let entry = try row(1, sealed: false)
        let batches = try await change([entry], "private", agreed: false)
        let item = try XCTUnwrap(batches.first?.first)
        XCTAssertNil(item.text)
        XCTAssertEqual(
            VaultCustody.openJournalText(authorUserId: "user-1", entryDateIso: entry.entry_date, encryptedTextB64: try XCTUnwrap(item.encrypted_text)),
            TnoCrypto.OpenedJournal(text: "words 1", familyId: "f1", memberId: "m1")
        )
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
        XCTAssertEqual(JournalElsewhereCopy.notShared(1, "5 Sep"), "Your entry for 5 Sep came from another journal, so its words aren't shared. To share them, open the entry, change the words and save it.")
        XCTAssertEqual(JournalElsewhereCopy.notShared(2, "5 Sep"), "2 entries, the latest for 5 Sep, came from another journal, so their words aren't shared. To share one, open the entry, change the words and save it.")
        XCTAssertEqual(JournalElsewhereCopy.DICTATED, "The entry saved for this day came from another journal, so your note wasn't added. Open the entry in your journal and add it there.")
        XCTAssertEqual(JournalShareCopy.title("Doe family"), "Share your journal with Doe family?")
        XCTAssertEqual(JournalShareCopy.body("Doe family"), "Everyone in Doe family will be able to read what you wrote on every day, and can keep a copy. You can make it private again, but words they have already read can't be taken back. Backups made while it is shared keep the words too.")
        XCTAssertEqual(JournalShareCopy.CONFIRM, "Share my journal")
        XCTAssertEqual(JournalShareCopy.NOT_SHARED, "The words of some entries aren't shared from this device yet, so your family can't read them.")
        XCTAssertEqual(JournalShareCopy.SHARE_HERE, "Share the words")
        XCTAssertEqual(JournalShareCopy.NOT_LOCKED, "Some entries aren't locked with your own key again yet.")
        XCTAssertEqual(JournalShareCopy.LOCK_HERE, "Finish making it private")
        XCTAssertEqual(JournalShareCopy.FAILED, "Not every entry could be changed. Try again.")
        XCTAssertEqual(JournalShareCopy.NO_KEY, "This device can't open your journal's words, so it can't share or lock them. Open the journal on a device that can.")
        XCTAssertEqual(WORDS_NOT_SHARED_NOTE, "The words of this entry aren't shared yet. The author can share them from their own device.")
    }
}
