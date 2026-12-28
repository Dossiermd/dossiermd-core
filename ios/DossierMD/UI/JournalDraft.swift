import SwiftUI

// Unsaved journal words, and the choice when the day holds another entry.
// TWIN: web/src/lib/journal.ts (`draftWorthRestoring`, `JOURNAL_CONFLICT_COPY`) and
// pages/JournalPage.tsx EntryEditor ↔ Android ui/JournalDraft.kt. A save names the revision it
// replaces (`expected_updated_at`, nil when no entry was saved); the server refuses a stale one
// with 409 `journal_entry_conflict` and writes nothing.

struct JournalDraft: Hashable {
    var text = ""
    var mood: Int? = nil
    var tags: [String] = []
    var conditions: [String] = []
    /// The seal `text` came out of, sent back while the words are still the ones it holds: sealing them
    /// again would make words from another journal look written in this one. TWIN: web `sealedAsWritten`.
    var sealed: String? = nil

    var isEmpty: Bool { text.isBlank && mood == nil && tags.isEmpty && conditions.isEmpty }

    func sameAs(_ other: JournalDraft) -> Bool {
        text.trimmed == other.text.trimmed && mood == other.mood &&
            tags.sorted() == other.tags.sorted() && conditions.sorted() == other.conditions.sorted()
    }
}

extension JournalEntryOut {
    var draft: JournalDraft {
        JournalDraft(text: text, mood: mood, tags: tags, conditions: record_ids, sealed: text.isEmpty || words_from_here ? nil : encrypted_text)
    }
    /// Sealed prose this device could not open.
    var isLocked: Bool { text.isEmpty && !(encrypted_text ?? "").isBlank }
    /// The saved entry can never be opened: the person may replace or delete it.
    var isDamaged: Bool { unreadable == "damaged" }
    /// It only lacks its key here, so nothing offers to replace or delete it.
    var keyMissing: Bool { unreadable != nil && !isDamaged }
}

/// What to show in place of the words of a saved entry that can't be opened by `userId`. TWIN: Android `unreadableNote`.
func unreadableNote(_ entry: JournalEntryOut, _ userId: String? = nil) -> String? {
    if entry.isDamaged { return JournalUnreadableCopy.DAMAGED }
    if entry.keyMissing { return JournalUnreadableCopy.LOCKED }
    guard entry.isLocked else { return nil }
    guard let userId, let author = entry.author_user_id, author != userId else { return SEALED_PROSE_NOTE }
    return WORDS_NOT_SHARED_NOTE
}

let SEALED_PROSE_NOTE = "Personal diary prose is sealed with the author's journal key; only their devices can open it."

/// Someone else's shared entry whose words the author's device has not shared yet. Copy twin of web
/// and Android `WORDS_NOT_SHARED_NOTE`.
let WORDS_NOT_SHARED_NOTE =
    "The words of this entry aren't shared yet. The author can share them from their own device."

// Copy byte-identical with web `JOURNAL_UNREADABLE_COPY` and Android `JournalUnreadableCopy`. `REFUSED`
// is also the server's message in `app/api/journal.py`.
enum JournalUnreadableCopy {
    static let DAMAGED = "The entry saved for this day is damaged and can't be opened."
    static let LOCKED = "The entry saved for this day is locked with a key that isn't available here, so it can't be opened or replaced."
    static let REPLACE_TITLE = "Replace the damaged entry?"
    static let REPLACE_BODY = "What it says can't be shown. Replacing it removes it for good."
    static let REPLACE_CONFIRM = "Replace entry"
    static let REFUSED = "The saved entry for this day can't be opened. Nothing was replaced."
}

extension View {
    /// The one question before a save replaces an entry that can't be opened. `asked` is the revision it
    /// was asked about and `shown` the one on screen: a newer one takes the question away.
    func replaceDamagedDialog(asked: Binding<String?>, shown: JournalEntryOut?, onConfirm: @escaping () -> Void) -> some View {
        confirmDialog(
            JournalUnreadableCopy.REPLACE_TITLE,
            isPresented: Binding(
                get: { asked.wrappedValue != nil && shown?.isDamaged == true && asked.wrappedValue == shown?.updated_at },
                set: { if !$0 { asked.wrappedValue = nil } }
            ),
            message: JournalUnreadableCopy.REPLACE_BODY,
            confirmLabel: JournalUnreadableCopy.REPLACE_CONFIRM,
            onConfirm: onConfirm
        )
    }
}

