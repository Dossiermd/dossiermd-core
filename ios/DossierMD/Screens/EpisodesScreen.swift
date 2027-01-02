import SwiftUI

// Port of android ui/EpisodesScreen.kt — keep in lockstep (see ios/PORTING.md).

// Common kinds offered by the log dialog — suggestions, not a closed set (a custom
// kind saves as free text). Two families: recurring flares/attacks of a condition you
// carry, then one-off bouts of ordinary illness (a dose of flu, a stomach bug) — those
// are episodes too. TWIN: web `web/src/lib/episodes.ts` EPISODE_KINDS.
let EPISODE_KINDS: [(String, String)] = [
    ("migraine", "Migraine"),
    ("headache", "Headache"),
    ("asthma_attack", "Asthma attack"),
    ("ibd_flare", "IBD flare"),
    ("gut_flare", "Gut / IBS flare"),
    ("pain_flare", "Pain flare"),
    ("hot_flush", "Hot flush"),
    ("night_sweat", "Night sweat"),
    ("seizure", "Seizure"),
    ("hypo", "Hypo (low blood sugar)"),
    ("panic_attack", "Panic attack"),
    ("allergy_reaction", "Allergic reaction"),
    ("vertigo", "Vertigo / dizziness"),
    ("pots_flare", "POTS flare"),
    ("flu", "Flu"),
    ("cold", "Cold"),
    ("covid", "COVID-19"),
    ("fever", "Fever"),
    ("sore_throat", "Sore throat"),
    ("chest_infection", "Chest infection"),
    ("stomach_bug", "Stomach bug"),
    ("food_poisoning", "Food poisoning"),
    ("uti", "UTI"),
    ("sprain", "Sprain / strain"),
    ("dose_change", "Medication dose change"),
]

/// Plain-language severity band for a 0–10 score. TWIN: web `severityWord`.
func episodeSeverityWord(_ v: Int) -> String {
    if v == 0 { return "None" }
    if v <= 3 { return "Mild" }
    if v <= 6 { return "Moderate" }
    return "Severe"
}

/// Kinds where an "aura" flag is meaningful (migraine hub badge). TWIN: web `AURA_KINDS`.
let EPISODE_AURA_KINDS: Set<String> = ["migraine", "headache"]

/// TWIN: web `episodeKindLabel`.
func episodeKindLabel(_ kind: String) -> String {
    EPISODE_KINDS.first { $0.0 == kind }?.1
        ?? kind.replacingOccurrences(of: "_", with: " ").replaceFirstCharUppercase()
}

/// The calendar day an episode started (YYYY-MM-DD), for the day-grouped surfaces that merge
/// episodes with dated records — the medical-history timeline. Deliberately NOT
/// `started_at.prefix(10)`: an episode that starts at 23:30 would be filed under the following
/// UTC day and sort ahead of things that happened after it. The day is resolved in the ACCOUNT
/// timezone (`displayZone()`, device-local when unset), so a timeline groups identically on
/// every device. TWIN: web `episodeDay`, Android `episodeDay`.
func episodeDay(_ e: EpisodeOut) -> String {
    isoDate(
        Date(timeIntervalSince1970: Double(measuredMillis(e.started_at)) / 1000.0),
        in: displayZone()
    )
}

/// TWIN: web `episodeDuration` — "3 h 30 m", or "ongoing" with no end.
func episodeDuration(_ e: EpisodeOut) -> String {
    guard let ended = e.ended_at else { return "ongoing" }
    let ms = measuredMillis(ended) - measuredMillis(e.started_at)
    if ms <= 0 { return "—" }
    let mins = Int((Double(ms) / 60_000.0).rounded())
    if mins < 60 { return "\(mins) m" }
    let h = mins / 60
    let m = mins % 60
    return m > 0 ? "\(h) h \(m) m" : "\(h) h"
}

struct TriggerCorrelation {
    let label: String
    let r: Double
    let n: Int
    let episodeDays: Int
}

