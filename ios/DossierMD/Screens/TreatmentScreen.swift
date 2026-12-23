import SwiftUI

// Port of android ui/TreatmentScreen.kt — keep in lockstep (see ios/PORTING.md).

// Treatment-cycle math — the "C3D8 of FOLFOX" computation. TWIN: web/src/lib/treatment.ts and
// android ui/TreatmentScreen.kt (cycleStatus, cycleStartDate, nextInfusion, cycleSchedule,
// courseProgress + STATUSES). The schedule is Tier-0, so all of this is pure client math over
// plaintext dates/lengths; the regimen name is Tier-1 and only ever shown from the decrypted
// record, never in a reminder's notification text. Whole-day arithmetic on LocalDate is
// inherently DST-safe (no wall-clock time), matching the web's UTC-noon anchoring.
//
// `nextInfusion` is deliberately a MIRROR of the server's app/services/treatment.py
// next_infusion, not the definition: the server owns when a reminder actually fires (so three
// clients can't drift on the rule that tells a chemo patient when to turn up), and this copy
// exists so the UI can SHOW the next treatment day without a round trip.

let TREATMENT_STATUSES = ["active", "completed", "paused", "stopped"]

let TREATMENT_STATUS_LABEL: [String: String] = [
    "active": "Active",
    "completed": "Completed",
    "paused": "Paused",
    "stopped": "Stopped",
]

/// Statuses that mean the course is over — grouped together and collapsed in the UI.
let TREATMENT_FINISHED_STATUSES: Set<String> = ["completed", "stopped"]

/// How many cycles a schedule lists for a regimen with no planned count. TWIN: web.
let OPEN_ENDED_CYCLES = 12

/// Defensive ceiling on a displayed cycle number. The API now bounds started_on, but a row
/// stored before that could hold 0001-01-01, which rendered as "C739853D1". TWIN: web.
let MAX_CYCLE_NUMBER = 999

// Whole-day count "today − start" reuses the shared DST-safe [daysBetween] (CycleScreen.swift);
// its (a, b) argument order is a − b, so we call daysBetween(today, start). TWIN: web daysBetween.

struct CycleStatus {
    let cycle: Int
    let day: Int
    let label: String
    let complete: Bool
    let notStarted: Bool
}

/// Current cycle + day for a treatment, given today's local date. Cycle 1 Day 1 is the start
/// date. Clamps to [cyclesPlanned] when set — once complete, reports the final day of the last
/// cycle and complete=true. TWIN: web cycleStatus.
func cycleStatus(
    _ startedOn: String,
    _ cycleLengthDays: Int,
    _ cyclesPlanned: Int?,
    _ todayIso: String
) -> CycleStatus {
    let len = max(1, cycleLengthDays)
    let dayIndex = daysBetween(todayIso, startedOn) // today − start; 0 on the start date
    if dayIndex < 0 {
        return CycleStatus(cycle: 1, day: 1, label: "C1D1", complete: false, notStarted: true)
    }
    var cycle = dayIndex / len + 1
    var day = dayIndex % len + 1
    var complete = false
    if let cyclesPlanned, cycle > cyclesPlanned {
        cycle = cyclesPlanned
        day = len
        complete = true
    }
    cycle = min(cycle, MAX_CYCLE_NUMBER)
    return CycleStatus(cycle: cycle, day: day, label: "C\(cycle)D\(day)", complete: complete, notStarted: false)
}

/// The next infusion day and how much of the course is still ahead of it. TWIN: web NextInfusion.
struct NextInfusion {
    let on: String
    let cycle: Int
    let remaining: Int?
    let until: String?
}

/// The next infusion day on or after `todayIso`, or nil once the planned course is over.
/// MIRRORS app/services/treatment.py next_infusion. Today counts when today IS an infusion day,
/// so opening the app on treatment morning says "today", not "in 14 days". TWIN: web nextInfusion.
func nextInfusion(
    _ startedOn: String,
    _ cycleLengthDays: Int,
    _ cyclesPlanned: Int?,
    _ todayIso: String
) -> NextInfusion? {
    let len = max(1, cycleLengthDays)
    let elapsed = daysBetween(todayIso, startedOn) // today − start
    var cycle: Int
    if elapsed < 0 {
        cycle = 1 // the course has not begun; its real first day is still ahead
    } else {
        cycle = elapsed / len + 1
        if elapsed % len != 0 { cycle += 1 } // past this cycle's infusion day → the next one
    }
    if let cyclesPlanned, cycle > cyclesPlanned { return nil }
    return NextInfusion(
        on: cycleStartDate(startedOn, len, cycle),
        cycle: cycle,
        remaining: cyclesPlanned.map { $0 - cycle + 1 },
        until: cyclesPlanned.map { cycleStartDate(startedOn, len, $0) }
    )
}

