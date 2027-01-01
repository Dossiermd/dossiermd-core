import SwiftUI

// The due-dose sheet: logs a dose that is due, from a "due" row on Home or a tapped dose reminder.
// Opening it logs nothing. TWIN: Android ui/DueDoseSheet.kt, web components/SupplementReminderDialog.tsx.

/// One dose to log, and the reminder it answers (none before it has gone out).
struct DueDose: Equatable, Identifiable {
    let item: SupplementOut
    let note: NotificationOut?
    var id: String { note?.id ?? item.id }

    /// What logging it at `now` records: the reminder it answers, and the reminder's own day once that
    /// day is over, when the time it was taken isn't known unless `time` says.
    func intake(now: Date, time: String? = nil, dose: String? = nil) -> SupplementIntakeCreate {
        let lateDay = lateDoseDay(item, dueOn: note?.due_on, now: now)
        let typed = dose?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let at = time.map { takenAt($0, lateDay: lateDay, now: now) }
            ?? (lateDay == nil ? ISO8601DateFormatter().string(from: now) : nil)
        return SupplementIntakeCreate(
            taken_on: lateDay, taken_at: at,
            dose: typed.isEmpty || typed == doseLine(item) ? nil : typed,
            reminder_time: note?.scheduled_time, reminder_on: note?.due_on)
    }
}

/// A dose reminder. A supply alert also carries a `supplement_id`, but no `event_type`.
func isDoseReminder(_ n: NotificationOut) -> Bool {
    n.kind == "reminder" && n.event_type == "supplement" && !(n.supplement_id ?? "").isEmpty
}

private func dueBefore(_ a: DueDose, _ b: DueDose) -> Bool {
    let x = (a.note?.due_on ?? "", a.note?.scheduled_time ?? "", a.item.name.lowercased(), a.id)
    let y = (b.note?.due_on ?? "", b.note?.scheduled_time ?? "", b.item.name.lowercased(), b.id)
    return x < y
}