/// "What precedes my episodes?" — prior-day factor values correlated against next-day
/// episode occurrence (point-biserial via `pearson`), gated on n ≥ 8 observed days and
/// ≥ 3 episode days. TWIN: web `web/src/lib/episodes.ts` `episodeTriggerCorrelations`.
func episodeTriggerCorrelations(
    _ episodes: [EpisodeOut],
    _ factors: [(String, [String: Double])]
) -> [TriggerCorrelation] {
    let episodeDays = Set(episodes.map(episodeDay))
    func nextDay(_ day: String) -> String {
        LocalDate.parse(day)?.plusDays(1).description ?? day
    }
    var out: [TriggerCorrelation] = []
    for (label, byDay) in factors {
        var outcome: [String: Double] = [:]
        for day in byDay.keys {
            outcome[day] = episodeDays.contains(nextDay(day)) ? 1.0 : 0.0
        }
        let (xs, ys) = alignByDay(byDay, outcome)
        let hits = ys.filter { $0 == 1.0 }.count
        if xs.count < 8 || hits < 3 || hits == xs.count { continue }
        guard let r = pearson(xs, ys) else { continue }
        out.append(TriggerCorrelation(label: label, r: r, n: xs.count, episodeDays: hits))
    }
    return out.sorted { abs($0.r) > abs($1.r) }
}

