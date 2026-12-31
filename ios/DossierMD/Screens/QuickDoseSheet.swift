import SwiftUI
import UIKit

// The quick-add "Log a dose" sheet: pick something the person already TRACKS (an active
// medication or supplement) and log one dose of it — never a free-text dose that bypasses the
// regimen.
// Twin: web `components/QuickDoseDialog.tsx`, android `ui/QuickDoseSheet.kt` — same rows, same
// strings and shared DoseLogState guard. Presented by MainShell's ＋ sheet and by Search's "Log a dose". "Add a new
// medication" / "Add a new supplement" hand back to the presenter, which opens that page's add
// dialog through PendingAdd (consumed by SupplementsScreen).

// --- rows (pure; twin: android QuickDoseSheet.kt `quickDoseRows`) ----------------------------

/// One pickable row: the tracked item and where it stands today.
struct QuickDoseRow: Hashable, Identifiable {
    let supplement: SupplementOut
    /// "{n} of {t} today" · "Not due today" · "As needed" · `QUICK_DOSE_COUNT_UNKNOWN`.
    let status: String

    var id: String { supplement.id }
}

/// What a due row says while today's count is unknown (the intakes read failed or hasn't
/// answered) — never "0 of N". Twin: android `QUICK_DOSE_COUNT_UNKNOWN`, the checklist's words.
let QUICK_DOSE_COUNT_UNKNOWN = "Might already be taken"

/// The sheet's rows: active items only (a stopped item or a finished course has nothing left to
/// log against), medications before supplements, each by name ignoring case.
///
/// `taken` is each item's doses on its own day, counted from a landed intakes read
/// (`dosesOnScheduleDay`) plus the queued ones (`quickDoseQueuedCounts`); an id it lacks has none.
/// nil while that count is unknown. NEVER the list's own `doses_today`: an offline list is the
/// vault's copy, which holds no queued dose, so a dose just saved offline read "0 of 1" and was
/// offered again. Twin: android `quickDoseRows`.
func quickDoseRows(_ items: [SupplementOut], _ todayIso: String, _ taken: [String: Int]?,
                   _ skipped: [String: Int] = [:]) -> [QuickDoseRow] {
    let active = items.filter { $0.active && !$0.course_complete }
    let meds = quickDoseByName(active.filter { $0.kind == "medication" })
    let supps = quickDoseByName(active.filter { $0.kind != "medication" })
    return (meds + supps).map { s in
        QuickDoseRow(supplement: s, status: quickDoseStatus(s, todayIso, taken.map { $0[s.id] ?? 0 }, skipped[s.id] ?? 0))
    }
}

private func quickDoseByName(_ items: [SupplementOut]) -> [SupplementOut] {
    // The index breaks ties so equal names keep their given order (Swift's sort isn't
    // documented stable; Kotlin's sortedBy is).
    items.enumerated()
        .sorted { a, b in
            let x = a.element.name.lowercased()
            let y = b.element.name.lowercased()
            return x != y ? x < y : a.offset < b.offset
        }
        .map(\.element)
}

/// "1 of 2 today" on a dose day ("0 of 1 today · 1 skipped" once one is skipped), "Not due today" on a day the schedule skips (on its own local
/// day — `isDueToday`), "As needed" for an item with no schedule, and
/// `QUICK_DOSE_COUNT_UNKNOWN` for a due item whose count (`taken`, nil) is unknown.
private func quickDoseStatus(_ s: SupplementOut, _ todayIso: String, _ taken: Int?, _ skipped: Int) -> String {
    let schedule = scheduleOf(s, todayIso)
    if schedule.pattern == "as_needed" { return "As needed" }
    if !isDueToday(s, todayIso) { return "Not due today" }
    guard let taken else { return QUICK_DOSE_COUNT_UNKNOWN }
    // The per-dose-day target, else the schedule's slot count (a snapshot without it).
    return "\(taken) of \(s.target_per_day ?? schedule.slots.count) today\(skippedSuffix(skipped))"
}

// --- the day a dose belongs to (twin: android RegimenPresentation.kt `scheduleDayOf`) -------

