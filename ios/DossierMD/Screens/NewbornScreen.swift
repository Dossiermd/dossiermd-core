import SwiftUI

// Port of android ui/NewbornScreen.kt — keep in lockstep (see ios/PORTING.md).

// --- Shared newborn care-log math. TWIN: web/src/lib/newborn.ts — NEWBORN_KINDS +
// newbornKindLabel + SIDE/DIAPER labels + day key + entry line + day summary + feed
// gap. Keep in lockstep. The details (side, volume, nappy type) are Tier-1 by design —
// day totals and the gap-since-last-feed are computed client-side over the decrypted list.

let NEWBORN_KINDS: [(String, String)] = [
    ("nursing", "Nursing"),
    ("bottle", "Bottle"),
    ("pump", "Pumping"),
    ("diaper", "Nappy"),
]

/// TWIN: web `newbornKindLabel`.
func newbornKindLabel(_ kind: String) -> String {
    if let label = NEWBORN_KINDS.first(where: { $0.0 == kind })?.1 { return label }
    let spaced = kind.replacingOccurrences(of: "_", with: " ")
    guard let first = spaced.first else { return spaced }
    return String(first).uppercased() + String(spaced.dropFirst())
}

let SIDE_LABEL: [String: String] = ["left": "Left", "right": "Right", "both": "Both sides"]

let DIAPER_LABEL: [String: String] = ["wet": "Wet", "dirty": "Dirty", "both": "Wet + dirty"]

/// Local DEVICE-day YYYY-MM-DD key for a timestamp — day grouping follows the device
/// day, matching how a parent thinks about "today's feeds". TWIN: web `newbornDayKey`.
func newbornDayKey(_ iso: String) -> String {
    isoDate(Date(timeIntervalSince1970: Double(measuredMillis(iso)) / 1000.0))
}

/// Java `Math.round` parity (half-up) — matches the Kotlin `roundToInt`/web `Math.round` twins.
private func newbornRoundToInt(_ v: Double) -> Int { Int((v + 0.5).rounded(.down)) }

/// One line per entry, e.g. "Nursing · Left · 25 m" / "Bottle · 90 ml" / "Nappy · Wet".
/// TWIN: web `newbornEntryLine`.
func newbornEntryLine(_ e: NewbornLogOut) -> String {
    var parts = [newbornKindLabel(e.kind)]
    if let side = e.side { parts.append(SIDE_LABEL[side] ?? side) }
    if let ml = e.volume_ml { parts.append("\(newbornRoundToInt(ml)) ml") }
    if let d = e.diaper { parts.append(DIAPER_LABEL[d] ?? d) }
    if let ended = e.ended_at {
        let mins = newbornRoundToInt(Double(measuredMillis(ended) - measuredMillis(e.started_at)) / 60_000.0)
        if mins > 0 { parts.append("\(mins) m") }
    } else if e.kind == "nursing" || e.kind == "pump" {
        parts.append("running")
    }
    return parts.joined(separator: " · ")
}

/// Totals for the entries of ONE day (caller pre-filters by [newbornDayKey]).
/// TWIN: web `NewbornDaySummary` + `newbornDaySummary`.
struct NewbornDaySummary {
    let feeds: Int // nursing + bottle entries
    let bottleMl: Int // total bottle volume
    let pumpedMl: Int // total pumped volume
    let nursingMinutes: Int // total completed nursing time
    let diapers: Int
}

func newbornDaySummary(_ entries: [NewbornLogOut]) -> NewbornDaySummary {
    var feeds = 0
    var bottleMl = 0.0
    var pumpedMl = 0.0
    var nursingMinutes = 0.0
    var diapers = 0
    for e in entries {
        if e.kind == "nursing" || e.kind == "bottle" { feeds += 1 }
        if e.kind == "bottle", let ml = e.volume_ml { bottleMl += ml }
        if e.kind == "pump", let ml = e.volume_ml { pumpedMl += ml }
        if e.kind == "nursing", let ended = e.ended_at {
            let mins = Double(measuredMillis(ended) - measuredMillis(e.started_at)) / 60_000.0
            if mins > 0 { nursingMinutes += mins }
        }
        if e.kind == "diaper" { diapers += 1 }
    }
    return NewbornDaySummary(
        feeds: feeds,
        bottleMl: newbornRoundToInt(bottleMl),
        pumpedMl: newbornRoundToInt(pumpedMl),
        nursingMinutes: newbornRoundToInt(nursingMinutes),
        diapers: diapers
    )
}