/// Episode / flare diary (mirrors the web EpisodesPage): bounded symptom events —
/// started, lasted, how bad, resolved. The kind is encrypted (never Tier-0), so all
/// per-kind filtering happens client-side over the decrypted list.
struct EpisodesScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil

    @ObservedObject private var activePerson = ActivePerson.shared
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var addOpen = false
    @StateObject private var captures = PendingCaptures()
    @State private var savedCapture: CaptureReceipt?
    @State private var reviewEpisode: OfflineQueue.PendingWrite?
    @State private var projection = PendingProjection<EpisodeOut>()
    @State private var kindFilter = ""
    @State private var confirmDelete: EpisodeOut? = nil
    // The episode opened from its row, and the one being edited, each as it was when tapped.
    @State private var opened: EpisodeOut?
    @State private var editing: EpisodeOut?
    // ONE retained keyed attempt for the add dialog PER PERSON, in the session's CreateSubmitStore:
    // an unresolved attempt reopens on exactly what was sent and Retry resends it. A person switch
    // only hides it: returning to that person shows the same attempt and
    // key; a session boundary or an account/unit switch erases them all. TWIN: Android
    // EpisodesScreen addMemory (rememberCreateFormMemory) / web useFormWrite parked owners.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private func episodeOwner(_ fid: String, _ memberId: String) -> WriteOwner {
        formWriteOwner(repo, fid, memberId, "episodes", userId: session.me.id)
    }
    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0
    @State private var episodes: LoadState<[EpisodeOut]> = .loading
    /// Where the paged episode history stopped; "Load more" advances it.
    @State private var episodesMore = HistoryContinuationState()
    @State private var episodeReadScope: String?
    @State private var sleep: LoadState<[SleepEntryOut]> = .loading
    /// Each metric's days, worked out once when the readings arrive: there can be thousands, and the
    /// screen draws again on every tap.
    @State private var factorDays: LoadState<[(String, [String: Double])]> = .loading

    var body: some View {
        let fid = session.activeFamilyId
        let memberList = membersState.value ?? []
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId
            ?? memberList.first?.id

        Group {
            if let memberId {
                content(fid: fid, memberId: memberId)
            } else {
                ScreenColumn("Episodes") {
                    ListState(state: membersState, empty: "Add a person first.", onRetry: { membersRetry += 1 }) { _ in
                        CenteredLoader()
                    }
                }
            }
        }
        .loadTask(id: "members|\(fid)|\(membersRetry)", into: $membersState) { try await repo.api.members(fid) }
    }

    /// The ONE sender for Save and Retry (a closure, so both resend this exact frozen episode
    /// through the keyed wrapper). Through the capturing wrapper an episode logged offline is queued
    /// instead of lost; a captured one is not on the server yet, so only a synced save re-reads the
    /// diary. A reviewed refusal is replaced by this new intent, never re-keyed.
    /// TWIN: Android EpisodesScreen.kt AddEpisodeDialog onSave.
    private var sendEpisode: (WriteSnapshot) -> Void { { proposal in
        // The attempt belongs to the person it was written for (its store entry); a send hidden by a
        // person switch became UNKNOWN, and only its Retry's answer settles it.
        guard formWriteCurrent(proposal, repo: repo) else { return }
        var submit = submitStore[proposal.owner]
        let begun = submit.begin(snapshot: proposal)
        submitStore[proposal.owner] = submit
        guard let frozen = begun else { return }
        let attempt = submit.attempt
        let refused = reviewEpisode
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await replaceReviewed(repo, refused) {
                    try await repo.logEpisode(snapshot.owner.familyId, try snapshot.decoded(EpisodeCreate.self), idempotencyKey: snapshot.key)
                }
            }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, attempt: attempt, result) else { return }
            if let outcome = result.outcome {
                addOpen = false; reviewEpisode = nil
                savedCapture = CaptureReceipt(key: frozen.key, outcome: outcome)
                if outcome == .SYNCED { refresh += 1 }
            }
        }
    } }

    /// What the add form opens on: the attempt still held, or a refused entry chosen for review.
    private func unsentEpisode(_ held: CreateSubmit, _ refused: OfflineQueue.PendingWrite?) -> EpisodeOut? {
        var body = try? held.snapshot?.decoded(EpisodeCreate.self)
        if body == nil, let refused { body = try? JSONDecoder().decode(EpisodeCreate.self, from: Data(refused.bodyJson.utf8)) }
        guard let body else { return nil }
        return EpisodeOut(id: "", member_id: body.member_id, started_at: body.started_at, ended_at: body.ended_at,
                          kind: body.kind, severity: body.severity, notes: body.notes, fields: body.fields)
    }

    /// SwiftUI can't present a sheet while another is dismissing: close the details, then go on.
    private func afterDetails(_ next: @escaping @MainActor () -> Void) {
        opened = nil
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 350_000_000)
            next()
        }
    }

    @ViewBuilder private func content(fid: String, memberId: String) -> some View {
        let editable = canEdit(session)
        let scope = "\(session.me.id)|\(fid)|\(memberId)"
        let addOwner = episodeOwner(fid, memberId)
        let addSubmit = submitStore[addOwner]
        let read = scopedRead(episodes, readScope: episodeReadScope, owner: scope)
        let captureRead = captures.current(repo)
        let awaiting = captureRead.writes.contains { write in
            guard write.familyId == fid, write.kind == "episode", write.willReplay,
                  let body = try? JSONDecoder().decode(EpisodeCreate.self, from: Data(write.bodyJson.utf8)) else { return false }
            return body.member_id == memberId
        }
        let saved = projection.baseline(read.value, !captureRead.ready || (!OfflineState.shared.shortCircuit && awaiting), failed: read.error != nil, scope: scope)
        let pending = projection.update(captureRead.writes, Set((saved ?? []).map(\.id)), scope: scope)
        let all = projectCapturedRows(saved ?? [], pending, fid, memberId, "episode", EpisodeOut.self)
        let displayed: LoadState<[EpisodeOut]> = saved != nil || !all.isEmpty ? .loaded(all) : read

        ScreenColumn("Episodes") {
            if let text = savedCapture?.text(captureRead.writes) { MutedText(text) }
            ForEach(captureRead.writes.filter { $0.familyId == fid && $0.kind == "episode" && $0.failureStatus != nil }, id: \.idempotencyKey) { write in
                if let body = try? JSONDecoder().decode(EpisodeCreate.self, from: Data(write.bodyJson.utf8)), body.member_id == memberId {
                    RefusedCaptureReceipt(repo: repo, write: write, title: "Episode refused: \(episodeKindLabel(body.kind))", noun: "episode",
                        reviewLabel: "Review episode", onReview: { if addSubmit.snapshot == nil { reviewEpisode = write }; addOpen = true })
                    if let notes = body.notes { MutedText(notes) }
                }
            }
            if editable {
                Button {
                    if addSubmit.snapshot == nil { reviewEpisode = nil }
                    addOpen = true
                } label: {
                    Text("Log episode").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            ListState(
                state: displayed,
                empty: "No episodes logged. Track bounded events — a migraine attack, an " +
                    "asthma flare, a hypo, a week of flu: when it started, how long, how bad.",
                onRetry: { refresh += 1 }
            ) { list in
                let kinds = list.reduce(into: [String]()) { acc, e in
                    if !acc.contains(e.kind) { acc.append(e.kind) }
                }
                if kinds.count > 1 || !kindFilter.isEmpty {
                    ChipRow(
                        options: [("", "All")] + kinds.map { ($0, episodeKindLabel($0)) },
                        selected: kindFilter
                    ) { kindFilter = $0 }
                }
                let shown = kindFilter.isEmpty ? list : list.filter { $0.kind == kindFilter }
                let ongoing = shown.filter { $0.ended_at == nil }
                let past = shown.filter { $0.ended_at != nil }

                if !ongoing.isEmpty {
                    ongoingCard(ongoing, fid: fid, editable: editable)
                }

                severitySection(shown)
                frequencyCard(shown)
                patternsCard(shown)

                if !past.isEmpty {
                    historyCard(past, editable: editable)
                }
                HistoryContinuation(rows: $episodes, state: $episodesMore, idOf: { $0.id }) { cursor in
                    try await repo.api.episodeHistory(fid, memberId: memberId, cursor: cursor)
                }
            }
        }
        .actionWriteErrors(actions)
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)|\(memberId)")
        .onChange(of: captures.confirmations) { _ in refresh += 1 }
        .loadTask(id: "episodes|\(scope)|\(refresh)", into: $episodes) {
            await MainActor.run { if !Task.isCancelled { episodeReadScope = scope } }
            let window = try await repo.api.episodeHistory(fid, memberId: memberId)
            await MainActor.run { if !Task.isCancelled { episodesMore = HistoryContinuationState(window) } }
            return window.items
        }
        .loadTask(id: "sleep|\(memberId)", into: $sleep) {
            try await repo.api.sleepEntries(fid, memberId: memberId)
        }
        .loadTask(id: ("factors|\(memberId)") + "|\(displayZone().identifier)", into: $factorDays) {
            measurementDailyFactors(try await repo.api.measurements(fid, memberId: memberId, maxPoints: 1000))
        }
        // Captured, so the sheet is built from the entry just chosen for review: read only inside the
        // closure, it would open on the value from before the tap, a blank form.
        .sheet(isPresented: $addOpen) { [reviewEpisode] in
            AddEpisodeDialog(
                // An unresolved attempt reopens on exactly what was sent.
                initial: unsentEpisode(addSubmit, reviewEpisode),
                write: addSubmit,
                onRetry: { if let snapshot = addSubmit.snapshot { sendEpisode(snapshot) } },
                onStartNewAfterReview: { submitStore[addOwner].startNewAfterReview() },
                onDismiss: { if !addSubmit.saving { addOpen = false; if addSubmit.snapshot == nil { submitStore.clear(addOwner) } } },
                onSave: { draft, initial in
                    // The keyed runner drops a tap while the last one is in flight and retries only
                    // the frozen original, so a slow link cannot log the same attack twice.
                    guard !addSubmit.editsLocked else { return }
                    let minutes = draft.ongoing ? nil : episodeMinutes(draft.duration, draft.unit)
                    guard var (started, ended) = episodeWindow(date: draft.date, time: draft.time, hours: minutes.map { Double($0) / 60 }) else { return }
                    // A reviewed entry whose times weren't changed keeps them to the second.
                    if let initial {
                        let changes = episodeChanges(initial, draft)
                        if changes["started_at"] == nil && changes["ended_at"] == nil { started = initial.started_at; ended = initial.ended_at }
                    }
                    let body = EpisodeCreate(
                        member_id: memberId, started_at: started, ended_at: ended, kind: draft.kind, severity: draft.severity,
                        notes: draft.notes.blankToNil,
                        fields: EPISODE_AURA_KINDS.contains(draft.kind) && draft.aura ? ["aura": "yes"] : nil
                    )
                    do { sendEpisode(try formWriteSnapshot(body, owner: addOwner, submit: addSubmit)) }
                    catch { submitStore[addOwner].end(formWriteFailureMessage(error, "Could not save episode.")) }
                }
            )
        }
        .sheet(item: $opened) { e in
            EpisodeDetailSheet(
                repo: repo, session: session, episode: e, editable: editable && !e.id.hasPrefix("pending:"),
                onEdit: { afterDetails { editing = e } },
                onDelete: { afterDetails { confirmDelete = e } },
                onDismiss: { opened = nil }
            )
        }
        .sheet(item: $editing) { e in
            EditEpisode(repo: repo, session: session, episode: e) { changed in
                editing = nil
                if changed { refresh += 1 }
            }
        }
        .onChange(of: memberId) { _ in opened = nil; editing = nil }
        // A person switch hides the shown person's attempt (CreateSubmitStore, under its owner); an
        // account or unit switch, like a session boundary, erases every attempt.
        .retainsCreateSubmit(owner: addOwner, onShow: { _ in reviewEpisode = nil; addOpen = false })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            reviewEpisode = nil; addOpen = false; opened = nil; editing = nil
        }
        .confirmDialog(
            "Delete this \(episodeKindLabel(confirmDelete?.kind ?? "episode").lowercased())?",
            isPresented: Binding(get: { confirmDelete != nil }, set: { if !$0 { confirmDelete = nil } }),
            message: "This removes the episode from the diary. This can't be undone.",
            confirmLabel: "Delete"
        ) {
            if let e = confirmDelete {
                actions.run("delete|\(e.id)", "Could not delete episode.", deleting: true) {
                    _ = try await repo.api.deleteEpisode(fid, e.id)
                } onDone: { refresh += 1 }
            }
        }
    }

    @ViewBuilder private func ongoingCard(_ ongoing: [EpisodeOut], fid: String, editable: Bool) -> some View {
        SectionCard("Ongoing") {
            ForEach(ongoing) { e in
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(episodeKindLabel(e.kind)).font(.body).fontWeight(.medium)
                        MutedText(
                            ([
                                "started \(fmtInstant(measuredMillis(e.started_at)))",
                                e.severity.map { "severity \($0)/10" },
                            ] as [String?]).compactMap { $0 }.joined(separator: " · ")
                        )
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .opensEpisode { opened = e }
                    if editable && !e.id.hasPrefix("pending:") {
                        Button("End now") {
                            // A retry keeps the end time of the tap.
                            let ended: [String: JSONValue] = ["ended_at": .string(nowIso())]
                            actions.run("end|\(e.id)", "Could not end episode.") {
                                _ = try await repo.api.updateEpisode(fid, e.id, ended)
                            } onDone: { refresh += 1 }
                        }
                    }
                }
                .padding(.vertical, 6)
                Divider().overlay(Color.brandBorder)
            }
        }
    }

    // Severity over time — the shared chart (kind filter applies).
    @ViewBuilder private func severitySection(_ shown: [EpisodeOut]) -> some View {
        let points = shown
            .filter { $0.severity != nil }
            .sorted { $0.started_at < $1.started_at }
            .map { e in
                MeasurementOut(
                    id: e.id,
                    member_id: e.member_id,
                    metric_type: "other",
                    unit: "",
                    measured_at: e.started_at,
                    value: Double(e.severity!),
                    custom_metric: "Severity"
                )
            }
        if points.count > 1 {
            SectionCard("Severity over time") {
                MeasurementChart(points: points, yLabel: "Severity (0–10)", trendCaption: true)
            }
        }
    }

    // Frequency — episodes per month, last 6 months (TWIN: web episodesPerMonth).
    @ViewBuilder private func frequencyCard(_ shown: [EpisodeOut]) -> some View {
        SectionCard("Frequency (last 6 months)") {
            let now = YearMonth.from(LocalDate.parse(today()) ?? LocalDate.now())
            let monthly: [(String, Int)] = (0...5).reversed().map { back in
                let ym = now.minusMonths(back)
                let key = String(format: "%04d-%02d", ym.year, ym.month) // YYYY-MM
                return (key, shown.filter { episodeDay($0).hasPrefix(key) }.count)
            }
            let maxCount = max(1, monthly.map { $0.1 }.max() ?? 1)
            MutedText("Episodes per month").accessibilityHidden(true)
            HStack(alignment: .bottom, spacing: 8) {
                ForEach(monthly, id: \.0) { m in
                    VStack(spacing: 2) {
                        Text("\(m.1)").font(.caption).fontWeight(.medium)
                        UnevenRoundedRectangle(topLeadingRadius: 4, topTrailingRadius: 4)
                            .fill(Color.brandPrimary.opacity(0.7))
                            .frame(height: CGFloat(m.1) / CGFloat(maxCount) * 64 + 2)
                            .frame(maxWidth: .infinity)
                            .accessibilityHidden(true)
                        MutedText(episodeMonthLabel(m.0))
                    }
                    .frame(maxWidth: .infinity)
                }
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Episodes per month: " + episodeMonthsSpoken(monthly))
        }
    }

    // "What tends to come before these?" — local, zero egress, honestly framed.
    private func buildFactors() -> [(String, [String: Double])] {
        var factors: [(String, [String: Double])] = []
        var sleepByDay: [String: Double] = [:]
        for s in sleep.value ?? [] where s.duration_min != nil {
            sleepByDay[s.night_of] = s.duration_min! / 60
        }
        if !sleepByDay.isEmpty {
            factors.append(("Short/long sleep the night before", sleepByDay))
        }
        for (label,days) in factorDays.value ?? [] {
            factors.append(("\(label) the day before",days))
        }
        return factors
    }

    @ViewBuilder private func patternsCard(_ shown: [EpisodeOut]) -> some View {
        let correlations = Array(episodeTriggerCorrelations(shown, buildFactors()).prefix(3))
        if !correlations.isEmpty {
            SectionCard("Patterns (experimental)") {
                ForEach(correlations, id: \.label) { c in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(c.label).font(.body).fontWeight(.medium)
                        MutedText(
                            "\(correlationLabel(c.r)) \(c.r > 0 ? "positive" : "negative") " +
                            "association (r = \(String(format: "%.2f", c.r))) · \(c.n) days observed · " +
                            "\(c.episodeDays) episode days"
                        )
                    }
                    .padding(.vertical, 6)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    Divider().overlay(Color.brandBorder)
                }
                MutedText(
                    "Computed on this device over your own data — nothing leaves your record. " +
                    "Correlation is not cause; treat these as questions to explore with a " +
                    "clinician, not answers."
                )
            }
        }
    }

    @ViewBuilder private func historyCard(_ past: [EpisodeOut], editable: Bool) -> some View {
        SectionCard("History") {
            ForEach(past) { e in
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(
                            episodeKindLabel(e.kind) + (e.severity.map { " · \($0)/10" } ?? "")
                        )
                        .font(.body)
                        .fontWeight(.medium)
                        MutedText(
                            ([
                                fmtInstant(measuredMillis(e.started_at)),
                                episodeDuration(e),
                                e.fields?["aura"] == "yes" ? "aura" : nil,
                                e.notes,
                            ] as [String?]).compactMap { $0 }.joined(separator: " · ")
                        )
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .opensEpisode { opened = e }
                .padding(.vertical, 6)
                Divider().overlay(Color.brandBorder)
            }
        }
    }
}

