import SwiftUI

// Port of android ui/JournalScreen.kt. Twin of web/src/lib/journal.ts + JournalPage.tsx. A
// private daily diary — one entry per person per day (the editor upserts today's in place);
// NEVER in reports/shares, and all analytics here are computed ON-DEVICE and never leave the app.


struct Mood {
    let value: Int
    let emoji: String
    let label: String
}

let MOODS: [Mood] = [
    Mood(value: 1, emoji: "😞", label: "Rough"),
    Mood(value: 2, emoji: "😕", label: "Low"),
    Mood(value: 3, emoji: "😐", label: "Okay"),
    Mood(value: 4, emoji: "🙂", label: "Good"),
    Mood(value: 5, emoji: "😄", label: "Great"),
]

private func moodEmoji(_ m: Int?) -> String? { MOODS.first { $0.value == m }?.emoji }

/// Diverging rough→great ramp, matching web moodColor (used to tint mood dots).
private func moodColor(_ m: Int?) -> Color? {
    switch m {
    case 1: return Color(hex: 0xC2544D)
    case 2: return Color(hex: 0xD98A4E)
    case 3: return Color(hex: 0xD9B64E)
    case 4: return Color(hex: 0x7FAA6E)
    case 5: return Color(hex: 0x3F9B72)
    default: return nil
    }
}

// Curated factor/symptom/activity suggestions — one-tap chips that keep tags canonical.
let FACTOR_SUGGESTIONS: [String] = [
    "good sleep", "poor sleep", "exercise", "stress", "anxious", "low energy", "fatigue",
    "pain", "headache", "nausea", "good day", "hard day", "work", "social", "family",
    "caffeine", "alcohol", "travel", "period", "relaxed", "outdoors", "productive",
]

// Gentle, health-aware writing prompts (the "guided journaling" feel with zero AI).
private let PROMPTS: [String] = [
    "How did your body feel today?",
    "Any symptoms worth noting — when did they start or ease?",
    "What affected your energy today?",
    "How did you sleep, and how did it show up today?",
    "One thing that went well, and one that was hard.",
    "Has anything changed in how you're feeling since yesterday?",
    "What's on your mind about your health right now?",
    "Did anything trigger — or ease — how you felt?",
    "What did you do for yourself today?",
    "Anything you'd want to remember to tell your doctor?",
    "How's your stress, and what's driving it?",
    "What are you grateful for today?",
]

private func promptForDate(_ iso: String) -> String {
    let n = PROMPTS.count
    guard let d = LocalDate.parse(iso) else { return PROMPTS[0] }
    // 1-based day-of-year (java `dayOfYear` / web doy parity), stable within a calendar day.
    let doy = d.toEpochDay - LocalDate(year: d.year, month: 1, day: 1).toEpochDay + 1
    return PROMPTS[((doy % n) + n) % n]
}

/// Consecutive days ending today (or yesterday if today isn't logged) — mirrors web streakDays.
private func journalStreak(_ logged: Set<String>, _ todayIso: String) -> Int {
    var cursor = logged.contains(todayIso)
        ? todayIso
        : (LocalDate.parse(todayIso)?.minusDays(1).description ?? todayIso)
    var run = 0
    while logged.contains(cursor) {
        run += 1
        guard let next = LocalDate.parse(cursor)?.minusDays(1).description else { break }
        cursor = next
    }
    return run
}

func averageMood(_ moods: [Int?]) -> Double? {
    let v = moods.compactMap { $0 }
    return v.isEmpty ? nil : Double(v.reduce(0, +)) / Double(v.count)
}

// --- On-device "what affects your mood" (twin of web moodInsights) ---
// A factor is a tag the person typed, a condition they linked, or one DERIVED from another
// domain (a short night) — derived factors let the same correlation answer "does sleep affect
// my mood?" without asking anyone to tag it by hand.
struct FactorRef { let key: String; let label: String; let kind: String } // "tag" | "condition" | "derived"
struct EntryFactors { let mood: Int?; let factors: [FactorRef] }
struct FactorImpact: Identifiable {
    let key: String
    let label: String
    let kind: String
    let daysWith: Int
    let avgWith: Double
    let avgWithout: Double
    let delta: Double // avgWith − avgWithout
    var id: String { key }
}

/// For each factor, mean mood on days that carry it vs days that don't; only factors with at
/// least `minN` rated days on BOTH sides are returned, strongest effect first. Purely local.
func moodInsights(_ entries: [EntryFactors], minN: Int = 3) -> [FactorImpact] {
    let rated = entries.filter { $0.mood != nil }
    if rated.count < minN * 2 { return [] }
    var meta: [String: (String, String)] = [:]
    var withMoods: [String: [Int]] = [:]
    for e in rated {
        var seen = Set<String>()
        for f in e.factors {
            if !seen.insert(f.key).inserted { continue }
            if meta[f.key] == nil { meta[f.key] = (f.label, f.kind) }
            withMoods[f.key, default: []].append(e.mood!)
        }
    }
    var impacts: [FactorImpact] = []
    for (key, w) in withMoods {
        let without = rated.filter { e in !e.factors.contains { $0.key == key } }.compactMap { $0.mood }
        if w.count < minN || without.count < minN { continue }
        let avgWith = Double(w.reduce(0, +)) / Double(w.count)
        let avgWithout = Double(without.reduce(0, +)) / Double(without.count)
        let (label, kind) = meta[key]!
        impacts.append(FactorImpact(key: key, label: label, kind: kind, daysWith: w.count,
                                    avgWith: avgWith, avgWithout: avgWithout, delta: avgWith - avgWithout))
    }
    return impacts.sorted { abs($0.delta) > abs($1.delta) }
}

/// The nights (by `night_of`) that fall below this person's own short-night threshold — their
/// 25th percentile, the same dichotomisation the server-side trigger finder uses, so the
/// comparison is against their normal rather than a population number. Empty until there are
/// enough nights to have a threshold. TWIN: web `JournalPage.tsx` MoodInsightsCard.
private func shortNightDates(_ nights: [SleepEntryOut]) -> Set<String> {
    guard let below = shortNightThreshold(nights) else { return [] }
    var dates: Set<String> = []
    for n in nights {
        if let d = eligibleAsleepMinutes(n), d < below { dates.insert(n.night_of) }
    }
    return dates
}