/// One row of the cycle-by-cycle plan. TWIN: web ScheduleRow.
struct TreatmentScheduleRow: Identifiable {
    let cycle: Int
    let firstDay: String
    let lastDay: String
    let state: String // done | current | upcoming
    var id: Int { cycle }
}

/// The cycle-by-cycle plan — what the offline archive viewer has always shown and the live app
/// never did. An open-ended regimen lists its first `OPEN_ENDED_CYCLES`. TWIN: web cycleSchedule.
func cycleSchedule(
    _ startedOn: String,
    _ cycleLengthDays: Int,
    _ cyclesPlanned: Int?,
    _ todayIso: String
) -> [TreatmentScheduleRow] {
    let len = max(1, cycleLengthDays)
    let count = min(cyclesPlanned ?? OPEN_ENDED_CYCLES, MAX_CYCLE_NUMBER)
    guard count >= 1 else { return [] }
    return (1...count).map { cycle in
        let firstDay = cycleStartDate(startedOn, len, cycle)
        let nextFirst = cycleStartDate(startedOn, len, cycle + 1)
        let lastDay = cycleStartDate(nextFirst, 1, 0)
        let state: String
        if todayIso < firstDay {
            state = "upcoming"
        } else if todayIso > lastDay {
            state = "done"
        } else {
            state = "current"
        }
        return TreatmentScheduleRow(cycle: cycle, firstDay: firstDay, lastDay: lastDay, state: state)
    }
}

/// How far through the planned course, 0...1. Nil for an open-ended regimen — there is no
/// finish line to draw a bar against. TWIN: web courseProgress.
func courseProgress(
    _ startedOn: String,
    _ cycleLengthDays: Int,
    _ cyclesPlanned: Int?,
    _ todayIso: String
) -> Double? {
    guard let planned = cyclesPlanned else { return nil }
    let total = planned * max(1, cycleLengthDays)
    guard total > 0 else { return nil }
    let elapsed = daysBetween(todayIso, startedOn)
    return min(max(Double(elapsed) / Double(total), 0), 1)
}

/// "today" / "tomorrow" / "in 5 days" — the shape a patient actually thinks in. TWIN: web.
func relativeDay(_ iso: String, _ todayIso: String) -> String {
    let days = daysBetween(iso, todayIso)
    if days <= 0 { return "today" }
    if days == 1 { return "tomorrow" }
    return "in \(days) days"
}

/// The date of day 1 of a given (1-based) cycle — used to schedule infusion reminders.
/// TWIN: web cycleStartDate.
func cycleStartDate(_ startIso: String, _ cycleLengthDays: Int, _ cycle: Int) -> String {
    let dayPart = String(startIso.prefix(10))
    guard let d = LocalDate.parse(dayPart) else { return dayPart }
    return d.plusDays((cycle - 1) * max(1, cycleLengthDays)).description
}

/// Treatment cycles — chemo / biologics / infusion regimens tracked by cycle ("C3D8 of
/// FOLFOX"). The regimen name is encrypted; the schedule is plaintext, so the current
/// cycle/day is computed on-device and infusion reminders are ordinary recurring calendar
/// events. Side-effects are logged as Episodes; injection sites as doses. Person-scoped via
/// the top-bar person switcher ([ActivePerson]).
struct TreatmentScreen: View {
    let repo: DossierMDRepository
    let session: Session

    @ObservedObject private var activePerson = ActivePerson.shared
    @ObservedObject private var membersRefresh = MembersRefresh.shared
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var addOpen = false
    @State private var editing: TreatmentCycleOut? = nil
    @State private var confirmDelete: TreatmentCycleOut? = nil
    @State private var toast: String? = nil
    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var cycles: LoadState<[TreatmentCycleOut]> = .loading