private func nowIso() -> String {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    f.timeZone = .current
    return f.string(from: Date())
}

private extension View {
    /// A row that opens the episode's details, read and pressed as one button.
    func opensEpisode(_ open: @escaping () -> Void) -> some View {
        contentShape(Rectangle())
            .onTapGesture(perform: open)
            .accessibilityElement(children: .combine)
            .accessibilityAddTraits(.isButton)
            .accessibilityAction(.default, open)
    }
}

/// The instants a typed episode covers. The date and clock time are read in the zone the app shows
/// times in and sent with their offset: the server reads a time without one as UTC. The end is added
/// as elapsed time, so an episode across a clock change lasts what the person typed. No clock time
/// means noon; no end when ongoing or the duration is not positive.
/// TWIN: Android EpisodesScreen.kt and web lib/episodes.ts `episodeWindow`.
func episodeWindow(date: String, time: String, hours: Double?, zone: TimeZone = displayZone()) -> (started: String, ended: String?)? {
    guard let day = LocalDate.parse(date) else { return nil }
    let clock = time.split(separator: ":").compactMap { Int($0) }
    let (hour, minute) = clock.count >= 2 ? (clock[0], clock[1]) : (12, 0)
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = zone
    guard let start = calendar.date(from: DateComponents(year: day.year, month: day.month, day: day.day, hour: hour, minute: minute)) else { return nil }
    let iso = ISO8601DateFormatter()
    iso.timeZone = zone
    let ended = hours.flatMap { $0 > 0 ? iso.string(from: start.addingTimeInterval(($0 * 60).rounded() * 60)) : nil }
    return (iso.string(from: start), ended)
}