// MARK: - Journal visibility
// TWIN of web `lib/journal.ts` (isJournalAuthor / canReadJournal / canSetJournalVisibility)
// and Android `ui/JournalScreen.kt`. These mirror the server's require_journal_access so the
// UI hides what the API would refuse; the server stays authoritative.

/// This person's journal belongs to the signed-in user (server rule 2).
func isJournalAuthor(_ member: MemberDto?, _ userId: String?) -> Bool {
    guard let member, let userId else { return false }
    return member.user_id == userId
}

/// Whether the signed-in user may READ this person's journal: their own (rule 2), an
/// unclaimed person's while they can edit (rules 3/4 — never a viewer), or one its author
/// has shared with the family (rule 5).
func canReadJournal(_ member: MemberDto?, _ userId: String?, _ canEdit: Bool) -> Bool {
    guard let member else { return false }
    if isJournalAuthor(member, userId) { return true }
    if member.user_id == nil { return canEdit }
    return member.journal_visibility == "family"
}

/// Whether the signed-in user may change who sees this journal — the author, or a caregiver
/// while the person is unclaimed. Never someone who merely READS a shared journal, and never
/// a unit owner/admin over another adult: that exclusion is the point of the control.
func canSetJournalVisibility(_ member: MemberDto?, _ userId: String?, _ canEdit: Bool) -> Bool {
    guard let member, canEdit else { return false }
    if isJournalAuthor(member, userId) { return true }
    return member.user_id == nil
}

/// Shown when the author's journal key is not on this device, wherever journal prose would
/// otherwise leave it in plain: this screen's Save and a voice-dictated note (UI/VoiceCard.swift).
let JOURNAL_KEY_LOCKED = "Private diary encryption key is locked — sign in again to save private notes."

/// The author whose journal key seals `member`'s prose: the signed-in user for their OWN journal,
/// unless they made it family-visible. Nil means the entry is stored like the rest of the record.
/// The one rule behind this screen's Save and the voice confirm card.
/// TWIN: web JournalPage ↔ Android ui/JournalScreen.kt.
func journalSealAuthor(_ member: MemberDto?, _ userId: String) -> String? {
    guard let member, member.user_id == userId, member.journal_visibility != "family" else { return nil }
    return userId
}

/// Shown while an earlier save of the day has landed but the day has not been read again.
/// TWIN: Android ui/JournalScreen.kt `JOURNAL_DAY_LOADING`.
let JOURNAL_DAY_LOADING =
    "Save is paused until today's entry loads, so a blank page can't overwrite what you already wrote."

/// Whether Save is offered — twin of Android `journalSaveEnabled` (ui/JournalScreen.kt).
/// The save REPLACES the whole day, so it waits until the day's entry is KNOWN (a successful read)
/// and there is something to save. An editor that opened blank because the read failed would
/// otherwise replace an entry written on another device that day with the one new line typed here —
/// and a save queued offline would do it later, out of sight. Displaying local captures
/// (including clock/age parks or acknowledgements) never counts as a successful read of the day.
func journalSaveEnabled(_ entriesState: LoadState<[JournalEntryOut]>, text: String, hasOtherContent: Bool) -> Bool {
    entriesState.value != nil
        && (!text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || hasOtherContent)
        // An oversized entry is refused here (inline error), never sent.
        && !clinicalTextTooLarge(text)
}

