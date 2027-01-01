import SwiftUI

// The words of the signed-in person's own journal, saved again after they share it with the family
// or make it private. Every ordinary save is sealed with the author's own key; only this file sends
// plain words, and only on a device where the person agreed to it. A server that merely says "this
// journal is shared" must never be enough.
// TWIN: web `lib/journalWords.ts` + `components/JournalVisibilityCard.tsx`, Android `ui/JournalShare.kt`.

/// Copy byte-identical with web `JOURNAL_SHARE_COPY` and Android `JournalShareCopy`.
enum JournalShareCopy {
    static func title(_ unit: String) -> String { "Share your journal with \(unit)?" }
    static func body(_ unit: String) -> String {
        "Everyone in \(unit) will be able to read what you wrote on every day, and can keep a copy. "
            + "You can make it private again, but words they have already read can't be taken back. "
            + "Backups made while it is shared keep the words too."
    }
    static let CONFIRM = "Share my journal"
    static func sharing(_ done: Int, _ total: Int) -> String { "Sharing your entries: \(done) of \(total)" }
    static func locking(_ done: Int, _ total: Int) -> String { "Making your entries private: \(done) of \(total)" }
    static let NOT_SHARED = "The words of some entries aren't shared from this device yet, so your family can't read them."
    static let SHARE_HERE = "Share the words"
    static let NOT_LOCKED = "Some entries aren't locked with your own key again yet."
    static let LOCK_HERE = "Finish making it private"
    static let FAILED = "Not every entry could be changed. Try again."
    static let NO_KEY = "This device can't open your journal's words, so it can't share or lock them. Open the journal on a device that can."
}

/// Own entries whose words were sealed for another journal: they are
/// never shared as they are, because a compromised server could have put them in this list. `notShared`:
/// `latest` is the newest one's day as shown. Copy byte-identical with web `JOURNAL_ELSEWHERE_COPY` and
/// Android `JournalElsewhereCopy`.
enum JournalElsewhereCopy {
    static func notShared(_ count: Int, _ latest: String) -> String {
        count == 1
            ? "Your entry for \(latest) came from another journal, so its words aren't shared. "
                + "To share them, open the entry, change the words and save it."
            : "\(count) entries, the latest for \(latest), came from another journal, so their words aren't shared. "
                + "To share one, open the entry, change the words and save it."
    }
    static let DICTATED = "The entry saved for this day came from another journal, so your note wasn't added. "
        + "Open the entry in your journal and add it there."
}

/// Whether the person agreed on this device that the family may read this journal's words.
/// Cleared at every session end with the other local state (`LocalPHI.clearAll`).
enum JournalShareAgreement {
    static let prefix = "journal_share|"

    private static func key(_ userId: String, _ familyId: String, _ memberId: String) -> String {
        "\(prefix)\(userId)|\(familyId)|\(memberId)"
    }

    static func given(_ userId: String, _ familyId: String, _ memberId: String) -> Bool {
        UserDefaults.standard.bool(forKey: key(userId, familyId, memberId))
    }

    static func set(_ userId: String, _ familyId: String, _ memberId: String, _ agreed: Bool) {
        if agreed { UserDefaults.standard.set(true, forKey: key(userId, familyId, memberId)) }
        else { UserDefaults.standard.removeObject(forKey: key(userId, familyId, memberId)) }
    }

    static func clear() {
        let defaults = UserDefaults.standard
        for k in defaults.dictionaryRepresentation().keys where k.hasPrefix(prefix) { defaults.removeObject(forKey: k) }
    }
}

private let WORDS_BATCH = 25 // the server's cap
private let WORDS_PAGE = 200

/// The person's own entries whose words are not in the form `visibility` calls for, and that this
/// device can change.
func journalWordsToChange(_ rows: [JournalEntryOut], _ userId: String, _ visibility: String) -> [JournalEntryOut] {
    rows.filter { row in
        guard row.unreadable == nil, row.updated_at != nil, !row.text.isBlank, !clinicalTextTooLarge(row.text) else { return false }
        let sealed = !(row.encrypted_text ?? "").isBlank
        return visibility == "family" ? sealed && row.author_user_id == userId && row.words_from_here : !sealed
    }
}