/// When a dose change on `date` is stamped: midday in the account's zone, so the marker stays on the
/// day picked, or now while today's midday is still to come. TWIN: web and Android `doseChangeStart`.
func doseChangeStart(_ date: String, now: Date = Date(), zone: TimeZone = displayZone()) -> String? {
    let iso = ISO8601DateFormatter()
    iso.timeZone = zone
    guard let noon = episodeWindow(date: date, time: "12:00", hours: nil, zone: zone)?.started,
          let midday = iso.date(from: noon) else { return nil }
    return date == isoDate(now, in: zone) && now < midday ? iso.string(from: now) : noon
}

/// The edit form of one stored episode, on the diary and on Medical history. `onClose` says whether
/// anything may have changed. TWIN: Android `EditEpisode`.
struct EditEpisode: View {
    let repo: DossierMDRepository
    let session: Session
    let episode: EpisodeOut
    let onClose: (_ changed: Bool) -> Void
    @State private var submit = CreateSubmit()
    /// What this edit already sent: a send without an answer may be stored.
    @State private var sent: Set<String> = []

    var body: some View {
        AddEpisodeDialog(
            initial: episode, edits: true, write: submit, onRetry: {}, onStartNewAfterReview: {},
            onDismiss: { if !submit.saving { onClose(!sent.isEmpty) } },
            onSave: { draft, _ in save(draft) }
        )
    }