/// Is this draft worth offering back? Only if it holds something AND differs from what is already
/// saved for that day. TWIN: web `draftWorthRestoring`.
func draftWorthRestoring(_ draft: JournalDraft?, _ saved: JournalDraft?) -> Bool {
    guard let draft, !draft.isEmpty else { return false }
    return saved.map { !draft.sameAs($0) } ?? true
}

/// An unsaved draft as this device keeps it, in the encrypted offline vault: one per login (the
/// vault's directory), person and day, together with `base`, the revision it was started from. The
/// author's own private journal is sealed on this device before it goes anywhere, so its draft text
/// is kept sealed too (`encrypted_text`, with `text` empty).
struct StoredJournalDraft: Codable, Equatable {
    var text = ""
    var mood: Int? = nil
    var tags: [String] = []
    var conditions: [String] = []
    var base: String? = nil
    var encrypted_text: String? = nil

    /// The draft in the clear, or nil while its sealed text cannot be opened here.
    func open(_ userId: String, _ day: String) -> JournalDraft? {
        var words = text
        if let encrypted_text {
            guard let opened = VaultCustody.decryptJournalText(authorUserId: userId, entryDateIso: day, encryptedTextB64: encrypted_text) else { return nil }
            words = opened
        }
        return JournalDraft(text: words, mood: mood, tags: tags, conditions: conditions, sealed: encrypted_text)
    }

    /// The author's journal key is here and does not fit: it was replaced (a password reset makes a
    /// new one), and the old one is gone for good.
    func neverOpens(_ userId: String, _ day: String) -> Bool {
        guard let encrypted_text, TnoCrypto.isJournalProse(encrypted_text) else { return false }
        // Asked before and after: a key that comes or goes during the attempt is not damage.
        return VaultCustody.hasJournalKey(userId) && open(userId, day) == nil && VaultCustody.hasJournalKey(userId)
    }

    /// Nil when the text must be sealed and the key is not here: it is then kept in memory only.
    static func of(
        _ draft: JournalDraft, base: String?, sealAuthor: String?, day: String, familyId: String, memberId: String
    ) -> StoredJournalDraft? {
        var stored = StoredJournalDraft(text: draft.text, mood: draft.mood, tags: draft.tags, conditions: draft.conditions, base: base)
        guard !draft.text.isEmpty, sealAuthor != nil || draft.sealed != nil else { return stored }
        guard let sealed = draft.sealed ?? sealAuthor.flatMap({
            VaultCustody.encryptJournalText(authorUserId: $0, entryDateIso: day, plaintext: draft.text, familyId: familyId, memberId: memberId)
        }) else { return nil }
        stored.text = ""
        stored.encrypted_text = sealed
        return stored
    }
}

/// One day whose unsaved words are on this device and do not open. `damaged`: they never will.
struct UnreadableJournalDraft: Equatable, Identifiable {
    let day: String
    let damaged: Bool
    var id: String { day }
}

/// What this device keeps for one person, newest day first. TWIN: Android `StoredJournalDrafts`.
struct StoredJournalDrafts {
    var kept: [(day: String, draft: StoredJournalDraft)] = []
    var unreadable: [UnreadableJournalDraft] = []
}

struct RestoredJournalDraft: Equatable {
    let day: String
    let words: JournalDraft
    let base: String?
}

/// Every day's words that open, newest first, and every day whose words do not. Sealed text whose
/// journal key is not here may open later, so it is not damaged. TWIN: Android `openJournalDrafts`.
func openJournalDrafts(_ stored: StoredJournalDrafts, _ userId: String) -> (opened: [RestoredJournalDraft], unreadable: [UnreadableJournalDraft]) {
    var opened: [RestoredJournalDraft] = [], unreadable = stored.unreadable
    for (day, draft) in stored.kept {
        if let words = draft.open(userId, day) { opened.append(RestoredJournalDraft(day: day, words: words, base: draft.base)) }
        else { unreadable.append(UnreadableJournalDraft(day: day, damaged: draft.neverOpens(userId, day))) }
    }
    return (opened.filter { !$0.words.isEmpty }, unreadable.sorted { $0.day > $1.day })
}