/// Minutes since the last FEED (nursing/bottle) started, or null with no feeds yet.
/// The anchor is the feed START — "fed every 3 hours" counts from the start of a feed;
/// future-dated starts are ignored. TWIN: web `minutesSinceLastFeed`.
func minutesSinceLastFeed(_ entries: [NewbornLogOut], _ nowMs: Int64) -> Int? {
    var latest: Int64? = nil
    for e in entries {
        if e.kind != "nursing" && e.kind != "bottle" { continue }
        let t = measuredMillis(e.started_at)
        if t <= nowMs && (latest == nil || t > latest!) { latest = t }
    }
    guard let anchor = latest else { return nil }
    // Floor division (anchor <= nowMs, so / is already a floor) — matches web Math.floor.
    return Int((nowMs - anchor) / 60_000)
}

/// "2 h 15 m ago" formatting for the feed-gap headline. TWIN: web `feedGapLabel`.
func feedGapLabel(_ minutes: Int) -> String {
    if minutes < 60 { return "\(minutes) m ago" }
    let h = minutes / 60
    let m = minutes % 60
    return m > 0 ? "\(h) h \(m) m ago" : "\(h) h ago"
}

private func nowIso() -> String {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime]
    return f.string(from: Date())
}

/// Newborn care log — feeds, pumping, nappies (mirrors the web NewbornPage). The
/// highest-frequency logging a family does, so the screen is built around one-tap
/// quick actions: a nursing tap starts a running timer, bottles and nappies log in
/// one tap.
struct NewbornScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil

    @ObservedObject private var activePerson = ActivePerson.shared
    @StateObject private var captures = PendingCaptures()
    @State private var projection = PendingProjection<NewbornLogOut>()
    @State private var savedCapture: CaptureReceipt?
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var bottleOpen = false
    // Each quick-log action is its own retained keyed create: a lost answer locks THAT action and
    // offers Retry of its frozen entry, while the other quick logs stay one tap away.
    // TWIN: Android NewbornScreen.kt newbornMemory. Each lives in the session's CreateSubmitStore
    // (row = action): a person switch hides it, returning restores it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var actionOwner: WriteOwner { formWriteOwner(repo, fid, memberId ?? "", "newborn-logs", userId: session.me.id) }
    private func actionWrite(_ action: String) -> CreateSubmit? { submitStore.peek(actionOwner, row: action) }

    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0
    @State private var logs: LoadState<[NewbornLogOut]> = .loading

    private var fid: String { session.activeFamilyId }
    private var editable: Bool { canEdit(session) }

    private var memberList: [MemberDto] { members.value ?? [] }

    private var memberId: String? {
        preselectMemberId ?? activePerson.memberId ?? session.selfMemberId
            ?? memberList.first?.id
    }

    private static let ACTION_LABELS: [(String, String)] = [
        ("nurse-left", "Nurse · left"), ("nurse-right", "Nurse · right"), ("bottle", "Bottle / pump"),
        ("diaper-wet", "Nappy · wet"), ("diaper-dirty", "Nappy · dirty"), ("diaper-both", "Nappy · wet + dirty"),
    ]

    private func actionLocked(_ action: String) -> Bool { actionWrite(action)?.editsLocked == true }

    /// One quick-log tap: its timestamps freeze here, once, so Retry resends this exact entry.
    private var logAction: (String, NewbornLogCreate) -> Void { { action, body in
        guard let memberId, !actionLocked(action) else { return }
        let owner = formWriteOwner(repo, fid, memberId, "newborn-logs", userId: session.me.id)
        do { sendAction(action, try formWriteSnapshot(body, owner: owner, submit: submitStore[owner, row: action])) }
        catch { submitStore[owner, row: action].end(formWriteFailureMessage(error, "Couldn't save this entry.")) }
    } }

    /// The ONE sender for every quick-log action and its Retry (a closure, so its keyed write is this
    /// screen's own). A quick log: queued when DossierMD can't be reached —
    /// a 3 a.m. feed behind `try?` was lost and looked saved. A captured entry is not re-read: offline
    /// that read fails and blanks today's figures.
    private var sendAction: (String, WriteSnapshot) -> Void { { action, proposal in
        var write = submitStore[proposal.owner, row: action]
        let started = formWriteCurrent(proposal, repo: repo) ? write.begin(snapshot: proposal) : nil
        submitStore[proposal.owner, row: action] = write
        guard let frozen = started else { return }
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.logNewborn(snapshot.owner.familyId, try snapshot.decoded(NewbornLogCreate.self), idempotencyKey: snapshot.key)
            }
            // A send hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: action, attempt: attempt, result) else { return }
            if let outcome = result.outcome {
                if action == "bottle" { bottleOpen = false }
                savedCapture = CaptureReceipt(key: frozen.key, outcome: outcome)
                if outcome == .SYNCED { refresh += 1 }
            }
        }
    } }

    var body: some View {
        ScreenColumn("Newborn log") {
            if let memberId {
                CaptureFeedback(repo: repo, writes: captures.current(repo).writes, familyId: fid, memberId: memberId, kinds: ["newborn_log"])
                screenBody(memberId)
            } else {
                ListState(state: members, empty: "Add a person first.", onRetry: { membersRetry += 1 }) { (_: [MemberDto]) in
                    CenteredLoader()
                }
            }
        }
        .actionWriteErrors(actions)
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)")
        .onChange(of: captures.confirmations) { _, _ in
            if captures.writes.contains(where: { $0.familyId == fid && ["newborn_log"].contains($0.kind) && $0.confirmedId != nil }) {
                refresh += 1
            }
        }
        .loadTask(id: "\(fid)|\(membersRetry)", into: $members) { try await repo.api.members(fid) }
        .loadTask(id: "newborn|\(memberId ?? "")|\(refresh)", into: $logs) {
            guard let memberId else { return [] }
            // Newest first: the collected window always holds the newest day groups shown.
            return try await repo.api.newbornLogHistory(fid, memberId: memberId).items
        }
        .sheet(isPresented: $bottleOpen) {
            if let memberId {
                BottleDialog(
                    // An unresolved attempt reopens on exactly what was sent.
                    initial: try? actionWrite("bottle")?.snapshot?.decoded(NewbornLogCreate.self),
                    write: actionWrite("bottle"),
                    onRetry: { if let snapshot = actionWrite("bottle")?.snapshot { sendAction("bottle", snapshot) } },
                    onStartNewAfterReview: { submitStore[actionOwner, row: "bottle"].startNewAfterReview() },
                    onDismiss: { bottleOpen = false },
                    onLog: { volume, kind in
                        // A logged volume means the feed/session already happened — closed interval.
                        let now = nowIso()
                        logAction("bottle", NewbornLogCreate(member_id: memberId, kind: kind, started_at: now, ended_at: now, volume_ml: volume))
                    }
                )
            }
        }
        // Another person never SEES an action's retained attempt (it is hidden,
        // and restored with the same key when that baby is shown again); another unit or the session
        // boundary erases every one. TWIN: Android NewbornScreen newbornMemory (rememberCreateFormMemory).
        // (CreateSubmitStore; a family switch erases every one.)
        .retainsCreateSubmit(owner: actionOwner, onShow: { _ in bottleOpen = false })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            bottleOpen = false
        }
    }

    @ViewBuilder private func screenBody(_ memberId: String) -> some View {
        let person = memberList.first { $0.id == memberId }
        MutedText(
            person.map { "Feeds, pumping and nappies for \($0.display_name)." }
                ?? "Feeds, pumping and nappies."
        )

        let captureRead = captures.current(repo)
        let awaiting = !projectCapturedRows([], captureRead.writes.filter { $0.willReplay }, fid, memberId, "newborn_log", NewbornLogOut.self).isEmpty
        let saved = projection.baseline(logs.value, !captureRead.ready || awaiting, failed: logs.error != nil, scope: "\(fid)|\(memberId)") ?? []
        let pending = projection.update(captureRead.writes, Set(saved.map(\.id)), scope: "\(fid)|\(memberId)")
        let all = projectCapturedRows(saved, pending, fid, memberId, "newborn_log", NewbornLogOut.self)
        let running = all.filter { $0.ended_at == nil && ($0.kind == "nursing" || $0.kind == "pump") }

        if editable {
            SectionCard("Quick log") {
                if let text = savedCapture?.text(captures.current(repo).writes) { MutedText(text) }
                // One failure belongs to ONE action: the other quick logs stay tappable.
                ForEach(Self.ACTION_LABELS, id: \.0) { entry in
                    let action = entry.0
                    if let write = actionWrite(action), write.error != nil, !(bottleOpen && action == "bottle") {
                        Text(entry.1).font(.footnote).fontWeight(.medium)
                        FormActionMessage(error: write.error,
                            onRetry: write.canRetry ? { if let snapshot = actionWrite(action)?.snapshot { sendAction(action, snapshot) } } : nil,
                            retryEnabled: !write.saving, failureRevision: write.failureRevision,
                            onStartNewAfterReview: write.phase == .PARKED ? { submitStore[actionOwner, row: action].startNewAfterReview() } : nil)
                    }
                }
                HStack(spacing: 8) {
                    Button {
                        logAction("nurse-left",
                            NewbornLogCreate(
                                member_id: memberId,
                                kind: "nursing",
                                started_at: nowIso(),
                                side: "left"
                            )
                        )
                    } label: {
                        Text("Nurse · left")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(actionLocked("nurse-left"))
                    Button {
                        logAction("nurse-right",
                            NewbornLogCreate(
                                member_id: memberId,
                                kind: "nursing",
                                started_at: nowIso(),
                                side: "right"
                            )
                        )
                    } label: {
                        Text("Nurse · right")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(actionLocked("nurse-right"))
                }
                Button {
                    bottleOpen = true
                } label: {
                    Text("Bottle / pump")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                HStack(spacing: 8) {
                    ForEach(["wet", "dirty", "both"], id: \.self) { d in
                        Button {
                            // Nappies are point events — a closed interval.
                            let now = nowIso()
                            logAction("diaper-\(d)",
                                NewbornLogCreate(
                                    member_id: memberId,
                                    kind: "diaper",
                                    started_at: now,
                                    ended_at: now,
                                    diaper: d
                                )
                            )
                        } label: {
                            Text("Nappy · \((DIAPER_LABEL[d] ?? d).lowercased())")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .disabled(actionLocked("diaper-\(d)"))
                    }
                }
                ForEach(running) { e in
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(newbornEntryLine(e))
                                .font(.subheadline)
                                .fontWeight(.medium)
                            MutedText("started \(fmtInstant(measuredMillis(e.started_at)))")
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        if newbornServerActionsAllowed(e.id) { Button("Finish") {
                            // A retry keeps the finish time of the tap.
                            let finished = NewbornLogUpdate(ended_at: nowIso())
                            actions.run("finish|\(e.id)", "Couldn't finish this session. Retry keeps the recorded finish time.") {
                                _ = try await repo.api.updateNewbornLog(fid, e.id, finished)
                            } onDone: { refresh += 1 }
                        }
                        .font(.subheadline) } else { MutedText(CAPTURE_RECEIPT) }
                    }
                    .padding(.vertical, 4)
                }
            }
        }

        switch logs {
        case .loading:
            CenteredLoader()
        case .failed:
            SectionReadError("this newborn log") { refresh += 1 }
        case .loaded:
            let nowMs = Int64((Date().timeIntervalSince1970 * 1000).rounded(.down))
            let todayKey = today()
            let todayEntries = all.filter { newbornDayKey($0.started_at) == todayKey }
            let summary = newbornDaySummary(todayEntries)
            let gap = minutesSinceLastFeed(all, nowMs)

            HStack(spacing: 8) {
                NewbornStatTile(label: "Since last feed", value: gap.map { feedGapLabel($0) } ?? "—")
                NewbornStatTile(label: "Feeds today", value: "\(summary.feeds)")
            }
            HStack(spacing: 8) {
                NewbornStatTile(
                    label: "Bottle today",
                    value: summary.bottleMl > 0 ? "\(summary.bottleMl) ml" : "—"
                )
                NewbornStatTile(
                    label: "Nursing today",
                    value: summary.nursingMinutes > 0 ? "\(summary.nursingMinutes) m" : "—"
                )
                NewbornStatTile(label: "Nappies today", value: "\(summary.diapers)")
            }

            if all.isEmpty {
                BlurredPreview(
                    title: "Nothing logged yet",
                    description: "Use the quick-log buttons — a nursing tap starts a timer you " +
                        "finish when done; bottles and nappies log in one tap.",
                    sample: .LIST,
                    icon: "figure.and.child.holdinghands"
                )
            } else {
                // Last 7 day groups, newest first (the list endpoint is already newest-first).
                let grouped = groupByDay(all)
                ForEach(grouped.prefix(7), id: \.0) { day, entries in
                    let daySummary = newbornDaySummary(entries)
                    SectionCard(
                        day == todayKey ? "Today" : fmtDate(day),
                        action: {
                            Text("\(daySummary.feeds) feeds · \(daySummary.diapers) nappies")
                                .font(.caption2)
                                .foregroundStyle(Color.brandMutedFg)
                        }
                    ) {
                        ForEach(Array(entries.enumerated()), id: \.element.id) { i, e in
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(newbornEntryLine(e))
                                        .font(.subheadline)
                                    MutedText(
                                        fmtInstant(measuredMillis(e.started_at))
                                            + (e.notes.map { " — \($0)" } ?? "")
                                    )
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                if editable && newbornServerActionsAllowed(e.id) {
                                    Button {
                                        actions.run("delete|\(e.id)", "Couldn't remove this entry. Try again.", deleting: true) {
                                            try await repo.api.deleteNewbornLog(fid, e.id)
                                        } onDone: { refresh += 1 }
                                    } label: {
                                        Image(systemName: "xmark")
                                            .foregroundStyle(Color.brandMutedFg)
                                    }
                                    .accessibilityLabel("Remove entry")
                                }
                            }
                            .padding(.vertical, 4)
                            if i != entries.count - 1 {
                                Divider().overlay(Color.brandBorder)
                            }
                        }
                    }
                }
            }
        }
    }
}

/// LinkedHashMap parity: group entries by device day, preserving first-seen (newest-first) order.
private func groupByDay(_ all: [NewbornLogOut]) -> [(String, [NewbornLogOut])] {
    var order: [String] = []
    var byDay: [String: [NewbornLogOut]] = [:]
    for e in all {
        let key = newbornDayKey(e.started_at)
        if byDay[key] == nil {
            byDay[key] = []
            order.append(key)
        }
        byDay[key]!.append(e)
    }
    return order.map { ($0, byDay[$0]!) }
}

/// Compact label-over-value tile (matches the web StatTile on the newborn page).
private struct NewbornStatTile: View {
    let label: String
    let value: String

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label.uppercased())
                .font(.caption2)
                .foregroundStyle(Color.brandMutedFg)
            Text(value)
                .font(.headline)
                .fontWeight(.semibold)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.brandBorder, lineWidth: 1))
    }
}