    @MainActor private func save(_ draft: EpisodeDraft) {
        let changes = episodeResend(episode, sent, episodeChanges(episode, draft))
        if changes.isEmpty { onClose(false); return }
        guard let key = submit.begin() else { return }
        sent = Set(changes.keys)
        let fid = session.activeFamilyId
        Task { @MainActor in
            let failure = await runFormWrite(key: key, failure: "Could not save the episode.") { _ in
                _ = try await repo.api.updateEpisode(fid, episode.id, changes)
            }
            submit.end(failure)
            if failure == nil { onClose(true) }
        }
    }
}

/// The one form that logs an episode and, with `edits`, changes `initial`.
private struct AddEpisodeDialog: View {
    let initial: EpisodeOut?
    let edits: Bool
    let write: CreateSubmit
    let onRetry: () -> Void
    let onStartNewAfterReview: () -> Void
    let onDismiss: () -> Void
    let onSave: (EpisodeDraft, EpisodeOut?) -> Void
    @State private var draft: EpisodeDraft
    @State private var custom: Bool
    @State private var customKind: String
    @State private var leaving = false

    init(initial: EpisodeOut?, edits: Bool = false, write: CreateSubmit, onRetry: @escaping () -> Void,
         onStartNewAfterReview: @escaping () -> Void, onDismiss: @escaping () -> Void,
         onSave: @escaping (EpisodeDraft, EpisodeOut?) -> Void) {
        self.initial = initial
        self.edits = edits
        self.write = write
        self.onRetry = onRetry
        self.onStartNewAfterReview = onStartNewAfterReview
        self.onDismiss = onDismiss
        self.onSave = onSave
        let draft = initial.map(episodeDraft) ?? EpisodeDraft(kind: "migraine", date: today(), time: episodeClock(Date()))
        let custom = !EPISODE_KINDS.contains { $0.0 == draft.kind }
        _draft = State(initialValue: draft)
        _custom = State(initialValue: custom)
        _customKind = State(initialValue: custom ? Self.shown(draft.kind) : "")
    }