/// What the editor holds and what it was filled from. TWIN: web EntryEditor's `savedDraft`/`base` ↔
/// Android `JournalEditorState`. `saved` and `base` stay put while the person types: a read of a
/// newer entry must never lend its revision to words written before it.
struct JournalEditorState: Equatable {
    var text = ""
    var mood: Int? = nil
    var tagsInput = ""
    var conditions: Set<String> = []
    private(set) var saved = JournalDraft()
    private(set) var base: String? = nil
    private(set) var restored = false
    /// False while `saved` is not what restored words were started from: only their revision was kept.
    private var savedKnown = true
    /// What the form was last filled with.
    private var filled = JournalDraft()

    var tags: [String] { tagsInput.split(separator: ",").map { String($0).trimmed }.filter { !$0.isEmpty } }
    var draft: JournalDraft {
        let sealed = [filled, saved].first { $0.sealed != nil && $0.text.trimmed == text.trimmed }?.sealed
        return JournalDraft(text: text, mood: mood, tags: tags, conditions: conditions.sorted(), sealed: sealed)
    }
    var dirty: Bool { draftWorthRestoring(draft, saved) }

    private mutating func fill(_ content: JournalDraft) {
        filled = content
        text = content.text
        mood = content.mood
        tagsInput = content.tags.joined(separator: ", ")
        conditions = Set(content.conditions)
    }

    /// Fill the form (and what it is compared with) from `content`, saved as `revision`.
    mutating func seed(_ content: JournalDraft, _ revision: String?) {
        saved = content
        base = revision
        restored = false
        savedKnown = true
        fill(content)
    }

    /// Put unsaved words back, with the revision they were started from.
    mutating func restore(_ draft: JournalDraft, _ startedFrom: String?) {
        fill(draft)
        base = startedFrom
        restored = true
        savedKnown = false
    }

    /// What the day holds has landed or changed. An untouched form follows it; typed words stay, and
    /// move to the new revision only when the content they were started from is what is saved.
    mutating func follow(_ content: JournalDraft, _ revision: String?) {
        if content == saved && revision == base { return }
        if !dirty || draft.sameAs(content) { seed(content, revision) }
        else if base == revision || base.map({ damagedRevision + $0 == revision }) == true || (savedKnown && saved.sameAs(content)) { keepMine(content, revision) }
    }

    /// The typed words replace `content`, now that the person has seen it.
    mutating func keepMine(_ content: JournalDraft, _ revision: String?) {
        saved = content
        base = revision
        savedKnown = true
    }

    /// Typed words were started from another version than the one saved now.
    func moved(_ revision: String?) -> Bool { dirty && base != revision }
}

/// The revision of the saved entry as the person has seen it: nil when none is saved, or while its
/// sealed text is still locked, so words typed before that never replace it unseen. A damaged entry has
/// its own notice and its own question before a save replaces it, and is marked: should it open later
/// under the same revision, its words are still unseen. TWIN: web, Android `seenRevision`.
func seenRevision(_ entry: JournalEntryOut?) -> String? {
    guard let entry, !entry.isLocked, !entry.keyMissing else { return nil }
    return entry.updated_at.map { entry.isDamaged ? damagedRevision + $0 : $0 }
}

let damagedRevision = "damaged:"

/// `seenRevision` as the server knows it.
func sentRevision(_ seen: String?) -> String? {
    guard let seen, seen.hasPrefix(damagedRevision) else { return seen }
    return String(seen.dropFirst(damagedRevision.count))
}

// Copy byte-identical with web `JOURNAL_CONFLICT_COPY` and Android `JournalConflictCopy`. `REFUSED`
// is also the server's message in `app/api/journal.py`. The last three are the phones' own.
enum JournalConflictCopy {
    static let REFUSED = "This entry changed since you opened it. Nothing was replaced."
    static let CHANGED = "A different entry is saved for this day. What you typed is still here."
    static let DELETED = "The saved entry for this day was deleted. What you typed is still here."
    static let SAVED_HEADING = "Saved entry"
    static let KEEP_MINE = "Keep mine"
    static let USE_SAVED = "Use the saved one"
    static let DISCARD_MINE = "Discard mine"
    static let RESTORED = "Restored what you were writing."
    static let DISCARD_DRAFT = "Discard draft"
    static let MINE_HEADING = "What you wrote"
    static let UNREAD = "Connect to see the saved entry, then choose which one to keep."
    static let LOCKED = "This entry is locked. Sign in again to choose which one to keep."
}