/// The doses `memberId`'s reminders in `notes` ask for, earliest first. TWIN: Android `dueDoses`.
func dueDoses(_ memberId: String, _ items: [SupplementOut], _ notes: [NotificationOut]) -> [DueDose] {
    let byId = Dictionary(items.filter { $0.member_id == memberId }.map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
    return notes.filter { isDoseReminder($0) && $0.member_id == memberId }
        .compactMap { note in note.supplement_id.flatMap { byId[$0] }.map { DueDose(item: $0, note: note) } }
        .sorted(by: dueBefore)
}

/// The reminder a dose of `item` taken now answers: today's earliest open one.
/// TWIN: web lib/dueDose.ts `openReminder`, Android ui/DueDoseSheet.kt.
func openReminder(_ item: SupplementOut, _ doses: [DueDose], now: Date) -> NotificationOut? {
    doses.first { $0.item.id == item.id && lateDoseDay(item, dueOn: $0.note?.due_on, now: now) == nil }?.note
}

/// "Due 08:00", with its day once that is not today's.
func dueAtText(_ note: NotificationOut?, today: String) -> String? {
    guard let note else { return nil }
    let words = [note.due_on.flatMap { $0 == today ? nil : fmtDate($0) },
                 note.scheduled_time.flatMap { $0.isEmpty ? nil : fmtTime($0) }].compactMap { $0 }
    return words.isEmpty ? nil : (["Due"] + words).joined(separator: " ")
}

/// Only the server can say which reminders are open: a saved copy may ask for a dose already taken. A
/// reminder that a dose logged here and not sent yet answers is held back.
private func readDueDoses(_ repo: DossierMDRepository, _ familyId: String, _ memberId: String) async throws -> [DueDose] {
    let notes = try await repo.rawApi.notifications(familyId).filter { isDoseReminder($0) && $0.member_id == memberId }
    if notes.isEmpty { return [] }
    let items = try await repo.rawApi.supplements(familyId, memberId: memberId)
    let queued = await Reminders.loggedHere(repo, familyId: familyId)
    let now = Date()
    return dueDoses(memberId, items, notes).filter { due in
        guard let id = due.note.flatMap({ doseNoticeId($0) }), let day = due.note?.due_on, let time = due.note?.scheduled_time
        else { return true }
        let zone = due.item.schedule?.tz ?? displayZone().identifier
        let isToday = day == todayIn(zone, now: now)
        let cover = max(1, doseCover(due.item, day: day, time: time, logged: isToday ? due.item.answeredToday : 0,
                                     answered: isToday ? due.item.answered_times ?? [] : []))
        return !doseCovered(id, ScheduledDose(atMs: 0, neutral: false, cover: cover, zone: zone), by: queued, familyId: familyId)
    }
}

private struct DueDoseRead {
    /// `DoseLogState.settledWrites` when it began: a dose settled later may still be in it.
    let settled: Int
    let doses: [DueDose]
}

struct DueDoseSheet: View {
    let repo: DossierMDRepository
    let session: Session
    let target: DueDoseTarget
    /// The name of someone other than the signed-in person, once the family has been read.
    let memberName: String?
    let onOpenItem: (SupplementOut) -> Void
    let onDismiss: () -> Void

    @ObservedObject private var doseLog = DoseLogState.shared
    @ObservedObject private var suppRefresh = SupplementsRefresh.shared
    @State private var read: LoadState<DueDoseRead> = .loading
    /// The last list that landed: a dose still due must not leave the sheet, nor a form being filled in
    /// close, because a later read is under way or failed.
    @State private var kept: DueDoseRead?
    @State private var retry = 0
    @State private var logged: [String: DueDose] = [:]
    @State private var skipped: Set<String> = []
    @State private var picked: DueDose?

    init(repo: DossierMDRepository, session: Session, target: DueDoseTarget, memberName: String?,
         onOpenItem: @escaping (SupplementOut) -> Void, onDismiss: @escaping () -> Void) {
        self.repo = repo
        self.session = session
        self.target = target
        self.memberName = memberName
        self.onOpenItem = onOpenItem
        self.onDismiss = onDismiss
    }

    private var landed: DueDoseRead? { read.value ?? kept }
    private var listed: [DueDose] { landed?.doses ?? [] }
    private var doses: [DueDose] { (Array(logged.values) + listed.filter { logged[$0.id] == nil }).sorted(by: dueBefore) }
    /// A logged dose leaves the reminders; its row stays, so what was just done can be seen. Undone or
    /// refused, it is free again and still listed by a read that began after the last settle.
    private func answered(_ due: DueDose) -> Bool {
        guard logged[due.id] != nil else { return false }
        return doseLog.blockedIds.contains(due.item.id) || landed?.settled != doseLog.settledWrites
            || !listed.contains { $0.id == due.id }
    }
    private var single: DueDose? {
        if let picked { return picked }
        guard logged.isEmpty else { return nil }
        if let item = target.item { return DueDose(item: item, note: openReminder(item, listed, now: Date())) }
        return doses.count == 1 ? doses.first : nil
    }

    /// Arms `all` in one undo window. False when a dose of one of them still waits to be saved.
    private func log(_ all: [DueDose], _ now: Date, body: (DueDose) -> SupplementIntakeCreate) -> Bool {
        guard !all.isEmpty, !all.contains(where: { doseLog.blockedIds.contains($0.item.id) }) else { return false }
        let captured = ISO8601DateFormatter().string(from: now)
        for (index, due) in all.enumerated() {
            let intake = body(due)
            doseLog.deferDose(repo, session.me.id, target.familyId, due.item, captured, body: intake, joining: index > 0)
            if intake.status == "skipped" { skipped.insert(due.id) } else { skipped.remove(due.id) }
            logged[due.id] = due
        }
        picked = nil
        return true
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 10) {
                        if target.memberId != session.selfMemberId {
                            Text("For \(memberName ?? listed.first?.note?.member_name ?? "someone else")").font(.subheadline.weight(.semibold))
                        }
                        if let single {
                            OneDueDose(repo: repo, familyId: target.familyId, due: single,
                                blocked: doseLog.blockedIds.contains(single.item.id),
                                onLog: { body, now in
                                    guard log([single], now, body: { _ in body }) else { return false }
                                    // Home shows the same Undo.
                                    if target.item != nil { onDismiss() }
                                    return true
                                },
                                onOpenItem: { onOpenItem(single.item) },
                                onSnoozed: {
                                    if picked != nil { picked = nil } else {
                                        OfflineState.shared.toast = "You'll be reminded about \(single.item.name) in an hour."
                                        onDismiss()
                                    }
                                })
                                .id(single.item.id)
                        } else {
                            list
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .principal) {
                    Text(title).font(.headline).presentationHeading().accessibilityIdentifier("due-dose-title")
                }
                ToolbarItem(placement: .cancellationAction) {
                    if picked != nil { Button("Back") { picked = nil } }
                    else { Button(logged.isEmpty ? "Cancel" : "Done", action: onDismiss) }
                }
            }
        }
        .safeAreaInset(edge: .bottom) { DoseUndoBar(state: doseLog, memberId: target.memberId).padding(.horizontal) }
        .presentationDetents([.medium, .large])
        .onAppear { doseLog.configure(session.me.id, target.familyId) }
        .loadTask(id: "\(target.id.uuidString)|\(retry)|\(suppRefresh.version)", into: $read) { [repo, target] in
            let settled = DoseLogState.shared.settledWrites
            // A dose still waiting to be saved keeps its guard; a read that began after it lets the next one go.
            let next = try await DoseLogState.shared.readIntakes(memberId: target.memberId) {
                DueDoseRead(settled: settled, doses: try await readDueDoses(repo, target.familyId, target.memberId))
            }
            try Task.checkCancellation()
            kept = next
            return next
        }
    }

    private var title: String {
        if let single { return single.item.name }
        if doses.isEmpty { return read.isLoading || read.error != nil ? "Doses due" : "Nothing left to log" }
        switch doses.filter({ !answered($0) }).count {
        case 0: return skipped.isEmpty ? "All marked taken" : "Nothing left to log"
        case 1: return "1 dose due"
        case let left: return "\(left) doses due"
        }
    }

    @ViewBuilder private var list: some View {
        if doses.isEmpty, read.isLoading {
            ProgressView().controlSize(.small)
        } else if doses.isEmpty, read.error != nil {
            SectionReadError(message: "Couldn't check which doses are due.", onRetry: { retry += 1 })
        } else if doses.isEmpty {
            MutedText("This dose is already logged, or its reminder has ended.")
        } else {
            if read.error != nil {
                SectionReadError(message: "Couldn't check which doses are due.", onRetry: { retry += 1 })
            }
            ForEach(doses) { due in
                // Another person's private item keeps its neutral name until its own row is opened.
                let name = aggregateRegimenVisible(due.item, session.selfMemberId, true, false)
                    ? due.item.name : regimenVocabulary(due.item.kind).reminder
                let done = answered(due)
                RowItem(
                    title: name,
                    subtitle: [doseLine(due.item), dueAtText(due.note, today: today())].compactMap { $0 }.joined(separator: " · "),
                    onClick: done ? nil : ({ picked = due } as () -> Void),
                    trailing: {
                        if done { MutedText(skipped.contains(due.id) ? "Skipped" : "Marked taken") }
                        else {
                            Button("Taken") { let now = Date(); _ = log([due], now) { $0.intake(now: now) } }
                                .buttonStyle(.bordered)
                                .disabled(doseLog.blockedIds.contains(due.item.id))
                                .accessibilityLabel("Taken · \(name)")
                        }
                    }
                )
            }
            let ready = doses.filter { !answered($0) && !doseLog.blockedIds.contains($0.item.id) }
            if ready.count > 1 {
                Button { let now = Date(); _ = log(ready, now) { $0.intake(now: now) } } label: {
                    Text("Mark all \(ready.count) taken").frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
                .controlSize(.large)
            }
        }
    }
}

