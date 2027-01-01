import SwiftUI

// Port of android ui/MeScreen.kt — the personal at-a-glance health snapshot.

// Mirrors web FREQUENCY_LABELS (web/src/lib/supplements.ts) for the compact "taking" lists.
private let FREQUENCY_LABELS: [String: String] = [
    "daily": "Daily",
    "twice_daily": "Twice daily",
    "thrice_daily": "Three times daily",
    "weekly": "Weekly",
    "as_needed": "As needed",
]

private func doseText(_ dose: Double?, _ unit: String?) -> String? {
    guard let dose else { return nil }
    let d = dose.truncatingRemainder(dividingBy: 1) == 0 ? String(Int(dose)) : String(dose)
    if let unit, !unit.trimmingCharacters(in: .whitespaces).isEmpty {
        return "\(d) \(unit)"
    }
    return d
}

private func ageYears(_ birthDate: String?) -> Int? {
    guard let birthDate, !birthDate.isEmpty else { return nil }
    let parts = birthDate.split(separator: "-").compactMap { Int($0) }
    guard parts.count == 3 else { return nil }
    let now = LocalDate.now()
    var a = now.year - parts[0]
    if now.month < parts[1] || (now.month == parts[1] && now.day < parts[2]) { a -= 1 }
    return a
}

private func greeting() -> String {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = displayZone()
    let h = calendar.component(.hour, from: Date())
    if h < 12 { return "Good morning" }
    return h < 18 ? "Good afternoon" : "Good evening"
}

private func capitalizedFirst(_ s: String) -> String {
    guard let first = s.first else { return s }
    return String(first).uppercased() + String(s.dropFirst())
}

/**
 * Personal at-a-glance health snapshot for the logged-in user's own "self" member — the home
 * landing. Mirrors web `MePage`. Distinct from the family `DashboardScreen` (reachable via the
 * Dashboard nav entry + the "Family dashboard" Explore button). Reuses MemberAvatar, StatCard,
 * MeasurementSparklines and the shared cards rather than rebuilding.
 */
struct MeScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    var onOpenSecurity: () -> Void = {}
    var onOpenProtection: () -> Void = {}
    let onOpenPerson: (String) -> Void
    let onOpenMedications: (String) -> Void
    let onOpenSupplements: (String) -> Void
    let onOpenAllergies: (String) -> Void
    let onOpenCalendar: (String) -> Void
    let onOpenMeasurements: (String) -> Void
    let onOpenHistory: (String) -> Void
    let onOpenDocuments: (String) -> Void
    let onOpenImmunizations: (String) -> Void
    let onOpenDashboard: () -> Void
    /// Opens one regimen item (the doses cards' "Running low" rows).
    var onOpenRegimen: (SupplementOut) -> Void = { _ in }
    var onFirstStep: (String) -> Void = { _ in }

    var body: some View {
        RegimenDisplayOwner(repo: vm.repo, session: session, unlocked: !vm.locked) { _ in
            MeScreenContent(vm: vm, session: session, onOpenSecurity: onOpenSecurity, onOpenProtection: onOpenProtection, onOpenPerson: onOpenPerson, onOpenMedications: onOpenMedications, onOpenSupplements: onOpenSupplements, onOpenAllergies: onOpenAllergies, onOpenCalendar: onOpenCalendar, onOpenMeasurements: onOpenMeasurements, onOpenHistory: onOpenHistory, onOpenDocuments: onOpenDocuments, onOpenImmunizations: onOpenImmunizations, onOpenDashboard: onOpenDashboard, onOpenRegimen: onOpenRegimen, onFirstStep: onFirstStep)
        }
    }
}