/// One answer about the journal. `answered`: this device's captures that DossierMD had already
/// confirmed or refused when the read was sent, so the answer is newer than them. `olderDays`: days
/// before the listed window that were read too. TWIN: Android ui/JournalDraft.kt.
struct JournalRead {
    var entries: [JournalEntryOut] = []
    var answered: Set<String> = []
    var olderDays: Set<String> = []
}

let JOURNAL_CONFLICT_CODE = "journal_entry_conflict"
let JOURNAL_UNREADABLE_CODE = "journal_entry_unreadable"
/// The write named another version than the saved one, or a saved entry that can't be opened: nothing
/// was written, and the day must be read again.
private let JOURNAL_REFUSALS: Set<String> = [JOURNAL_CONFLICT_CODE, JOURNAL_UNREADABLE_CODE]

/// DossierMD's own refusal of a journal save, as the queue keeps it.
func isJournalConflict(_ write: OfflineQueue.PendingWrite) -> Bool {
    guard write.kind == "journal_entry", write.failureStatus == 409, let body = write.failureBody,
          let root = try? JSONSerialization.jsonObject(with: Data(body.utf8)) as? [String: Any],
          let code = (root["detail"] as? [String: Any])?["code"] as? String else { return false }
    return JOURNAL_REFUSALS.contains(code)
}

/// The same refusal, answered directly.
func isJournalConflict(_ error: Error?) -> Bool { journalRefusalCode(error).map(JOURNAL_REFUSALS.contains) ?? false }

func journalRefusalCode(_ error: Error?) -> String? {
    guard let api = (error as? ApiError)?.httpError,
          OfflinePolicy.isApiRejection(api, statusCodes: [409]) else { return nil }
    return api.structuredDetail?["code"] as? String
}

/// One captured whole-day save with its decoded body.
struct JournalCapture: Equatable {
    let write: OfflineQueue.PendingWrite
    let body: JournalEntryUpsert

    /// This person's captures, oldest first. A body this build cannot decode is left to the queue.
    static func of(_ writes: [OfflineQueue.PendingWrite], _ familyId: String, _ memberId: String) -> [JournalCapture] {
        writes.filter { $0.familyId == familyId && $0.kind == "journal_entry" }
            .sorted { $0.capturedAtEpochMs < $1.capturedAtEpochMs }
            .compactMap { write in
                guard let body = try? JSONDecoder().decode(JournalEntryUpsert.self, from: Data(write.bodyJson.utf8)),
                      body.member_id == memberId else { return nil }
                return JournalCapture(write: write, body: body)
            }
    }
}

/// A captured day's words, or nil while its sealed text cannot be opened here.
/// TWIN: Android ui/JournalScreen.kt `capturedJournalDraft`.
func capturedJournalDraft(_ write: OfflineQueue.PendingWrite, _ userId: String) -> JournalDraft? {
    guard let body = try? JSONDecoder().decode(JournalEntryUpsert.self, from: Data(write.bodyJson.utf8)) else { return nil }
    return sentJournalDraft(body, userId)
}

/// The words of a sealed or plain whole-day body.
func sentJournalDraft(_ body: JournalEntryUpsert, _ userId: String) -> JournalDraft? {
    var words = body.text
    let sealed = body.encrypted_text.flatMap { $0.isBlank ? nil : $0 }
    if words.isEmpty, let sealed {
        guard let opened = VaultCustody.decryptJournalText(authorUserId: userId, entryDateIso: body.entry_date, encryptedTextB64: sealed) else { return nil }
        words = opened
    }
    return JournalDraft(text: words, mood: body.mood, tags: body.tags, conditions: body.record_ids, sealed: sealed)
}

/// The mood, tags and conditions on one line.
func journalDraftRest(_ content: JournalDraft, _ recordName: (String) -> String) -> String {
    let mood = MOODS.first { $0.value == content.mood }.map { [$0.label] } ?? []
    return (mood + content.tags.map { "#\($0)" } + content.conditions.map(recordName)).joined(separator: " · ")
}

