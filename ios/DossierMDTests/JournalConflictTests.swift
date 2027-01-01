import CryptoKit
import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

/// Words typed into the journal outlive a late read, a save refused because the day changed, and a
/// closed app. TWIN: Android ui/JournalConflictTest.kt ↔ web pages/JournalPage.test.tsx.
@MainActor final class JournalConflictTests: XCTestCase {
    private var directory: URL!
    private var tokens: TokenStore!
    private var vault: OfflineVault!
    private var repo: DossierMDRepository!
    private var session: Session!
    // Read when a test runs: XCTest makes every test object at the start, and a long run can pass midnight.
    private var today: String { LocalDate.now().description }
    private let label = "Notes"

    /// The day the stub server holds, and whether it accepts the next save.
    private final class Server: @unchecked Sendable {
        private let lock = NSLock()
        private var _entries = "[]", _visibility = "family", _refuses = false, _gate: RecoveryResponseGate?, _older: [String: String] = [:]
        private func locked<T>(_ body: () -> T) -> T { lock.lock(); defer { lock.unlock() }; return body() }
        var entries: String { get { locked { _entries } } set { locked { _entries = newValue } } }
        var visibility: String { get { locked { _visibility } } set { locked { _visibility = newValue } } }
        var refuses: Bool { get { locked { _refuses } } set { locked { _refuses = newValue } } }
        /// Entries answered only to a read of that one day.
        var older: [String: String] { get { locked { _older } } set { locked { _older = newValue } } }
        /// Refuse the next delete, after which the day holds this. A delete that is accepted empties the day.
        private var _deleteFinds: String?
        var deleteFinds: String? { get { locked { _deleteFinds } } set { locked { _deleteFinds = newValue } } }
        var gate: RecoveryResponseGate? { get { locked { _gate } } set { locked { _gate = newValue } } }
    }
    private var server: Server!

