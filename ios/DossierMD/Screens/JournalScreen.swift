import SwiftUI

// Port of android ui/JournalScreen.kt. Twin of web/src/lib/journal.ts + JournalPage.tsx. A
// private daily diary — one entry per person per day (the editor upserts today's in place);
// NEVER in reports/shares, and all analytics here are computed ON-DEVICE and never leave the app.

fileprivate extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
    var isBlank: Bool { trimmed.isEmpty }
}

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

/// Whether Save is offered — twin of Android `journalSaveEnabled` (ui/JournalScreen.kt).
/// The save REPLACES the whole day, so it waits until the day's entry is KNOWN (a successful read)
/// and there is something to save. An editor that opened blank because the read failed would
/// otherwise replace an entry written on another device that day with the one new line typed here —
/// and a save queued offline would do it later, out of sight. Android's other escape, a day this
/// device already has a replayable capture queued for, is not used here. Displaying local captures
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
    @StateObject private var captures = PendingCaptures()
    @State private var projection = PendingProjection<JournalEntryOut>()
    @State private var savedCapture: CaptureReceipt?
    @State private var refresh = 0
    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var entriesState: LoadState<[JournalEntryOut]> = .loading
    @State private var recordsState: LoadState<[RecordOut]> = .loading
    /// The same window of nights, for the derived short-night factor. Read-only: nothing
    /// about the journal leaves the device, and this adds no call beyond the sleep list.
    @State private var sleepState: LoadState<[SleepEntryOut]> = .loading

    // Editor state; re-seeded on save (new id) or when the person changes (see `seedKey`).
    @State private var text = ""
    @State private var mood: Int? = nil
    @State private var tagsInput = ""
    @State private var conditions: Set<String> = []
    @State private var condQuery = ""
    // ONE retained keyed attempt for today's entry: a lost answer locks the editor on what was
    // sent and Retry resends that exact whole-day PUT. TWIN: Android JournalScreen journalWrite.
    // Held per person in the session's CreateSubmitStore: a person switch
    // hides it, returning restores it with the same key and reseeds the editor from it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var journalSubmit: CreateSubmit {
        get { submitStore[journalOwner] } nonmutating set { submitStore[journalOwner] = newValue }
    }
    @State private var error: String? = nil
    @State private var toDelete: JournalEntryOut? = nil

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
    private var todayIso: String { LocalDate.now().description }
    private var since: String { LocalDate.now().minusDays(90).description }
    private var entries: [JournalEntryOut] {
        guard let memberId else { return [] }
        let writes = captures.current(repo).writes.filter {
            $0.familyId == fid && $0.kind == "journal_entry"
        }.sorted { $0.capturedAtEpochMs < $1.capturedAtEpochMs }
        let saved = entriesState.value ?? []
        let pending = projection.update(writes, Set(saved.map(\.id)), scope: "\(fid)|\(memberId)",
            matchesRead: { journalCaptureMatchesRead($0, saved, writes) })
        return projectJournal(saved, pending, fid, memberId, authorUserId: session.me.id)
    }
    private var records: [RecordOut] { recordsState.value ?? [] }
    private var nights: [SleepEntryOut] { sleepState.value ?? [] }
    private var logged: Set<String> { Set(entries.map { $0.entry_date }) }
    private var streak: Int { journalStreak(logged, todayIso) }
    private var todayEntry: JournalEntryOut? { entries.first { $0.entry_date == todayIso } }
    private var todayUndecrypted: Bool {
        guard let e = todayEntry else { return false }
        return !(e.encrypted_text ?? "").isEmpty && e.text.isEmpty
    }
    private var seedKey: String { "\(todayEntry?.id ?? "")|\(memberId ?? "")" }

    private func recordName(_ id: String) -> String { records.first { $0.id == id }?.title ?? "Linked condition" }
    private func currentTags() -> [String] {
        tagsInput.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }
    private func addFactor(_ f: String) {
        let tags = currentTags()
        if !tags.contains(f) { tagsInput = (tags + [f]).joined(separator: ", ") }
    }

    var body: some View {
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
                if let memberId { CaptureFeedback(repo: repo, writes: captures.current(repo).writes, familyId: fid, memberId: memberId, kinds: ["journal_entry"]) }
                content
            }
        }
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)")
        .onChange(of: captures.confirmations) { _, _ in
            if captures.writes.contains(where: { $0.familyId == fid && ["journal_entry"].contains($0.kind) && $0.confirmedId != nil }) {
                refresh += 1
            }
        }
        .loadTask(id: fid, into: $membersState) { try await repo.api.members(fid) }
        .loadTask(id: "\(fid)|\(memberId ?? "")|\(refresh)", into: $entriesState) {
            guard let m = memberId else { return [] }
            return try await repo.api.journalEntries(fid, memberId: m, start: since)
                .map { VaultCustody.decryptJournalEntry($0, familyId: fid) }
        }
        .loadTask(id: "rec|\(fid)|\(memberId ?? "")|\(refresh)", session: session, flags: [], into: $recordsState) {
            guard let m = memberId else { return [] }
            return try await repo.api.records(fid, memberId: m)
        }
        // The same window the journal itself loads — writing an entry doesn't change a
        // night, so this one isn't tied to `refresh`.
        .loadTask(id: "sleep|\(fid)|\(memberId ?? "")", into: $sleepState) {
            guard let m = memberId else { return [] }
            return try await repo.api.sleepEntries(fid, memberId: m, start: since)
        }
        // A refetch never reseeds over an unresolved attempt's frozen draft.
        .onChange(of: seedKey) { if journalSubmit.snapshot == nil { reseed() } }
        .retainsCreateSubmit(owner: journalOwner, onShow: { restored in
            if let restored, reseed(from: restored) { return }
            reseed()
        }, onAppearRestored: { _ = reseed(from: $0) })
        .alert(
            "Delete entry?",
            isPresented: Binding(get: { toDelete != nil }, set: { if !$0 { toDelete = nil } }),
            presenting: toDelete
        ) { entry in
            Button("Delete", role: .destructive) {
                Task {
                    _ = try? await repo.api.deleteJournalEntry(fid, entry.id)
                    refresh += 1
                    toDelete = nil
                }
            }
            Button("Cancel", role: .cancel) { toDelete = nil }
        } message: { entry in
            Text("Delete your journal entry for \(fmtDate(entry.entry_date))?")
        }
    }

    @ViewBuilder private var content: some View {
        let editable = canEdit(session)

        if streak > 0 {
            Text("🔥 \(streak) day\(streak == 1 ? "" : "s") in a row")
                .fontWeight(.semibold)
        }

        if editable {
            SectionCard(todayEntry == nil ? "Today's entry" : "Edit today's entry") {
                VStack(alignment: .leading, spacing: 8) {
                if todayEntry == nil && text.isBlank {
                    Text(promptForDate(todayIso))
                        .font(.subheadline).italic()
                        .foregroundStyle(Color.brandMutedFg)
                }
                MultilineField("How was your day?", text: $text, minLines: 4)
                ClinicalTextError(value: text)
                Text("Mood").font(.footnote).foregroundStyle(Color.brandMutedFg)
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(MOODS, id: \.value) { m in
                            Chip(label: "\(m.emoji) \(m.label)", selected: mood == m.value) {
                                mood = (mood == m.value) ? nil : m.value
                            }
                        }
                    }
                }
                Field("Tags (comma-separated)", text: $tagsInput)
                // One-tap factor suggestions.
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(FACTOR_SUGGESTIONS.filter { !currentTags().contains($0) }.prefix(12), id: \.self) { f in
                            Chip(label: "+ \(f)", selected: false) { addFactor(f) }
                        }
                    }
                }

                // Condition linking — search the person's own records; selected shown as chips.
                Text("Conditions").font(.footnote).foregroundStyle(Color.brandMutedFg)
                if !conditions.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(Array(conditions), id: \.self) { id in
                                SelectedConditionChip(name: recordName(id)) { conditions.remove(id) }
                            }
                        }
                    }
                }
                if records.isEmpty {
                    MutedText("No conditions recorded for this person yet.")
                } else {
                    Field("Link a condition…", text: $condQuery)
                    let matches = condQuery.isBlank
                        ? []
                        : records.filter { !conditions.contains($0.id) && $0.title.range(of: condQuery.trimmed, options: .caseInsensitive) != nil }.prefix(6)
                    if !matches.isEmpty {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 6) {
                                ForEach(Array(matches)) { r in
                                    Chip(label: r.title, selected: false) {
                                        conditions.insert(r.id)
                                        condQuery = ""
                                    }
                                }
                            }
                        }
                    }
                }

                }
                .disabled(journalSubmit.editsLocked)

                if let error {
                    Text(error).font(.subheadline).foregroundStyle(Color.brandDestructive)
                }
                FormActionMessage(error: journalSubmit.error,
                    onRetry: journalSubmit.canRetry ? { if let snapshot = journalSubmit.snapshot { sendJournal(snapshot) } } : nil,
                    retryEnabled: !journalSubmit.saving, failureRevision: journalSubmit.failureRevision,
                    onStartNewAfterReview: journalSubmit.phase == .PARKED ? { journalSubmit.startNewAfterReview() } : nil)
                if todayUndecrypted {
                    MutedText("Today's encrypted note is locked — sign in again before editing so it isn't overwritten.")
                }
                if entriesState.error != nil {
                    MutedText(
                        "Your journal couldn't be loaded, so saving is paused — a save now could " +
                            "replace today's entry from another device."
                    )
                }
                Button {
                    save()
                } label: {
                    Text(journalSubmit.saving ? "Saving…" : "Save today's entry").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(
                    journalSubmit.editsLocked || !journalSaveEnabled(
                        entriesState,
                        text: text,
                        hasOtherContent: mood != nil || !currentTags().isEmpty || !conditions.isEmpty
                    ) || todayUndecrypted
                )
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

        SectionCard("Recent entries") {
            ListState(state: entries.isEmpty ? entriesState : .loaded(entries), empty: "No entries yet.") { list in
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(list.sorted { $0.entry_date > $1.entry_date }) { e in
                        JournalEntryRow(e: e, editable: editable && !e.id.hasPrefix("pending:"), recordName: recordName) { toDelete = e }
                    }
                }
            }
        }
    }

    /// Re-seed the editor from today's entry (mirrors Kotlin `remember(todayEntry?.id, memberId)`).
    private func reseed() {
        let e = todayEntry
        text = e?.text ?? ""
        mood = e?.mood
        tagsInput = e?.tags.joined(separator: ", ") ?? ""
        conditions = Set(e?.record_ids ?? [])
        condQuery = ""
    }

    /// A restored attempt shows exactly the whole day it sent.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(JournalEntryUpsert.self) else { return false }
        if sent.text.isEmpty, let enc = sent.encrypted_text, !enc.isEmpty {
            let syncedId = (entriesState.value ?? []).first(where: { $0.entry_date == sent.entry_date })?.id
            if let syncedId, !syncedId.isEmpty,
               let v2 = VaultCustody.decryptJournalText(authorUserId: session.me.id, entryDateIso: sent.entry_date, encryptedTextB64: enc, familyId: fid, entryId: syncedId) {
                text = v2
            } else {
                text = VaultCustody.decryptJournalText(authorUserId: session.me.id, entryDateIso: sent.entry_date, encryptedTextB64: enc) ?? ""
            }
        } else {
            text = sent.text
        }
        mood = sent.mood; tagsInput = sent.tags.joined(separator: ", ")
        conditions = Set(sent.record_ids); condQuery = ""
        return true
    }

    private var journalOwner: WriteOwner { formWriteOwner(repo, fid, memberId ?? "", "journal-entries", userId: session.me.id) }

    private func save() {
        guard let m = memberId, !journalSubmit.editsLocked else { return }
        if todayUndecrypted {
            error = "Today's encrypted note is locked — sign in again before saving."
            return
        }
        let tags = Array(currentTags().prefix(10))
        let rawText = text.trimmed
        let sealUid = journalSealAuthor(activeMemberDto, session.me.id)
        let existingEntryId = (entriesState.value ?? []).first(where: { $0.entry_date == todayIso })?.id
        let sealedText = (sealUid != nil && !rawText.isEmpty)
            ? VaultCustody.encryptJournalText(authorUserId: sealUid!, entryDateIso: todayIso, plaintext: rawText, familyId: fid, entryId: existingEntryId)
            : nil
        if sealUid != nil && !rawText.isEmpty && sealedText == nil {
            error = JOURNAL_KEY_LOCKED
            return
        }
        let body = JournalEntryUpsert(
            member_id: m,
            entry_date: todayIso,
            text: sealedText != nil ? "" : rawText,
            encrypted_text: sealedText,
            mood: mood,
            tags: tags,
            record_ids: Array(conditions)
        )
        error = nil
        do { sendJournal(try formWriteSnapshot(body, owner: journalOwner, submit: journalSubmit)) }
        catch { journalSubmit.end(formWriteFailureMessage(error, "Could not save your entry.")) }
    }

    /// The ONE sender for Save and Retry (a closure, so both resend this exact frozen day).
    /// A quick log: queued when DossierMD can't be reached and replayed
    /// as the same whole-day PUT — safe only behind `journalSaveEnabled`. A queued entry is not
    /// re-read: offline that read fails and would reseed the editor blank.
    private var sendJournal: (WriteSnapshot) -> Void { { proposal in
        var write = submitStore[proposal.owner]
        guard formWriteCurrent(proposal, repo: repo), let frozen = write.begin(snapshot: proposal) else { return }
        submitStore[proposal.owner] = write
        let attempt = write.attempt
        Task { @MainActor in
            let sealUid = journalSealAuthor(activeMemberDto, session.me.id)
            // The same authenticated data as `save()`: the family and, once it exists, the day's entry id.
            let sealEntryId = (entriesState.value ?? []).first(where: { $0.entry_date == todayIso })?.id
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.saveJournalEntry(snapshot.owner.familyId, try snapshot.decoded(JournalEntryUpsert.self), idempotencyKey: snapshot.key, sealAuthorUserId: sealUid, sealEntryId: sealEntryId)
            }
            // A day hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, attempt: attempt, result) else { return }
            if let outcome = result.outcome {
                savedCapture = CaptureReceipt(key: frozen.key, outcome: outcome)
                if outcome == .SYNCED { refresh += 1 }
            }
        }
    } }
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
            } else if let enc = e.encrypted_text, !enc.isEmpty {
                Text("Personal diary prose is sealed with the author's journal key; only their devices can open it.")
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
