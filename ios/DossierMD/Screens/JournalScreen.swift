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

// The same prompts when a caregiver writes for someone who has no login: same order, same length.
private func promptsAbout(_ name: String) -> [String] {
    [
        "How did \(name)'s body feel today?",
        "Any symptoms worth noting — when did they start or ease?",
        "What affected \(name)'s energy today?",
        "How did \(name) sleep, and how did it show up today?",
        "One thing that went well, and one that was hard.",
        "Has anything changed in how \(name) is feeling since yesterday?",
        "What's on \(name)'s mind about their health right now?",
        "Did anything trigger — or ease — how \(name) felt?",
        "What did \(name) enjoy today?",
        "Anything you'd want to remember to tell \(name)'s doctor?",
        "How's \(name)'s stress, and what's driving it?",
        "What was a good moment for \(name) today?",
    ]
}

/// What today's entry asks. TWIN: web `journalQuestion`, Android `journalQuestion`.
func journalQuestion(_ about: String?) -> String { "How was \(about.map { "\($0)'s" } ?? "your") day?" }

/// The server keeps ten tags on a day.
private let MAX_TAGS = 10

/// `about`: the person a caregiver writes for, or nil in the writer's own journal.
func promptForDate(_ iso: String, about: String? = nil) -> String {
    let prompts = about.map(promptsAbout) ?? PROMPTS
    let n = prompts.count
    guard let d = LocalDate.parse(iso) else { return prompts[0] }
    // 1-based day-of-year (java `dayOfYear` / web doy parity), stable within a calendar day.
    let doy = d.toEpochDay - LocalDate(year: d.year, month: 1, day: 1).toEpochDay + 1
    return prompts[((doy % n) + n) % n]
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
/// also while it is shared with the family (only UI/JournalShare.swift sends its words readable). Nil means the entry is stored like the rest of the record.
/// The one rule behind this screen's Save and the voice confirm card.
/// TWIN: web JournalPage ↔ Android ui/JournalScreen.kt.
func journalSealAuthor(_ member: MemberDto?, _ userId: String) -> String? {
    isJournalAuthor(member, userId) ? userId : nil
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
        ScreenColumn("Journal") {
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
                    JournalVisibility(
                        repo: repo, familyId: fid, member: m,
                        unitName: session.me.units.first { $0.id == fid }?.name ?? "your family",
                        authorUserId: isJournalAuthor(m, session.me.id) ? session.me.id : nil,
                        entries: feed.synced
                    ) {
                        // In place: a reload would take the card and the editor off the screen.
                        let family = fid
                        if let people = try? await repo.api.members(family), family == fid { membersState = .loaded(people) }
                        refresh += 1
                    }
                    .id("\(session.me.id)|\(fid)|\(m.id)")
                } else if let m = activeMemberDto {
                    JournalPrivacyLine(text: journalPrivacy(shared: m.journal_visibility == "family", own: isJournalAuthor(m, session.me.id)))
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
            let entries = rows.map { VaultCustody.decryptJournalEntry($0, familyId: fid, memberId: m) }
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
                    toDelete = VaultCustody.decryptJournalEntry(now, familyId: fid, memberId: person)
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

        let streakText = streak > 0 ? "🔥 \(streak) day\(streak == 1 ? "" : "s") in a row" : nil
        if !editable, let streakText { Text(streakText).fontWeight(.semibold) }

        ForEach(feed.conflicts, id: \.write.idempotencyKey) { capture in
            let saved = feed.synced.first { $0.entry_date == capture.body.entry_date }
            RefusedJournalCapture(
                repo: repo, familyId: fid, capture: capture,
                mine: capturedJournalDraft(capture.write, session.me.id),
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
                todayIso: todayIso, entriesState: entriesState, feed: feed, streakText: streakText, recordsState: recordsState,
                recordName: recordName, dayRead: dayRead,
                onDay: { editorDay = $0 },
                onSaved: { savedCapture = $0 },
                onRefresh: { refresh += 1 }
            )
            // Everything the editor holds belongs to one login, family and person.
            .id("\(session.me.id)|\(fid)|\(memberId)")
        }

        SectionCard("Recent entries") {
            ListState(state: entries.isEmpty ? entriesState : .loaded(entries), empty: "No entries yet. Each day you save appears here.", onRetry: { refresh += 1 }) { list in
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(list.sorted { $0.entry_date > $1.entry_date }) { e in
                        JournalEntryRow(e: e, userId: session.me.id, editable: editable && !e.id.hasPrefix("pending:") && !e.keyMissing, recordName: recordName) { deleteChanged = nil; toDelete = e }
                    }
                }
            }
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
    let streakText: String?
    let recordsState: LoadState<RecordsRead>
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
    @State private var tagSheet = false
    @State private var conditionSheet = false
    @State private var error: String? = nil
    /// The damaged entry's revision the person is asked about replacing.
    @State private var replacing: String? = nil

    init(repo: DossierMDRepository, session: Session, fid: String, memberId: String, member: MemberDto?,
         todayIso: String, entriesState: LoadState<[JournalEntryOut]>, feed: JournalFeed, streakText: String?, recordsState: LoadState<RecordsRead>,
         recordName: @escaping (String) -> String, dayRead: @escaping (String) -> Bool, onDay: @escaping (String) -> Void,
         onSaved: @escaping (CaptureReceipt) -> Void, onRefresh: @escaping () -> Void) {
        self.repo = repo; self.session = session; self.fid = fid; self.memberId = memberId; self.member = member
        self.todayIso = todayIso; self.entriesState = entriesState; self.feed = feed; self.streakText = streakText; self.recordsState = recordsState
        self.recordName = recordName; self.dayRead = dayRead; self.onDay = onDay; self.onSaved = onSaved; self.onRefresh = onRefresh
        _day = State(initialValue: todayIso)
    }

    private var journalOwner: WriteOwner { formWriteOwner(repo, fid, memberId, "journal-entries", userId: session.me.id) }
    private var journalSubmit: CreateSubmit {
        get { submitStore[journalOwner] } nonmutating set { submitStore[journalOwner] = newValue }
    }
    private var locked: Bool { journalSubmit.editsLocked }
    private var sealAuthor: String? { journalSealAuthor(member, session.me.id) }

    /// Someone without a login: the page names them, because "you" would mean the writer.
    private var about: String? { isJournalAuthor(member, session.me.id) ? nil : member?.display_name }
    private var question: String { day == todayIso ? journalQuestion(about) : "Entry for \(fmtDate(day))" }

    private var dayEntry: JournalEntryOut? { feed.entries.first { $0.entry_date == day } }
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
        feed.conflicts.filter { $0.body.entry_date == day }.compactMap { capturedJournalDraft($0.write, session.me.id) }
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
        SectionCard {
            HStack(spacing: 8) {
                SectionLabel(fmtDayHeading(day) + (dayCaptures.isEmpty && dayKnown && dayEntry?.draft.sameAs(editor.draft) == true ? " · Saved" : ""))
                Spacer(minLength: 0)
                if let streakText { Text(streakText).font(.footnote.weight(.semibold)) }
            }
            Text(question).font(.system(.title2, design: .serif)).accessibilityAddTraits(.isHeader)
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
            MoodRow(mood: $editor.mood)
            MultilineField("Notes", text: $editor.text, minLines: 4, placeholder: promptForDate(day, about: about))
            ClinicalTextError(value: editor.text)
            Text("Tags").font(.footnote).foregroundStyle(Color.brandMutedFg)
            TagPills(editor: $editor, suggestions: 4) { Chip(label: "More tags", selected: false) { tagSheet = true } }
            Text("Linked conditions").font(.footnote).foregroundStyle(Color.brandMutedFg)
            FlowLayout(spacing: 6) {
                ForEach(editor.conditions.sorted(), id: \.self) { id in
                    ChosenChip(text: "🩺 \(recordName(id))", removeLabel: "Unlink \(recordName(id))") { editor.conditions.remove(id) }
                }
                Chip(label: "+ Link a condition", selected: false) { conditionSheet = true }
            }
        }
        .sheet(isPresented: $tagSheet) { TagSheet(editor: $editor) { tagSheet = false } }
        .sheet(isPresented: $conditionSheet) {
            ConditionSheet(linked: $editor.conditions, state: recordsState, onRetry: onRefresh) { conditionSheet = false }
        }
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
            let opened = sentJournalDraft(sent, session.me.id) ?? found.opened.first { $0.day == sent.entry_date }?.words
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
              let stored = StoredJournalDraft.of(editor.draft, base: editor.base, sealAuthor: sealAuthor, day: day, familyId: fid, memberId: memberId) else { return }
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
        // Words that came sealed leave sealed, also from the journal of someone without a login.
        let sealedText = rawText.isEmpty ? nil : editor.draft.sealed ?? sealAuthor.flatMap {
            VaultCustody.encryptJournalText(authorUserId: $0, entryDateIso: day, plaintext: rawText, familyId: fid, memberId: memberId)
        }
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
        let sealUid = sealAuthor
        // Captures that will never be sent, refused or too old: this save replaces them.
        let replaced = dayCaptures.map(\.write).filter { !$0.willReplay && $0.confirmedId == nil }
            .map(\.idempotencyKey).filter { $0 != frozen.key }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let outcome = try await repo.saveJournalEntry(snapshot.owner.familyId, try snapshot.decoded(JournalEntryUpsert.self), idempotencyKey: snapshot.key, sealAuthorUserId: sealUid)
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
            settleEditor(frozen)
            if outcome == .SYNCED { onRefresh() }
        }
    } }

    /// `frozen` is saved. Words changed since it was sent (after a refusal that left the form open,
    /// then Retry) stay as unsaved words on top of it.
    private func settleEditor(_ frozen: WriteSnapshot) {
        let sent = (try? frozen.decoded(JournalEntryUpsert.self)).flatMap { sentJournalDraft($0, session.me.id) }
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
        guard mine != nil else { return }
        // The same words in the same seal; the revision is the one on screen.
        var corrected = capture.body
        corrected.expected_updated_at = saved?.updated_at
        corrected.replace_unreadable = saved?.isDamaged == true ? true : nil
        let author = sealAuthor, body = corrected
        settle {
            _ = try await recaptureReviewed(repo, capture.write, body) { idempotencyKey in
                try await repo.saveJournalEntry(familyId, body, idempotencyKey: idempotencyKey, sealAuthorUserId: author)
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

/// The five moods in one row; tapping the chosen one clears it. At the largest text sizes they wrap.
private struct MoodRow: View {
    @Binding var mood: Int?
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 6), count: typeSize.isAccessibilitySize ? 2 : MOODS.count), spacing: 6) {
            ForEach(MOODS, id: \.value) { m in
                let selected = mood == m.value
                Button { mood = selected ? nil : m.value } label: {
                    VStack(spacing: 2) {
                        Text(m.emoji).font(.title2)
                        Text(m.label).font(.caption).fontWeight(selected ? .semibold : .regular).lineLimit(1).minimumScaleFactor(0.8)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 8)
                    .background(RoundedRectangle(cornerRadius: 12).fill(selected ? Color.brandAccent : Color.brandMuted))
                    .overlay(RoundedRectangle(cornerRadius: 12).stroke(selected ? Color.brandPrimary : Color.clear, lineWidth: 1.5))
                    .foregroundStyle(selected ? Color.brandAccentFg : Color.brandForeground)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(m.label)
                .accessibilityAddTraits(selected ? .isSelected : [])
            }
        }
    }
}

/// Something chosen for the entry; a tap takes it off again.
private struct ChosenChip: View {
    let text: String
    let removeLabel: String
    let onRemove: () -> Void
    var body: some View {
        Button(action: onRemove) {
            HStack(spacing: 4) {
                Text(text).font(.footnote).fontWeight(.medium)
                Image(systemName: "xmark").font(.system(size: 10, weight: .semibold)).accessibilityHidden(true)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandAccent))
            .foregroundStyle(Color.brandAccentFg)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(removeLabel)
    }
}

private extension JournalEditorState {
    mutating func addTags(_ added: [String]) {
        var all = tags
        for tag in added where !tag.isEmpty && !all.contains(tag) && all.count < MAX_TAGS { all.append(tag) }
        tagsInput = all.joined(separator: ", ")
    }
}

/// The day's tags, then one-tap suggestions while there is room for more, then `more`.
private struct TagPills<More: View>: View {
    @Binding var editor: JournalEditorState
    let suggestions: Int
    @ViewBuilder let more: More

    var body: some View {
        FlowLayout(spacing: 6) {
            ForEach(editor.tags, id: \.self) { tag in
                ChosenChip(text: tag, removeLabel: "Remove tag \(tag)") {
                    editor.tagsInput = editor.tags.filter { $0 != tag }.joined(separator: ", ")
                }
            }
            if editor.tags.count < MAX_TAGS {
                ForEach(FACTOR_SUGGESTIONS.filter { !editor.tags.contains($0) }.prefix(suggestions), id: \.self) { f in
                    Chip(label: "+ \(f)", selected: false) { editor.addTags([f]) }
                }
            }
            more
        }
    }
}

private struct TagSheet: View {
    @Binding var editor: JournalEditorState
    let onClose: () -> Void
    @State private var typed = ""

    private func add() {
        editor.addTags(typed.split(separator: ",").map { String($0).trimmed })
        typed = ""
    }

    var body: some View {
        JournalSheet(title: "Tags", closeLabel: "Done", onClose: onClose) {
            Field("Type a tag of your own", text: $typed)
                .submitLabel(.done)
                .onSubmit(add)
                .disabled(editor.tags.count >= MAX_TAGS)
            HStack {
                MutedText("Up to \(MAX_TAGS) tags on a day.")
                Spacer()
                if !typed.isBlank { Button("Add", action: add).frame(minHeight: 44) }
            }
            TagPills(editor: $editor, suggestions: FACTOR_SUGGESTIONS.count) { EmptyView() }
        }
        .presentationDetents([.large])
        // However the sheet closes, a typed tag is kept.
        .onDisappear(perform: add)
    }
}

private struct ConditionSheet: View {
    @Binding var linked: Set<String>
    let state: LoadState<RecordsRead>
    let onRetry: () -> Void
    let onClose: () -> Void
    @State private var query = ""

    var body: some View {
        JournalSheet(title: "Link a condition", closeLabel: "Done", onClose: onClose) {
            ListState(state: state.map(\.rows),
                      empty: state.value?.complete == false ? EMERGENCY_INCOMPLETE : "No conditions recorded for this person yet.",
                      onRetry: onRetry) { rows in
                Field("Search", text: $query)
                let matches = query.isBlank ? rows : rows.filter { $0.title.range(of: query.trimmed, options: .caseInsensitive) != nil }
                // A partial copy never says that something is not there.
                if state.value?.complete == false { MutedText(EMERGENCY_INCOMPLETE) }
                else if matches.isEmpty { MutedText("No matches.") }
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(matches) { r in
                        let chosen = linked.contains(r.id)
                        Button {
                            if chosen { linked.remove(r.id) } else { linked.insert(r.id) }
                        } label: {
                            HStack {
                                Text(r.title).font(.body)
                                Spacer()
                                if chosen { Image(systemName: "checkmark").foregroundStyle(Color.brandPrimary).accessibilityHidden(true) }
                            }
                            .padding(.vertical, 12)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(chosen ? .isSelected : [])
                        Divider().overlay(Color.brandBorder)
                    }
                }
            }
        }
        .presentationDetents([.large])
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
    let userId: String
    let editable: Bool
    let recordName: (String) -> String
    let onDelete: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            moodTile
            details
        }
    }

    @ViewBuilder private var moodTile: some View {
        let mood = MOODS.first { $0.value == e.mood }
        ZStack {
            RoundedRectangle(cornerRadius: 12).fill(moodColor(e.mood)?.opacity(0.22) ?? Color.brandMuted)
            if let mood { Text(mood.emoji) }
            else { Image(systemName: "square.and.pencil").font(.footnote).foregroundStyle(Color.brandMutedFg) }
        }
        .frame(width: 34, height: 34)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(mood.map { "Mood: \($0.label)" } ?? "")
        .accessibilityHidden(mood == nil)
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Text(fmtDayHeading(e.entry_date)).fontWeight(.semibold)
                Spacer(minLength: 0)
                if editable {
                    Button(action: onDelete) { Image(systemName: "trash").frame(width: 44, height: 34) }
                        .foregroundStyle(Color.brandMutedFg)
                        .accessibilityLabel("Delete entry for \(fmtDate(e.entry_date))")
                }
            }
            if !e.text.isBlank {
                Text(e.text).font(.body)
            } else if let note = unreadableNote(e, userId) {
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