struct JournalScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    @ObservedObject private var activePerson = ActivePerson.shared
    @ObservedObject private var offline = OfflineState.shared
    @StateObject private var captures = PendingCaptures()
    @State private var projection = PendingProjection<JournalEntryOut>()
    @State private var savedCapture: CaptureReceipt?
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var journalRead: LoadState<JournalRead> = .loading
    /// The day the editor holds, when it is not today (JournalDayEditor).
    @State private var editorDay: String?
    @State private var recordsState: LoadState<RecordsRead> = .loading
    /// The same window of nights, for the derived short-night factor. Read-only: nothing
    /// about the journal leaves the device, and this adds no call beyond the sleep list.
    @State private var sleepState: LoadState<[SleepEntryOut]> = .loading

    @State private var error: String? = nil
    /// The entry the person is asked about: the version they saw, whatever a refresh brings meanwhile.
    @State private var toDelete: JournalEntryOut? = nil
    /// Why nothing was deleted: `toDelete` is now the newer entry, shown inside the question.
    @State private var deleteChanged: String? = nil

    private var fid: String { session.activeFamilyId }
    private var members: [MemberDto] { membersState.value ?? [] }
    /// A journal is private to its author — mirror the server so the UI never walks
    /// into a 403.
    private var activeMemberDto: MemberDto? { members.first { $0.id == memberId } }
    private var mayRead: Bool { canReadJournal(activeMemberDto, session.me.id, session.canEdit) }
    private var mayShare: Bool {
        canSetJournalVisibility(activeMemberDto, session.me.id, session.canEdit)
    }
    private var memberId: String? {
        preselectMemberId ?? activePerson.memberId ?? session.selfMemberId ?? members.first?.id
    }
    /// Who may write here: sharing a journal lets the family read it, never write it.
    private var editable: Bool { mayShare }
    private var todayIso: String { LocalDate.now().description }
    private var since: String { LocalDate.now().minusDays(90).description }
    private var entriesState: LoadState<[JournalEntryOut]> { journalRead.map(\.entries) }
    /// A draft or a refused save can be older than the listed window; its day is then read on its own.
    private var olderDays: [String] {
        guard let memberId else { return [] }
        let refused = JournalCapture.of(captures.current(repo).writes.filter { isJournalConflict($0) }, fid, memberId).map(\.body.entry_date)
        return Set(refused + [editorDay].compactMap { $0 }).filter { $0 < since }.sorted()
    }
    private func dayRead(_ iso: String) -> Bool { iso >= since || journalRead.value?.olderDays.contains(iso) == true }

    /// The days as this device knows them: what was read, with this device's own unsent saves over it.
    /// A save refused because its day changed is not the day's entry: it waits for the person to
    /// choose, in its own card (RefusedJournalCapture).
    private var feed: JournalFeed {
        guard let memberId else { return JournalFeed() }
        let read = captures.current(repo)
        let writes = read.writes.filter {
            $0.familyId == fid && $0.kind == "journal_entry"
        }.sorted { $0.capturedAtEpochMs < $1.capturedAtEpochMs }
        let saved = entriesState.value ?? []
        let pending = projection.update(writes, Set(saved.map(\.id)), scope: "\(fid)|\(memberId)",
            answered: journalRead.value?.answered ?? [],
            matchesRead: { journalCaptureMatchesRead($0, saved, writes) })
        let queued = pending.filter { !isJournalConflict($0) }
        return JournalFeed(
            synced: saved,
            entries: projectJournal(saved, queued, fid, memberId, authorUserId: session.me.id),
            queued: JournalCapture.of(queued, fid, memberId),
            conflicts: JournalCapture.of(pending.filter { isJournalConflict($0) }, fid, memberId),
            capturesReady: read.ready
        )
    }
    private var records: [RecordOut] { recordsState.value?.rows ?? [] }
    private var nights: [SleepEntryOut] { sleepState.value ?? [] }

    private func recordName(_ id: String) -> String { records.first { $0.id == id }?.title ?? "Linked condition" }

    var body: some View {
        let feed = feed
        ScreenColumn("Journal", eyebrow: "Private to you · never in reports or shares") {
            if mayRead, let text = savedCapture?.text(captures.current(repo).writes) { MutedText(text) }
            if memberId == nil {
                MutedText("No person selected.")
            } else if let m = activeMemberDto, !mayRead {
                // Someone else's private diary — say so plainly rather than rendering it as
                // empty, which would read as "they haven't written anything".
                SectionCard("Private") {
                    MutedText(
                        "\(m.display_name)'s journal is private to them. Only they can choose "
                            + "to share it with the family."
                    )
                }
            } else {
                if mayShare, let m = activeMemberDto {
                    JournalVisibilityCard(current: m.journal_visibility) { next in
                        Task {
                            do {
                                _ = try await repo.api.setJournalVisibility(
                                    fid, memberId: m.id, visibility: next)
                                refresh += 1
                            } catch {
                                self.error = "Could not change who can see this."
                            }
                        }
                    }
                }
                if let memberId { CaptureFeedback(repo: repo, writes: captures.current(repo).writes.filter { !isJournalConflict($0) }, familyId: fid, memberId: memberId, kinds: ["journal_entry"]) }
                if let error { Text(error).font(.subheadline).foregroundStyle(Color.brandDestructive) }
                content(feed)
            }
        }
        .actionWriteErrors(actions)
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)")
        .onChange(of: captures.confirmations) { _, _ in
            if captures.writes.contains(where: { $0.familyId == fid && ["journal_entry"].contains($0.kind) && $0.confirmedId != nil }) {
                refresh += 1
            }
        }
        // A save was refused because its day changed: read the day again to choose against it.
        .onChange(of: feed.conflicts.map(\.write.idempotencyKey)) { _, keys in if !keys.isEmpty { refresh += 1 } }
        .loadTask(id: fid, into: $membersState) { try await repo.api.members(fid) }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(refresh)|\(olderDays.joined(separator: ","))", into: $journalRead) {
            guard let m = memberId else { return JournalRead() }
            let older = olderDays
            let known = await repo.offlineQueue()?.projectionSnapshot() ?? []
            let answered = known.filter { $0.kind == "journal_entry" && ($0.confirmedId != nil || isJournalConflict($0)) }.map(\.idempotencyKey)
            var rows = try await repo.api.journalEntries(fid, memberId: m, start: since)
            for day in older { rows += try await repo.api.journalEntries(fid, memberId: m, start: day, end: day) }
            let entries = rows.map { VaultCustody.decryptJournalEntry($0, familyId: fid) }
            // The offline copy says nothing about what this device just sent, or about older days.
            if OfflineState.shared.offline { return JournalRead(entries: entries) }
            return JournalRead(entries: entries, answered: Set(answered), olderDays: Set(older))
        }
        .loadTask(id: "rec|\(fid)|\(memberId ?? "")|\(refresh)", session: session, flags: [], into: $recordsState) {
            guard let m = memberId else { return RecordsRead(rows: [], complete: true, observation: ReadObservation()) }
            return try await readRecordsOrSaved(repo.api, fid, memberId: m)
        }
        // The same window the journal itself loads — writing an entry doesn't change a
        // night, so this one isn't tied to `refresh`.
        .loadTask(id: "sleep|\(fid)|\(memberId ?? "")", into: $sleepState) {
            guard let m = memberId else { return [] }
            return try await repo.api.sleepEntries(fid, memberId: m, start: since)
        }
        .alert(
            "Delete entry?",
            isPresented: Binding(get: { toDelete != nil }, set: { if !$0 { toDelete = nil } }),
            presenting: toDelete
        ) { entry in
            if !entry.keyMissing { Button("Delete", role: .destructive) { delete(entry) } }
            Button("Cancel", role: .cancel) { toDelete = nil }
        } message: { entry in
            Text(journalDeleteQuestion(entry, changed: deleteChanged, recordName: recordName))
        }
    }

    private func delete(_ entry: JournalEntryOut) {
        let fid = fid, person = entry.member_id
        actions.run("delete|\(entry.id)", "Could not delete entry.", deleting: true) {
            do {
                try await repo.api.deleteJournalEntry(fid, entry.id, expectedUpdatedAt: entry.updated_at ?? "")
            } catch where isJournalConflict(error) {
                // Nothing was deleted. Show what the day holds now and ask again. When this read fails the
                // question keeps the old version, so another try is refused and reads again.
                guard let rows = try? await repo.rawApi.journalEntries(fid, memberId: person, start: entry.entry_date, end: entry.entry_date)
                else { throw error }
                // Not there: already deleted elsewhere.
                guard let now = rows.first(where: { $0.id == entry.id }) else { return }
                let reason = friendlyWriteError(error, "Could not delete entry.")
                let asked = await MainActor.run {
                    guard memberId == person, toDelete == nil else { return false }
                    deleteChanged = reason
                    toDelete = VaultCustody.decryptJournalEntry(now, familyId: fid)
                    return true
                }
                // Another entry's question is open: say that this one was not deleted.
                if !asked { throw error }
            }
        } onDone: { refresh += 1 }
    }

    @ViewBuilder private func content(_ feed: JournalFeed) -> some View {
        let entries = feed.entries
        let streak = journalStreak(Set(entries.map(\.entry_date)), todayIso)

        if streak > 0 {
            Text("🔥 \(streak) day\(streak == 1 ? "" : "s") in a row")
                .fontWeight(.semibold)
        }

        ForEach(feed.conflicts, id: \.write.idempotencyKey) { capture in
            let saved = feed.synced.first { $0.entry_date == capture.body.entry_date }
            RefusedJournalCapture(
                repo: repo, familyId: fid, capture: capture,
                mine: capturedJournalDraft(capture.write, session.me.id, fid, saved?.id),
                saved: saved,
                seen: journalRead.value?.answered.contains(capture.write.idempotencyKey) == true && dayRead(capture.body.entry_date) && !offline.offline,
                editable: editable && !feed.queued.contains { $0.body.entry_date == capture.body.entry_date && $0.write.willReplay },
                sealAuthor: journalSealAuthor(activeMemberDto, session.me.id),
                recordName: recordName,
                onReadAgain: { refresh += 1 }
            )
        }

        if editable, let memberId {
            JournalDayEditor(
                repo: repo, session: session, fid: fid, memberId: memberId, member: activeMemberDto,
                todayIso: todayIso, entriesState: entriesState, feed: feed, records: records, recordsIncomplete: recordsState.value?.complete == false,
                recordName: recordName, dayRead: dayRead,
                onDay: { editorDay = $0 },
                onSaved: { savedCapture = $0 },
                onRefresh: { refresh += 1 }
            )
            // Everything the editor holds belongs to one login, family and person.
            .id("\(session.me.id)|\(fid)|\(memberId)")
        }

        // On-device mood insights.
        if entries.contains(where: { $0.mood != nil }) {
            let shortNights = shortNightDates(nights)
            let annotated: [EntryFactors] = entries.map { e in
                var factors: [FactorRef] = e.tags.map { FactorRef(key: "tag:\($0)", label: $0, kind: "tag") }
                factors += e.record_ids.map {
                    FactorRef(key: "cond:\($0)", label: recordName($0), kind: "condition")
                }
                // `night_of` is the morning you woke, so it IS this journal day's date.
                if shortNights.contains(e.entry_date) {
                    factors.append(FactorRef(key: "sleep:short", label: "A short night's sleep", kind: "derived"))
                }
                return EntryFactors(mood: e.mood, factors: factors)
            }
            let impacts = moodInsights(annotated).filter { abs($0.delta) >= 0.25 }
            MoodInsightsCard(
                avg: averageMood(entries.map { $0.mood }),
                ratedDays: entries.filter { $0.mood != nil }.count,
                brighter: Array(impacts.filter { $0.delta > 0 }.prefix(4)),
                harder: Array(impacts.filter { $0.delta < 0 }.prefix(4))
            )
        }

        SectionCard("Recent entries") {
            ListState(state: entries.isEmpty ? entriesState : .loaded(entries), empty: "No entries yet.", onRetry: { refresh += 1 }) { list in
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(list.sorted { $0.entry_date > $1.entry_date }) { e in
                        JournalEntryRow(e: e, editable: editable && !e.id.hasPrefix("pending:") && !e.keyMissing, recordName: recordName) { deleteChanged = nil; toDelete = e }
                    }
                }
            }
        }
    }
}