    override func setUp() async throws {
        RepoStubURLProtocol.reset()
        ActivePerson.shared.memberId = nil
        OfflineState.shared.markOnline()
        tokens = TokenStore()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        VaultCustody.storeJournalKey("user-1", vkJournal: Data(repeating: 9, count: 32))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(size: .bits256)
        vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("user-1", "family-1")
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"user-1","email":"synthetic@example.com","display_name":"Maya","units":[],"country":"GB","onboarding":{}}"#.utf8))
        session = Session(me: me, activeFamilyId: "family-1", selfMemberId: "m1", featureFlags: [:], role: "owner", flagResolution: .resolved)
        let server = Server()
        self.server = server
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            if path.hasSuffix("/members") {
                return .init(status: 200, contentType: "application/json",
                    body: #"[{"id":"m1","display_name":"Maya","is_self":true,"user_id":"user-1","journal_visibility":"\#(server.visibility)"}]"#)
            }
            if path.hasSuffix("/journal-entries") {
                if request.httpMethod == "PUT" {
                    return server.refuses
                        ? .init(status: 409, contentType: "application/json", body: #"{"detail":{"code":"journal_entry_conflict","message":"x"}}"#)
                        : .init(status: 200, contentType: "application/json", body: #"{"id":"j1"}"#)
                }
                return .init(status: 200, contentType: "application/json", 
                    body: URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems?
                        .first { $0.name == "end" }?.value.flatMap { server.older[$0] } ?? server.entries, gate: server.gate)
            }
            if path.hasSuffix("/journal-visibility") {
                return .init(status: 200, contentType: "application/json", body: #"{"member_id":"m1","journal_visibility":"family"}"#)
            }
            if path.hasSuffix("/journal-words") {
                server.entries = "[]"
                return .init(status: 200, contentType: "application/json", body: #"{"skipped_ids":[]}"#)
            }
            if path.hasSuffix("/journal-entries/j1") {
                guard let newer = server.deleteFinds else { server.entries = "[]"; return .init(status: 204, contentType: "application/json", body: "") }
                server.entries = newer
                server.deleteFinds = nil
                return .init(status: 409, contentType: "application/json",
                    body: #"{"detail":{"code":"journal_entry_conflict","message":"This entry changed since you opened it. Nothing was deleted."}}"#)
            }
            return .init(status: 200, contentType: "application/json", body: "[]")
        }
    }

    override func tearDown() async throws {
        CreateSubmitStore.shared.clearAll()
        tokens?.clear()
        RepoStubURLProtocol.reset()
        OfflineState.shared.markOnline()
        ActivePerson.shared.memberId = nil
        try? FileManager.default.removeItem(at: directory)
        repo = nil; vault = nil; tokens = nil
    }

    private func entry(_ text: String, _ revision: String, _ date: String? = nil) -> String {
        #"[{"id":"j1","member_id":"m1","entry_date":"\#(date ?? today)","text":"\#(text)","mood":null,"tags":[],"record_ids":[],"updated_at":"\#(revision)"}]"#
    }
    private func puts() throws -> [JournalEntryUpsert] {
        try RepoStubURLProtocol.requests(pathSuffix: "/journal-entries", method: "PUT").map {
            var body = try JSONDecoder().decode(JournalEntryUpsert.self, from: XCTUnwrap($0.body))
            // The editor seals the words; read them as the author would.
            if let sealed = body.encrypted_text {
                XCTAssertEqual(body.text, "")
                body.text = try XCTUnwrap(VaultCustody.decryptJournalText(authorUserId: "user-1", entryDateIso: body.entry_date, encryptedTextB64: sealed))
            }
            return body
        }
    }
    private typealias Host = DecimalFormHost<AnyView>
    /// `inScene`: a question (an alert) shows only in a window of the app's scene.
    private func render(inScene: Bool = false) -> Host {
        Host(AnyView(JournalScreen(repo: repo, session: session, preselectMemberId: "m1").environment(\.currentFeatureSession, { [session] in session })), inScene: inScene)
    }
    private func editor(_ host: Host) -> UITextView? {
        host.accessibleObjects.compactMap { $0 as? UITextView }.first { isShown($0) && $0.accessibilityLabel == label }
            ?? host.accessibleObjects.compactMap { $0 as? UITextView }.first { isShown($0) && $0.isEditable }
    }
    private func type(_ text: String, _ host: Host) async throws {
        try await host.waitFor { self.editor(host)?.isEditable == true }
        let field = try XCTUnwrap(editor(host))
        // An empty input view keeps the system keyboard away: on a shared CI simulator it can hang for
        // longer than a save may take, and the words are then queued instead of sent.
        field.inputView = UIView()
        XCTAssertTrue(field.becomeFirstResponder())
        UIPasteboard.general.string = text
        field.selectAll(nil)
        field.paste(nil)
        try await host.waitFor { self.editor(host)?.text == text }
        field.resignFirstResponder()
    }
    private func shows(_ text: String, _ host: Host) async throws {
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.contains(text) == true } }
    }
    /// Lets the held read answer. On a slow simulator the typing can outlast the read's own deadline;
    /// the read is then asked for again, as a person would.
    private func answerLate(_ gate: RecoveryResponseGate, _ host: Host) async throws {
        func shown(_ text: String) -> Bool { host.accessibleObjects.contains { $0.accessibilityLabel?.contains(text) == true } }
        gate.release()
        try await host.waitFor { shown(JournalConflictCopy.CHANGED) || shown("Try again") }
        if !shown(JournalConflictCopy.CHANGED) { try await host.activate("Try again") }
    }
    private func holds(_ text: String, _ host: Host) async throws {
        try await host.waitFor { self.editor(host)?.text == text }
    }

    func testALateReadNeverReplacesTypedWords() async throws {
        let gate = RecoveryResponseGate()
        server.gate = gate
        server.entries = entry("Written on the laptop.", "r1")
        let host = render()
        defer { gate.release(); host.close() }
        try await type("Typed before it loaded.", host)
        try await answerLate(gate, host)
        try await shows(JournalConflictCopy.CHANGED, host)
        try await shows("Written on the laptop.", host)
        try await holds("Typed before it loaded.", host)
        XCTAssertFalse(host.accessibleObjects.contains {
            $0.accessibilityLabel == "Save today's entry" && $0.accessibilityTraits.contains(.button) && !$0.accessibilityTraits.contains(.notEnabled)
        }, "Save waits for the choice")

        try await host.activate(JournalConflictCopy.KEEP_MINE)
        try await host.activate("Save today's entry")
        try await host.waitFor { (try? self.puts().count) == 1 }
        XCTAssertEqual(try puts().first?.expected_updated_at, "r1")
        XCTAssertEqual(try puts().first?.text, "Typed before it loaded.")
    }

    func testTheSavedEntryCanReplaceTypedWords() async throws {
        let gate = RecoveryResponseGate()
        server.gate = gate
        server.entries = entry("Written on the laptop.", "r1")
        let host = render()
        defer { gate.release(); host.close() }
        try await type("Typed before it loaded.", host)
        try await answerLate(gate, host)
        try await host.activate(JournalConflictCopy.USE_SAVED)
        try await holds("Written on the laptop.", host)
        XCTAssertEqual(try puts().count, 0)
    }

    func testARefusedSaveIsHeldAndKeepMineReplacesTheVersionShown() async throws {
        server.entries = entry("As first read.", "r1")
        let host = render()
        defer { host.close() }
        try await holds("As first read.", host)
        try await type("Mine.", host)
        server.refuses = true
        server.entries = entry("Theirs.", "r2")
        try await host.activate("Save today's entry")
        try await shows(JournalConflictCopy.REFUSED, host)
        try await shows("Theirs.", host)
        XCTAssertEqual(try puts().map(\.expected_updated_at), ["r1"])

        server.refuses = false
        try await host.activate(JournalConflictCopy.KEEP_MINE)
        try await host.waitFor { (try? self.puts().count) == 2 }
        XCTAssertEqual(try puts().last?.expected_updated_at, "r2")
        XCTAssertEqual(try puts().last?.text, "Mine.")
    }

    private func deletes() -> [String?] {
        RepoStubURLProtocol.requests(pathSuffix: "/journal-entries/j1", method: "DELETE").map { seen in
            // As the server reads it: "+" is a space.
            URLComponents(url: seen.request.url!, resolvingAgainstBaseURL: false)?.percentEncodedQuery?
                .replacingOccurrences(of: "+", with: " ").removingPercentEncoding?
                .replacingOccurrences(of: "expected_updated_at=", with: "")
        }
    }
    private func unreadable(_ reason: String, _ date: String? = nil) -> String {
        entry("", "r1", date).replacingOccurrences(of: #""mood":null"#, with: #""mood":null,"unreadable":"\#(reason)""#)
    }

    func testADeleteNeverRemovesWordsThePersonHasNotSeen() async throws {
        server.entries = entry("What I saw.", "2026-09-07T08:00:00+00:00")
        server.deleteFinds = entry("Written on the laptop.", "r2")
        let host = render(inScene: true)
        defer { host.close() }
        try await holds("What I saw.", host)
        try await host.activate("Delete entry for \(fmtDate(LocalDate.now().description))")
        try await host.waitFor { AlertActions.presentedAlert() != nil }
        try await host.activate("Delete")
        try await host.waitFor { AlertActions.presentedAlert()?.message?.contains("Written on the laptop.") == true }
        XCTAssertTrue(AlertActions.presentedAlert()?.message?.contains("Nothing was deleted.") == true)
        XCTAssertEqual(deletes(), ["2026-09-07T08:00:00+00:00"], "the offset's plus sign survives the query")
        try await host.activate("Delete")
        try await host.waitFor { self.deletes().count == 2 }
        XCTAssertEqual(deletes().last, "r2")
        try await holds("", host)
    }

    func testADamagedDayIsReplacedOnlyAfterItsOwnQuestion() async throws {
        server.entries = unreadable("damaged")
        let host = render(inScene: true)
        defer { host.close() }
        try await shows(JournalUnreadableCopy.DAMAGED, host)
        try await type("Written again.", host)
        try await host.activate("Save today's entry")
        try await host.waitFor { AlertActions.presentedAlert()?.message == JournalUnreadableCopy.REPLACE_BODY }
        XCTAssertEqual(try puts().count, 0)
        try await host.activate(JournalUnreadableCopy.REPLACE_CONFIRM)
        try await host.waitFor { (try? self.puts().count) == 1 }
        XCTAssertEqual(try puts().first?.expected_updated_at, "r1")
        XCTAssertEqual(try puts().first?.replace_unreadable, true)
    }

    func testALockedDayIsNeitherReplacedNorDeleted() async throws {
        server.entries = unreadable("locked")
        let host = render()
        defer { host.close() }
        try await shows(JournalUnreadableCopy.LOCKED, host)
        try await type("Mine.", host)
        try await host.settle()
        XCTAssertFalse(host.accessibleObjects.contains {
            $0.accessibilityLabel == "Save today's entry" && $0.accessibilityTraits.contains(.button) && !$0.accessibilityTraits.contains(.notEnabled)
        })
        try await host.reveal("Recent entries")
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel?.hasPrefix("Delete entry for") == true })
        try await holds("Mine.", host)
    }

    func testAHeldSaveOfADamagedDayAsksBeforeItReplaces() async throws {
        let day = LocalDate.now().minusDays(2).description
        server.entries = unreadable("damaged", day)
        OfflineState.shared.markOffline(nil)
        _ = try await repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id: "m1", entry_date: day, text: "Typed on the train.", expected_updated_at: "r0"))
        server.refuses = true
        OfflineState.shared.markOnline()
        await ReplayWorker.drain(repo)
        server.refuses = false
        let host = render(inScene: true)
        defer { host.close() }
        try await shows(JournalUnreadableCopy.DAMAGED, host)
        try await host.activate(JournalConflictCopy.KEEP_MINE)
        try await host.waitFor { AlertActions.presentedAlert()?.message == JournalUnreadableCopy.REPLACE_BODY }
        XCTAssertEqual(try puts().count, 1)
        try await host.activate(JournalUnreadableCopy.REPLACE_CONFIRM)
        try await host.waitFor { (try? self.puts().count) == 2 }
        XCTAssertEqual(try puts().last?.expected_updated_at, "r1")
        XCTAssertEqual(try puts().last?.replace_unreadable, true)
        XCTAssertEqual(try puts().last?.text, "Typed on the train.")
    }

    func testAReplayedStaleSaveIsHeldForThePerson() async throws {
        OfflineState.shared.markOffline(nil)
        _ = try await repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id: "m1", entry_date: "2026-09-05", text: "Typed on the train.", expected_updated_at: "r1"))
        server.refuses = true
        OfflineState.shared.markOnline()
        await ReplayWorker.drain(repo)
        await ReplayWorker.drain(repo)
        let queued = try XCTUnwrap(repo.offlineQueue())
        let rows = await queued.snapshot()
        let held = try XCTUnwrap(rows.first)
        XCTAssertEqual(rows.count, 1)
        XCTAssertFalse(held.willReplay)
        XCTAssertTrue(isJournalConflict(held))
        XCTAssertEqual(try puts().count, 1, "never sent again as it stands")
        XCTAssertEqual(capturedJournalDraft(held, "user-1")?.text, "Typed on the train.")
    }

    func testARefusedSaveOlderThanTheListIsComparedWithItsOwnDay() async throws {
        let day = LocalDate.now().minusDays(200).description
        server.older = [day: entry("Written on the laptop.", "r2", day)]
        OfflineState.shared.markOffline(nil)
        _ = try await repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id: "m1", entry_date: day, text: "Typed on the train.", expected_updated_at: "r1"))
        server.refuses = true
        OfflineState.shared.markOnline()
        await ReplayWorker.drain(repo)
        server.refuses = false
        let host = render()
        defer { host.close() }
        try await shows("Written on the laptop.", host)
        try await host.activate(JournalConflictCopy.KEEP_MINE)
        try await host.waitFor { (try? self.puts().count) == 2 }
        XCTAssertEqual(try puts().last?.expected_updated_at, "r2")
        XCTAssertEqual(try puts().last?.text, "Typed on the train.")
    }

    func testADayIsSavableAgainAfterItsSavedEntryWasDeleted() async throws {
        // The save lands and the entry is deleted elsewhere before this device reads it back.
        let host = render()
        defer { host.close() }
        try await type("First words.", host)
        try await host.activate("Save today's entry")
        try await host.waitFor { (try? self.puts().count) == 1 }
        try await holds("", host)
        try await type("Second words.", host)
        try await host.activate("Save today's entry")
        try await host.waitFor { (try? self.puts().count) == 2 }
        XCTAssertNil(try puts().last?.expected_updated_at)
        XCTAssertEqual(try puts().last?.text, "Second words.")
    }

    func testAnUnsavedPrivateDraftIsKeptSealedAndComesBack() async throws {
        server.visibility = "private"
        let day = "2026-09-05"
        let kept = try XCTUnwrap(StoredJournalDraft.of(JournalDraft(text: "Half a thought", mood: 4, tags: ["work"]), base: nil, sealAuthor: "user-1", day: day, familyId: "family-1", memberId: "m1"))
        XCTAssertEqual(kept.text, "")
        repo.keepJournalDraft("user-1", "family-1", "m1", day, kept)
        let stored = await repo.journalDrafts("user-1", "family-1", "m1").kept.first
        XCTAssertEqual(stored?.day, day)
        XCTAssertEqual(stored?.draft.open("user-1", day)?.text, "Half a thought")
        // Another login or family never sees it.
        let other = await repo.journalDrafts("user-2", "family-1", "m1")
        XCTAssertTrue(other.kept.isEmpty && other.unreadable.isEmpty)

        let host = render()
        defer { host.close() }
        try await shows(JournalConflictCopy.RESTORED, host)
        try await holds("Half a thought", host)
        try await host.activate(JournalConflictCopy.DISCARD_DRAFT)
        try await shows("How was your day?", host)
        let after = await repo.journalDrafts("user-1", "family-1", "m1").kept.first
        XCTAssertNil(after)
    }

    private func draftFile(_ day: String) throws -> URL {
        let name = VaultDatasets.journalDraft("m1", day) + ".bin"
        let all = FileManager.default.enumerator(at: directory, includingPropertiesForKeys: nil)?.compactMap { $0 as? URL } ?? []
        return try XCTUnwrap(all.first { $0.lastPathComponent == name })
    }

    func testWordsThatCanNeverOpenAreKeptUntilDiscarded() async throws {
        repo.keepJournalDraft("user-1", "family-1", "m1", today, StoredJournalDraft(text: "Lost words"))
        let written = await repo.journalDrafts("user-1", "family-1", "m1")
        XCTAssertEqual(written.kept.count, 1)
        let file = try draftFile(today)
        // The list of files counts, not the manifest: a lost stamp must not hide the words.
        try FileManager.default.removeItem(at: file.deletingLastPathComponent().appendingPathComponent("manifest.json"))
        var bytes = try Data(contentsOf: file)
        bytes[bytes.count - 1] ^= 1
        try bytes.write(to: file)
        let date = fmtDate(today)
        let host = render()
        defer { host.close() }
        try await shows(UnreadableDraftCopy.line(date, damaged: true) + " " + UnreadableDraftCopy.NOT_KEPT, host)

        // Neither typing nor saving the day touches the file.
        try await type("New words.", host)
        try await Task.sleep(nanoseconds: 900_000_000)
        server.entries = entry("New words.", "r1")
        try await host.activate("Save today's entry")
        try await host.waitFor { (try? self.puts().count) == 1 }
        try await shows("· Saved", host)
        _ = await repo.journalDrafts("user-1", "family-1", "m1") // after every earlier write
        XCTAssertEqual(try Data(contentsOf: file), bytes)
        try await shows(UnreadableDraftCopy.DISCARD, host)

        let gone = await repo.discardJournalDraft("user-1", "family-1", "m1", today)
        XCTAssertTrue(gone)
        XCTAssertFalse(FileManager.default.fileExists(atPath: file.path))
    }

    /// A password reset makes a new journal key; words sealed with the old one never open again.
    func testWordsSealedWithAReplacedJournalKeyCanBeDiscarded() async throws {
        let sealed = try XCTUnwrap(StoredJournalDraft.of(JournalDraft(text: "Sealed"), base: nil, sealAuthor: "user-1", day: today, familyId: "family-1", memberId: "m1"))
        repo.keepJournalDraft("user-1", "family-1", "m1", today, sealed)
        let opens = openJournalDrafts(await repo.journalDrafts("user-1", "family-1", "m1"), "user-1")
        XCTAssertEqual(opens.unreadable, [])
        VaultCustody.lockInMemory()
        let locked = openJournalDrafts(await repo.journalDrafts("user-1", "family-1", "m1"), "user-1")
        XCTAssertEqual(locked.unreadable, [UnreadableJournalDraft(day: today, damaged: false)], "a locked key may come back")
        let early = await repo.discardJournalDraft("user-1", "family-1", "m1", today)
        XCTAssertFalse(early)
        VaultCustody.storeJournalKey("user-1", vkJournal: Data(repeating: 8, count: 32))
        let replaced = openJournalDrafts(await repo.journalDrafts("user-1", "family-1", "m1"), "user-1")
        XCTAssertEqual(replaced.unreadable, [UnreadableJournalDraft(day: today, damaged: true)])
        let gone = await repo.discardJournalDraft("user-1", "family-1", "m1", today)
        XCTAssertTrue(gone)
    }

    func testWordsThatMayOpenLaterAreKeptAndNeverDamaged() async throws {
        var answers = true
        let key = SymmetricKey(size: .bits256)
        let fragile = OfflineVault(baseDir: directory.appendingPathComponent("fragile")) { answers ? key : nil }
        fragile.setActiveScope("user-1", "family-1")
        XCTAssertTrue(fragile.write("user-1", "family-1", "journal_draft_m1_2026-09-01", "words"))
        answers = false
        XCTAssertEqual(fragile.open("user-1", "family-1", "journal_draft_m1_2026-09-01"), .cannotOpen(damaged: false))
        answers = true
        XCTAssertEqual(fragile.open("user-1", "family-1", "journal_draft_m1_2026-09-01"), .opened("words"))
        XCTAssertEqual(fragile.open("user-1", "family-1", "journal_draft_m1_2026-09-02"), .absent)
        // Words that open are never discarded.
        repo.keepJournalDraft("user-1", "family-1", "m1", "2026-09-01", StoredJournalDraft(text: "Half a thought"))
        let gone = await repo.discardJournalDraft("user-1", "family-1", "m1", "2026-09-01")
        XCTAssertFalse(gone)
        let kept = await repo.journalDrafts("user-1", "family-1", "m1").kept.first
        XCTAssertEqual(kept?.draft.text, "Half a thought")
    }

    func testANewerBuildsWordsAndUnknownShapesAreNotDamage() async throws {
        repo.keepJournalDraft("user-1", "family-1", "m1", "2026-09-05", StoredJournalDraft(text: "Newer"))
        vault.write("user-1", "family-1", VaultDatasets.journalDraft("m1", "2026-09-04"), #"{"v":2,"body":"Other"}"#)
        repo.keepJournalDraft("user-1", "family-1", "m1", "2026-09-03", StoredJournalDraft(text: "Older"))
        _ = await repo.journalDrafts("user-1", "family-1", "m1")
        let file = try draftFile("2026-09-05")
        var bytes = try Data(contentsOf: file)
        bytes[0] = 9
        try bytes.write(to: file)
        let found = openJournalDrafts(await repo.journalDrafts("user-1", "family-1", "m1"), "user-1")
        XCTAssertEqual(found.unreadable, [UnreadableJournalDraft(day: "2026-09-05", damaged: false), UnreadableJournalDraft(day: "2026-09-04", damaged: false)])
        XCTAssertEqual(found.opened.first?.words.text, "Older", "an older readable draft still comes back")
        // Nothing offers to discard them.
        let host = render()
        defer { host.close() }
        try await shows(UnreadableDraftCopy.line(fmtDate("2026-09-05"), damaged: false), host)
        XCTAssertFalse(host.accessibleObjects.contains { $0.accessibilityLabel == UnreadableDraftCopy.DISCARD })
    }

    // Byte-identical with Android JournalConflictTest.
    func testTheUnreadableDraftCopy() {
        XCTAssertEqual(UnreadableDraftCopy.line("5 Sep 2026", damaged: false), "Unsaved words for 5 Sep 2026 can't be opened on this device right now. They are kept.")
        XCTAssertEqual(UnreadableDraftCopy.line("5 Sep 2026", damaged: true), "Unsaved words for 5 Sep 2026 can't be opened on this device any more. They are kept until you discard them.")
        XCTAssertEqual(UnreadableDraftCopy.discardBody("5 Sep 2026"), "The unsaved words for 5 Sep 2026 can never be opened again. Discarding deletes them from this device, and they can't be recovered. If you saved an entry for that day, it stays as it is.")
        XCTAssertEqual(UnreadableDraftCopy.NOT_KEPT, "What you type for this day isn't kept on this device until you save it.")
        XCTAssertEqual(UnreadableDraftCopy.DISCARD, "Discard unreadable words")
        XCTAssertEqual(UnreadableDraftCopy.DISCARD_TITLE, "Discard unreadable words?")
        XCTAssertEqual(UnreadableDraftCopy.DISCARD_FAILED, "Couldn't discard the unreadable words. Try again.")
    }

    func testTypedWordsAreKeptUntilSaved() async throws {
        let host = render()
        defer { host.close() }
        try await type("All done.", host)
        try await Task.sleep(nanoseconds: 900_000_000)
        let kept = await repo.journalDrafts("user-1", "family-1", "m1").kept.first
        XCTAssertEqual(kept?.draft.open("user-1", today)?.text, "All done.")
        server.entries = entry("All done.", "r1")
        try await host.activate("Save today's entry")
        try await host.waitFor { (try? self.puts().count) == 1 }
        XCTAssertNil(try puts().first?.expected_updated_at, "the first save of a day says that none was saved")
        try await shows("· Saved", host)
        // The day shows a captured save before the server has answered it; the draft goes after the answer.
        var after = await repo.journalDrafts("user-1", "family-1", "m1").kept.first
        for _ in 0..<250 where after != nil {
            try await Task.sleep(nanoseconds: 20_000_000)
            after = await repo.journalDrafts("user-1", "family-1", "m1").kept.first
        }
        XCTAssertNil(after)
    }

    // TWIN: web journal.test.ts draftWorthRestoring ↔ Android JournalConflictTest.
    func testOnlyWordsThatDifferFromTheSavedEntryAreWorthRestoring() {
        let saved = JournalDraft(text: "Slept well", mood: 4, tags: ["work", "social"], conditions: ["r1", "r2"])
        XCTAssertFalse(draftWorthRestoring(nil, saved))
        XCTAssertFalse(draftWorthRestoring(JournalDraft(text: "   "), nil))
        XCTAssertTrue(draftWorthRestoring(JournalDraft(mood: 3), nil))
        XCTAssertTrue(draftWorthRestoring(JournalDraft(text: "Slept well"), nil))
        XCTAssertFalse(draftWorthRestoring(JournalDraft(text: "Slept well  ", mood: 4, tags: ["social", "work"], conditions: ["r2", "r1"]), saved))
        XCTAssertTrue(draftWorthRestoring(JournalDraft(text: "Slept well", mood: 2, tags: saved.tags, conditions: saved.conditions), saved))
        XCTAssertTrue(draftWorthRestoring(JournalDraft(text: "Slept badly", mood: 4, tags: saved.tags, conditions: saved.conditions), saved))
    }

    func testADamagedDayThatOpensAgainIsStillUnseen() throws {
        func row(_ json: String) throws -> JournalEntryOut { try JSONDecoder().decode([JournalEntryOut].self, from: Data(json.utf8))[0] }
        let damaged = seenRevision(try row(unreadable("damaged"))), opened = seenRevision(try row(entry("Readable after all.", "r1")))
        var editor = JournalEditorState()
        editor.follow(JournalDraft(), damaged)
        XCTAssertEqual(sentRevision(editor.base), "r1")
        editor.text = "Written again."
        editor.follow(JournalDraft(text: "Readable after all."), opened)
        XCTAssertTrue(editor.moved(opened))
        // The other way round the person has seen the words: only the question before a save is new.
        editor.keepMine(JournalDraft(text: "Readable after all."), opened)
        editor.follow(JournalDraft(), damaged)
        XCTAssertFalse(editor.moved(damaged))
    }

    func testTypedWordsNeverBorrowANewerRevision() {
        var editor = JournalEditorState()
        editor.follow(JournalDraft(text: "one"), "r1")
        XCTAssertEqual(editor.base, "r1")
        editor.text = "one and a half"
        editor.follow(JournalDraft(text: "two"), "r2")
        XCTAssertEqual(editor.text, "one and a half")
        XCTAssertEqual(editor.base, "r1")
        XCTAssertTrue(editor.moved("r2"))
        // The same content under a new revision is this editor's own save landing.
        editor.follow(JournalDraft(text: "one"), "r3")
        XCTAssertEqual(editor.base, "r3")
        XCTAssertFalse(editor.moved("r3"))
    }

    func testWordsAddedToARestoredDraftFollowItsOwnSave() {
        var editor = JournalEditorState()
        editor.restore(JournalDraft(text: "restored"), "r1")
        editor.follow(JournalDraft(text: "before"), "r1")
        XCTAssertTrue(editor.restored)
        editor.text = "restored, and more"
        editor.keepMine(JournalDraft(text: "restored"), "r1") // the first words were sent
        editor.follow(JournalDraft(text: "restored"), "r2")
        XCTAssertFalse(editor.moved("r2"))
        XCTAssertEqual(editor.text, "restored, and more")
    }

    func testAServerThatSaysSharedNeverGetsTheWordsWithoutAYesOnThisDevice() async throws {
        defer { JournalShareAgreement.clear() }
        let words = try XCTUnwrap(VaultCustody.encryptJournalText(authorUserId: "user-1", entryDateIso: today, plaintext: "Mine alone.", familyId: "family-1", memberId: "m1"))
        server.entries = entry("", "r1").replacingOccurrences(of: #""mood":null"#, with: #""mood":null,"author_user_id":"user-1","encrypted_text":"\#(words)""#)
        func sent() -> Int { RepoStubURLProtocol.requests(pathSuffix: "/journal-words", method: "POST").count }
        let host = render(inScene: true)
        defer { host.close() }
        try await shows(JournalShareCopy.NOT_SHARED, host)
        try await host.settle()
        XCTAssertEqual(sent(), 0)
        try await host.activate(JournalShareCopy.SHARE_HERE)
        try await host.waitFor { AlertActions.presentedAlert()?.message == JournalShareCopy.body("your family") }
        XCTAssertEqual(sent(), 0)
        try await host.activate(JournalShareCopy.CONFIRM)
        try await host.waitFor { sent() == 1 }
        let body = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/journal-words", method: "POST").first?.body)
        XCTAssertEqual(try JSONDecoder().decode(JournalWordsUpdate.self, from: body).entries.first?.text, "Mine alone.")
    }

    func testAConfirmedSaveIsReconciledByAnyNewerRevision() throws {
        let body = JournalEntryUpsert(member_id: "m1", entry_date: today, text: "Mine", expected_updated_at: "r1")
        var write = OfflineQueue.PendingWrite(idempotencyKey: "k", kind: "journal_entry", familyId: "family-1", pathSuffix: "journal-entries",
            bodyJson: String(decoding: try JSONEncoder().encode(body), as: UTF8.self), capturedAtEpochMs: 1)
        write.confirmedId = "j1"
        func row(_ text: String, _ revision: String) throws -> [JournalEntryOut] {
            try JSONDecoder().decode([JournalEntryOut].self, from: Data(entry(text, revision).utf8))
        }
        XCTAssertFalse(journalCaptureMatchesRead(write, try row("Before", "r1"), [write]))
        XCTAssertTrue(journalCaptureMatchesRead(write, try row("Changed again since", "r3"), [write]))
        // An offline copy from before the version this save replaced.
        XCTAssertFalse(journalCaptureMatchesRead(write, try row("Long before", "r0"), [write]))
        XCTAssertTrue(isNewerRevision("2026-09-07T10:00:00.5Z", "2026-09-07T10:00:00Z"))
        XCTAssertFalse(isNewerRevision("2026-09-07T10:00:00Z", "2026-09-07T10:00:00.5Z"))
    }

    func testOnlyDossierMDsOwnConflictIsOne() {
        func http(_ status: Int, _ body: String, _ type: String = "application/json") -> ApiError {
            .http(status: status, body: body, contentType: type, requestId: nil, retryAfterSeconds: nil)
        }
        let conflict = #"{"detail":{"code":"journal_entry_conflict","message":"x"}}"#
        XCTAssertTrue(isJournalConflict(http(409, conflict)))
        XCTAssertTrue(isJournalConflict(http(409, #"{"detail":{"code":"journal_entry_unreadable","message":"x"}}"#)))
        XCTAssertFalse(isJournalConflict(http(409, conflict, "text/html")))
        XCTAssertFalse(isJournalConflict(http(422, conflict)))
        XCTAssertFalse(isJournalConflict(http(409, #"{"detail":"idempotency key reused"}"#)))
        XCTAssertFalse(isJournalConflict(nil as Error?))
    }
}