/// The delete question. `changed`: why the last answer deleted nothing; `entry` is then the newer one,
/// so what it holds is part of the question. TWIN: Android shows the same inside its dialog.
func journalDeleteQuestion(_ entry: JournalEntryOut, changed: String?, recordName: (String) -> String) -> String {
    let question = "Delete your journal entry for \(fmtDate(entry.entry_date))?"
    guard let changed else { return question }
    let saved = [unreadableNote(entry) ?? entry.text, journalDraftRest(entry.draft, recordName)].filter { !$0.isBlank }
    return ([changed, ([JournalConflictCopy.SAVED_HEADING + ":"] + saved).joined(separator: "\n")] + (entry.keyMissing ? [] : [question]))
        .joined(separator: "\n\n")
}

struct JournalDraftSummary: View {
    let heading: String
    let content: JournalDraft
    let recordName: (String) -> String

    private var rest: String { journalDraftRest(content, recordName) }
    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(heading).font(.footnote).foregroundStyle(Color.brandMutedFg)
            if !content.text.isBlank { Text(content.text).font(.body) }
            if !rest.isEmpty { MutedText(rest) }
        }
    }
}

/// The day's saved entry is not the one these words started from: show it and let the person
/// choose. `mine` is nil when the words are in the editor below. TWIN: web `JournalConflict` ↔ Android.
struct JournalConflictNotice: View {
    let message: String
    let saved: JournalEntryOut?
    let recordName: (String) -> String
    let enabled: Bool
    var mine: JournalDraft? = nil
    /// Nil when the saved entry can't be replaced.
    let onKeepMine: (() -> Void)?
    let onUseSaved: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(message).accessibilityAddTraits(.updatesFrequently)
            if let mine { JournalDraftSummary(heading: JournalConflictCopy.MINE_HEADING, content: mine, recordName: recordName) }
            if let saved { JournalDraftSummary(heading: JournalConflictCopy.SAVED_HEADING, content: shown(saved), recordName: recordName) }
            HStack(spacing: 8) {
                if let onKeepMine { Button(JournalConflictCopy.KEEP_MINE, action: onKeepMine) }
                Button(saved == nil || saved?.unreadable != nil ? JournalConflictCopy.DISCARD_MINE : JournalConflictCopy.USE_SAVED, action: onUseSaved)
            }
            .buttonStyle(.bordered)
            .disabled(!enabled)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func shown(_ entry: JournalEntryOut) -> JournalDraft {
        var content = entry.draft
        if let note = unreadableNote(entry) { content.text = note }
        return content
    }
}

/// Byte-identical with Android `UnreadableDraftCopy`.
enum UnreadableDraftCopy {
    static let DISCARD = "Discard unreadable words"
    static let DISCARD_TITLE = "Discard unreadable words?"
    static let DISCARD_FAILED = "Couldn't discard the unreadable words. Try again."
    static let NOT_KEPT = "What you type for this day isn't kept on this device until you save it."
    static func line(_ date: String, damaged: Bool) -> String {
        damaged ? "Unsaved words for \(date) can't be opened on this device any more. They are kept until you discard them."
            : "Unsaved words for \(date) can't be opened on this device right now. They are kept."
    }
    static func discardBody(_ date: String) -> String {
        "The unsaved words for \(date) can never be opened again. Discarding deletes them from this device, and they can't be " +
            "recovered. If you saved an entry for that day, it stays as it is."
    }
}

/// Unsaved words of one day that do not open: never read as "no draft". The way to discard them shows
/// only when they never will. `onDiscard` answers false when it failed. TWIN: Android.
struct UnreadableJournalDraftNotice: View {
    let draft: UnreadableJournalDraft
    let editing: Bool
    let onDiscard: () async -> Bool
    @State private var confirming = false
    @State private var failed = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            MutedText(UnreadableDraftCopy.line(fmtDate(draft.day), damaged: draft.damaged) + (editing ? " " + UnreadableDraftCopy.NOT_KEPT : ""))
            if failed { WriteErrorText(message: UnreadableDraftCopy.DISCARD_FAILED) }
            if draft.damaged {
                Button(UnreadableDraftCopy.DISCARD) { failed = false; confirming = true }.frame(minHeight: 44)
            }
        }
        .alert(UnreadableDraftCopy.DISCARD_TITLE, isPresented: $confirming) {
            Button("Discard", role: .destructive) { Task { @MainActor in failed = !(await onDiscard()) } }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(UnreadableDraftCopy.discardBody(fmtDate(draft.day)))
        }
    }
}