    private static func shown(_ kind: String) -> String { kind.replacingOccurrences(of: "_", with: " ") }
    private var saving: Bool { write.saving }
    private var locked: Bool { edits ? write.saving : write.editsLocked }
    private func close() {
        guard !write.saving else { return }
        if write.unconfirmed { leaving = true } else { onDismiss() }
    }

    private var finalKind: String {
        if !custom { return draft.kind }
        if let initial, customKind == Self.shown(initial.kind) { return initial.kind }
        return episodeKindValue(customKind)
    }

    private var lengthKept: Bool { edits && (initial.map { keepsEpisodeLength($0, draft) } ?? false) }

    private var valid: Bool {
        !finalKind.isEmpty && !draft.date.isEmpty
            && (draft.ongoing || lengthKept || episodeMinutes(draft.duration, draft.unit) != nil)
    }

    private func save() {
        var saved = draft
        saved.kind = finalKind
        onSave(saved, initial)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText("A bounded event — an attack or flare: when it started, how long, how bad.")
                        SearchablePickerField(label: "What kind", value: custom ? "custom" : draft.kind,
                                              options: EPISODE_KINDS + [("custom", "Other…")],
                                              onPick: { custom = $0 == "custom"; if !custom { draft.kind = $0 } })
                        if custom {
                            Field("Kind (e.g. cluster headache)", text: $customKind)
                        }
                        DateField("Date", value: draft.date) { draft.date = $0 }
                        TimeField("Start time", value: draft.time) { draft.time = $0 }

                        MutedText("How bad? (0–10, optional)")
                        ChipRow(
                            options: (0...10).map { (String($0), String($0)) },
                            selected: draft.severity.map(String.init) ?? ""
                        ) { draft.severity = draft.severity == Int($0) ? nil : Int($0) }
                        if let s = draft.severity {
                            MutedText(episodeSeverityWord(s))
                        }

                        MutedText("Status")
                        ChipRow(
                            options: [("ongoing", "Ongoing"), ("resolved", "Resolved")],
                            selected: draft.ongoing ? "ongoing" : "resolved"
                        ) { draft.ongoing = ($0 == "ongoing") }
                        if !draft.ongoing {
                            MutedText("How long did it last?")
                            ChipRow(
                                options: EPISODE_DURATION_PRESETS.map { ($0.label, $0.label) },
                                selected: EPISODE_DURATION_PRESETS.first { $0.value == draft.duration && $0.unit == draft.unit }?.label ?? ""
                            ) { label in
                                guard let preset = EPISODE_DURATION_PRESETS.first(where: { $0.label == label }) else { return }
                                draft.duration = preset.value; draft.unit = preset.unit
                            }
                            Picker("Duration unit", selection: $draft.unit) {
                                Text("Minutes").tag("minutes")
                                Text("Hours").tag("hours")
                            }
                            .pickerStyle(.segmented)
                            DecimalField("Duration (\(draft.unit))", text: $draft.duration,
                                error: lengthKept ? nil : episodeDurationError(draft.duration, draft.unit)) { _, _ in }
                        }
                        if EPISODE_AURA_KINDS.contains(finalKind) {
                            ToggleRow(label: "Aura beforehand?", checked: draft.aura) { draft.aura = $0 }
                        }
                        Field("Notes (optional)", text: $draft.notes)
                    }
                    .padding(16)
                    .disabled(locked)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(edits ? "Edit episode" : "Log an episode")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "Saving…" : edits ? "Save changes" : "Save", action: save)
                        .fontWeight(.semibold)
                        .disabled(locked || !valid)
                }
            }
        }
        .safeAreaInset(edge: .bottom) {
            FormActionMessage(error: write.error, onRetry: write.canRetry ? onRetry : nil,
                retryEnabled: !write.saving, failureRevision: write.failureRevision,
                onStartNewAfterReview: write.phase == .PARKED ? onStartNewAfterReview : nil)
        }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .interactiveDismissDisabled(saving || write.unconfirmed || (edits && write.error != nil))
        .presentationDetents([.medium, .large])
    }
}

private extension String {
    /// Kotlin `.trim().ifBlank { null }`.
    var blankToNil: String? {
        let t = trimmed
        return t.isEmpty ? nil : t
    }

    /// Kotlin `replaceFirstChar { it.uppercase() }`.
    func replaceFirstCharUppercase() -> String {
        isEmpty ? self : prefix(1).uppercased() + dropFirst()
    }
}