/// One due dose and what can be done about it.
private struct OneDueDose: View {
    let repo: DossierMDRepository
    let familyId: String
    let due: DueDose
    let blocked: Bool
    let onLog: (SupplementIntakeCreate, Date) -> Bool
    let onOpenItem: () -> Void
    let onSnoozed: () -> Void

    @StateObject private var actions = ActionWrites()
    @State private var adjusting = false
    @State private var dose: String
    @State private var time = nowLocalClock()
    @State private var problem: String?

    init(repo: DossierMDRepository, familyId: String, due: DueDose, blocked: Bool,
         onLog: @escaping (SupplementIntakeCreate, Date) -> Bool, onOpenItem: @escaping () -> Void,
         onSnoozed: @escaping () -> Void) {
        self.repo = repo
        self.familyId = familyId
        self.due = due
        self.blocked = blocked
        self.onLog = onLog
        self.onOpenItem = onOpenItem
        self.onSnoozed = onSnoozed
        self._dose = State(initialValue: doseLine(due.item) ?? "")
    }

    private func submit(_ body: SupplementIntakeCreate, _ now: Date) {
        if let at = body.taken_at, let future = quickDoseTimeProblem(at, now: now) { problem = future }
        else if onLog(body, now) { problem = nil }
        else { problem = "\(due.item.name) was just logged. Check today's doses before logging it again." }
        if let problem { announce(problem) }
    }