    var body: some View {
        let fid = session.activeFamilyId
        let editable = canEdit(session) // read-only viewers get no write affordances
        let memberList = membersState.value ?? []
        let memberId = activePerson.memberId ?? session.selfMemberId
            ?? memberList.first { $0.is_self }?.id ?? memberList.first?.id
        let person = memberList.first { $0.id == memberId }
        let now = today()

        ScreenColumn("Treatment cycles") {
            MutedText(
                person.map { "Chemo, biologics and infusion regimens for \($0.display_name)." }
                    ?? "Cycle-based treatment regimens."
            )

            if memberId != nil && editable {
                Button {
                    addOpen = true
                } label: {
                    Text("Add treatment").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }

            ListState(
                state: cycles,
                empty: "",
                onRetry: { refresh += 1 },
                emptyContent: {
                    BlurredPreview(
                        title: "No treatments tracked",
                        description: "Track a cycle-based regimen — its start, cycle length and " +
                            "number of cycles — to see the current cycle and day, and get " +
                            "infusion-day reminders.",
                        sample: .LIST,
                        icon: "syringe"
                    )
                }
            ) { list in
                // The server already orders active-first; grouping here makes that visible and
                // lets a long history sit apart instead of burying the current regimen.
                let live = list.filter { $0.status == "active" || $0.status == "paused" }
                let finished = list.filter { TREATMENT_FINISHED_STATUSES.contains($0.status) }
                if !live.isEmpty {
                    SectionCard("Current") {
                        ForEach(Array(live.enumerated()), id: \.element.id) { pair in
                            regimenRow(
                                pair.element,
                                isLast: pair.offset == live.count - 1,
                                fid: fid,
                                now: now,
                                editable: editable
                            )
                        }
                    }
                }
                if !finished.isEmpty {
                    SectionCard("Finished") {
                        ForEach(Array(finished.enumerated()), id: \.element.id) { pair in
                            regimenRow(
                                pair.element,
                                isLast: pair.offset == finished.count - 1,
                                fid: fid,
                                now: now,
                                editable: editable
                            )
                        }
                    }
                }
            }

            MedicalDisclaimer(
                "Log treatment side-effects as Episodes and injection sites as doses. This tracker " +
                "is for organisation, not medical advice."
            )
        }
        .actionWriteErrors(actions)
        .toast(message: $toast)
        .loadTask(id: "members|\(fid)|\(membersRefresh.version)", into: $membersState) {
            try await repo.api.members(fid)
        }
        .loadTask(id: "cycles|\(fid)|\(memberId ?? "")|\(refresh)", into: $cycles) {
            guard let memberId else { return [] }
            return try await repo.api.treatmentCycles(fid, memberId: memberId)
        }
        // TWIN: web separate create/edit instances / Android owner-only CreateFormMemory.
        .background {
            if let memberId {
                CycleDialog(
                    repo: repo, writeOwner: formWriteOwner(repo, fid, memberId, "treatment-cycles"),
                    isPresented: $addOpen, existing: nil,
                    defaultPrivate: session.usage?.default_private,
                    onDismiss: { addOpen = false },
                    onSave: { snapshot in
                        _ = try await repo.api.createTreatmentCycle(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                    },
                    onSaved: { addOpen = false; refresh += 1 }
                )
            }
        }
        .sheet(item: $editing) { target in
            CycleDialog(
                repo: repo, writeOwner: formWriteOwner(repo, fid, target.member_id, "treatment-cycles"),
                existing: target,
                onDismiss: { editing = nil },
                onSave: { snapshot in
                    let body = try JSONDecoder().decode(TreatmentCycleCreate.self, from: Data(snapshot.bodyJson.utf8))
                    _ = try await repo.api.updateTreatmentCycle(snapshot.owner.familyId, target.id, body)
                },
                onSaved: { editing = nil; refresh += 1 }
            )
        }
        .confirmDialog(
            "Remove this treatment?",
            isPresented: Binding(get: { confirmDelete != nil }, set: { if !$0 { confirmDelete = nil } }),
            message: confirmDelete.map { "\($0.regimen) will be removed." },
            confirmLabel: "Remove"
        ) {
            if let c = confirmDelete {
                actions.run("delete|\(c.id)", "Could not remove treatment.", deleting: true) {
                    _ = try await repo.api.deleteTreatmentCycle(fid, c.id)
                } onDone: { refresh += 1 }
            }
        }
    }

    @ViewBuilder private func regimenRow(
        _ c: TreatmentCycleOut,
        isLast: Bool,
        fid: String,
        now: String,
        editable: Bool
    ) -> some View {
        let st = cycleStatus(c.started_on, c.cycle_length_days, c.cycles_planned, now)
        let active = c.status == "active"
        let next = active ? nextInfusion(c.started_on, c.cycle_length_days, c.cycles_planned, now) : nil
        let progress = active ? courseProgress(c.started_on, c.cycle_length_days, c.cycles_planned, now) : nil
        let armed = c.reminders_event_id != nil
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 8) {
                        Text(c.regimen).font(.body).fontWeight(.semibold)
                        Pill(text: TREATMENT_STATUS_LABEL[c.status] ?? c.status, tone: .MUTED)
                        if c.exclude_from_processing == true { Pill(text: "Private", tone: .MUTED) }
                    }
                    HStack(spacing: 6) {
                        if active && !st.complete && !st.notStarted {
                            Pill(
                                text: st.label + (c.cycles_planned.map { " · cycle \(st.cycle)/\($0)" } ?? ""),
                                tone: .TEAL
                            )
                        }
                        if st.complete { Pill(text: "Course complete", tone: .SAGE) }
                    }
                    // The single most useful fact, and the one this screen never showed.
                    if let next {
                        Text("Next treatment \(relativeDay(next.on, now)) · \(fmtDate(next.on)) · cycle \(next.cycle)")
                            .font(.subheadline)
                            .fontWeight(.medium)
                    }
                    if active && st.complete && editable {
                        Button("Mark as completed") { markCompleted(c, fid: fid) }
                            .buttonStyle(.borderless)
                            .font(.subheadline)
                    }
                    if let progress {
                        ProgressView(value: progress)
                            .padding(.vertical, 4)
                            .accessibilityLabel("Course progress: \(Int(progress * 100)) percent")
                    }
                    MutedText(
                        ([
                            "\(c.cycle_length_days)-day cycles" +
                                (c.cycles_planned.map { " × \($0)" } ?? " · ongoing"),
                            "Started \(fmtDate(c.started_on))",
                            st.notStarted ? "Starts in the future" : nil,
                            armed ? "Reminders on" : nil,
                        ] as [String?]).compactMap { $0 }.joined(separator: " · ")
                    )
                    if let notes = c.notes, !notes.isEmpty { MutedText(notes) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                if editable {
                    // Shown whenever there is something to DO: arm an active regimen, or turn
                    // off a live series. A finished course has neither. (Before the fix this
                    // was `active`-only, so a stopped treatment's reminders could never be
                    // cleared.)
                    if armed || active {
                        Button {
                            toggleInfusionReminders(c, fid: fid)
                        } label: {
                            Image(systemName: armed ? "bell.fill" : "bell.badge")
                                .foregroundStyle(armed ? Color.accentColor : Color.brandMutedFg)
                        }
                        .accessibilityLabel(
                            armed
                                ? "Turn off infusion reminders for \(c.regimen)"
                                : "Add infusion reminders for \(c.regimen)"
                        )
                    }
                    Button {
                        editing = c
                    } label: {
                        Image(systemName: "pencil")
                    }
                    .accessibilityLabel("Edit \(c.regimen)")
                    Button {
                        confirmDelete = c
                    } label: {
                        Image(systemName: "xmark")
                    }
                    .accessibilityLabel("Remove \(c.regimen)")
                }
            }

            // The cycle-by-cycle plan the offline archive viewer always had and the live app
            // never did.
            DisclosureGroup("Cycle schedule") {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(cycleSchedule(c.started_on, c.cycle_length_days, c.cycles_planned, now)) { r in
                        HStack(spacing: 8) {
                            Text("C\(r.cycle)")
                                .font(.caption)
                                .fontWeight(r.state == "current" ? .semibold : .regular)
                                .frame(width: 44, alignment: .leading)
                            MutedText(fmtDate(r.firstDay))
                            MutedText(fmtDate(r.lastDay))
                            Spacer()
                            MutedText(r.state == "current" ? "Now" : (r.state == "done" ? "Done" : "Upcoming"))
                        }
                    }
                    if c.cycles_planned == nil {
                        MutedText("No planned number of cycles, so the first \(OPEN_ENDED_CYCLES) are shown.")
                    }
                }
            }
            .font(.subheadline)
        }
        .padding(.vertical, 6)
        if !isLast {
            Divider().overlay(Color.brandBorder)
        }
    }

    // Arming/disarming is a SERVER call: the anchor maths (which cycle is next), the
    // one-series-per-cycle rule and the cancel-on-stop rule all live in the backend. This
    // screen used to compose the recurring event itself, anchored at cycle 1 — which for a
    // mid-course regimen produced a series in the past and a calendar of overdue treatment
    // days.
    private func toggleInfusionReminders(_ c: TreatmentCycleOut, fid: String) {
        Task {
            let armed = c.reminders_event_id != nil
            do {
                if armed {
                    try await repo.api.disarmTreatmentReminders(fid, c.id)
                } else {
                    _ = try await repo.api.armTreatmentReminders(fid, c.id)
                }
                refresh += 1
                toast = armed ? "Reminders turned off" : "Infusion-day reminders on"
            } catch {
                // Surface what the server actually said — the old handler threw the message
                // away and showed one generic line for every failure.
                toast = (error as? ApiError)?.detail ?? "Could not change the reminders."
            }
        }
    }

    private func markCompleted(_ c: TreatmentCycleOut, fid: String) {
        actions.run("complete|\(c.id)", "Could not complete treatment.") {
            // The status alone: a retry must not put back details, or privacy, edited since the tap.
            _ = try await repo.api.setTreatmentStatus(fid, c.id, TreatmentStatusUpdate(status: "completed"))
        } onDone: { refresh += 1 }
    }


}