/// The journal's days: what was read (`synced`), the same with this device's captures over it
/// (`entries`), those captures, and the saves refused because their day changed.
struct JournalFeed {
    var synced: [JournalEntryOut] = []
    var entries: [JournalEntryOut] = []
    var queued: [JournalCapture] = []
    var conflicts: [JournalCapture] = []
    var capturesReady = false
}

/// The day's editor. It never fills the form over typed words, keeps them in the encrypted offline
/// vault until they are saved, and holds Save while the version it would replace is unknown.
/// TWIN: Android ui/JournalScreen.kt ↔ web pages/JournalPage.tsx `EntryEditor`.
private struct JournalDayEditor: View {
    let repo: DossierMDRepository
    let session: Session
    let fid: String
    let memberId: String
    let member: MemberDto?
    let todayIso: String
    let entriesState: LoadState<[JournalEntryOut]>
    let feed: JournalFeed
    let records: [RecordOut]
    let recordsIncomplete: Bool
    let recordName: (String) -> String
    let dayRead: (String) -> Bool
    let onDay: (String) -> Void
    let onSaved: (CaptureReceipt) -> Void
    let onRefresh: () -> Void

    @Environment(\.scenePhase) private var scenePhase
    // ONE retained keyed attempt: a lost answer locks the editor on what was sent and Retry resends
    // that exact whole-day PUT. Held per person in the session's CreateSubmitStore: a person switch
    // hides it, returning restores it with the same key. TWIN: Android JournalScreen journalWrite.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    @State private var editor = JournalEditorState()
    /// The day in the editor: today, but words being typed keep their own day past midnight, and an
    /// unsaved draft of an earlier day is offered back under that day.
    @State private var day: String
    // Unsaved words from an earlier visit come back first; the editor waits for that read, so
    // nothing typed can overwrite them. `unreadable`: days whose words are there but do not open.
    // Nothing writes over or removes those; only a confirmed discard does.
    @State private var draftRound = 0
    @State private var draftReady = false
    @State private var unreadable: [UnreadableJournalDraft] = []
    /// An unresolved save whose text cannot be opened here: the editor lacks it.
    @State private var sentUnopened = false
    private var draftUnopened: Bool { sentUnopened || unreadable.contains { $0.day == day } }
    @State private var condQuery = ""
    @State private var error: String? = nil
    /// The damaged entry's revision the person is asked about replacing.
    @State private var replacing: String? = nil

    init(repo: DossierMDRepository, session: Session, fid: String, memberId: String, member: MemberDto?,
         todayIso: String, entriesState: LoadState<[JournalEntryOut]>, feed: JournalFeed, records: [RecordOut], recordsIncomplete: Bool,
         recordName: @escaping (String) -> String, dayRead: @escaping (String) -> Bool, onDay: @escaping (String) -> Void,
         onSaved: @escaping (CaptureReceipt) -> Void, onRefresh: @escaping () -> Void) {
        self.repo = repo; self.session = session; self.fid = fid; self.memberId = memberId; self.member = member
        self.todayIso = todayIso; self.entriesState = entriesState; self.feed = feed; self.records = records; self.recordsIncomplete = recordsIncomplete
        self.recordName = recordName; self.dayRead = dayRead; self.onDay = onDay; self.onSaved = onSaved; self.onRefresh = onRefresh
        _day = State(initialValue: todayIso)
    }