    var body: some View {
        let item = due.item
        // One line from the start: the reminder's time landing must not move the buttons under a finger.
        let dueLine = dueAtText(due.note, today: today())
            ?? (item.target_per_day != nil && isDueToday(item, today()) ? "Due today" : nil)
        VStack(alignment: .leading, spacing: 10) {
            if item.exclude_from_processing { Text("Kept private").font(.caption) }
            if let dueLine { MutedText(dueLine) }
            let summary = supplementSummary(item)
            if !summary.isEmpty { MutedText(summary) }
            if let notes = item.notes, !notes.isEmpty { MutedText(notes) }
            if adjusting {
                Field("Dose taken", text: $dose)
                TimeField("Time taken", value: time) { time = $0; problem = nil }
                wide("Log dose") { let now = Date(); submit(due.intake(now: now, time: time, dose: dose), now) }
                    .buttonStyle(.brandProminent)
                    .disabled(blocked || time.isEmpty)
                Button("Cancel changes") { adjusting = false; problem = nil }.frame(minHeight: 44)
            } else {
                if blocked { MutedText("Just logged") }
                wide("Taken now") { let now = Date(); submit(due.intake(now: now), now) }
                    .buttonStyle(.brandProminent)
                    .disabled(blocked)
                wide("Taken earlier, or a different dose") { adjusting = true }
                    .buttonStyle(.bordered)
                    .disabled(blocked)
                if let note = due.note {
                    let busy = actions.busy(note.id)
                    wide(busy ? "Saving…" : "Remind me in an hour") {
                        actions.run(note.id, "Could not set the reminder. Try again.") { [repo, familyId] in
                            try await repo.api.snoozeNotification(familyId, note.id, minutes: 60)
                        } onLanded: {
                            _ = Reminders.snoozed(repo, note)
                            onSnoozed()
                        } onDone: { SupplementsRefresh.shared.bump() }
                    }
                    .buttonStyle(.bordered)
                    .disabled(blocked || busy)
                }
                wide("Skip this dose") {
                    let now = Date()
                    var body = due.intake(now: now)
                    body.status = "skipped"
                    submit(body, now)
                }
                .buttonStyle(.bordered)
                .disabled(blocked || due.note.map { actions.busy($0.id) } == true)
                Button("Open \(item.name)", action: onOpenItem).frame(minHeight: 44)
            }
            if let problem { WriteErrorText(message: problem) }
            ActionWriteErrors(writes: actions)
        }
    }

    private func wide(_ label: String, _ action: @escaping () -> Void) -> some View {
        Button(action: action) { Text(label).frame(maxWidth: .infinity) }.controlSize(.large)
    }
}

/// Opens the sheet over any page for `PendingDose`, once the app is unlocked. Someone who can't log
/// gets the person's page instead.
private struct DueDoseHost: ViewModifier {
    @ObservedObject var vm: MainViewModel
    let session: Session
    let members: [MemberDto]
    let navigate: (String) -> Void
    @ObservedObject private var pending = PendingDose.shared
    @State private var target: DueDoseTarget?
    /// Where "Open …" leads, once the sheet has gone.
    @State private var opened: String?

    init(vm: MainViewModel, session: Session, members: [MemberDto], navigate: @escaping (String) -> Void) {
        self.vm = vm
        self.session = session
        self.members = members
        self.navigate = navigate
    }

    func body(content: Content) -> some View {
        content
            .onChange(of: vm.locked ? nil : pending.target, initial: true) { _, next in
                guard let next else { return }
                pending.target = nil
                guard next.familyId == session.activeFamilyId else { return }
                if canEdit(session) { target = next } else { navigate("person/\(next.memberId)") }
            }
            .sheet(item: $target, onDismiss: { if let route = opened { opened = nil; navigate(route) } }) { shown in
                DueDoseSheet(repo: vm.repo, session: session, target: shown,
                    memberName: shown.memberId == session.selfMemberId ? nil : members.first { $0.id == shown.memberId }?.display_name,
                    onOpenItem: { opened = regimenSearchRoute($0.kind, $0.member_id, $0.id); target = nil },
                    onDismiss: { target = nil })
            }
    }
}

extension View {
    func dueDoseSheet(_ vm: MainViewModel, _ session: Session, _ members: [MemberDto], navigate: @escaping (String) -> Void) -> some View {
        modifier(DueDoseHost(vm: vm, session: session, members: members, navigate: navigate))
    }
}

/// The day a dose is filed on when its reminder's day has already ended on the schedule's own clock;
/// nil while that day lasts, when the server files it by the time taken.
/// TWIN: web lib/dueDose.ts, Android ui/NotificationsScreen.kt `lateDoseDay`.
func lateDoseDay(_ item: SupplementOut?, dueOn: String?, now: Date) -> String? {
    guard let zone = item?.schedule?.tz, !zone.isEmpty, let dueOn, dueOn < todayIn(zone, now: now) else { return nil }
    return dueOn
}

/// The instant a typed "HH:MM" names in the ACCOUNT's zone, as Android stores it: today, or `lateDay`
/// when today's is over an hour away (a time minutes ahead is just now).
func takenAt(_ time: String, lateDay: String?, now: Date) -> String {
    let today = isoDate(now, in: displayZone())
    let at = isoAtLocal(today, time)
    guard let lateDay, let instant = ISO8601DateFormatter().date(from: at), instant > now.addingTimeInterval(3600) else { return at }
    return isoAtLocal(lateDay, time)
}