/// The person's own entries that `journalWordsToChange` never shares: their words were not sealed for
/// this journal. Only the author can bring them in, by writing in the entry.
func journalWordsFromElsewhere(_ rows: [JournalEntryOut], _ userId: String) -> [JournalEntryOut] {
    rows.filter { row in
        !(row.encrypted_text ?? "").isBlank && !row.words_from_here && row.updated_at != nil
            && row.author_user_id == userId && !row.text.isBlank
    }
}

/// Whether words are in the wrong form while this device has no key to change them with.
func journalWordsNeedKey(_ rows: [JournalEntryOut], _ userId: String, _ visibility: String) -> Bool {
    rows.contains { row in
        let sealed = !(row.encrypted_text ?? "").isBlank
        return visibility == "family" ? sealed && row.author_user_id == userId : !sealed && !row.text.isBlank
    }
}

struct JournalWordsNotSealed: Error {}

/// Save every own entry's words in the form `visibility` calls for. Oldest first, so what an
/// interruption leaves is among the newest entries, where opening the journal finds it. Returns the
/// entries of the whole journal that are not shared because they came from elsewhere.
@discardableResult @MainActor func changeJournalWords(
    familyId: String, memberId: String, userId: String, visibility: String,
    readPage: (_ before: String?, _ limit: Int) async throws -> [JournalEntryOut],
    save: ([JournalWordsItem]) async throws -> Void,
    agreed: () -> Bool,
    onProgress: (_ done: Int, _ total: Int) -> Void
) async throws -> [JournalEntryOut] {
    var rows: [JournalEntryOut] = []
    while true {
        let page = try await readPage(rows.last?.entry_date, WORDS_PAGE)
        rows += page.map { VaultCustody.decryptJournalEntry($0, familyId: familyId, memberId: memberId) }
        if page.count < WORDS_PAGE { break }
    }
    let own = rows.filter { $0.member_id == memberId }
    let todo = Array(journalWordsToChange(own, userId, visibility).reversed())
    for start in stride(from: 0, to: todo.count, by: WORDS_BATCH) {
        onProgress(start, todo.count)
        var items: [JournalWordsItem] = []
        for row in todo[start..<min(start + WORDS_BATCH, todo.count)] {
            var item = JournalWordsItem(id: row.id, expected_updated_at: row.updated_at ?? "")
            if visibility == "family" {
                item.text = row.text
            } else {
                // The plain copy is about to go: only a sealed one that opens again may replace it.
                guard let sealed = VaultCustody.encryptJournalText(
                          authorUserId: userId, entryDateIso: row.entry_date, plaintext: row.text, familyId: familyId, memberId: memberId),
                      let opened = VaultCustody.openJournalText(authorUserId: userId, entryDateIso: row.entry_date, encryptedTextB64: sealed),
                      opened.text == row.text, opened.writtenIn(familyId, memberId)
                else { throw JournalWordsNotSealed() }
                item.encrypted_text = sealed
            }
            items.append(item)
        }
        // The answer can change while this runs: the agreement is read each time.
        if visibility == "family" && !agreed() { return [] }
        try await save(items)
    }
    return visibility == "family" ? journalWordsFromElsewhere(own, userId) : []
}

/// Who can see this journal: the line at the top of the page, the sheet it opens, and on the page
/// itself whatever still needs the person. Shown to the AUTHOR, or an unclaimed person's caregiver
/// (`authorUserId` nil), only.
///
/// The author's words are sealed with their own key, so sharing also saves them again in a form the
/// family can read, and making the journal private seals them again. This finishes either one
/// when the journal is next opened, also while the sheet is closed. That includes words a caregiver wrote before the person claimed
/// the journal. Until then those stay unsealed, so the copy doesn't claim nobody else can read them.
struct JournalVisibility: View {
    let repo: DossierMDRepository
    let familyId: String
    let member: MemberDto
    let unitName: String
    let authorUserId: String?
    let entries: [JournalEntryOut]
    /// Read the people and the entries again.
    let onChanged: () async -> Void