    private var journalOwner: WriteOwner { formWriteOwner(repo, fid, memberId, "journal-entries", userId: session.me.id) }
    private var journalSubmit: CreateSubmit {
        get { submitStore[journalOwner] } nonmutating set { submitStore[journalOwner] = newValue }
    }
    private var locked: Bool { journalSubmit.editsLocked }
    private var sealAuthor: String? { journalSealAuthor(member, session.me.id) }

    private var dayEntry: JournalEntryOut? { feed.entries.first { $0.entry_date == day } }
    private var syncedId: String? { feed.synced.first { $0.entry_date == day }?.id }
    private var dayCaptures: [JournalCapture] { feed.queued.filter { $0.body.entry_date == day } }
    private var dayContent: JournalDraft { dayEntry?.draft ?? JournalDraft() }
    private var dayRevision: String? {
        if let capture = dayCaptures.last { return capture.body.expected_updated_at }
        return seenRevision(dayEntry)
    }
    private var dayUndecrypted: Bool { dayEntry?.isLocked == true }
    private var dayLocked: Bool { dayUndecrypted || dayEntry?.keyMissing == true }
    // An earlier save of this day is still on its way, so the version the next one replaces is not
    // known yet: a second save is held, as on the cycle day editor.
    private var sending: Bool { dayCaptures.contains { $0.write.willReplay } }
    private var landing: Bool { dayCaptures.contains { $0.write.confirmedId != nil } }
    private var dayKnown: Bool { draftReady && feed.capturesReady && ((entriesState.value != nil && dayRead(day)) || !dayCaptures.isEmpty) }
    private var moved: Bool { dayKnown && !sending && !landing && !dayLocked && editor.moved(dayRevision) }
    /// Words that wait in a refused capture are shown there, not twice.
    private var waiting: [JournalDraft] {
        feed.conflicts.filter { $0.body.entry_date == day }.compactMap { capturedJournalDraft($0.write, session.me.id, fid, syncedId) }
    }
    private var canSave: Bool {
        !locked && !dayLocked && dayKnown && !sending && !landing && !moved && journalSaveEnabled(
            entriesState,
            text: editor.text,
            hasOtherContent: editor.mood != nil || !editor.tags.isEmpty || !editor.conditions.isEmpty
        )
    }