private struct MeScreenContent: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    var onOpenSecurity: () -> Void = {}
    var onOpenProtection: () -> Void = {}
    let onOpenPerson: (String) -> Void
    let onOpenMedications: (String) -> Void
    let onOpenSupplements: (String) -> Void
    let onOpenAllergies: (String) -> Void
    let onOpenCalendar: (String) -> Void
    let onOpenMeasurements: (String) -> Void
    let onOpenHistory: (String) -> Void
    let onOpenDocuments: (String) -> Void
    let onOpenImmunizations: (String) -> Void
    let onOpenDashboard: () -> Void
    var onOpenRegimen: (SupplementOut) -> Void = { _ in }
    var onFirstStep: (String) -> Void = { _ in }

    // SupplementsRefresh: a dose logged from the quick-add sheet (or a realtime change) updates
    // "n/target today" here too — android MeScreen reloads the same way, web invalidates
    // ["supplements"].
    @ObservedObject private var offline = OfflineState.shared
    @ObservedObject private var suppRefresh = SupplementsRefresh.shared
    @ObservedObject private var doseLog = DoseLogState.shared
    @ObservedObject private var privateOmitted = PrivateOmitted.shared
    @StateObject private var captures = PendingCaptures()
    @State private var doseProjection = PendingProjection<SupplementIntakeOut>()
    @State private var todayIntakes: LoadState<[SupplementIntakeOut]> = .loading
    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var meds: LoadState<[SupplementOut]> = .loading
    @State private var supps: LoadState<[SupplementOut]> = .loading
    @State private var records: LoadState<RecordsRead> = .loading
    @State private var hubRecords: LoadState<[HubSummaryOut]> = .loading
    @ObservedObject private var hubFavorites = HubShortcutFavorites.shared
    @ObservedObject private var recordsRefresh = RecordExplanationsRefresh.shared
    @ObservedObject private var hubsRefresh = HubsRefresh.shared
    @ObservedObject private var shortcutsRefresh = HubShortcutsRefresh.shared
    @State private var events: LoadState<[EventOut]> = .loading
    @State private var measurements: LoadState<[MeasurementOut]> = .loading
    // Readiness inputs. HRV + resting heart rate come out of `measurements` above —
    // `computeReadiness` picks its series out by key, so no extra per-metric queries.
    @State private var sleepNights: LoadState<[SleepEntryOut]> = .loading
    @State private var readinessCheckins: LoadState<[AssessmentOut]> = .loading
    @StateObject private var actions = ActionWrites()
    @State private var favRefresh = 0
    // Every "Try again" here: the reads whose emptiness would read as a fact about the person.
    @State private var readRefresh = 0
    @State private var membersRetry = 0
    @State private var ranges: LoadState<[MetricRangeOut]> = .loading
    /// The first steps already done; the card waits for the answer.
    @State private var firstStepsDone: LoadState<Set<String>> = .loading

    /// The person this snapshot is about — my login's member, else the family's "self",
    /// else anyone; only the chosen person while the login's own isn't known.
    private var me: MemberDto? {
        let members = membersState.value ?? []
        return members.first { $0.user_id == session.me.id }
            ?? members.first { $0.is_self }
            ?? (session.selfUnknown ? members.first { $0.id == session.defaultPersonId } : members.first)
    }

    @Environment(\.regimenDisplay) private var display
    // Split from `body` (the reads): as one expression it passed the type checker's time limit.
    private var observedContent: some View {
        let repo = vm.repo
        let fid = session.activeFamilyId
        let meId = me?.id ?? ""
        return Group {
            if membersState.isLoading {
                CenteredLoader()
            } else if let me {
                content(me, display: display)
            } else {
                VStack(alignment: .leading) {
                    ListState(state: membersState, empty: "Add a person to get started.",
                              onRetry: { membersRetry += 1 }) { _ in CenteredLoader() }
                }
                .padding(16)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)")
        .opensWelcomeSetup(repo, session)
        .loadTask(id: "\(fid)|\(firstStepsWanted(session))|\(stepContext(session))", into: $firstStepsDone) {
            guard firstStepsWanted(session) else { return [] }
            return try await doneFirstSteps(repo.rawApi, session)
        }
        .onAppear { doseLog.configure(session.me.id, fid) }
        .onChange(of: captures.confirmations) { _, _ in suppRefresh.bump() }
        .onChange(of: "\(session.me.id)|\(fid)|\(meId)|\(today())") { _, _ in doseProjection = PendingProjection<SupplementIntakeOut>() }
        .onReceive(captures.$writes) { writes in doseLog.handoff(writes, Set((todayIntakes.value ?? []).map(\.id))) }
        .onChange(of: Set((todayIntakes.value ?? []).map(\.id))) { _, ids in doseLog.handoff(captures.current(repo).writes, ids) }
    }

    var body: some View {
        let repo = vm.repo
        let fid = session.activeFamilyId
        let meId = me?.id ?? ""
        return observedContent
        .loadTask(id: "\(fid)|\(meId)|intakes|\(suppRefresh.version)", into: $todayIntakes) {
            guard !meId.isEmpty else { return [] }
            let day = today()
            return try await doseLog.readIntakes(memberId: meId) {
                try await repo.api.supplementIntakes(fid, memberId: meId, start: addDays(day, -2), end: addDays(day, 2))
            }
        }
        .loadTask(id: "\(fid)|\(membersRetry)", into: $membersState) {
            try await repo.api.members(fid)
        }
        .loadTask(id: "\(meId)|med|\(suppRefresh.version)|\(readRefresh)", into: $meds) {
            guard !meId.isEmpty else { return [] }
            return try await repo.api.supplements(fid, memberId: meId, kind: "medication")
        }
        .loadTask(id: "\(meId)|sup|\(suppRefresh.version)|\(readRefresh)", into: $supps) {
            guard !meId.isEmpty else { return [] }
            return try await repo.api.supplements(fid, memberId: meId, kind: "supplement")
        }
        .loadTask(id: "\(meId)|rec|\(readRefresh)", session: session, flags: [], into: $records) {
            guard !meId.isEmpty else { return RecordsRead(rows: [], complete: true, observation: ReadObservation()) }
            return try await readRecordsOrSaved(repo.api, fid, memberId: meId)
        }
        .loadTask(id: "\(fid)|\(hubFavorites.favorites(session))|\(session.flag("condition_hubs"))|\(recordsRefresh.version)|\(hubsRefresh.layout)|\(shortcutsRefresh.version)", into: $hubRecords) {
            guard session.flag("condition_hubs"), !hubFavorites.favorites(session).isEmpty else { return [] }
            let epoch = HubLauncherShortcuts.sessionEpoch()
            let list = try await readFamilyHubs(repo, fid)
            let pins = hubFavorites.favorites(session)
            let resolved = try await resolveHubFavorites(repo.api, fid, pins, list)
            try Task.checkCancellation()
            await MainActor.run { hubFavorites.rememberAliases(resolved.aliases, session, epoch: epoch, needKey: resolved.needKey, removed: resolved.removed) }
            return resolved.hubs
        }
        .loadTask(id: "\(meId)|evt|\(readRefresh)", into: $events) {
            guard !meId.isEmpty else { return [] }
            return try await repo.api.events(fid, memberId: meId)
        }
        .loadTask(id: ("\(meId)|meas|\(readRefresh)") + "|\(displayZone().identifier)", into: $measurements) {
            guard !meId.isEmpty else { return [] }
            return try await repo.measurements(fid, meId)
        }
        .loadTask(id: "\(meId)|sleep", into: $sleepNights) {
            guard !meId.isEmpty else { return [] }
            // Only last night matters to the score; the window covers a missed sync.
            return try await repo.api.sleepEntries(fid, memberId: meId, limit: 40)
        }
        .loadTask(id: "\(meId)|rdy", into: $readinessCheckins) {
            guard !meId.isEmpty else { return [] }
            return try await repo.api.assessments(
                fid, memberId: meId, questionnaireKey: "readiness_checkin", limit: 10
            )
        }
        .loadTask(id: "\(meId)|\(favRefresh)", into: $ranges) {
            guard !meId.isEmpty else { return [] }
            return try await repo.api.metricRanges(fid, memberId: meId)
        }
    }

    private func taking(_ read: LoadState<[SupplementOut]>) -> LoadState<[SupplementOut]> {
        read.map { list in
            list.filter { $0.active && !$0.course_complete && aggregateRegimenVisible($0, session.selfMemberId, !vm.locked, false) }
        }
    }

    @ViewBuilder private func content(_ me: MemberDto, display: @escaping (EventOut) -> RegimenEventDisplay) -> some View {
        let repo = vm.repo
        let fid = session.activeFamilyId
        let meId = me.id

        let openDue: ((SupplementOut) -> Void)? = canEdit(session)
            ? { PendingDose.shared.target = DueDoseTarget(familyId: fid, memberId: $0.member_id, item: $0) } : nil
        let captureRead = captures.current(repo)
        let medsRead = taking(meds)
        let suppsRead = taking(supps)
        let activeMeds = medsRead.value ?? []
        let activeSupps = suppsRead.value ?? []
        // The items running low or out (web TodayDoses' "Running low", Android TodayDueNow's): ONE
        // block over both kinds, so an out supplement sorts above a low medication.
        // From the same visible lists — so a private item only while its card shows it — and
        // only from reads that answered (a failed read leaves its list empty).
        let runningLowItems = runningLowRows(activeMeds + activeSupps)
        let captureWrites = captureRead.writes + doseLog.provisional
        let unconfirmed = projectIntakes([], captureWrites.filter { $0.confirmedId == nil }, activeMeds + activeSupps, fid, today())
        let baseline = doseProjection.baseline(todayIntakes.value, !captureRead.ready || !unconfirmed.isEmpty, failed: todayIntakes.error != nil)
        let writes = doseProjection.update(captureWrites, Set((baseline ?? []).map(\.id)))
        let intakes = projectIntakes(baseline ?? [], writes, activeMeds + activeSupps, fid, today())
        let taken: [String: Int]? = baseline.map { _ in
            Dictionary((activeMeds + activeSupps).map { ($0.id, dosesOnScheduleDay($0, intakes, today()).filter(\.isTaken).count) }, uniquingKeysWith: { first, _ in first })
        }
        let skipped: [String: Int] = Dictionary((activeMeds + activeSupps).map { ($0.id, dosesOnScheduleDay($0, intakes, today()).filter { !$0.isTaken }.count) }, uniquingKeysWith: { first, _ in first })
        let pendingIds = Set(intakes.filter { $0.id.hasPrefix("pending:") }.map(\.supplement_id))
        let recordsIncomplete = records.value?.complete == false
        let allergiesRead = records.map { read in
            read.rows.filter { ($0.record_type == "allergy" || $0.record_type == "intolerance") && $0.ended_on == nil }
        }
        let todayIso = today()
        let upcomingRead = events.map { list in
            list.filter { $0.status == "scheduled" && $0.scheduled_for >= todayIso }
                .sorted { $0.scheduled_for < $1.scheduled_for }
        }
        let nextAppt = upcomingRead.value?.first { $0.event_type == "appointment" || $0.event_type == "test" }
        let age = ageYears(me.birth_date)

        ScrollView {
            ContentColumn {
                VStack(alignment: .leading, spacing: 12) {
                    Group {
                        UrgentReadings(repo: repo, familyId: fid, country: session.me.country).id(fid)
                        // Both lead to a form that needs a connection.
                        if !offline.offline {
                            RecoveryPhrasePromptCard(session: session, onOpenSecurity: onOpenSecurity)
                            MfaPromptCard(me: session.me, onSetUp: onOpenProtection,
                                onNotNow: { vm.markOnboarding(MFA_PROMPT_ONBOARDING_KEY, "skipped") })
                        }
                        if firstStepsWanted(session), let done = firstStepsDone.value {
                            FirstStepsCard(session: session, done: done, onStep: onFirstStep,
                                onHide: { vm.markOnboarding(FIRST_STEPS_KEY, "skipped") })
                        }
                    }
                    let shortcuts = pinnedHubs(hubFavorites.favorites(session), hubRecords.value ?? [], aliases: hubFavorites.aliases(session))
                    if session.flag("condition_hubs"), !shortcuts.isEmpty {
                        SectionCard("Shortcuts") {
                            ForEach(shortcuts) { hub in
                                RowItem(title: hub.title, subtitle: hubSubtitle(hub),
                                    onClick: { PendingNav.shared.route = hubRoute(hub.id) })
                            }
                        }
                    }
                    // Profile hero (design): avatar + greeting eyebrow + serif name + age·sex·
                    // b.year, the whole card taps through to the full profile.
                    SectionCard(onClick: { onOpenPerson(meId) }) {
                        HStack(spacing: 14) {
                            MemberAvatar(
                                repo: repo,
                                familyId: fid,
                                memberId: me.id,
                                name: me.display_name,
                                hasPhoto: me.has_photo,
                                size: 52,
                                photoScanStatus: me.photo_scan_status
                            )
                            VStack(alignment: .leading, spacing: 2) {
                                SectionLabel(greeting(), tone: .TEAL)
                                Text(me.display_name)
                                    .font(.system(.title2, design: .serif))
                                    .fontWeight(.semibold)
                                let subParts: [String] = [
                                    age.map(String.init),
                                    me.sex.flatMap { s in
                                        (s.isEmpty || s == "unknown") ? nil : capitalizedFirst(s)
                                    },
                                    me.birth_date.flatMap { d in
                                        d.count >= 4 ? "b. \(String(d.prefix(4)))" : nil
                                    },
                                ].compactMap { $0 }
                                MutedText(subParts.isEmpty ? "Your health at a glance" : subParts.joined(separator: " · "))
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            Image(systemName: "chevron.right")
                                .foregroundStyle(Color.brandMutedFg)
                                .accessibilityLabel("Full profile")
                        }
                    }

                    // Readiness — above the tiles on purpose (mirrors web MePage): the tiles
                    // are counts about the household, this is the one-line answer to "how am
                    // I today". Withheld until the signals resolve, and the card itself draws
                    // nothing without enough of them — a new user never sees an empty gauge.
                    if let readings = measurements.value, let nights = sleepNights.value {
                        ReadinessCard(
                            measurements: readings,
                            sleep: nights,
                            subjective: (readinessCheckins.value ?? [])
                                .first { $0.taken_on == todayIso }
                                .map { Double($0.score) }
                        )
                    }

                    // Stat tiles (2×2).
                    HStack(alignment: .top, spacing: 8) {
                        StatCard(
                            label: "Medications",
                            value: countOrDash(medsRead),
                            icon: "pills",
                            onClick: { onOpenMedications(meId) },
                            hint: "active"
                        )
                        StatCard(
                            label: "Supplements",
                            value: countOrDash(suppsRead),
                            icon: "cross.case",
                            onClick: { onOpenSupplements(meId) },
                            hint: "active"
                        )
                    }
                    HStack(alignment: .top, spacing: 8) {
                        StatCard(
                            label: "Allergies",
                            value: recordsIncomplete ? "—" : countOrDash(allergiesRead),
                            icon: "exclamationmark.triangle",
                            onClick: { onOpenAllergies(meId) }
                        )
                        StatCard(
                            label: "Next appt.",
                            value: nextAppt.map { fmtShortDate($0.scheduled_for) } ?? "—",
                            icon: "calendar",
                            onClick: { onOpenCalendar(meId) }
                        )
                    }

                    // Latest vitals.
                    SectionCard(
                        "Latest vitals",
                        action: {
                            Button("View all") { onOpenMeasurements(meId) }
                        }
                    ) {
                        ActionWriteErrors(writes: actions)
                        ListState(state: measurements, empty: "No readings yet.", onRetry: { readRefresh += 1 },
                                  emptyContent: { MutedText("No readings yet.") }) { readings in
                            if let note=measurementExclusionNote(readings) { MutedText(note) }
                            MeasurementSparklines(
                                points: readings,
                                onPick: { _ in onOpenMeasurements(meId) },
                                overrides: ranges.value ?? [],
                                onToggleFavorite: canEdit(session) ? { mt, cm, fav in
                                actions.setFavorite(repo, fid, MetricRangeFavorite(member_id: meId, metric_type: mt, custom_metric: cm, favorite: fav)) { favRefresh += 1 }
                                } : nil,
                                favoriteBusy: actions.busy(ActionWrites.FAVORITE),
                                me: session.me,
                                repo: repo,
                                familyId: fid
                            )
                        }
                    }

                    Group {
                        DoseUndoBar(state: doseLog, memberId: me.id)
                        RefusedIntakeReceipts(repo: repo, writes: captureRead.writes,
                            regimens: (medsRead.value ?? []) + (suppsRead.value ?? []), familyId: fid, memberId: me.id)
                        TakingCard(
                            title: "Medications", read: medsRead, taken: taken, skipped: skipped, pendingIds: pendingIds, onOpenDue: openDue,
                            empty: "No active medications.", subject: "your medications",
                            onRetry: { readRefresh += 1 }, onManage: { onOpenMedications(meId) }
                        )
                        TakingCard(
                            title: "Supplements", read: suppsRead, taken: taken, skipped: skipped, pendingIds: pendingIds, onOpenDue: openDue,
                            empty: "No active supplements.", subject: "your supplements",
                            onRetry: { readRefresh += 1 }, onManage: { onOpenSupplements(meId) }
                        )
                        // Its own card (RunningLowList carries the heading), shown only with a row.
                        if !runningLowItems.isEmpty {
                            SectionCard { RunningLowList(rows: runningLowItems, onOpen: onOpenRegimen) }
                        }
                    }

                    // Upcoming.
                    SectionCard(
                        "Upcoming",
                        action: {
                            Button("Calendar") { onOpenCalendar(meId) }
                        }
                    ) {
                        ReadFactSection(upcomingRead, subject: "your calendar", onRetry: { readRefresh += 1 }) { upcoming in
                            RegimenDisplayFeedback(hasLinkedRegimen: upcoming.prefix(5).contains { $0.supplement_id != nil })
                            if upcoming.isEmpty { MutedText("Nothing scheduled.") }
                            ForEach(Array(upcoming.prefix(5))) { e in
                                HStack {
                                    Text(display(e).title.trimmingCharacters(in: .whitespaces).isEmpty ? e.event_type : display(e).title)
                                        .font(.subheadline)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                    if display(e).keptPrivate { Text("Kept private").font(.caption) }
                                    MutedText(fmtShortDate(e.scheduled_for))
                                }
                                .padding(.vertical, 3)
                            }
                        }
                    }

                    // Allergies (compact list, mirrors the person-screen allergies section).
                    SectionCard(
                        "Allergies & intolerances",
                        action: {
                            Button("Manage") { onOpenAllergies(meId) }
                        }
                    ) {
                        // "None recorded." about an allergy is said only from a read that landed.
                        ReadFactSection(allergiesRead, subject: "your allergies", onRetry: { readRefresh += 1 }) { allergies in
                            if recordsIncomplete || allergies.isEmpty { MutedText(noAllergiesText(meId, complete: !recordsIncomplete)) }
                            ForEach(allergies.sorted {
                                allergySeverityRank($0.details?["severity"]) > allergySeverityRank($1.details?["severity"])
                            }) { r in
                                AllergyRow(r: r)
                            }
                        }
                    }

                    // Explore.
                    // ⚠️ This is the TENTH direct child of the enclosing VStack, which is
                    // SwiftUI ViewBuilder's hard limit. Adding an eleventh here fails to
                    // compile with an unhelpful type-inference error rather than an arity
                    // one — wrap a few neighbours in a `Group { … }` first.
                    SectionCard("Explore") {
                        LazyVGrid(
                            columns: [GridItem(.adaptive(minimum: 150), spacing: 8, alignment: .leading)],
                            alignment: .leading,
                            spacing: 8
                        ) {
                            Button("Medical history") { onOpenHistory(meId) }.buttonStyle(.bordered)
                            Button("Measurements") { onOpenMeasurements(meId) }.buttonStyle(.bordered)
                            Button("Documents") { onOpenDocuments(meId) }.buttonStyle(.bordered)
                            Button("Immunisations") { onOpenImmunizations(meId) }.buttonStyle(.bordered)
                            Button("Family dashboard", action: onOpenDashboard).buttonStyle(.bordered)
                        }
                    }
                }
                .padding(16)
            }
        }
        .background(Color.brandBackground)
    }
}

/// TWIN: Android MeScreen.kt countOrDash. A count only from a read that landed.
private func countOrDash<T>(_ read: LoadState<[T]>) -> String { read.value.map { "\($0.count)" } ?? "—" }

private struct TakingCard: View {
    let title: String
    let read: LoadState<[SupplementOut]>
    let taken: [String: Int]?
    let skipped: [String: Int]
    let pendingIds: Set<String>
    /// Opens a dose that is still due; nil for someone who can't log one.
    let onOpenDue: ((SupplementOut) -> Void)?
    let empty: String
    let subject: String
    let onRetry: () -> Void
    let onManage: () -> Void

    @ViewBuilder private func row(_ s: SupplementOut) -> some View {
        HStack {
            Text(s.name + (doseText(s.dose, s.dose_unit).map { " · \($0)" } ?? ""))
                .font(.subheadline)
                .frame(maxWidth: .infinity, alignment: .leading)
            if s.exclude_from_processing { Text("Kept private").font(.caption) }
            MutedText(takingStatus(s, taken?[s.id], skipped[s.id] ?? 0) + (pendingIds.contains(s.id) ? " · Pending" : ""))
        }
        .padding(.vertical, 3)
    }

    var body: some View {
        SectionCard(
            title,
            action: {
                Button("Manage", action: onManage)
            }
        ) {
            ReadFactSection(read, subject: subject, onRetry: onRetry) { items in
                if items.isEmpty { MutedText(empty) }
                ForEach(items) { s in
                    if let onOpenDue, let target = s.target_per_day, let count = taken?[s.id], count + (skipped[s.id] ?? 0) < target, isDueToday(s, today()) {
                        // Still due: the row opens the sheet that logs it.
                        Button { onOpenDue(s) } label: {
                            HStack {
                                row(s)
                                Image(systemName: "chevron.right").font(.caption)
                                    .foregroundStyle(Color.brandMutedFg.opacity(0.6)).accessibilityHidden(true)
                            }
                            .frame(minHeight: 44)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityHint("Logs a dose")
                    } else {
                        row(s)
                    }
                }
            }
        }
    }
}

/// Today's line for one "taking" row: "n/target today", "Not due today" on a day the schedule
/// skips (never a 0/1 that reads as a miss), or the frequency label for as-needed items.
// TWIN: Android TodayScreen.kt dosesTakenLine uses the same projected intakes.
private func takingStatus(_ s: SupplementOut, _ taken: Int?, _ skipped: Int) -> String {
    guard let target = s.target_per_day else { return FREQUENCY_LABELS[s.frequency] ?? s.frequency }
    if !isDueToday(s, today()) { return "Not due today" }
    guard let taken else { return "Today’s dose count unavailable" }
    return "\(taken)/\(target) today\(skippedSuffix(skipped))"
}

private struct AllergyRow: View {
    let r: RecordOut

    var body: some View {
        let sev = r.details?["severity"]
        RowItem(
            title: r.title,
            subtitle: [
                r.record_type == "allergy" ? "Allergy" : "Intolerance",
                sev.map(capitalizedFirst),
                r.details?["reaction"],
            ]
            .compactMap { $0 }
            .joined(separator: " · ")
        )
    }
}
