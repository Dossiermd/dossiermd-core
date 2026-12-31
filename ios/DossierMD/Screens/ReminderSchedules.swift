import SwiftUI

/// Beside a reminder that was turned off, on the page it belongs to: turns that one on again, so
/// nobody has to set up a second. Nothing for one that is on.
/// TWIN: web components/TurnOnReminder.tsx ↔ Android ui/ReminderSchedules.kt.
struct TurnOnReminder: View {
    let event: EventOut
    let onTurnOn: (EventOut) -> Void

    var body: some View {
        if !event.remind { Button("Turn on") { onTurnOn(event) }.font(.subheadline) }
    }
}

/// Every reminder the unit has, each with a switch where it can be turned on or off here.
/// TWIN: web components/ReminderSchedules.tsx ↔ Android ui/ReminderSchedules.kt.
struct ReminderSchedules: View {
    let repo: DossierMDRepository
    let session: Session
    /// Read with the reminders that are off; nil while they are not known.
    let events: [EventOut]?
    let members: [MemberDto]
    let todayIso: String
    let unlocked: Bool
    let onOpen: (EventOut) -> Void
    let onNavigate: (String) -> Void
    /// A switch changed what the events say: read them again.
    let onChanged: () -> Void

    private struct Row: Identifiable {
        var id: String
        var title: String
        var subtitle: String
        /// Shown where there is no switch.
        var state: String
        var on: Bool
        var open: () -> Void
        /// Nil where the reminder can't be turned on or off here.
        var set: ((Bool) -> Void)?
    }

    @ObservedObject private var offlineState = OfflineState.shared
    @ObservedObject private var supplementsRefresh = SupplementsRefresh.shared
    @Environment(\.regimenDisplay) private var display
    @Environment(\.remindersBlocked) private var blocked
    @State private var doseRead = RetainedRead<[SupplementOut]>()
    @State private var treatmentRead = RetainedRead<[TreatmentCycleOut]>()
    @State private var retry = 0
    @State private var treatmentRefresh = 0
    /// What a switch was last set to, until its own list has been read again.
    @State private var chosen: [String: Bool] = [:]
    @State private var busy: Set<String> = []
    @State private var switchError: String?

    private var fid: String { session.activeFamilyId }
    private var owner: String {
        "\(session.me.id)|\(fid)|\(session.selfMemberId ?? "")|\(repo.tokens.displayGeneration())|\(unlocked)"
    }

    var body: some View {
        let doses = doseRead.visible(for: owner), treatments = treatmentRead.visible(for: owner)
        let sections: [(String, [Row])] = [
            ("Doses", (doses.result.value ?? []).filter(showsDose).map(doseRow)),
            ("Measurements", eventRows { $0.event_type == "measurement" }),
            ("Appointments & treatments",
             eventRows { !isReminderEvent($0) } + (treatments.result.value ?? []).map(treatmentRow)),
            ("Sleep & other reminders", eventRows { isReminderEvent($0) && $0.event_type != "measurement" }),
        ].filter { !$0.1.isEmpty }
        let dosesFailed = failed(doses), treatmentsFailed = failed(treatments)
        VStack(alignment: .leading, spacing: 12) {
            if let switchError { WriteErrorText(message: switchError) }
            ForEach(sections, id: \.0) { title, rows in
                SectionCard(title) { ForEach(rows) { rowView($0) } }
            }
            if session.canEdit && offlineState.offline && !sections.isEmpty {
                MutedText("Connect to turn reminders on or off.")
            }
            if dosesFailed { MutedText("Dose schedules couldn't be loaded.") }
            if treatmentsFailed { MutedText("Treatment reminders couldn't be loaded.") }
            if dosesFailed || treatmentsFailed {
                Button("Try again") { retry += 1 }.frame(minHeight: 44)
            }
            // Only when every list was read: a failed one may hold reminders.
            if sections.isEmpty && events != nil && !dosesFailed && !treatmentsFailed
                && doses.result.value != nil && treatments.result.value != nil {
                MutedText("No reminders set up.")
            }
        }
        .retainedLoadTask(identity: owner, id: "\(supplementsRefresh.version)|\(retry)", into: $doseRead) {
            [repo, fid, reads = session.flag("medications") || session.flag("supplements")] in
            try await reads ? repo.api.supplements(fid) : []
        }
        .retainedLoadTask(identity: owner, id: "\(treatmentRefresh)|\(retry)", into: $treatmentRead) {
            [repo, fid, reads = session.flag("treatments")] in
            try await reads ? repo.api.treatmentCycles(fid) : []
        }
        // Only a read that landed: a failed one still shows the rows from before the change.
        .onChange(of: doseRead.loading) { _, loading in if !loading, doseRead.failure == nil { settle("dose/") } }
        .onChange(of: treatmentRead.loading) { _, loading in if !loading, treatmentRead.failure == nil { settle("treatment/") } }
        .onChange(of: events) { _, _ in settle("event/") }
        .onChange(of: owner) { _, _ in chosen = [:]; busy = []; switchError = nil }
    }

    /// Offline, a saved copy is an answer and the offline banner says so.
    private func failed<T>(_ read: RetainedRead<T>) -> Bool {
        read.result.error != nil || (read.failure != nil && !offlineState.offline)
    }

    private func settle(_ kind: String) {
        chosen = chosen.filter { !$0.key.hasPrefix(kind) || busy.contains($0.key) }
    }