    private struct DayKey: Equatable {
        let day: String
        let settled: Bool
        let content: JournalDraft
        let revision: String?
        let waiting: [JournalDraft]
    }
    private struct DraftKey: Equatable {
        let day: String
        let ready: Bool
        let unopened: Bool
        let editor: JournalEditorState
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if draftReady {
                ForEach(unreadable) { draft in
                    UnreadableJournalDraftNotice(draft: draft, editing: draft.day == day) { await discardDraft(draft) }
                        .padding(.bottom, 12)
                }
            }
            if draftReady { card } else { ProgressView().frame(maxWidth: .infinity) }
        }
        .task(id: draftRound) { await loadDraft() }
        .onChange(of: day, initial: true) { _, now in onDay(now) }
        // What the day holds has landed or changed. An unresolved save pins the editor.
        .onChange(of: DayKey(day: day, settled: dayKnown && journalSubmit.snapshot == nil, content: dayContent,
                             revision: dayRevision, waiting: waiting), initial: true) { _, now in
            guard now.settled else { return }
            if now.waiting.contains(where: { editor.draft.sameAs($0) }) { editor.seed(now.content, now.revision) }
            else { editor.follow(now.content, now.revision) }
        }
        .task(id: DraftKey(day: day, ready: draftReady, unopened: draftUnopened, editor: editor)) {
            guard draftReady else { return }
            guard editor.dirty else { forgetDraft(); return }
            try? await Task.sleep(nanoseconds: 500_000_000)
            if !Task.isCancelled { flushDraft() }
        }
        .onChange(of: todayIso) {
            if draftReady && day != todayIso && !editor.dirty && journalSubmit.snapshot == nil { finishDay() }
        }
        // Leaving the screen or the app inside that half second still keeps the last words.
        .onChange(of: scenePhase) { _, phase in
            if phase != .active { flushDraft() }
            else { Task { await lookAgain() } }
        }
        .onChange(of: !editor.dirty && journalSubmit.snapshot == nil) { _, free in if free { Task { await lookAgain() } } }
        .onDisappear { flushDraft() }
        .retainsCreateSubmit(owner: journalOwner)
    }

    @ViewBuilder private var card: some View {
        let isToday = day == todayIso
        SectionCard(!isToday ? "Entry for \(fmtDate(day))" : dayEntry == nil ? "Today's entry" : "Edit today's entry") {
            fields.disabled(locked)
            notices
            if let error {
                Text(error).font(.subheadline).foregroundStyle(Color.brandDestructive)
            }
            FormActionMessage(error: journalSubmit.error,
                onRetry: journalSubmit.canRetry ? { if let snapshot = journalSubmit.snapshot { sendJournal(snapshot) } } : nil,
                retryEnabled: !journalSubmit.saving, failureRevision: journalSubmit.failureRevision,
                onStartNewAfterReview: journalSubmit.phase == .PARKED ? { journalSubmit.startNewAfterReview() } : nil)
            Button {
                if dayEntry?.isDamaged == true { replacing = dayEntry?.updated_at } else { save(replacesDamaged: false) }
            } label: {
                Text(journalSubmit.saving ? "Saving…" : isToday ? "Save today's entry" : "Save this entry").frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .disabled(!canSave)
            .replaceDamagedDialog(asked: $replacing, shown: dayEntry) { save(replacesDamaged: true) }
        }
    }

    /// Why Save waits, and the choice when the day holds something else.
    @ViewBuilder private var notices: some View {
        if sending {
            MutedText(CYCLE_DAY_SENDING)
        } else if landing || (entriesState.value != nil && !dayRead(day)) {
            MutedText(JOURNAL_DAY_LOADING)
        } else if entriesState.error != nil {
            MutedText(
                "Your journal couldn't be loaded, so saving is paused — a save now could " +
                    "replace today's entry from another device."
            )
        }
        if dayUndecrypted {
            MutedText("This day's encrypted note is locked — sign in again before editing so it isn't overwritten.")
        }
        if !moved, let dayEntry, dayEntry.unreadable != nil, let note = unreadableNote(dayEntry) { MutedText(note) }
        if moved {
            JournalConflictNotice(
                message: dayEntry == nil ? JournalConflictCopy.DELETED : JournalConflictCopy.CHANGED,
                saved: dayEntry, recordName: recordName, enabled: !locked,
                onKeepMine: { editor.keepMine(dayContent, dayRevision) },
                onUseSaved: { editor.seed(dayContent, dayRevision); finishDay() }
            )
        } else if editor.restored && editor.dirty {
            HStack(spacing: 8) {
                MutedText(JournalConflictCopy.RESTORED)
                Button(JournalConflictCopy.DISCARD_DRAFT) {
                    if dayKnown { editor.seed(dayContent, dayRevision) } else { editor.seed(JournalDraft(), nil) }
                    finishDay()
                }
                .disabled(locked)
            }
        }
    }

    @ViewBuilder private var fields: some View {
        VStack(alignment: .leading, spacing: 8) {
            if editor.text.isBlank {
                Text(promptForDate(day))
                    .font(.subheadline).italic()
                    .foregroundStyle(Color.brandMutedFg)
            }
            MultilineField("How was your day?", text: $editor.text, minLines: 4)
            ClinicalTextError(value: editor.text)
            Text("Mood").font(.footnote).foregroundStyle(Color.brandMutedFg)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(MOODS, id: \.value) { m in
                        Chip(label: "\(m.emoji) \(m.label)", selected: editor.mood == m.value) {
                            editor.mood = (editor.mood == m.value) ? nil : m.value
                        }
                    }
                }
            }
            Field("Tags (comma-separated)", text: $editor.tagsInput)
            // One-tap factor suggestions.
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(FACTOR_SUGGESTIONS.filter { !editor.tags.contains($0) }.prefix(12), id: \.self) { f in
                        Chip(label: "+ \(f)", selected: false) { addFactor(f) }
                    }
                }
            }
            conditionLinks
        }
    }

    /// Condition linking: search the person's own records; selected shown as chips.
    @ViewBuilder private var conditionLinks: some View {
        Text("Conditions").font(.footnote).foregroundStyle(Color.brandMutedFg)
        if !editor.conditions.isEmpty {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(editor.conditions.sorted(), id: \.self) { id in
                        SelectedConditionChip(name: recordName(id)) { editor.conditions.remove(id) }
                    }
                }
            }
        }
        if records.isEmpty {
            MutedText(recordsIncomplete ? EMERGENCY_INCOMPLETE : "No conditions recorded for this person yet.")
        } else {
            Field("Link a condition…", text: $condQuery)
            if !conditionMatches.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(conditionMatches) { r in
                            Chip(label: r.title, selected: false) {
                                editor.conditions.insert(r.id)
                                condQuery = ""
                            }
                        }
                    }
                }
            }
        }
    }

    private var conditionMatches: [RecordOut] {
        if condQuery.isBlank { return [] }
        return Array(records.filter {
            !editor.conditions.contains($0.id) && $0.title.range(of: condQuery.trimmed, options: .caseInsensitive) != nil
        }.prefix(6))
    }

    private func addFactor(_ f: String) {
        if !editor.tags.contains(f) { editor.tagsInput = (editor.tags + [f]).joined(separator: ", ") }
    }

    // --- the unsaved draft ----------------------------------------------------------------

    private func loadDraft() async {
        guard !draftReady else { return }
        let stored = await repo.journalDrafts(session.me.id, fid, memberId)
        guard !Task.isCancelled else { return }
        let found = openJournalDrafts(stored, session.me.id)
        unreadable = found.unreadable
        sentUnopened = false
        if let sent = try? journalSubmit.snapshot?.decoded(JournalEntryUpsert.self) {
            // An unresolved save shows exactly the whole day it sent.
            day = sent.entry_date
            let opened = sentJournalDraft(sent, session.me.id, fid, [syncedId]) ?? found.opened.first { $0.day == sent.entry_date }?.words
            sentUnopened = opened == nil
            editor.restore(opened ?? JournalDraft(mood: sent.mood, tags: sent.tags, conditions: sent.record_ids),
                           sent.replace_unreadable == true ? sent.expected_updated_at.map { damagedRevision + $0 } : sent.expected_updated_at)
        } else if let kept = found.opened.first {
            day = kept.day
            editor.restore(kept.words, kept.base)
        } else if day != todayIso {
            day = todayIso
            editor.seed(JournalDraft(), nil)
        }
        draftReady = true
    }

    /// Words that did not open may open now, or be lost for good. Never replaces words on screen, nor a
    /// save that is not settled.
    private func lookAgain() async {
        guard draftReady, unreadable.contains(where: { !$0.damaged }) else { return }
        let now = openJournalDrafts(await repo.journalDrafts(session.me.id, fid, memberId), session.me.id).unreadable
        guard draftReady else { return }
        if unreadable.contains(where: { old in !now.contains { $0.day == old.day } }) && !editor.dirty && journalSubmit.snapshot == nil {
            editor.seed(JournalDraft(), nil)
            draftReady = false
            draftRound += 1
        } else {
            // A day that opens by now stays listed until it can be shown, so nothing writes over it.
            unreadable = unreadable.map { old in now.first { $0.day == old.day && $0.damaged } ?? old }
        }
    }

    private func flushDraft() {
        guard draftReady, !draftUnopened, editor.dirty,
              let stored = StoredJournalDraft.of(editor.draft, base: editor.base, sealAuthor: sealAuthor, day: day) else { return }
        repo.keepJournalDraft(session.me.id, fid, memberId, day, stored)
    }

    private func forgetDraft() {
        if !draftUnopened { repo.keepJournalDraft(session.me.id, fid, memberId, day, nil) }
    }

    /// False when it failed.
    private func discardDraft(_ draft: UnreadableJournalDraft) async -> Bool {
        if await repo.discardJournalDraft(session.me.id, fid, memberId, draft.day) {
            unreadable.removeAll { $0.day == draft.day }
            return true
        }
        if openJournalDrafts(await repo.journalDrafts(session.me.id, fid, memberId), session.me.id).unreadable.contains(draft) { return false }
        // They may open again: read them, unless that would replace words on screen.
        unreadable = unreadable.map { $0 == draft ? UnreadableJournalDraft(day: draft.day, damaged: false) : $0 }
        if !editor.dirty && journalSubmit.snapshot == nil {
            editor.seed(JournalDraft(), nil)
            draftReady = false
            draftRound += 1
        }
        return true
    }

    /// The words of `day` are saved, or given up: back to today, or to an older draft.
    private func finishDay() {
        forgetDraft()
        if day != todayIso {
            editor.seed(JournalDraft(), nil)
            draftReady = false
            draftRound += 1
        }
    }

    // --- saving -----------------------------------------------------------------------------

    private func save(replacesDamaged: Bool) {
        guard canSave else { return }
        let rawText = editor.text.trimmed
        let sealedText = (sealAuthor != nil && !rawText.isEmpty)
            ? VaultCustody.encryptJournalText(authorUserId: sealAuthor!, entryDateIso: day, plaintext: rawText, familyId: fid, entryId: syncedId)
            : nil
        if sealAuthor != nil && !rawText.isEmpty && sealedText == nil {
            error = JOURNAL_KEY_LOCKED
            return
        }
        let body = JournalEntryUpsert(
            member_id: memberId,
            entry_date: day,
            text: sealedText != nil ? "" : rawText,
            encrypted_text: sealedText,
            mood: editor.mood,
            tags: Array(editor.tags.prefix(10)),
            record_ids: editor.conditions.sorted(),
            expected_updated_at: sentRevision(editor.base),
            replace_unreadable: replacesDamaged ? true : nil
        )
        error = nil
        do { sendJournal(try formWriteSnapshot(body, owner: journalOwner, submit: journalSubmit)) }
        catch { journalSubmit.end(formWriteFailureMessage(error, "Could not save your entry.")) }
    }

    /// The ONE sender for Save and Retry (a closure, so both resend this exact frozen day).
    /// A quick log: queued when DossierMD can't be reached and replayed
    /// as the same whole-day PUT — safe only behind `journalSaveEnabled`. A queued entry is not
    /// re-read: offline that read fails and would leave the day unknown.
    private var sendJournal: (WriteSnapshot) -> Void { { proposal in
        var write = submitStore[proposal.owner]
        guard formWriteCurrent(proposal, repo: repo), let frozen = write.begin(snapshot: proposal) else { return }
        submitStore[proposal.owner] = write
        let attempt = write.attempt
        // The same authenticated data as `save()`: the family and, once it exists, the day's entry id.
        let sealUid = sealAuthor, sealEntryId = syncedId
        // Captures that will never be sent, refused or too old: this save replaces them.
        let replaced = dayCaptures.map(\.write).filter { !$0.willReplay && $0.confirmedId == nil }
            .map(\.idempotencyKey).filter { $0 != frozen.key }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let outcome = try await repo.saveJournalEntry(snapshot.owner.familyId, try snapshot.decoded(JournalEntryUpsert.self), idempotencyKey: snapshot.key, sealAuthorUserId: sealUid, sealEntryId: sealEntryId)
                if let queue = repo.offlineQueue() { for key in replaced { try? await queue.remove(key) } }
                return outcome
            }
            // Nothing was stored. The words stay here (a queued save's wait in its refused capture)
            // and the day is read again to choose.
            let changed = isJournalConflict(result.error)
            // A day hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo),
                  submitStore.settle(frozen, attempt: attempt, changed ? FormWriteResult(outcome: .SYNCED, error: nil) : result) else { return }
            if changed { onRefresh(); return }
            guard let outcome = result.outcome else { return }
            onSaved(CaptureReceipt(key: frozen.key, outcome: outcome))
            settleEditor(frozen, sealEntryId)
            if outcome == .SYNCED { onRefresh() }
        }
    } }

    /// `frozen` is saved. Words changed since it was sent (after a refusal that left the form open,
    /// then Retry) stay as unsaved words on top of it.
    private func settleEditor(_ frozen: WriteSnapshot, _ entryId: String?) {
        let sent = (try? frozen.decoded(JournalEntryUpsert.self)).flatMap { sentJournalDraft($0, session.me.id, fid, [entryId]) }
        var typed = editor.draft
        typed.tags = Array(typed.tags.prefix(10))
        if let sent, !typed.sameAs(sent) { editor.keepMine(sent, editor.base); return }
        editor.seed(typed, editor.base)
        finishDay()
    }
}