private struct BottleDialog: View {
    let write: CreateSubmit?
    let onRetry: () -> Void
    let onStartNewAfterReview: () -> Void
    let onDismiss: () -> Void
    /// Starts the keyed quick log; a refusal or lost answer keeps the dialog open with the volume.
    let onLog: (_ volumeMl: Double, _ kind: String) -> Void

    @State private var kind: String
    @State private var volume: String
    @State private var leaving = false

    init(initial: NewbornLogCreate?, write: CreateSubmit?, onRetry: @escaping () -> Void,
         onStartNewAfterReview: @escaping () -> Void, onDismiss: @escaping () -> Void,
         onLog: @escaping (_ volumeMl: Double, _ kind: String) -> Void) {
        self.write = write; self.onRetry = onRetry; self.onStartNewAfterReview = onStartNewAfterReview
        self.onDismiss = onDismiss; self.onLog = onLog
        _kind = State(initialValue: initial?.kind ?? "bottle")
        _volume = State(initialValue: initial?.volume_ml.map { formatDecimalInput($0) } ?? "")
    }
    private var locked: Bool { write?.editsLocked == true }
    private func close() {
        guard write?.saving != true else { return }
        if write?.snapshot != nil { leaving = true } else { onDismiss() }
    }

    var body: some View {
        let parsed = parseNumber(volume)
        let valid = parsed != nil && parsed! > 0
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText("Volume in millilitres.")
                        ChipRow(
                            options: [("bottle", "Bottle feed"), ("pump", "Pumping")],
                            selected: kind,
                            onSelect: { kind = $0 }
                        )
                        DecimalField("Volume (ml)", text: $volume, error: !volume.isBlank && parseNumber(volume) == nil ? "Enter a number." : nil) { _, _ in }
                    }
                    .padding(16)
                    .disabled(locked)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Log a bottle or pumping session")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(write?.saving == true)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(write?.saving == true ? "Saving…" : "Log") {
                        guard let parsed, !locked else { return }
                        onLog(parsed, kind)
                    }
                    .fontWeight(.semibold)
                    .disabled(!valid || locked)
                }
            }
        }
        .safeAreaInset(edge: .bottom) {
            if let write {
                FormActionMessage(error: write.error, onRetry: write.canRetry ? onRetry : nil,
                    retryEnabled: !write.saving, failureRevision: write.failureRevision,
                    onStartNewAfterReview: write.phase == .PARKED ? onStartNewAfterReview : nil)
            }
        }
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: $leaving, titleVisibility: .visible) {
            Button("Leave form", role: .destructive, action: onDismiss)
            Button("Keep editing", role: .cancel) {}
        } message: { Text("Check your saved history before starting a new entry.") }
        .interactiveDismissDisabled(write?.saving == true || write?.snapshot != nil)
        .presentationDetents([.medium])
    }
}

// TWIN: Android NewbornScreen.kt pending-row Finish/Delete gates.
func newbornServerActionsAllowed(_ id: String) -> Bool { !id.hasPrefix("pending:") }