    private func rowView(_ row: Row) -> some View {
        RowItem(title: row.title, subtitle: row.subtitle, onClick: row.open, trailing: {
            if let set = row.set, session.canEdit {
                Toggle("Remind about \(row.title)", isOn: Binding(get: { chosen[row.id] ?? row.on }, set: set))
                    .labelsHidden()
                    .frame(minHeight: 44)
                    .disabled(offlineState.offline || busy.contains(row.id))
            } else {
                MutedText(row.state)
            }
        })
    }

    private func name(_ memberId: String) -> String? { members.first { $0.id == memberId }?.display_name }

    private func line(_ parts: String?...) -> String {
        parts.compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
    }

    private func showsDose(_ dose: SupplementOut) -> Bool {
        dose.active && aggregateRegimenVisible(dose, session.selfMemberId, unlocked, false)
            && session.flag(dose.kind == "supplement" ? "supplements" : "medications")
    }

    private func doseRow(_ dose: SupplementOut) -> Row {
        let asNeeded = (dose.schedule?.pattern ?? dose.frequency) == "as_needed"
        let on = !dose.course_complete && !asNeeded && (!dose.reminder_times.isEmpty || dose.reminder_event_id != nil)
        let id = "dose/\(dose.id)", fid = self.fid
        return Row(
            id: id, title: dose.name,
            subtitle: line(on && blocked ? REMINDER_BLOCKED : nil, name(dose.member_id),
                           dose.reminder_times.map { fmtTime($0) }.joined(separator: ", "),
                           dose.exclude_from_processing ? "Kept private" : nil),
            state: dose.course_complete ? "Inactive" : asNeeded ? "As needed" : on ? "On" : "Off",
            on: on,
            open: { onNavigate("\(dose.kind == "supplement" ? "supplements" : "medications")/\(dose.member_id)") },
            set: dose.course_complete || asNeeded ? nil : { next in
                let current = scheduleOf(dose, todayIso)
                let schedule = normalizeForSave(setRemind(current, next), current.tz ?? displayZone().identifier)
                if next, let problem = scheduleProblem(schedule) {
                    switchError = "\(dose.name): \(problem)"
                    return
                }
                switchTo(id, dose.name, next) { [repo] in
                    _ = try await repo.api.updateSupplement(fid, dose.id, SupplementUpdate(schedule: schedule))
                } saved: {
                    supplementsRefresh.bump()
                    onChanged()
                }
            })
    }

    /// Doses are listed from their own regimens.
    private func eventRows(_ kind: (EventOut) -> Bool) -> [Row] {
        (events ?? []).filter {
            $0.status == "scheduled" && $0.event_type != "supplement" && showsInReminders($0, todayIso) && kind($0)
        }.map { event in
            let id = "event/\(event.id)", fid = self.fid, title = display(event).title
            return Row(
                id: id, title: title,
                subtitle: line(event.remind && blocked ? REMINDER_BLOCKED : nil, name(event.member_id),
                               recurrenceSummary(event), eventTimeLabel(event), fmtDate(event.scheduled_for)),
                state: event.remind ? "On" : "Off",
                on: event.remind,
                open: { onOpen(event) },
                // A treatment's days follow the treatment's own row.
                set: event.supplement_id != nil || event.treatment_cycle_id != nil ? nil : { next in
                    switchTo(id, title, next) { [repo] in
                        try await repo.api.setEventReminder(fid, event.id, next)
                    } saved: { onChanged() }
                })
        }
    }

    private func treatmentRow(_ course: TreatmentCycleOut) -> Row {
        let on = course.reminders_event_id != nil
        let finished = TREATMENT_FINISHED_STATUSES.contains(course.status)
        // The server turns reminders on only for an active course with a treatment day still ahead.
        let canTurnOn = course.status == "active"
            && nextInfusion(course.started_on, course.cycle_length_days, course.cycles_planned, todayIso) != nil
        let state = finished ? "Finished" : on ? "On" : canTurnOn ? "Off"
            : course.status == "active" ? "No upcoming day" : TREATMENT_STATUS_LABEL[course.status] ?? "Off"
        let id = "treatment/\(course.id)", fid = self.fid
        return Row(
            id: id, title: course.regimen,
            subtitle: line(on && blocked ? REMINDER_BLOCKED : nil, name(course.member_id), "\(course.cycle_length_days)-day cycles"),
            state: state,
            on: on,
            open: { onNavigate("treatments") },
            set: finished || !(on || canTurnOn) ? nil : { next in
                switchTo(id, course.regimen, next) { [repo] in
                    if next { _ = try await repo.api.armTreatmentReminders(fid, course.id) }
                    else { try await repo.api.disarmTreatmentReminders(fid, course.id) }
                } saved: {
                    treatmentRefresh += 1
                    onChanged()
                }
            })
    }

    private func switchTo(_ id: String, _ title: String, _ on: Bool,
                          _ write: @escaping @Sendable () async throws -> Void, saved: @escaping () -> Void) {
        guard !busy.contains(id) else { return }
        busy.insert(id)
        chosen[id] = on
        switchError = nil
        let started = owner
        Task { @MainActor in
            let failure = await runFormWrite(key: id, failure: "Couldn't change this reminder. Try again.") { _ in
                try await write()
            }
            guard started == owner else { return }
            busy.remove(id)
            if let failure {
                chosen[id] = nil
                switchError = failure == UNCONFIRMED_WRITE_MESSAGE ? failure : "\(title): \(failure)"
            }
            // An unanswered change may have landed, so read it again too.
            if failure == nil || failure == UNCONFIRMED_WRITE_MESSAGE { saved() }
        }
    }
}