/// A captured save the server refused because the day changed. It is held here for the person: never
/// resent as it stands (the same revision would be refused for ever), never dropped. The saved entry
/// is shown only from a live read (`seen`), so nobody chooses against a copy from before the change.
/// TWIN: Android ui/JournalDraft.kt `RefusedJournalCapture`.
private struct RefusedJournalCapture: View {
    let repo: DossierMDRepository
    let familyId: String
    let capture: JournalCapture
    /// The captured words in the clear, or nil while they cannot be opened.
    let mine: JournalDraft?
    let saved: JournalEntryOut?
    let seen: Bool
    let editable: Bool
    let sealAuthor: String?
    let recordName: (String) -> String
    let onReadAgain: () -> Void

    @State private var busy = false
    @State private var error: String?
    @State private var replacing: String?

    private var locked: Bool { mine == nil || saved?.isLocked == true }

    var body: some View {
        SectionCard("Journal · \(fmtDate(capture.body.entry_date))") {
            if !seen || locked {
                Text(JournalConflictCopy.REFUSED).accessibilityAddTraits(.updatesFrequently)
                if let mine { JournalDraftSummary(heading: JournalConflictCopy.MINE_HEADING, content: mine, recordName: recordName) }
                MutedText(locked ? JournalConflictCopy.LOCKED : JournalConflictCopy.UNREAD)
                if !locked { Button("Try again", action: onReadAgain) }
            } else {
                JournalConflictNotice(
                    message: saved == nil ? JournalConflictCopy.DELETED : JournalConflictCopy.REFUSED,
                    saved: saved, recordName: recordName, enabled: editable && !busy, mine: mine,
                    onKeepMine: saved?.keyMissing == true ? nil : {
                        if saved?.isDamaged == true { replacing = saved?.updated_at } else { keepMine() }
                    },
                    onUseSaved: { settle { try await repo.offlineQueue()?.remove(capture.write.idempotencyKey) } }
                )
            }
            if let error { WriteErrorText(message: error) }
        }
        .replaceDamagedDialog(asked: $replacing, shown: saved, onConfirm: keepMine)
    }