    @State private var busy = false
    @State private var asking = false
    @State private var open = false
    /// The question comes once the sheet is gone: nothing can be asked from under it.
    @State private var asksNext = false
    @State private var progress: String?
    @State private var error: String?
    /// What the last sharing left out, also from before the entries on screen.
    @State private var leftOut: [JournalEntryOut] = []
    /// What was tried without being asked: once per set of entries.
    @State private var tried = ""
    /// What this card last switched to, until the people list says the same.
    @State private var switchedTo: String?

    private var value: String { member.journal_visibility }
    private var shared: Bool { value == "family" }
    private var left: [JournalEntryOut] {
        guard let authorUserId, VaultCustody.hasJournalKey(authorUserId) else { return [] }
        return journalWordsToChange(entries, authorUserId, value)
    }
    private var needsKey: Bool {
        guard let authorUserId, !VaultCustody.hasJournalKey(authorUserId) else { return false }
        return journalWordsNeedKey(entries, authorUserId, value)
    }
    private var elsewhere: [JournalEntryOut] {
        guard let authorUserId, shared else { return [] }
        let shown = Set(entries.map(\.id))
        return journalWordsFromElsewhere(entries + leftOut.filter { $0.member_id == member.id && !shown.contains($0.id) }, authorUserId)
    }
    private var leftKey: String { left.map { "\($0.id)@\($0.updated_at ?? "")" }.joined(separator: ",") }

    var body: some View {
        let left = left
        let latestElsewhere = elsewhere.map(\.entry_date).max()
        VStack(alignment: .leading, spacing: 12) {
            JournalPrivacyLine(text: journalPrivacy(shared: shared, own: authorUserId != nil)) { open = true }
            if (busy && progress != nil) || !left.isEmpty || latestElsewhere != nil || needsKey || error != nil {
                SectionCard("Who can see this") {
                    if busy {
                        if let progress { MutedText(progress) }
                    } else if !left.isEmpty {
                        Text(shared ? JournalShareCopy.NOT_SHARED : JournalShareCopy.NOT_LOCKED).font(.subheadline)
                        Button(shared ? JournalShareCopy.SHARE_HERE : JournalShareCopy.LOCK_HERE) {
                            if shared, let authorUserId, !JournalShareAgreement.given(authorUserId, familyId, member.id) { asking = true }
                            else { run(value, switched: true) }
                        }
                        .buttonStyle(.brandProminent)
                    }
                    if let latestElsewhere {
                        Text(JournalElsewhereCopy.notShared(elsewhere.count, fmtDate(latestElsewhere))).font(.subheadline)
                    }
                    if needsKey && error != JournalShareCopy.NO_KEY { Text(JournalShareCopy.NO_KEY).font(.subheadline) }
                    if let error { Text(error).font(.subheadline).foregroundStyle(Color.brandDestructive) }
                }
            }
        }
        .sheet(isPresented: $open, onDismiss: { if asksNext { asksNext = false; asking = true } }) { sheet }
        .confirmDialog(
            JournalShareCopy.title(unitName), isPresented: $asking, message: JournalShareCopy.body(unitName),
            confirmLabel: JournalShareCopy.CONFIRM, isDestructive: false
        ) { run("family", switched: true) }
        .task(id: "\(value)|\(leftKey)|\(busy)") { finish() }
    }

    private var explanation: String {
        if authorUserId == nil {
            return (shared ? "Anyone in your family can read these entries. " : "")
                + "Caregivers with editing access can read and write until \(member.display_name) has their own account."
        }
        return shared
            ? "Anyone in your family can read your entries. Only you can write them."
            : "Only you can open this journal in the app."
    }