private struct CycleDialog: View {
    let repo: DossierMDRepository
    let writeOwner: WriteOwner
    let isPresented: Binding<Bool>?
    @ObservedObject private var offline = OfflineState.shared
    @State private var leaving = false
    let onSaved: () -> Void
    let existing: TreatmentCycleOut?
    let onDismiss: () -> Void
    // Throws to keep the sheet open; the key is the create's (an edit is a PATCH and ignores it).
    let onSave: @MainActor (WriteSnapshot) async throws -> Void

    // The create's key and the busy guard, re-sent by every retry. An edit keeps its own row.
    // Held in the session's CreateSubmitStore: a person switch hides an
    // unresolved attempt and returning restores it with the same key; the session boundary erases it.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submitRow: String { existing?.id ?? "" }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: submitRow] }
        nonmutating set { submitStore[writeOwner, row: submitRow] = newValue }
    }

    @State private var regimen: String
    @State private var startedOn: String
    @State private var cycleLength: String
    @State private var cyclesPlanned: String
    @State private var status: String
    @State private var notes: String
    // Nil until the person chooses: a new treatment then follows the family's "Private by default",
    // shown on while that is not known. An "off" nobody chose is left out of the save, so an
    // out-of-date answer can't make it shared. TWIN: web CycleDialog / Android CycleDialog.
    @State private var chosenPrivacy: Bool?
    private let defaultPrivate: Bool?
    /// While a save has no confirmed answer the form shows what that save sent.
    private var keepPrivate: Bool {
        if submit.editsLocked, let sent = try? submit.snapshot?.decoded(TreatmentCycleCreate.self) {
            return sent.exclude_from_processing ?? false
        }
        return chosenPrivacy ?? defaultPrivate ?? true
    }

    init(
        repo: DossierMDRepository, writeOwner: WriteOwner, isPresented: Binding<Bool>? = nil,
        existing: TreatmentCycleOut?, defaultPrivate: Bool? = nil,
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (WriteSnapshot) async throws -> Void,
        onSaved: @escaping () -> Void
    ) {
        self.repo = repo; self.writeOwner = writeOwner; self.isPresented = isPresented; self.onSaved = onSaved
        self.existing = existing
        self.defaultPrivate = defaultPrivate
        self.onDismiss = onDismiss
        self.onSave = onSave
        _regimen = State(initialValue: existing?.regimen ?? "")
        _startedOn = State(initialValue: existing?.started_on ?? today())
        _cycleLength = State(initialValue: String(existing?.cycle_length_days ?? 21))
        _cyclesPlanned = State(initialValue: existing?.cycles_planned.map(String.init) ?? "")
        _status = State(initialValue: existing?.status ?? "active")
        _notes = State(initialValue: existing?.notes ?? "")
        _chosenPrivacy = State(initialValue: existing?.exclude_from_processing)
    }

    private var valid: Bool {
        !regimen.trimmed.isEmpty && !startedOn.isEmpty && (Int(cycleLength) ?? 0) >= 1
    }

    // On UPDATE the server pops empty notes, so "" (not nil) clears it.
    private func optNotes() -> String? {
        let t = notes.trimmed
        return t.isEmpty ? (existing != nil ? "" : nil) : t
    }

    private func save() {
        guard !submit.editsLocked else { return }
        let cycle = TreatmentCycleCreate(
            member_id: existing?.member_id ?? writeOwner.subjectId,
            regimen: regimen.trimmed,
            started_on: startedOn,
            cycle_length_days: max(1, Int(cycleLength) ?? 1),
            cycles_planned: Int(cyclesPlanned.trimmed).map { min(max($0, 1), 99) },
            status: status,
            notes: optNotes(),
            exclude_from_processing: chosenPrivacy ?? (keepPrivate ? true : nil)
        )
        prepare(cycle)
    }


    private func prepare(_ body: TreatmentCycleCreate) {
        guard !submit.editsLocked else { return }
        do { dispatch(try formWriteSnapshot(body, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare this entry.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard !offline.offline, formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await onSave(snapshot)
                return .SYNCED
            }
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, row: submitRow, attempt: attempt, result) else { return }
            if result.outcome == .SYNCED {
                if existing == nil {
                    regimen = existing?.regimen ?? ""
                    startedOn = existing?.started_on ?? today()
                    cycleLength = String(existing?.cycle_length_days ?? 21)
                    cyclesPlanned = existing?.cycles_planned.map(String.init) ?? ""
                    status = existing?.status ?? "active"
                    notes = existing?.notes ?? ""
                    chosenPrivacy = existing?.exclude_from_processing
                }
                onSaved()
            }
        }
    }
    private func close() {
        guard !submit.saving else { return }
        if submit.snapshot != nil { leaving = true } else { onDismiss() }
    }
    /// A restored attempt (its person shown again, or the form reopened) shows exactly what was sent.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(TreatmentCycleCreate.self) else { return false }
        regimen = sent.regimen; startedOn = sent.started_on; cycleLength = String(sent.cycle_length_days)
        cyclesPlanned = sent.cycles_planned.map(String.init) ?? ""; status = sent.status
        notes = sent.notes ?? ""; chosenPrivacy = sent.exclude_from_processing
        return true
    }
    private var recovery: some View {
        FormActionMessage(error: submit.error, blockedReason: networkFormBlockReason(offline: offline.offline),
            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
            failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
            .padding(.horizontal, 16)
    }
    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText(
                            "The regimen name is encrypted and never appears in a reminder. The schedule " +
                            "drives the cycle/day display."
                        )
                        Field("Regimen", text: $regimen, placeholder: "e.g. FOLFOX, R-CHOP, Humira")
                        DateField("Started on", value: startedOn) { startedOn = $0 }
                        NumberField(value: cycleLength, label: "Cycle length (days)") { cycleLength = $0 }
                        NumberField(value: cyclesPlanned, label: "Cycles planned (optional — blank = ongoing)") {
                            cyclesPlanned = $0
                        }
                        MutedText("Status")
                        ChipRow(
                            options: TREATMENT_STATUSES.map { ($0, TREATMENT_STATUS_LABEL[$0] ?? $0) },
                            selected: status
                        ) { status = $0 }
                        Field("Notes (optional)", text: $notes)
                        Toggle(isOn: Binding(get: { keepPrivate }, set: { chosenPrivacy = $0 })) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Keep private").font(.subheadline)
                                MutedText(
                                    "Leave this regimen out of shared reports and summaries. " +
                                    "It stays visible to you here."
                                )
                            }
                        }
                        .accessibilityLabel("Keep private")
                    }
                    .padding(16)
                }
                .disabled(submit.editsLocked)
            }
            .background(Color.brandBackground)
            .navigationTitle(existing != nil ? "Edit treatment" : "Add a treatment")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(submit.saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(submit.saving ? "Saving…" : (existing != nil ? "Save changes" : "Add treatment"), action: save)
                        .fontWeight(.semibold)
                        .disabled(!valid || submit.editsLocked || offline.offline)
                }
            }
        }

        .safeAreaInset(edge: .bottom) { recovery }
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: $leaving, titleVisibility: .visible) {
            Button("Leave form", role: .destructive, action: onDismiss)
            Button("Keep editing", role: .cancel) {}
        } message: { Text("Check your saved history before starting a new entry.") }
        .interactiveDismissDisabled(submit.editsLocked)
        .formPresentation(isPresented)
        // A person switch hides the attempt (CreateSubmitStore); the shown person's own attempt
        // reseeds the form, else it starts afresh.
        .retainsCreateSubmit(owner: writeOwner, row: submitRow, onShow: { restored in
            if let restored, reseed(from: restored) { return }
            regimen = ""; notes = ""; startedOn = today(); cycleLength = "21"; cyclesPlanned = ""; chosenPrivacy = nil
        }, onAppearRestored: { _ = reseed(from: $0) })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            regimen = ""; notes = ""; startedOn = today(); cycleLength = "21"; cyclesPlanned = ""; chosenPrivacy = nil; isPresented?.wrappedValue = false
        }
        .presentationDetents([.medium, .large])
    }
}