    private func keepMine() {
        guard let mine else { return }
        // Sealed again for the entry it now replaces; the revision is the one on screen.
        var corrected = capture.body
        corrected.text = mine.text
        corrected.encrypted_text = nil
        corrected.expected_updated_at = saved?.updated_at
        corrected.replace_unreadable = saved?.isDamaged == true ? true : nil
        let entryId = saved?.id, author = sealAuthor, body = corrected
        settle {
            _ = try await recaptureReviewed(repo, capture.write, body) { idempotencyKey in
                try await repo.saveJournalEntry(familyId, body, idempotencyKey: idempotencyKey, sealAuthorUserId: author, sealEntryId: entryId)
            }
        }
    }

    private func settle(_ action: @escaping () async throws -> Void) {
        guard !busy else { return }
        busy = true
        error = nil
        Task { @MainActor in
            defer { busy = false }
            do {
                try await action()
                onReadAgain()
            } catch is CancellationError {
            } catch {
                self.error = friendlyWriteError(error, "Could not save your choice. Try again.")
            }
        }
    }
}

private struct SelectedConditionChip: View {
    let name: String
    let onRemove: () -> Void
    var body: some View {
        HStack(spacing: 4) {
            Text("🩺 \(name)").font(.footnote).fontWeight(.medium)
            Button(action: onRemove) {
                Image(systemName: "xmark").font(.system(size: 10, weight: .semibold))
            }
            .accessibilityLabel("Unlink \(name)")
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandAccent))
        .foregroundStyle(Color.brandAccentFg)
    }
}

private struct MoodInsightsCard: View {
    let avg: Double?
    let ratedDays: Int
    let brighter: [FactorImpact]
    let harder: [FactorImpact]

    var body: some View {
        SectionCard("Mood insights") {
            MoodInsightsBody(avg: avg, ratedDays: ratedDays, brighter: brighter, harder: harder)
        }
    }
}

/// The insight lines without their card — the hub mood tile frames them itself.
/// TWIN: android JournalScreen.kt `MoodInsightsBody`.
struct MoodInsightsBody: View {
    let avg: Double?
    let ratedDays: Int
    let brighter: [FactorImpact]
    let harder: [FactorImpact]

    var body: some View {
        if let avg {
            Text("\(moodEmoji(Int(avg.rounded())) ?? "") \(String(format: "%.1f", avg))/5 · avg over \(ratedDays) rated day\(ratedDays == 1 ? "" : "s")")
                .fontWeight(.semibold)
        }
        if brighter.isEmpty && harder.isEmpty {
            MutedText("Keep logging your mood alongside tags and conditions — once a factor shows up on a few rated days, its effect appears here.")
        } else {
            if !harder.isEmpty { ImpactList(title: "Harder days", impacts: harder) }
            if !brighter.isEmpty { ImpactList(title: "Brighter days", impacts: brighter) }
        }
    }
}

private struct ImpactList: View {
    let title: String
    let impacts: [FactorImpact]
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.footnote).fontWeight(.medium)
            ForEach(impacts) { i in
                HStack {
                    // A derived factor wasn't tagged by hand — mark it so it reads as
                    // something the app worked out, not something the person typed.
                    if i.kind == "derived" {
                        Image(systemName: "moon")
                            .font(.caption)
                            .foregroundStyle(Color.brandMutedFg)
                            .accessibilityHidden(true)
                    }
                    Text(i.kind == "tag" ? "#\(i.label)" : i.label).font(.body)
                    Spacer(minLength: 8)
                    Text("\(moodEmoji(Int(i.avgWith.rounded())) ?? "") \(String(format: "%.1f", i.avgWith)) · \(i.daysWith)d")
                        .font(.caption).foregroundStyle(Color.brandMutedFg)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct JournalEntryRow: View {
    let e: JournalEntryOut
    let editable: Bool
    let recordName: (String) -> String
    let onDelete: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                if let c = moodColor(e.mood) {
                    RoundedRectangle(cornerRadius: 3).fill(c).frame(width: 10, height: 10)
                }
                Text(fmtDate(e.entry_date)).fontWeight(.semibold)
                if let em = moodEmoji(e.mood) { Text(em) }
                Spacer(minLength: 0)
                if editable {
                    Button("Delete", action: onDelete)
                }
            }
            if !e.text.isBlank {
                Text(e.text).font(.body)
            } else if let note = unreadableNote(e) {
                Text(note)
                    .font(.caption)
                    .italic()
                    .foregroundStyle(Color.brandMutedFg)
            }
            if !e.record_ids.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(e.record_ids, id: \.self) { id in
                            Text("🩺 \(recordName(id))")
                                .font(.caption)
                                .foregroundStyle(Color.brandAccentFg)
                                .padding(.horizontal, 6).padding(.vertical, 2)
                                .background(RoundedRectangle(cornerRadius: 6).fill(Color.brandAccent))
                        }
                    }
                }
            }
            if !e.tags.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(e.tags, id: \.self) { t in
                            Text("#\(t)").font(.caption).foregroundStyle(Color.brandPrimary)
                        }
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}


/// Who can see this journal — shown to the AUTHOR only.
/// TWIN of web `components/JournalVisibilityCard.tsx` and Android `JournalVisibilityCard`.
///
/// The copy deliberately does NOT claim nobody else can read it: entries are encrypted under
/// the FAMILY key, so a recovery-phrase holder can restore a backup and read them. This is an
/// authorization boundary, not a cryptographic one — and the bug it fixed was copy that
/// overclaimed, so overclaiming differently would be no better.
struct JournalVisibilityCard: View {
    let current: String
    let onChange: (String) -> Void

    private var shared: Bool { current == "family" }

    var body: some View {
        SectionCard("Who can see this") {
            MutedText(
                shared
                    ? "Anyone in your family can read your entries. Only you can write them."
                    : "Only you can open this journal in the app."
            )
            Button(shared ? "Make it private again" : "Share with my family") {
                onChange(shared ? "private" : "family")
            }
            .buttonStyle(.bordered)
            Text(
                "Sharing lets them read, never write. Whoever holds this family's recovery "
                    + "phrase can still restore a backup containing it."
            )
            .font(.footnote)
            .foregroundStyle(.secondary)
        }
    }
}