/// The calendar day a dose of `supp` at `at` belongs to — the one rule used both to FILE a dose
/// (`quickDoseDay`) and to COUNT one (`dosesOnScheduleDay`, the Supplements screen, the queue):
/// its schedule's OWN day — a zoned schedule's local date at that instant, the day its
/// reminders fire and the server files a one-tap dose on — else `localDay`, the account's day. A
/// dose filed on one day and counted on another read as still due when the two zones disagree
/// about the date, inviting a second one.
func scheduleDayOf(_ supp: SupplementOut, _ localDay: String, at: Date = Date()) -> String {
    if let tz = supp.schedule?.tz, !tz.isEmpty { return todayIn(tz, now: at) }
    return localDay
}

/// `supp`'s doses in `intakes`, taken or skipped, that are filed on `todayIso` — the ones filed on its schedule's own
/// day. Twin: android `dosesOnScheduleDay`.
func dosesOnScheduleDay(
    _ supp: SupplementOut, _ intakes: [SupplementIntakeOut], _ todayIso: String, now: Date = Date()
) -> [SupplementIntakeOut] {
    let day = scheduleDayOf(supp, todayIso, at: now)
    return intakes.filter { $0.supplement_id == supp.id && $0.taken_on == day }
}

/// The day a dose taken at `takenAtIso` is filed under (its `taken_on`): `scheduleDayOf` at that
/// instant, else `localDate` (the day picked). Twin: android `quickDoseDay`.
func quickDoseDay(_ s: SupplementOut, _ takenAtIso: String, _ localDate: String) -> String {
    guard let millis = isoMillis(takenAtIso) else { return localDate }
    return scheduleDayOf(s, localDate, at: Date(timeIntervalSince1970: Double(millis) / 1000))
}