    private var sheet: some View {
        JournalSheet(title: "Who can see this", closeLabel: "Close", onClose: { open = false }) {
            Text(explanation)
            MutedText(
                "Sharing lets them read, never write. Whoever holds this family's recovery "
                    + "phrase can still restore a backup containing it."
            )
            Button {
                open = false
                if shared { run("private", switched: true) }
                else if authorUserId == nil { run("family", switched: true) }
                else { asksNext = true }
            } label: {
                Text(shared ? "Make it private again" : authorUserId == nil ? "Share with the family" : "Share with my family")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .disabled(busy)
        }
        .presentationDetents([.medium, .large])
    }

    /// Finish what an interruption, another device or a save made while shared left.
    private func finish() {
        guard let authorUserId, !busy, !OfflineState.shared.offline else { return }
        if let switchedTo, switchedTo != value { return }
        switchedTo = nil
        // This device agreed to one sharing, not to the next.
        if !shared { JournalShareAgreement.set(authorUserId, familyId, member.id, false) }
        let attempt = "\(value):\(leftKey)"
        guard !leftKey.isEmpty, tried != attempt else { return }
        if shared && !JournalShareAgreement.given(authorUserId, familyId, member.id) { return }
        tried = attempt
        run(value, switched: false)
    }

    /// `switched`: the person changed who can see the journal. Without it, only the words are finished.
    private func run(_ next: String, switched: Bool) {
        guard !busy else { return }
        busy = true
        error = nil
        let author = authorUserId, family = familyId, person = member.id
        Task { @MainActor in
            defer { busy = false; progress = nil }
            if switched {
                do {
                    _ = try await repo.api.setJournalVisibility(family, memberId: person, visibility: next)
                    switchedTo = next
                } catch {
                    self.error = friendlyWriteError(error, "Could not change who can see this.")
                    return
                }
            }
            if let author {
                if switched { JournalShareAgreement.set(author, family, person, next == "family") }
                do {
                    if VaultCustody.hasJournalKey(author) {
                        leftOut = try await changeJournalWords(
                            familyId: family, memberId: person, userId: author, visibility: next,
                            readPage: { try await repo.rawApi.journalPage(family, memberId: person, end: "9999-12-30", before: $0, limit: $1) },
                            save: { _ = try await repo.rawApi.saveJournalWords(family, memberId: person, JournalWordsUpdate(entries: $0)) },
                            agreed: { JournalShareAgreement.given(author, family, person) },
                            onProgress: { done, total in
                                progress = next == "family" ? JournalShareCopy.sharing(done, total) : JournalShareCopy.locking(done, total)
                            }
                        )
                    }
                } catch {
                    if journalRefusalCode(error) == "journal_visibility_changed" { JournalShareAgreement.set(author, family, person, false) }
                    // A finish that nobody asked for stays quiet: the card still says what is left.
                    guard switched else { return }
                    self.error = JournalShareCopy.FAILED
                }
            }
            await onChanged()
        }
    }
}

/// The page's first line. TWIN: Android `JournalPrivacyLine`, web `journalPrivacy`.
func journalPrivacy(shared: Bool, own: Bool) -> String {
    (shared ? "Shared with your family." : own ? "Private to you." : "Caregivers only.") + " Never in reports or shares."
}

struct JournalPrivacyLine: View {
    let text: String
    var onOpen: (() -> Void)? = nil

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "lock").font(.footnote).foregroundStyle(Color.brandMutedFg).accessibilityHidden(true)
            Text(text).font(.footnote).foregroundStyle(Color.brandMutedFg)
                .frame(maxWidth: .infinity, alignment: .leading)
            if let onOpen {
                Button("Who can see this", action: onOpen).font(.footnote.weight(.semibold)).frame(minHeight: 44)
            }
        }
    }
}

/// The journal's pull-up sheets: a title with its close button over scrolling content.
struct JournalSheet<Content: View>: View {
    let title: String
    let closeLabel: String
    let onClose: () -> Void
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(title).font(.headline).accessibilityAddTraits(.isHeader)
                Spacer()
                Button(closeLabel, action: onClose).frame(minHeight: 44)
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 12) { content }.frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(16)
    }
}