/// A numeric text field (digits only).
private struct NumberField: View {
    let value: String
    let label: String
    let onChange: (String) -> Void

    var body: some View {
        Field(
            label,
            text: Binding(get: { value }, set: { onChange($0.filter(\.isNumber)) }),
            keyboard: .numberPad
        )
    }
}

// --- Person-page section (compact summary) -----------------------------------

/// Compact treatment-cycle summary on the person page — active regimens with their current
/// cycle/day and next infusion date, plus the most recent finished course so a completed
/// treatment doesn't vanish from the profile entirely. Read-only; the editor lives on the
/// Treatments screen. TWIN: web components/TreatmentsCard.tsx.
struct TreatmentsPersonSection: View {
    let repo: DossierMDRepository
    let fid: String
    let memberId: String

    @State private var cycles: LoadState<[TreatmentCycleOut]> = .loading

    var body: some View {
        let rows = cycles.value ?? []
        let active = rows.filter { $0.status == "active" }
        // Finished courses used to be invisible here: the section rendered nothing unless
        // something was active, so a person's treatment history vanished from their profile.
        let lastFinished = rows.first { TREATMENT_FINISHED_STATUSES.contains($0.status) }
        let now = today()

        Group {
            if !active.isEmpty || lastFinished != nil {
                SectionCard("Treatment cycles") {
                    ForEach(active) { c in
                        let st = cycleStatus(c.started_on, c.cycle_length_days, c.cycles_planned, now)
                        let next = nextInfusion(c.started_on, c.cycle_length_days, c.cycles_planned, now)
                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 8) {
                                Image(systemName: "syringe")
                                    .font(.system(size: 14))
                                    .foregroundStyle(Color.brandMutedFg)
                                    .accessibilityHidden(true)
                                Text(c.regimen)
                                    .font(.subheadline)
                                    .fontWeight(.semibold)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                if st.complete {
                                    MutedText("Course complete")
                                } else if st.notStarted {
                                    MutedText("Starts soon")
                                } else {
                                    Pill(text: st.label, tone: .TEAL)
                                }
                            }
                            if let next, !st.complete {
                                MutedText("Next treatment \(fmtDate(next.on))")
                            }
                        }
                        .padding(.vertical, 4)
                    }
                    if active.isEmpty, let lastFinished {
                        MutedText(
                            "Last treatment: \(lastFinished.regimen) · " +
                            (lastFinished.status == "completed" ? "completed" : "stopped")
                        )
                    }
                }
            }
        }
        .loadTask(id: "cycles|\(memberId)", into: $cycles) {
            try await repo.api.treatmentCycles(fid, memberId: memberId)
        }
    }
}