/// The queued (offline) doses per item that count toward `todayIso`: filed — by an explicit
/// `taken_on`, else the schedule's day at the capture instant — on the item's own day. A read-only
/// projection; replay stays the queue's job. Twin: android `regimenQueuedCounts`.
func quickDoseQueuedCounts(
    _ writes: [OfflineQueue.PendingWrite],
    familyId: String,
    _ todayIso: String,
    _ regimens: [SupplementOut],
    now: Date = Date()
) -> [String: Int] {
    let byId = Dictionary(regimens.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
    var counts: [String: Int] = [:]
    for write in writes where write.familyId == familyId && write.kind == "supplement_intake" {
        let parts = write.pathSuffix.split(separator: "/")
        guard parts.count == 3, parts[0] == "supplements", parts[2] == "log",
              let body = try? JSONDecoder().decode(SupplementIntakeCreate.self, from: Data(write.bodyJson.utf8))
        else { continue }
        let id = String(parts[1])
        let regimen = byId[id]
        let atMillis = body.taken_at.flatMap { isoMillis($0) } ?? write.capturedAtEpochMs
        let at = Date(timeIntervalSince1970: Double(atMillis) / 1000)
        let localDay = isoDate(at, in: displayZone())
        let filed = body.taken_on ?? regimen.map { scheduleDayOf($0, localDay, at: at) } ?? localDay
        let counted = regimen.map { scheduleDayOf($0, todayIso, at: now) } ?? todayIso
        if filed == counted { counts[id, default: 0] += 1 }
    }
    return counts
}

/// Why a dose at `takenAtIso` can't be logged, or nil: the Date field stops at today but the Time
/// field doesn't, so 23:00 could be picked at 10:00. Twins: web QuickDoseDialog's submit guard,
/// android QuickDoseSheet.kt `quickDoseTimeProblem` — the same words.
func quickDoseTimeProblem(_ takenAtIso: String, now: Date = Date()) -> String? {
    guard let millis = isoMillis(takenAtIso) else { return nil }
    return Double(millis) > now.timeIntervalSince1970 * 1000 ? "A dose can't be logged in the future." : nil
}

// --- sheet -----------------------------------------------------------------------------------

struct QuickDoseSheet: View {
    let repo: DossierMDRepository
    let session: Session
    /// The person the sheet opens on — the header's active person, else the caller's own.
    let defaultMemberId: String?
    let onDismiss: () -> Void
    /// "Add a new medication" / "Add a new supplement": the kind ("medication" | "supplement")
    /// and the chosen person. The presenter closes this sheet and opens that page's add dialog.
    let onAddNew: (_ kind: String, _ memberId: String) -> Void

    @ObservedObject private var omitted = PrivateOmitted.shared
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var items: LoadState<[SupplementOut]> = .loading
    // Each row's count: this person's intakes (a window around today — every item's own day is
    // within two days of the account's, zones differing by up to 26 h) plus the queued doses.
    @State private var intakes: LoadState<[SupplementIntakeOut]> = .loading
    @StateObject private var captures = PendingCaptures()
    @ObservedObject private var doseLog = DoseLogState.shared
    @ObservedObject private var suppRefresh = SupplementsRefresh.shared
    @State private var projection = PendingProjection<SupplementIntakeOut>()
    @State private var retry = 0
    @State private var memberId: String?
    @State private var picked: SupplementOut? = nil
    @State private var dose = ""
    // What "Dose" was prefilled with — only an EDITED dose is recorded on the intake.
    @State private var prefilledDose = ""
    @State private var date = today()
    @State private var time = nowLocalClock()
    @State private var busy = false
    @State private var failure: String? = nil

    init(
        repo: DossierMDRepository,
        session: Session,
        defaultMemberId: String?,
        onDismiss: @escaping () -> Void,
        onAddNew: @escaping (_ kind: String, _ memberId: String) -> Void
    ) {
        self.repo = repo
        self.session = session
        self.defaultMemberId = defaultMemberId
        self.onDismiss = onDismiss
        self.onAddNew = onAddNew
        self._memberId = State(initialValue: defaultMemberId)
    }

    var body: some View {
        let fid = session.activeFamilyId
        let memberList = (members.value ?? []).filter { $0.linked_unit_name == nil }
        // The chosen person — kept while the roster loads, else the login's own, else the first
        // person once it shows the choice isn't in this family.
        let subject: String? = {
            if let memberId, members.value == nil || memberList.contains(where: { $0.id == memberId }) {
                return memberId
            }
            return quickAddPerson(memberList, activeId: memberId, selfId: session.defaultPersonId)?.id
        }()
        let personName = memberList.first { $0.id == subject }?.display_name ?? ""
        let todayIso = today()
        let captureRead = captures.current(repo)
        let itemList = items.value ?? []
        // Counted as the checklist counts: landed intakes on each item's own day + the queue. nil
        // (unknown) until the intakes read answers — never the list's doses_today.
        let captureWrites = captureRead.writes + doseLog.provisional
        let unconfirmed = projectIntakes([], captureWrites.filter { $0.confirmedId == nil }, itemList, fid, todayIso)
        let baseline = projection.baseline(intakes.value, !captureRead.ready || !unconfirmed.isEmpty, failed: intakes.error != nil)
        let writes = projection.update(captureWrites, Set((baseline ?? []).map(\.id)))
        let projected = projectIntakes(baseline ?? [], writes, itemList, fid, todayIso)
        let taken: [String: Int]? = baseline.map { _ in
            return Dictionary(
                itemList.map { s in (s.id, dosesOnScheduleDay(s, projected, todayIso).filter(\.isTaken).count) },
                uniquingKeysWith: { first, _ in first }
            )
        }
        let skipped: [String: Int] = Dictionary(
            itemList.map { s in (s.id, dosesOnScheduleDay(s, projected, todayIso).filter { !$0.isTaken }.count) },
            uniquingKeysWith: { first, _ in first }
        )
        let rows = quickDoseRows(itemList, todayIso, taken, skipped)

        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText("Record a dose of something you already track.")
                        if memberList.count > 1, let subject {
                            MenuPicker(
                                label: "Person",
                                options: personOptions(memberList),
                                selected: subject
                            ) { id in
                                if id != subject {
                                    memberId = id
                                    pick(nil)
                                }
                            }
                        }
                        DeceasedNotice(person: memberList.first { $0.id == subject })

                        // With no person yet (no default and the roster still loading, or it
                        // failed) there is no list to show — not an empty one.
                        PrivateOmittedLine(resources: ["supplements"], memberId: subject)
                        if items.isLoading || (subject == nil && members.isLoading) {
                            ProgressView()
                                .controlSize(.small)
                        } else if items.error != nil || subject == nil {
                            // A failed read is not "nothing tracked": say so, offer the retry.
                            // Twin: android QuickDoseSheet's SectionReadError, word for word.
                            PollReadError(
                                message: personName.isEmpty
                                    ? "The medications and supplements couldn't be loaded, so none are listed here."
                                    : "\(personName)'s medications and supplements couldn't be loaded, so none are listed here.",
                                checking: items.isLoading
                            ) { retry += 1 }
                        } else if rows.isEmpty, omitted.has(["supplements"], subject) {
                            // Private ones may be tracked, so an empty list doesn't say that nothing is.
                            EmptyView()
                        } else if rows.isEmpty {
                            EmptyState(
                                icon: "pills",
                                title: personName.isEmpty
                                    ? "Nothing tracked yet"
                                    : "Nothing tracked for \(personName) yet"
                            )
                        } else {
                            rowList(rows)
                        }

                        if picked != nil {
                            Field("Dose", text: $dose)
                            DateField("Date", value: date, max: todayIso) { date = $0; failure = nil }
                            TimeField("Time", value: time) { time = $0; failure = nil }
                        }
                        RefusedIntakeReceipts(repo: repo, writes: captureRead.writes, regimens: itemList, familyId: fid, memberId: subject)
                        if let failure {
                            Text(failure)
                                .font(.footnote)
                                .foregroundStyle(Color.brandDestructive)
                        }

                        if let subject {
                            addLinks(subject)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Log a dose")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                // The title as the sheet's own heading (local fallback).
                ToolbarItem(placement: .principal) {
                    Text("Log a dose")
                        .font(.headline)
                        .presentationHeading()
                        .accessibilityIdentifier("presentation-heading")
                }
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Log dose") { log(fid: fid, personName: personName) }
                        .fontWeight(.semibold)
                        // A cleared Date or Time would log at midnight — web and android
                        // disable the button the same way.
                        .disabled(picked == nil || busy || (picked.map { doseLog.blockedIds.contains($0.id) } ?? false) || date.isEmpty || time.isEmpty)
                }
            }
        }
        .safeAreaInset(edge: .bottom) { DoseUndoBar(state: doseLog, memberId: subject).padding(.horizontal) }
        .presentationDetents([.medium, .large])
        // A refusal or a failed save appears below the fields — say it, as web's toast does.
        .onChange(of: failure) { _, message in
            if let message { announce(message) }
        }
        .loadTask(id: fid, into: $members) { [repo] in
            try await repo.api.members(fid)
        }
        // Changing the person refetches that person's list (both kinds, active only).
        .loadTask(id: "\(fid)|\(subject ?? "")|\(retry)", into: $items) { [repo] in
            guard let subject else { return [] }
            return try await repo.api.supplements(fid, memberId: subject)
        }
        // …and the intakes each row counts from (see `taken` above).
        .loadTask(id: "intakes|\(fid)|\(subject ?? "")|\(retry)|\(suppRefresh.version)", into: $intakes) { [repo] in
            guard let subject else { return [] }
            let day = today()
            return try await doseLog.readIntakes(memberId: subject) {
                try await repo.api.supplementIntakes(
                    fid, memberId: subject, start: addDays(day, -2), end: addDays(day, 2)
                )
            }
        }
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)")
        .onAppear { doseLog.configure(session.me.id, fid) }
        .onChange(of: captures.confirmations) { _, _ in retry += 1 }
        .onChange(of: "\(session.me.id)|\(fid)|\(subject ?? "")|\(todayIso)") { _, _ in projection = PendingProjection<SupplementIntakeOut>() }
        .onReceive(captures.$writes) { writes in doseLog.handoff(writes, Set((intakes.value ?? []).map(\.id))) }
        .onChange(of: Set((intakes.value ?? []).map(\.id))) { _, ids in doseLog.handoff(captureRead.writes, ids) }
    }

    /// Medications, then supplements — one selectable card per tracked item (the web
    /// radiogroup "Medications and supplements").
    @ViewBuilder
    private func rowList(_ rows: [QuickDoseRow]) -> some View {
        let meds = rows.filter { $0.supplement.kind == "medication" }
        let supps = rows.filter { $0.supplement.kind != "medication" }
        VStack(alignment: .leading, spacing: 8) {
            if !meds.isEmpty {
                SectionLabel("Medications")
                ForEach(meds) { row in rowButton(row) }
            }
            if !supps.isEmpty {
                SectionLabel("Supplements")
                ForEach(supps) { row in rowButton(row) }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Medications and supplements")
    }

    private func rowButton(_ row: QuickDoseRow) -> some View {
        let s = row.supplement
        let selected = picked?.id == s.id
        let title = [s.name, doseLine(s)].compactMap { $0 }.joined(separator: " · ")
        let summary = scheduleSummary(s)
        // An as-needed item's summary IS its status — say it once.
        let detail = summary == row.status ? summary : "\(summary) · \(row.status)"
        return Button {
            pick(s)
        } label: {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(title)
                        .font(.subheadline)
                        .fontWeight(.medium)
                        .foregroundStyle(Color.brandForeground)
                    if s.exclude_from_processing { Text("Kept private").font(.caption) }
                    Text(detail)
                        .font(.footnote)
                        .foregroundStyle(Color.brandMutedFg)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(selected ? Color.brandPrimary : Color.brandMutedFg)
                    .accessibilityHidden(true)
            }
            .padding(12)
            .background(RoundedRectangle(cornerRadius: 12).fill(selected ? Color.brandAccent : Color.brandCard))
            .overlay(
                RoundedRectangle(cornerRadius: 12)
                    .stroke(selected ? Color.brandPrimary : Color.brandBorder, lineWidth: 1)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
    }

    /// "Add a new medication" · "Add a new supplement" — into the full add flow on the page it
    /// belongs to (only for the pages this deployment shows).
    @ViewBuilder
    private func addLinks(_ subject: String) -> some View {
        // Each link hands the shell's Add launch to that page's add form (MainShell onAddNew);
        // the 44 pt hit frame is inside the label.
        HStack(spacing: 16) {
            if session.flag("medications") {
                Button { onAddNew("medication", subject) } label: {
                    Text("Add a new medication")
                        .frame(minHeight: ACCESSIBLE_TARGET_PT)
                        .contentShape(Rectangle())
                }
            }
            if session.flag("supplements") {
                Button { onAddNew("supplement", subject) } label: {
                    Text("Add a new supplement")
                        .frame(minHeight: ACCESSIBLE_TARGET_PT)
                        .contentShape(Rectangle())
                }
            }
        }
        .font(.subheadline)
        .padding(.top, 4)
    }

    /// Select a row (nil clears it) and prefill its dose as "{dose} {unit}".
    private func pick(_ s: SupplementOut?) {
        picked = s
        prefilledDose = s.flatMap { doseLine($0) } ?? ""
        dose = prefilledDose
        failure = nil
    }

    private func log(fid: String, personName: String) {
        guard let s = picked else { return }
        let typed = dose.trimmingCharacters(in: .whitespacesAndNewlines)
        let edited: String? = typed == prefilledDose || typed.isEmpty ? nil : typed
        let takenAt = isoAtLocal(date, time)
        if let problem = quickDoseTimeProblem(takenAt) {
            failure = problem
            return
        }
        // Filed on the item's own schedule day — the day the checklist counts it on.
        let intake = SupplementIntakeCreate(taken_on: quickDoseDay(s, takenAt, date), taken_at: takenAt, dose: edited)
        guard !doseLog.blockedIds.contains(s.id) else {
            failure = "\(s.name) was just logged. Check today's doses before logging it again."
            return
        }
        failure = nil
        // The checklist's own dose sender: this form's body is frozen once into ONE keyed attempt
        // (the Undo echo's key is the queue key), and a lost answer stays held with Retry in the
        // DoseUndoBar below. TWIN: Android QuickDoseSheet → DoseLogState.defer(body =).
        doseLog.deferDose(repo, session.me.id, fid, s, takenAt, body: intake)
        picked = nil

    }
}
