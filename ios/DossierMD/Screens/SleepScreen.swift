import SwiftUI

// Port of android ui/SleepScreen.kt — keep in lockstep (see ios/PORTING.md).
//
// Sleep analytics + logger: ONE window selector driving the summary tiles, a
// metric-switchable nightly trend chart and the sleep-schedule section (avg bedtime/wake
// + a consistency label), the sensor-based holistic quality card, the nightly journal
// (with hypnogram for staged nights), the "remind me to log sleep" card, and the logger
// (which doubles as the editor for a night already logged).

struct SleepScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil
    // A "log your sleep" reminder deep-links here with log=true to open the logger directly.
    var openLogger: Bool = false

    @ObservedObject private var activePerson = ActivePerson.shared
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    // Reminders use the calendar/events infra; bump to refetch after create/clear.
    @State private var reminderRefresh = 0
    // The reminder card's create, keyed per person (twin of Android SleepReminderCard's
    // `createKey`): a Set retried after a lost answer replays the first create instead of filing
    // a second reminder. The entry goes once the create has landed, so the next reminder is fresh.
    // Retained attempts (the night, the reminder) live in the session's CreateSubmitStore.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var sleepSubmit: CreateSubmit {
        get { submitStore[sleepOwner] } nonmutating set { submitStore[sleepOwner] = newValue }
    }
    /// Bumped once a new night lands, so the retained logger opens on a fresh draft next time.
    @State private var sleepFormRevision = 0
    @State private var showAdd = false
    /// Whose night the new-night form is for, once its picker names someone other than this page's
    /// person. Each person has their own attempt, so one unconfirmed night never blocks another's.
    @State private var loggerMemberId: String?
    @State private var sleepWrite = CreateSubmit()
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute
    @StateObject private var loggerSheet = FocusPresentation()
    /// The night the logger is editing — nil logs a new one.
    @State private var editing: SleepEntryOut? = nil
    /// The night opened in the read-only detail sheet (a journal row's tap target).
    @State private var detail: SleepEntryOut? = nil
    @State private var toDelete: SleepEntryOut? = nil
    /// A POST rejected with 409: the id of the night already logged, offered as an edit.
    @State private var conflict: String? = nil
    /// ONE window selection for the whole page (summary + trend + schedule).
    @State private var sel = DEFAULT_RANGE
    /// The deep-linked logger opens once per visit — `openLogger` stays true for the
    /// route's lifetime, so an unguarded onAppear re-opened it on every reappearance.
    @State private var loggerAutoOpened = false
    @State private var toast: String? = nil

    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var entriesState: LoadState<[SleepEntryOut]> = .loading
    @StateObject private var captures = PendingCaptures()
    @State private var projection = PendingProjection<SleepEntryOut>()
    private var projectedEntries: [SleepEntryOut] {
        let captureRead = captures.current(repo)
        let bounds = rangeBounds(sel)
        let unconfirmed = projectSleep([], captureRead.writes.filter { $0.confirmedId == nil }, fid, memberId ?? "").contains {
            $0.night_of >= (bounds.start ?? "1900-01-01") && $0.night_of <= bounds.end
        }
        let saved = projection.baseline(entriesState.value, !captureRead.ready || unconfirmed, failed: entriesState.error != nil) ?? []
        let writes = projection.update(captureRead.writes, Set(saved.map(\.id)))
        return projectSleep(saved, writes, fid, memberId ?? "").filter {
            !$0.id.hasPrefix("pending:") || ($0.night_of >= (bounds.start ?? "1900-01-01") && $0.night_of <= bounds.end)
        }
    }
    @State private var eventsState: LoadState<[EventOut]> = .loading
    @State private var overnightHr: LoadState<[MeasurementOut]> = .loading
    @State private var overnightSpo2: LoadState<[MeasurementOut]> = .loading
    // The night-detail Overnight facts (resting heart rate / breaths per minute) need
    // THIS opened night's own overnight sensors, not just the most-recent-wearable score above
    // — an older night's own vitals never showed even when they existed.
    @State private var openedHr: LoadState<[MeasurementOut]> = .loading
    @State private var openedSpo2: LoadState<[MeasurementOut]> = .loading
    @State private var openedResp: LoadState<[MeasurementOut]> = .loading

    private var fid: String { session.activeFamilyId }
    private var editable: Bool { canEdit(session) } // read-only viewers get no write affordances

    private var members: [MemberDto] { membersState.value ?? [] }

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    private var memberId: String? {
        preselectMemberId
            ?? activePerson.memberId
            ?? session.selfMemberId
            ?? members.first?.id
    }

    /// The reminder card's Set: true once the create has landed. A failure stays under the card
    /// with the schedule as typed, and the retry re-sends the same key.
    /// The person's sleep-reminder attempt lives in the session's CreateSubmitStore
    /// (a person switch hides it, returning restores it with the same key).
    private static let reminderRow = "sleep-reminder"
    private func reminderOwner(_ memberId: String) -> WriteOwner {
        formWriteOwner(repo, fid, memberId, "events", userId: session.me.id)
    }

    @MainActor
    private func createReminder(_ create: EventCreate, memberId: String) {
        let owner = reminderOwner(memberId)
        do {
            let proposal = try formWriteSnapshot(create, owner: owner, submit: submitStore[owner, row: Self.reminderRow])
            dispatchReminder(proposal)
        } catch {
            submitStore[owner, row: Self.reminderRow].end(formWriteFailureMessage(error, "Could not prepare the reminder."))
        }
    }
    private func dispatchReminder(_ proposal: WriteSnapshot) {
        var write = submitStore[proposal.owner, row: Self.reminderRow]
        let started = write.begin(snapshot: proposal)
        submitStore[proposal.owner, row: Self.reminderRow] = write
        guard let frozen = started else { return }
        let attempt = write.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                _ = try await repo.api.createEvent(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                return .SYNCED
            }
            guard fid == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo),
                  submitStore.settle(frozen, row: Self.reminderRow, attempt: attempt, result) else { return }
            if result.outcome != nil && result.error == nil {
                submitStore.clear(frozen.owner, row: Self.reminderRow); reminderRefresh += 1
            }
        }
    }

    // Holistic (sensor-based) quality for the most recent WEARABLE night in view — a night with a
    // real sleep_start/end from a device/health_app. We fetch overnight HR + SpO2 at full
    // resolution for just that ~8-hour window (one boundary open per metric), then score
    // client-side. Wearable-gated: a manual/quick-logged night has no window, so nothing loads.
    private var holisticNight: SleepEntryOut? {
        (entriesState.value ?? [])
            .sorted { $0.night_of > $1.night_of }
            .first { ($0.source == "device" || $0.source == "health_app") && nightWindow($0) != nil }
    }

    private var holistic: HolisticSleepQuality? {
        guard let n = holisticNight, nightWindow(n) != nil else { return nil }
        return holisticSleepQualityFromReadings(n,overnightHr.value ?? [],overnightSpo2.value ?? [])
    }

    /// The night open in the detail sheet, wearable-gated the same way as `holisticNight`.
    private var openedWindow: NightWindow? {
        guard let n = detail, n.source == "device" || n.source == "health_app" else { return nil }
        return nightWindow(n)
    }

    private var openedQuality: HolisticSleepQuality? {
        guard let n = detail, openedWindow != nil else { return nil }
        return holisticSleepQualityFromReadings(n,openedHr.value ?? [],openedSpo2.value ?? [])
    }

    /// Average, not min — "breaths per minute" is a steady overnight rate, not a dip.
    private var openedBreathsPerMin: Double? {
        guard let win = openedWindow else { return nil }
        let samples = samplesInWindow(openedResp.value ?? [], win)
        if samples.isEmpty { return nil }
        return samples.reduce(0) { $0 + $1.value } / Double(samples.count)
    }

    // Out of `body`: inline, the optional array sums pushed it past the type checker's time limit.
    private var overnightNote: String? {
        let rows: [MeasurementOut] = (overnightHr.value ?? []) + (overnightSpo2.value ?? [])
        return measurementExclusionNote(rows)
    }

    private var openedSensorNote: String? {
        let rows: [MeasurementOut] = (openedHr.value ?? []) + (openedSpo2.value ?? []) + (openedResp.value ?? [])
        return measurementExclusionNote(rows).map { openedQuality == nil ? "Sleep corroboration unavailable · \($0)" : $0 }
    }

    /// This person's refused sleep captures, shown as receipts.
    private func refusedNights(_ writes: [OfflineQueue.PendingWrite]) -> [OfflineQueue.PendingWrite] {
        writes.filter { write -> Bool in
            guard write.familyId == fid, write.kind == "sleep", write.failureStatus != nil else { return false }
            let body = try? JSONDecoder().decode(SleepEntryCreate.self, from: Data(write.bodyJson.utf8))
            return body?.member_id == memberId
        }
    }

    var body: some View {
        let captureRead = captures.current(repo)
        ScreenColumn("Sleep") {
            if editable {
                Button {
                    openSleepLogger(nil)
                } label: {
                    // "Log sleep" on every surface — the help article tells users to press it.
                    Text("Log sleep")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.brandProminent)
                .disabled(memberId == nil)
            }

            ForEach(refusedNights(captureRead.writes), id: \.idempotencyKey) { write in
                let night = (try? JSONDecoder().decode(SleepEntryCreate.self, from: Data(write.bodyJson.utf8)))?.night_of ?? ""
                let existing = write.failureBody.flatMap { conflictEntryId(.http(status: 409, body: $0, contentType: nil, requestId: nil, retryAfterSeconds: nil)) }
                RefusedCaptureReceipt(repo: repo, write: write, title: "Sleep refused: \(fmtDate(night))", noun: "night",
                    reviewLabel: existing == nil ? nil : "Review existing night",
                    onReview: existing.map { id in { conflict = id; refresh += 1 } })
            }

            // ONE selector for the page: the summary, the trend and the schedule used to hold
            // three independent windows (and the schedule was hard-wired to 30 nights), so the
            // three cards could each describe a different span. It sits OUTSIDE the list so a
            // window that happens to be empty can still be widened.
            VStack(alignment: .leading, spacing: 6) {
                SectionLabel("Summary window")
                TimeRangeChips(value: sel) { sel = $0 }
            }

            ListState(
                state: projection.hasBaseline || !projectedEntries.isEmpty ? .loaded(projectedEntries) : entriesState,
                empty: "No sleep entries yet.",
                onRetry: { refresh += 1 },
                emptyContent: {
                    BlurredPreview(
                        title: "No sleep logged yet",
                        description: "Log a night to start tracking your sleep — duration, quality and trends appear like the preview behind this.",
                        sample: .CHART
                    )
                }
            ) { (all: [SleepEntryOut]) in
                let sorted = all.sorted { $0.night_of > $1.night_of }
                VStack(alignment: .leading, spacing: 12) {
                    if sorted.contains(where: { $0.id.hasPrefix("pending:") }) { MutedText("Includes nights saved on this device · Pending sync") }
                    if !projection.hasBaseline { MutedText("Saved sleep history unavailable; summaries cover only pending nights.") }
                    SleepSummaryCard(entries: sorted, sel: sel)

                    SleepTrendCard(entries: sorted, sel: sel)

                    SleepScheduleCard(entries: sorted, sel: sel)

                    if let note = overnightNote {
                        SectionCard("Sleep corroboration") { if holistic == nil { MutedText("Sleep corroboration unavailable") }; MutedText(note) }
                    }
                    if let holistic, let holisticNight {
                        HolisticSleepCard(q: holistic, nightOf: holisticNight.night_of)
                    }

                    NightlyJournalCard(sorted: sorted, onOpen: { detail = $0 })
                }
            }

            // Reminder is secondary — placed below the actual sleep data (the design leads
            // with the data, not the nudge).
            if let memberId, editable {
                SleepReminderCard(
                    existing: (eventsState.value ?? [])
                        .filter { $0.event_type == "sleep" && $0.status == "scheduled" },
                    write: submitStore.peek(reminderOwner(memberId), row: Self.reminderRow),
                    onRetry: { if let snapshot = submitStore.peek(reminderOwner(memberId), row: Self.reminderRow)?.snapshot { dispatchReminder(snapshot) } },
                    onStartNewAfterReview: { submitStore[reminderOwner(memberId), row: Self.reminderRow].startNewAfterReview() },
                    onCreate: { create in createReminder(create, memberId: memberId) },
                    onClear: { event in
                        actions.run("reminder|\(event.id)", "Could not clear the sleep reminder. Try again.", deleting: true) {
                            try await repo.api.deleteEvent(fid, event.id)
                        } onDone: { reminderRefresh += 1 }
                    },
                    onTurnOn: { event in
                        actions.run("reminder|\(event.id)", "Could not turn on the sleep reminder. Try again.") {
                            try await repo.api.setEventReminder(fid, event.id, true)
                        } onDone: { reminderRefresh += 1 }
                    },
                    memberId: memberId
                )
            }
        }
        .actionWriteErrors(actions)
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)|\(memberId ?? "")")
        // A person switch hides the reminder attempt; returning restores it (CreateSubmitStore).
        .retainsCreateSubmit(owner: reminderOwner(memberId ?? ""), row: Self.reminderRow)
        .onChange(of: captures.confirmations) { _, _ in refresh += 1 }
        .onChange(of: "\(session.me.id)|\(fid)|\(memberId ?? "")|\(sel.preset)|\(sel.start ?? "")|\(sel.end ?? "")") { _, _ in projection = PendingProjection<SleepEntryOut>() }
        .loadTask(id: fid, into: $membersState) { try await repo.api.members(fid) }
        .loadTask(
            id: "entries|\(fid)|\(memberId ?? "")|\(sel.preset)|\(sel.start ?? "")|\(sel.end ?? "")|\(refresh)",
            into: $entriesState
        ) {
            guard let memberId else { return [] }
            // Fetch exactly the selected window. Without an explicit start the server falls
            // back to the last 366 nights, which silently clipped "1Y" (and gutted "All") —
            // the page then filtered an already-truncated set. Twin: web `rangeFetchBounds`.
            let bounds = rangeBounds(sel)
            return try await repo.api.sleepEntries(
                fid, memberId: memberId, start: bounds.start ?? "1900-01-01", end: bounds.end
            )
        }
        .loadTask(id: "events|\(fid)|\(memberId ?? "")|\(reminderRefresh)", into: $eventsState) {
            guard let memberId else { return [] }
            // The ones turned off too: a second one is never offered beside them.
            return try await repo.api.events(fid, memberId: memberId, includeOff: true)
        }
        .loadTask(id: "sleep-hr-\(holisticNight?.id ?? "none")|\(memberId ?? "")|\(displayZone().identifier)", into: $overnightHr) {
            guard let memberId, let n = holisticNight else { return [] }
            return try await repo.api.measurements(
                fid, memberId: memberId, metricType: "heart_rate",
                start: n.sleep_start, end: n.sleep_end
            )
        }
        .loadTask(id: "sleep-spo2-\(holisticNight?.id ?? "none")|\(memberId ?? "")|\(displayZone().identifier)", into: $overnightSpo2) {
            guard let memberId, let n = holisticNight else { return [] }
            return try await repo.api.measurements(
                fid, memberId: memberId, metricType: "oxygen_saturation",
                start: n.sleep_start, end: n.sleep_end
            )
        }
        .loadTask(id: "night-hr-\(detail?.id ?? "none")|\(memberId ?? "")|\(displayZone().identifier)", into: $openedHr) {
            guard let memberId, let n = detail, openedWindow != nil else { return [] }
            return try await repo.api.measurements(
                fid, memberId: memberId, metricType: "heart_rate",
                start: n.sleep_start, end: n.sleep_end
            )
        }
        .loadTask(id: "night-spo2-\(detail?.id ?? "none")|\(memberId ?? "")|\(displayZone().identifier)", into: $openedSpo2) {
            guard let memberId, let n = detail, openedWindow != nil else { return [] }
            return try await repo.api.measurements(
                fid, memberId: memberId, metricType: "oxygen_saturation",
                start: n.sleep_start, end: n.sleep_end
            )
        }
        .loadTask(id: "night-resp-\(detail?.id ?? "none")|\(memberId ?? "")|\(displayZone().identifier)", into: $openedResp) {
            guard let memberId, let n = detail, openedWindow != nil else { return [] }
            return try await repo.api.measurements(
                fid, memberId: memberId, metricType: "respiratory_rate",
                start: n.sleep_start, end: n.sleep_end
            )
        }
        .onAppear {
            if openLogger && editable && !loggerAutoOpened {
                loggerAutoOpened = true
                openSleepLogger(nil)
            }
        }
        .consumeQuickAdd("sleep") { if editable { openSleepLogger(nil) } }
        .toast(message: $toast)
        .background {
            if let memberId {
                AddSleepDialog(onDismiss: { showAdd = false }, onSave: saveNight,
                    onUpdate: updateNight, memberId: loggerMemberId ?? memberId,
                    // A profile linked to another family is logged there.
                    members: members.filter { $0.linked_unit_name == nil || $0.id == memberId },
                    onMemberChange: { loggerMemberId = $0 }, existing: nil,
                    isPresented: Binding(get: { showAdd && editing == nil }, set: { showAdd = $0 }),
                    write: sleepSubmit,
                    onRetry: { if let snapshot = sleepSubmit.snapshot { dispatchNight(snapshot) } },
                    onStartNewAfterReview: { sleepSubmit.startNewAfterReview() })
                    // The dialog presents itself (formPresentation); its sheet's onDismiss is this.
                    .focusPresented(loggerSheet)
                    .environment(\.formSheetOnDismiss, { focusHost?.dismissed(loggerSheet) })
                    .id("\(repo.tokens.formEpoch())|\(session.me.id)|\(fid)|\(memberId)|\(sleepFormRevision)")
            }
        }
        .sheet(isPresented: Binding(get: { showAdd && editing != nil }, set: { showAdd = $0 }), onDismiss: { focusHost?.dismissed(loggerSheet) }) {
            if let memberId, let target = editing {
                // An edit is a PATCH through the tip's keyless `sleepWrite` (no retained create).
                AddSleepDialog(onDismiss: { if !sleepWrite.saving { showAdd = false } }, onSave: saveNight,
                    onUpdate: updateNight, memberId: memberId, members: members, existing: target, write: sleepWrite)
                    // A fresh dialog per night — @State prefills only at first construction.
                    .id(target.id)
                    .focusPresented(loggerSheet)
            }
        }
        // A person switch hides an unresolved night (restored, same key,
        // when that person is shown again; the night dialog reseeds from it); the session boundary
        // erases every one (CreateSubmitStore).
        .retainsCreateSubmit(owner: sleepOwner)
        .onChange(of: memberId) { _, _ in loggerMemberId = nil }
        .onChange(of: showAdd) { _, open in
            // The next opening is for this page's person again, on a fresh form.
            if !open, loggerMemberId != nil { loggerMemberId = nil; sleepFormRevision += 1 }
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            showAdd = false
        }
        .sheet(item: $detail) { night in
            SleepNightDetail(
                night: night,
                editable: editable && !night.id.hasPrefix("pending:"),
                restingHr: openedQuality?.hrMin,
                breathsPerMin: openedBreathsPerMin,
                sensorNote: openedSensorNote,
                onEdit: {
                    // Swap sheets: dismiss the detail first, then present the logger
                    // (SwiftUI can't present while another sheet is dismissing).
                    detail = nil
                    Task { @MainActor in
                        try? await Task.sleep(nanoseconds: 350_000_000)
                        openSleepLogger(night)
                    }
                },
                onDelete: {
                    // The row's own delete path, unchanged — the confirm dialog below still
                    // asks before anything is removed.
                    detail = nil
                    Task { @MainActor in
                        try? await Task.sleep(nanoseconds: 350_000_000)
                        toDelete = night
                    }
                },
                onDismiss: { detail = nil }
            )
        }
        .confirmDialog(
            "Delete sleep entry?",
            isPresented: Binding(get: { toDelete != nil }, set: { if !$0 { toDelete = nil } }),
            message: toDelete.map { "This will remove the night logged for \(fmtDate($0.night_of))." },
            confirmLabel: "Delete"
        ) {
            if let entry = toDelete {
                Task {
                    do {
                        try await repo.api.deleteSleep(fid, entry.id)
                        refresh += 1
                    } catch {
                        // A failed delete used to be swallowed by `try?`, so the row stayed
                        // and the user had no idea why.
                        toast = friendlyError(error)
                    }
                }
                toDelete = nil
            }
        }
        .confirmDialog(
            "That night is already logged",
            isPresented: Binding(get: { conflict != nil }, set: { if !$0 { conflict = nil } }),
            message: "One night per person — open the logged night and edit it instead?",
            confirmLabel: "Edit night",
            isDestructive: false
        ) {
            if let id = conflict, let entry = (entriesState.value ?? []).first(where: { $0.id == id }) {
                openSleepLogger(entry)
            } else {
                // The night sits outside the loaded window — refetch so it shows up.
                refresh += 1
            }
            conflict = nil
        }
    }

    /// Open the logger prefilled for [entry], or blank for a new night.
    private func openSleepLogger(_ entry: SleepEntryOut?) {
        // A routed quick-add "Sleep" claims the shell's Add launch here; the page's own
        // openers are not registered launchers, so their final close lands on the Sleep heading.
        focusHost?.open(loggerSheet, from: nil, route: focusRoute)
        editing = entry
        sleepWrite = CreateSubmit()
        showAdd = true
    }

    private var sleepOwner: WriteOwner { formWriteOwner(repo, fid, loggerMemberId ?? memberId ?? "", "sleep-entries", userId: session.me.id) }
    @MainActor
    private func saveNight(_ create: SleepEntryCreate) {
        guard !sleepSubmit.editsLocked else { return }
        do { dispatchNight(try formWriteSnapshot(create, owner: sleepOwner, submit: sleepSubmit)) }
        catch { sleepSubmit.end(formWriteFailureMessage(error, "Could not prepare this night.")) }
    }
    /// The ONE sender for Save and Retry (a closure, so both resend this exact frozen night through
    /// the keyed wrapper). TWIN: Android SleepScreen sleepWrite.runKeyed.
    private var dispatchNight: (WriteSnapshot) -> Void { { proposal in
        guard formWriteCurrent(proposal, repo: repo), let frozen = sleepSubmit.begin(snapshot: proposal) else { return }
        let attempt = sleepSubmit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.logSleep(snapshot.owner.familyId, try snapshot.decoded(SleepEntryCreate.self), idempotencyKey: snapshot.key)
            }
            // A send hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, attempt: attempt, result) else { return }
            if let outcome = result.outcome {
                // Another person's night is not on this page, so say where it went.
                if let id = loggerMemberId, id != memberId, let name = members.first(where: { $0.id == id })?.display_name {
                    toast = outcome == .SAVED_OFFLINE ? "Sleep saved offline for \(name)." : "Sleep saved for \(name)."
                }
                showAdd = false; sleepFormRevision += 1; refresh += 1
            }
            // One night per person: a live 409 hands back the night already logged,
            // offered as an edit — the refused attempt stays reviewable in the store. Another
            // person's nights are not on this page, so their form stays open on the refusal.
            else if frozen.owner.subjectId == memberId, let e = result.error as? ApiError, e.status == 409, let id = conflictEntryId(e) {
                showAdd = false
                conflict = id
            }
        }
    } }

    @MainActor
    private func updateNight(_ entryId: String, _ patch: SleepEntryUpdate) {
        guard let key = sleepWrite.begin() else { return }
        let fid = fid
        Task {
            let failure = await runFormWrite(key: key, failure: "Couldn't save that night.") { _ in
                _ = try await repo.api.updateSleep(fid, entryId, patch)
            }
            sleepWrite.end(failure)
            if failure == nil { showAdd = false; refresh += 1 }
        }
    }

}

/// The already-logged night's id out of a POST 409 body
/// (`{"detail": {"message": …, "entry_id": …, "night_of": …}}`).
private func conflictEntryId(_ error: ApiError) -> String? {
    guard let data = error.body.data(using: .utf8),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let detail = obj["detail"] as? [String: Any],
          let id = detail["entry_id"] as? String, !id.isEmpty
    else { return nil }
    return id
}

// ---------------------------------------------------------------------------
// Shared sleep compute — the single source of truth for window filtering,
// per-metric extraction, averages, the schedule (bedtime/wake + consistency),
// and duration formatting. Reused by the Sleep screen AND the person-screen
// Sleep section (PersonSleepCard) so the math never diverges.
// ---------------------------------------------------------------------------

/// The nights inside the last [days] CALENDAR days, newest-first. Inclusive of BOTH ends:
/// `days = 7` ending 2026-07-10 spans 07-04..07-10.
///
/// Counting calendar days rather than entries matters with sparse logging, and the cutoff is
/// `today - (days - 1)`: the old `today - days` spanned 31 days for a "30 nights" window.
/// TWIN: web `lib/sleep.ts sleepWindow`, Android `ui/SleepScreen.kt`.
func sleepWindow(_ entries: [SleepEntryOut], _ days: Int, today: String = today()) -> [SleepEntryOut] {
    let cutoff = (LocalDate.parse(today) ?? LocalDate.now()).minusDays(days - 1).description
    return entries
        .filter { $0.night_of >= cutoff && $0.night_of <= today }
        .sorted { $0.night_of > $1.night_of }
}

/// The nights inside the shared time-range selection, newest-first.
func sleepWindow(_ entries: [SleepEntryOut], _ range: TimeRangeSel) -> [SleepEntryOut] {
    entries.filter { inRangeInstant($0.night_of, range) }.sorted { $0.night_of > $1.night_of }
}

/// How many distinct calendar nights these entries cover — a night logged twice (a double-tap,
/// or a wearable syncing a night already typed in) counts once, so it can't read as two nights
/// or double-weight that night in an average. TWIN: web `distinctNights`.
func distinctNights(_ entries: [SleepEntryOut]) -> Int {
    Set(entries.map { $0.night_of }).count
}

/// The nightly numeric series a sleep chart can plot. `extract` reads the field in its STORAGE
/// unit (minutes for duration/latency) so averages match their twins; `toChart` scales it for
/// plotting (duration → hours); `axisLabel` titles the chart's Y axis.
struct SleepMetric {
    let key: String
    let label: String
    let unit: String
    /// Titled Y axis for the trend chart. Every metric needs one: `unit` is "" for
    /// awakenings/nocturia, so without this those two plotted with no Y title at all.
    let axisLabel: String
    let extract: (SleepEntryOut) -> Double?
    var toChart: (Double) -> Double = { $0 }
}

/// Strict sleep timestamps; legacy naive timestamps mean UTC, as in the server core.
/// TWIN: web sleep.ts sleepInstant ↔ Android SleepScreen.kt sleepInstant.
private func sleepInstant(_ iso: String) -> Int64? {
    if let ms = isoMillis(iso) { return ms }
    return isoMillis(iso + "Z")
}

// TWIN: web/src/lib/sleep.ts ↔ Android ui/SleepScreen.kt; vectors in all three twin suites.
func inBedMinutes(_ e: SleepEntryOut) -> Double? {
    guard let win=nightWindow(e) else { return nil }
    let span=Double(win.end-win.start)/60000
    return span > 0 && span <= 1440 ? span : nil
}

func eligibleAsleepMinutes(_ e: SleepEntryOut) -> Double? {
    guard e.duration_basis == "device" || e.duration_basis == "reported",
          let v=e.duration_min, v.isFinite, v > 0, v <= 1440 else { return nil }
    if let span=inBedMinutes(e), v > span { return nil }
    return v
}

func sleepDurationLabel(_ e: SleepEntryOut) -> String? {
    e.duration_basis == "device" ? "Recorded asleep" : e.duration_basis == "reported" ? "Reported asleep" : nil
}

func sleepDurationText(_ e: SleepEntryOut) -> String {
    if let label=sleepDurationLabel(e), let v=e.duration_min { return "\(label) \(fmtDuration(v))" }
    if let v=inBedMinutes(e) { return "Time in bed \(fmtDuration(v))" }
    return "Asleep time not recorded"
}

func sleepDurationMetric(_ entries: [SleepEntryOut]) -> SleepMetric {
    SLEEP_METRICS.first { $0.key == (entries.contains { eligibleAsleepMinutes($0) != nil } ? "duration" : "in_bed") }!
}

struct SleepSummary {
    let duration: Double?
    let eligibleNights: Int
    let inBedDuration: Double?
    let inBedNights: Int
    let quality: Double?
    let latency: Double?
    let awakenings: Double?
    let nocturia: Double?
    let nightsLogged: Int
}

func summarise(_ entries: [SleepEntryOut]) -> SleepSummary {
    func mean(_ xs:[Double]) -> Double? { xs.isEmpty ? nil : xs.reduce(0,+)/Double(xs.count) }
    return SleepSummary(duration:mean(entries.compactMap(eligibleAsleepMinutes)),
        eligibleNights:distinctNights(entries.filter { eligibleAsleepMinutes($0) != nil }),
        inBedDuration:mean(entries.compactMap(inBedMinutes)),
        inBedNights:distinctNights(entries.filter { inBedMinutes($0) != nil }),
        quality:mean(entries.compactMap { $0.quality.map(Double.init) }),
        latency:mean(entries.compactMap { $0.latency_min }),
        awakenings:mean(entries.compactMap { $0.awakenings.map(Double.init) }),
        nocturia:mean(entries.compactMap { $0.nocturia.map(Double.init) }), nightsLogged:distinctNights(entries))
}

func deviceStageMinutes(_ entry: SleepEntryOut) -> Double? {
    guard let win=nightWindow(entry), inBedMinutes(entry) != nil,
          let stages=entry.stages, !stages.isEmpty else { return nil }
    var intervals:[(Int64,Int64,String)]=[]
    for st in stages {
        guard let start = sleepInstant(st.start), let end = sleepInstant(st.end) else { return nil }
        intervals.append((start,end,st.stage))
    }
    intervals.sort { $0.0 < $1.0 }
    var previous=win.start
    var total=0.0
    for (start,end,stage) in intervals {
        guard ["light","rem","deep","awake","out_of_bed"].contains(stage), start >= previous,
              start >= win.start, end > start, end <= win.end else { return nil }
        if ["light","rem","deep"].contains(stage) { total += Double(end-start)/60000 }
        previous=end
    }
    return total > 0 ? total : nil
}

let SLEEP_METRICS = [
    SleepMetric(
        key: "duration", label: "Asleep time", unit: "h", axisLabel: "Asleep time (hours)",
        // Minutes → hours, 2dp. `.rounded()` is Math.round for a non-negative duration.
        extract: eligibleAsleepMinutes, toChart: { ($0 / 60.0 * 100).rounded() / 100 }
    ),
    SleepMetric(key: "in_bed", label: "Time in bed", unit: "h", axisLabel: "Time in bed (hours)",
        extract: inBedMinutes, toChart: { ($0 / 60 * 100).rounded() / 100 }),
    SleepMetric(
        key: "quality", label: "Quality", unit: "/5", axisLabel: "Quality (1–5)",
        extract: { $0.quality.map(Double.init) }
    ),
    SleepMetric(
        key: "awakenings", label: "Awakenings", unit: "", axisLabel: "Awakenings (count)",
        extract: { $0.awakenings.map(Double.init) }
    ),
    SleepMetric(
        key: "nocturia", label: "Times up to pee", unit: "", axisLabel: "Times up to pee (count)",
        extract: { $0.nocturia.map(Double.init) }
    ),
    SleepMetric(
        key: "latency", label: "Time to fall asleep", unit: "min", axisLabel: "Time to fall asleep (minutes)",
        extract: { $0.latency_min }
    ),
]

/// Average of a metric's non-null values over [entries], or null if none.
func avgSleepMetric(_ entries: [SleepEntryOut], _ metric: SleepMetric) -> Double? {
    let values = entries.compactMap(metric.extract)
    guard !values.isEmpty else { return nil }
    return values.reduce(0, +) / Double(values.count)
}

/// Minutes-since-midnight of the wall-clock time in an ISO timestamp, or null.
/// (Kotlin `OffsetDateTime.parse(iso).toLocalTime()` — the time as written in the
/// timestamp's own offset, never converted.)
/// Minutes after midnight that an instant reads as in the user's ACCOUNT timezone, or nil.
///
/// It used to string-slice the characters after the "T", i.e. the wall clock AS WRITTEN in
/// whatever offset the timestamp carried — so a night written by web (a UTC instant) was read
/// as UTC, and the average bedtime, the consistency label and the verdict built on it all
/// shifted by the account's offset. TWIN: web `clockMinutes`, Android `minutesOfDay`.
private func minutesOfDay(_ iso: String?) -> Int? {
    guard let iso else { return nil }
    // Reuses the file's existing instant parser (the one `nightWindow` uses) rather than a
    // second one — it already tolerates fractional seconds and a date-only string.
    let ms = measuredMillis(iso)
    if ms == 0 { return nil }
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = displayZone()
    let c = cal.dateComponents(
        [.hour, .minute],
        from: Date(timeIntervalSince1970: Double(ms) / 1000)
    )
    guard let h = c.hour, let m = c.minute else { return nil }
    return h * 60 + m
}

/// "23:14" clock from minutes-after-midnight (wraps a day). The minutes are ROUNDED, not
/// truncated — an average bedtime of 23:14.7 reads 23:15, not 23:14. TWIN: web `fmtClock`.
func fmtClock(_ minutes: Double) -> String {
    let m = ((Int(mathRound(minutes)) % 1440) + 1440) % 1440
    return String(format: "%02d:%02d", m / 60, m % 60)
}

/// Fewer timed nights than this and the spread isn't a pattern worth naming.
private let MIN_SCHEDULE_NIGHTS = 3

struct SleepSchedule {
    let bedtime: Double // minutes after midnight (wrapped so evenings read e.g. 23:00)
    let wake: Double // minutes after midnight
    let consistency: String // human label from bedtime variability
    let count: Int // timed nights used
}

/// Recorded bedtimes on the continuous late-night axis (12:00–36:00). Afternoon-or-later
/// bedtimes belong to the previous evening, so shifting them keeps a pre-/post-midnight
/// cluster from averaging out to noon.
private func shiftedBedtimes(_ entries: [SleepEntryOut]) -> [Double] {
    entries.compactMap { minutesOfDay($0.sleep_start) }
        .map { Double($0 < 12 * 60 ? $0 + 24 * 60 : $0) }
}

private func sdOf(_ xs: [Double], _ mean: Double) -> Double {
    (xs.map { ($0 - mean) * ($0 - mean) }.reduce(0, +) / Double(xs.count)).squareRoot()
}

/// Average bedtime + wake clock-time and a consistency label, from the nights that have a
/// recorded sleep_start/sleep_end. Returns null below 3 timed nights (too few to call a
/// pattern — it used to name one off two). TWIN: web `sleepSchedule`.
func sleepSchedule(_ entries: [SleepEntryOut]) -> SleepSchedule? {
    let beds = shiftedBedtimes(entries)
    let wakes = entries.compactMap { minutesOfDay($0.sleep_end) }.map { Double($0) }
    if beds.count < MIN_SCHEDULE_NIGHTS { return nil }

    let meanBed = beds.reduce(0, +) / Double(beds.count)
    let meanWake = wakes.isEmpty ? meanBed : wakes.reduce(0, +) / Double(wakes.count)
    let sd = sdOf(beds, meanBed)
    let consistency: String
    if sd <= 30 {
        consistency = "Very consistent"
    } else if sd <= 60 {
        consistency = "Fairly consistent"
    } else {
        consistency = "Variable"
    }
    return SleepSchedule(bedtime: meanBed, wake: meanWake, consistency: consistency, count: beds.count)
}

/// Bedtime spread in minutes — the number behind the "Very consistent / Fairly consistent /
/// Variable" label, which was computed and then thrown away. Null below the same minimum
/// `sleepSchedule` uses. TWIN: web `bedtimeSdMinutes`.
func bedtimeSdMinutes(_ entries: [SleepEntryOut]) -> Double? {
    let beds = shiftedBedtimes(entries)
    if beds.count < MIN_SCHEDULE_NIGHTS { return nil }
    let mean = beds.reduce(0, +) / Double(beds.count)
    return sdOf(beds, mean)
}

/// The nightly duration sleep debt is measured against — 8h, the midpoint of the 7–9h adult
/// band the verdict ladder already uses. One constant so every client reports the same debt.
/// TWIN: web `SLEEP_TARGET_MIN`.
let SLEEP_TARGET_MIN: Double = 480

/// The nightly sleep target for one person: their stored `sleep_target_min` when it is inside the
/// allowed 240-840 minutes, else the 8-hour default (nil, 0 and out-of-range all read as unset).
/// Any future reader of the target for the shown person goes through this, never the constant.
/// TWIN: web `sleepTargetMin` in `sleep.ts` ↔ Android `sleepTargetMin` in `ui/SleepScreen.kt`.
func sleepTargetMin(_ member: MemberDto?) -> Double {
    if let stored = member?.sleep_target_min, (240...840).contains(stored) { return Double(stored) }
    return SLEEP_TARGET_MIN
}

/// Cumulative sleep debt in minutes over the given nights against a nightly target: the
/// shortfalls, net of any surplus, floored at zero. Null when no night has a duration.
/// TWIN: web `sleepDebt`.
func sleepDebt(_ entries: [SleepEntryOut], _ targetMin: Double) -> Double? {
    let durations = entries.compactMap(eligibleAsleepMinutes)
    if durations.isEmpty { return nil }
    return max(0, durations.reduce(0) { $0 + (targetMin - $1) })
}

/// Fewest nights we'll call a personal sleep baseline from. Below this a "short night" would
/// just be "shorter than the handful you happened to log". TWIN: web `MIN_BASELINE_NIGHTS`.
let MIN_BASELINE_NIGHTS = 14

/// The duration below which a night counts as short FOR THIS PERSON — their own 25th
/// percentile, never a population cutoff. Linear-interpolated to match the server's
/// `_percentile` in `app/services/triggers.py`, so the journal's on-device mood correlation
/// and the server-side trigger finder dichotomise sleep identically. Null until [minNights]
/// nights carry a duration. TWIN: web `web/src/lib/sleep.ts shortNightThreshold`.
func shortNightThreshold(_ entries: [SleepEntryOut], minNights: Int = MIN_BASELINE_NIGHTS) -> Double? {
    let s = entries.compactMap(eligibleAsleepMinutes).sorted()
    if s.count < minNights { return nil }
    if s.count == 1 { return s[0] }
    let rank = 0.25 * Double(s.count - 1)
    let lo = Int(rank.rounded(.down))
    let hi = Int(rank.rounded(.up))
    return lo == hi ? s[lo] : s[lo] + (rank - Double(lo)) * (s[hi] - s[lo])
}

/// Device-only efficiency. TWIN: web sleep.ts ↔ Android SleepScreen.kt ↔ backend hubs/series.py.
func timedEfficiency(_ entry: SleepEntryOut) -> Double? {
    guard entry.duration_basis == "device", let asleep=eligibleAsleepMinutes(entry),
          let inBed=inBedMinutes(entry) else { return nil }
    return asleep/inBed*100
}

/// "7h 30m" from a duration in minutes; em dash when null. The minutes are ROUNDED (449.7
/// reads "7h 30m", not "7h 29m") and a whole hour drops them ("8h", not "8h 0m").
/// TWIN: web `fmtDuration`.
func fmtDuration(_ durationMin: Double?) -> String {
    guard let durationMin else { return "—" }
    let total = Int(mathRound(durationMin))
    let h = total / 60
    let m = total % 60
    return m != 0 ? "\(h)h \(m)m" : "\(h)h"
}

/// TWIN: web sleepLegacyDurationText ↔ Android ui/SleepScreen.kt.
func sleepLegacyDurationText(_ minutes: Double?) -> String? {
    minutes.map { "Earlier recorded total \(fmtDuration($0))" }
}

// ---------------------------------------------------------------------------
// Holistic (sensor-based) sleep quality. Corroborates — never replaces — the self-reported
// quality/5 using wearable readings taken DURING the sleep window: overnight heart rate, SpO2,
// and (when present) the stage hypnogram. Scores only the sub-signals present. Wearable-gated:
// a manual/quick-logged night (no sleep_start/end) returns null.
// TWIN: web `web/src/lib/sleep.ts` (holisticSleepQuality + helpers) — keep byte-identical.

/// One overnight reading: epoch-ms instant + value.
struct OvernightSample {
    let at: Int64
    let value: Double
}

struct NightWindow {
    let start: Int64
    let end: Int64
}

struct HolisticSleepQuality {
    let score: Int
    let band: String // "restful" | "fair" | "restless"
    /// Share of the full sensor set that actually contributed (0–1): heart rate carries 0.5
    /// (dip + arousals), SpO2 0.3, stages 0.2. The score is a weighted mean over the signals
    /// PRESENT, so a stages-only night resolves to 100 × 0.2 / 0.2 = 100 — a perfect score
    /// from one saturated signal. Coverage is what stops that reading as the whole picture.
    let coverage: Double
    /// Fewer than two independent signals — the score is indicative, not a composite.
    let partial: Bool
    let headline: String
    let contributors: [String]
    let sensors: [String]
    let hrMin: Double?
    let hrDipPct: Double?
    let spo2Min: Double?
    let spo2TimeBelow90Pct: Double?
    let disturbances: Int?
    let efficiencyPct: Double?
    let concern: Bool
}

private func clampD(_ v: Double, _ lo: Double, _ hi: Double) -> Double { max(lo, min(hi, v)) }

/// Java `Math.round` parity (half-up) — matches the Kotlin/web twins.
private func mathRound(_ v: Double) -> Double { (v + 0.5).rounded(.down) }

/// The absolute [start,end] instant window of one night, or null for an untimed (manual) night.
func nightWindow(_ entry: SleepEntryOut) -> NightWindow? {
    guard let s = entry.sleep_start, let e = entry.sleep_end else { return nil }
    guard let sm = sleepInstant(s), let em = sleepInstant(e), em > sm else { return nil }
    return NightWindow(start: sm, end: em)
}

/// Readings whose instant falls inside the night window, oldest-first.
func samplesInWindow(_ readings: [MeasurementOut], _ win: NightWindow) -> [OvernightSample] {
    readings.compactMap { r -> OvernightSample? in
        guard let checked=measurementForComputation(r) else { return nil }
        let at = measuredMillis(r.measured_at)
        return (win.start...win.end).contains(at) ? OvernightSample(at: at, value: checked.value) : nil
    }
    .sorted { $0.at < $1.at }
}

/// Count arousal "runs" — contiguous stretches above a spike threshold (a dense cluster counts once).
private func countArousals(_ samples: [OvernightSample], _ threshold: Double) -> Int {
    var runs = 0
    var inRun = false
    for s in samples {
        if s.value > threshold {
            if !inRun { runs += 1 }
            inRun = true
        } else {
            inRun = false
        }
    }
    return runs
}

/// Sleep efficiency % = asleep time (light+rem+deep) / time in bed. Null without stages.
private func stageEfficiency(_ entry: SleepEntryOut, _ win: NightWindow) -> Double? {
    guard entry.duration_basis == "device", eligibleAsleepMinutes(entry) != nil,
          let asleep=deviceStageMinutes(entry), let inBed=inBedMinutes(entry) else { return nil }
    return asleep/inBed*100
}

/// Composite recovery/quality read for one night from its overnight sensors. TWIN: web.
func holisticSleepQuality(
    _ entry: SleepEntryOut,
    _ hr: [OvernightSample],
    _ spo2: [OvernightSample]
) -> HolisticSleepQuality? {
    guard let win = nightWindow(entry) else { return nil }

    struct Part {
        let score: Double
        let weight: Double
    }
    var parts: [Part] = []
    var contributors: [String] = []
    var sensors: [String] = []
    var hrMin: Double? = nil
    var hrDipPct: Double? = nil
    var disturbances: Int? = nil
    var spo2Min: Double? = nil
    var spo2Below: Double? = nil

    if hr.count >= 10 {
        let vals = hr.map { $0.value }
        let mean = vals.reduce(0, +) / Double(vals.count)
        let sd = (vals.map { ($0 - mean) * ($0 - mean) }.reduce(0, +) / Double(vals.count)).squareRoot()
        hrMin = vals.min()
        hrDipPct = mean > 0 ? (mean - hrMin!) / mean * 100 : nil
        parts.append(Part(score: clampD(((hrDipPct ?? 0.0) - 2) / 16 * 100, 0.0, 100.0), weight: 0.3))
        disturbances = countArousals(hr, mean + 1.5 * sd)
        parts.append(Part(score: clampD(100.0 - Double(disturbances!) * 12.0, 0.0, 100.0), weight: 0.2))
        sensors.append("heart rate")
        if let dip = hrDipPct { contributors.append("HR dipped \(Int(mathRound(dip)))% overnight") }
        if disturbances! > 0 {
            contributors.append("\(disturbances!) HR arousal\(disturbances == 1 ? "" : "s")")
        }
    }

    if spo2.count >= 10 {
        let vals = spo2.map { $0.value }
        spo2Min = vals.min()
        spo2Below = Double(vals.filter { $0 < 90 }.count) / Double(vals.count) * 100
        parts.append(
            Part(score: clampD(100.0 - spo2Below! * 2 - max(0.0, 94 - spo2Min!) * 8, 0.0, 100.0), weight: 0.3)
        )
        sensors.append("SpO2")
        contributors.append("SpO₂ low of \(Int(mathRound(spo2Min!)))%")
    }

    let efficiency = stageEfficiency(entry, win)
    if let efficiency {
        parts.append(Part(score: clampD((efficiency - 60) / 35 * 100, 0.0, 100.0), weight: 0.2))
        sensors.append("stages")
        contributors.append("\(Int(mathRound(efficiency)))% sleep efficiency")
    }

    if parts.isEmpty { return nil }
    let totalWeight = parts.map { $0.weight }.reduce(0, +)
    let score = Int(mathRound(parts.map { $0.score * $0.weight }.reduce(0, +) / totalWeight))
    let band = score >= 75 ? "restful" : (score >= 55 ? "fair" : "restless")
    // TOTAL_SENSOR_WEIGHT: HR dip 0.3 + HR arousals 0.2 + SpO2 0.3 + stages 0.2.
    let coverage = totalWeight / 1.0
    let partial = sensors.count < 2
    let headline: String
    if partial {
        // One signal is not "strong recovery signals": a stages-only night scored 100 × 0.2 /
        // 0.2 = 100 and claimed a full-picture verdict off one saturated sensor.
        let looks = band == "restful" ? "Looks restful" : (band == "fair" ? "Looks fair" : "Looks restless")
        headline = "\(looks) — based on \(sensors.joined(separator: " · ")) only"
    } else {
        switch band {
        case "restful": headline = "Restful — strong recovery signals"
        case "fair": headline = "Fairly restful"
        default: headline = "Restless — disturbed recovery signals"
        }
    }
    let concern = spo2Below != nil && spo2Below! >= 5
    return HolisticSleepQuality(
        score: score, band: band, coverage: coverage, partial: partial, headline: headline,
        contributors: contributors, sensors: sensors,
        hrMin: hrMin, hrDipPct: hrDipPct, spo2Min: spo2Min, spo2TimeBelow90Pct: spo2Below,
        disturbances: disturbances, efficiencyPct: efficiency, concern: concern
    )
}

// ---------------------------------------------------------------------------
// Sleep screen cards
// ---------------------------------------------------------------------------

// Axis gutters for the trend chart: a left strip for value (Y) labels and their rotated
// title, a bottom strip for the date (X) labels and title. Same shape as MeasurementChart.
private let SLEEP_CHART_LEFT_PAD: CGFloat = 46
private let SLEEP_CHART_BOTTOM_PAD: CGFloat = 30
private let SLEEP_CHART_TOP_PAD: CGFloat = 4
private let SLEEP_CHART_LABEL_SIZE: CGFloat = 10

/// One plotted night: its date (epoch ms, for date-proportional spacing) + the chart value.
private struct SleepPoint {
    let t: Int64
    let value: Double
}

/// Metric-switchable nightly trend over the page's window — pick the metric to plot
/// (Duration / Quality / Awakenings / Nocturia / Latency) and chart that series, with both
/// axes titled and the x spacing proportional to the DATE (an index-spaced line drew a
/// fortnight's gap as one step and lied about the shape of the trend).
struct SleepTrendCard: View {
    let entries: [SleepEntryOut]
    let sel: TimeRangeSel
    @State private var metricKey = "duration"

    var body: some View {
        let window = sleepWindow(entries, sel)
        let metric = metricKey == "duration" ? sleepDurationMetric(window) : SLEEP_METRICS.first { $0.key == metricKey }!
        // Oldest-first for the line; a night missing this metric is dropped.
        let points: [SleepPoint] = sleepWindow(entries, sel)
            .sorted { $0.night_of < $1.night_of }
            .compactMap { e in
                metric.extract(e).map { SleepPoint(t: dateStartMillis(e.night_of), value: metric.toChart($0)) }
            }

        SectionCard("Trend") {
            ChipRow(
                options: SLEEP_METRICS.map { ($0.key, $0.label) },
                selected: metric.key,
                onSelect: { metricKey = $0 }
            )

            if points.count < 2 {
                MutedText(
                    points.isEmpty
                        ? "No \(metric.label.lowercased()) data in this range."
                        : "Add another night to see a trend."
                )
                .padding(.top, 8)
            } else {
                let values = points.map { $0.value }
                let minV = values.min()!
                let maxV = values.max()!
                let u = metric.unit.isEmpty ? "" : " \(metric.unit)"
                let avg = values.reduce(0, +) / Double(values.count)
                // TWIN: web sleep duration callback ↔ Android SleepTrendCard. Lab axis policy is separate.
                let ticks = (maxV > minV ? [maxV, (minV + maxV) / 2, minV] : [minV]).map { v in
                    (v, metricKey == "duration" ? fmtDuration((v * 60).rounded()) : trim(v))
                }

                Canvas { ctx, size in
                    drawTrend(&ctx, size: size, points: points, metric: metric, minV: minV, maxV: maxV, ticks: ticks)
                }
                .frame(height: 160)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 8)
                .accessibilityLabel(
                    "Sleep trend chart, \(metric.label) over \(points.count) nights, " +
                        String(format: "%.1f to %.1f%@, average %.1f%@", minV, maxV, u, avg, u) +
                        ". Y axis: " + ticks.map { $0.1 }.joined(separator: ", ")
                )

                MutedText(
                    "\(fmtDate(millisDate(points.first!.t))) – \(fmtDate(millisDate(points.last!.t))) · " +
                        String(format: "%.1f–%.1f%@ · avg %.1f%@", minV, maxV, u, avg, u)
                )
            }
        }
    }

    private func drawTrend(
        _ ctx: inout GraphicsContext,
        size: CGSize,
        points: [SleepPoint],
        metric: SleepMetric,
        minV: Double,
        maxV: Double,
        ticks: [(Double, String)]
    ) {
        let w = size.width
        let h = size.height
        let plotW = max(w - SLEEP_CHART_LEFT_PAD, 1)
        let plotH = max(h - SLEEP_CHART_BOTTOM_PAD - SLEEP_CHART_TOP_PAD, 1)
        let plotBottom = SLEEP_CHART_TOP_PAD + plotH
        let minT = points.first!.t
        let maxT = points.last!.t
        let span = max(maxT - minT, 1)
        // A perfectly consistent week has no value range: draw it down the middle of the
        // frame rather than pinned flat to the bottom edge (which read as "zero").
        let flat = (maxV - minV) <= 0
        let rangeV = flat ? 1.0 : (maxV - minV)

        func px(_ t: Int64) -> CGFloat {
            SLEEP_CHART_LEFT_PAD + CGFloat(Double(t - minT) / Double(span)) * plotW
        }
        func py(_ v: Double) -> CGFloat {
            flat
                ? SLEEP_CHART_TOP_PAD + plotH / 2
                : SLEEP_CHART_TOP_PAD + (plotH - CGFloat((v - minV) / rangeV) * plotH)
        }

        let axisColor = Color.brandMutedFg
        let gridColor = axisColor.opacity(0.15)
        let labelFont = Font.system(size: SLEEP_CHART_LABEL_SIZE)
        let titleFont = Font.system(size: SLEEP_CHART_LABEL_SIZE, weight: .semibold)

        // --- Y value ticks (min / mid / max, or the single value when flat) ---
        for (v, label) in ticks {
            let y = py(v)
            var grid = Path()
            grid.move(to: CGPoint(x: SLEEP_CHART_LEFT_PAD, y: y))
            grid.addLine(to: CGPoint(x: w, y: y))
            ctx.stroke(grid, with: .color(gridColor), lineWidth: 1)
            ctx.draw(
                Text(label).font(labelFont).foregroundStyle(axisColor),
                at: CGPoint(x: SLEEP_CHART_LEFT_PAD - 4, y: y),
                anchor: .trailing
            )
        }
        // --- X date ticks: the first and last night, in the account's date format ---
        ctx.draw(
            Text(fmtDate(millisDate(minT))).font(labelFont).foregroundStyle(axisColor),
            at: CGPoint(x: SLEEP_CHART_LEFT_PAD, y: plotBottom + 2),
            anchor: .topLeading
        )
        if maxT != minT {
            ctx.draw(
                Text(fmtDate(millisDate(maxT))).font(labelFont).foregroundStyle(axisColor),
                at: CGPoint(x: w, y: plotBottom + 2),
                anchor: .topTrailing
            )
        }
        // --- axis titles: X centred under the date ticks, Y rotated at far left ---
        ctx.draw(
            Text("Date").font(titleFont).foregroundStyle(axisColor),
            at: CGPoint(x: SLEEP_CHART_LEFT_PAD + plotW / 2, y: h),
            anchor: .bottom
        )
        var yctx = ctx
        yctx.translateBy(x: SLEEP_CHART_LABEL_SIZE, y: SLEEP_CHART_TOP_PAD + plotH / 2)
        yctx.rotate(by: .degrees(-90))
        yctx.draw(
            Text(metric.axisLabel).font(titleFont).foregroundStyle(axisColor),
            at: .zero,
            anchor: .center
        )

        // --- the series ---
        var path = Path()
        for (i, p) in points.enumerated() {
            let point = CGPoint(x: px(p.t), y: py(p.value))
            if i == 0 { path.move(to: point) } else { path.addLine(to: point) }
        }
        ctx.stroke(path, with: .color(Color.brandPrimary), lineWidth: 3)
        for p in points {
            ctx.fill(
                Path(ellipseIn: CGRect(x: px(p.t) - 4, y: py(p.value) - 4, width: 8, height: 8)),
                with: .color(Color.brandPrimary)
            )
        }
    }
}

/// Average bedtime + wake time + a consistency label from the bedtime stddev, over the
/// page's window (it used to compute its own hard-wired 30 nights).
private struct SleepScheduleCard: View {
    let entries: [SleepEntryOut]
    let sel: TimeRangeSel

    var body: some View {
        let window = sleepWindow(entries, sel)
        if let schedule = sleepSchedule(window) {
            let spread = bedtimeSdMinutes(window)
            SectionCard("Sleep schedule") {
                MutedText("Average bedtime: \(fmtTime(fmtClock(schedule.bedtime)))")
                MutedText("Average wake time: \(fmtTime(fmtClock(schedule.wake)))")
                MutedText(
                    "Consistency: \(schedule.consistency)" +
                        // The spread is the number the label is derived from — say it.
                        (spread.map { " (±\(Int(mathRound($0))) min)" } ?? "") +
                        " over \(schedule.count) timed night\(schedule.count == 1 ? "" : "s")"
                )
            }
        }
    }
}

/// Sensor-based sleep quality — a composite recovery read from the wearable readings taken DURING
/// the night (overnight HR, SpO2, sleep stages), corroborating the self-reported quality/5. Purely
/// wellness framing — never a diagnosis. Compute lives in holisticSleepQuality (twin of
/// web/src/lib/sleep.ts). TWIN: web `HolisticSleepCard` in pages/SleepPage.tsx.
private struct HolisticSleepCard: View {
    let q: HolisticSleepQuality
    let nightOf: String

    var body: some View {
        let tone: Color = {
            switch q.band {
            case "restful": return .brandPrimary
            case "fair": return toneColor(.OCHRE)
            default: return .brandDestructive
            }
        }()
        SectionCard("Sensor sleep quality · \(fmtDate(nightOf))") {
            HStack(alignment: .bottom, spacing: 0) {
                Text("\(q.score)")
                    .font(.system(.title2, design: .serif))
                    .fontWeight(.semibold)
                    .foregroundStyle(tone)
                Text("/100")
                    .font(.footnote)
                    .foregroundStyle(Color.brandMutedFg)
            }
            Text(q.headline)
                .font(.subheadline)
                .foregroundStyle(tone)
            if !q.contributors.isEmpty {
                MutedText(q.contributors.joined(separator: " · "))
            }
            MutedText(
                "From \(q.sensors.joined(separator: " · ")) during the night. A wellness estimate, not a diagnosis."
            )
            if q.concern {
                Text("Blood-oxygen dipped below 90% for part of the night — worth mentioning to your doctor.")
                    .font(.footnote)
                    .foregroundStyle(Color.brandDestructive)
            }
        }
    }
}

/// Newest-first journal, paginated 20 at a time with a Load more affordance.
private struct NightlyJournalCard: View {
    let sorted: [SleepEntryOut]
    let onOpen: (SleepEntryOut) -> Void
    @State private var shown = 20

    var body: some View {
        SectionCard("Nightly journal") {
            if sorted.isEmpty {
                MutedText("No sleep entries yet.")
            } else {
                ForEach(sorted.prefix(shown)) { entry in
                    // Tapping a night OPENS it — that night's own bedtime/wake and what it
                    // recorded, with edit and delete as actions in there. The row used to
                    // jump straight into the editor, past the numbers it summarises.
                    RowItem(
                        title: fmtDate(entry.night_of),
                        subtitle: (entry.id.hasPrefix("pending:") ? "Pending sync · " : "") + sleepSubtitle(entry),
                        onClick: { onOpen(entry) }
                    )
                    if let stages = entry.stages, !stages.isEmpty {
                        Hypnogram(stages: stages)
                    }
                }
                if shown < sorted.count {
                    Button {
                        shown += 20
                    } label: {
                        Text("Load more")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
        .onChange(of: sorted.count) { _, _ in shown = 20 }
    }
}

/// A night's provenance label: none for a typed-in night (whatever its source_app), else the
/// one observation-source vocabulary (UI/Metrics.swift) with the provider — "Device · Oura".
/// TWIN: web lib/sleep.ts `sleepSourceLabel` ↔ Android ui/SleepScreen.kt.
func sleepSourceLabel(_ source: String, _ sourceApp: String?) -> String? {
    source == "manual" ? nil : sourceLabel(source, nil, sourceApp)
}

private func sleepSubtitle(_ entry: SleepEntryOut) -> String {
    var parts: [String] = [sleepDurationText(entry)]
    if let q = entry.quality { parts.append("Quality \(q)/5") }
    // Latency was recorded and then never shown — the one number the logger asks for that
    // the journal didn't carry back.
    if let l = entry.latency_min { parts.append("\(trim(l)) min to sleep") }
    // Zero awakenings / zero nocturia is the unremarkable case; listing it read as a finding.
    if let a = entry.awakenings, a > 0 { parts.append("\(a) awakening\(a == 1 ? "" : "s")") }
    if let n = entry.nocturia, n > 0 { parts.append("Up \(n)× in the night") }
    if let eff = timedEfficiency(entry) { parts.append("\(Int(mathRound(eff)))% efficiency") }
    // "Health app", not the raw `health_app` wire value — the shared provenance helper.
    if let label = sleepSourceLabel(entry.source, entry.source_app) { parts.append(label) }
    if let j = entry.journal, !j.isEmpty { parts.append(j) }
    return parts.joined(separator: " · ")
}

/// ONE night, opened from its journal row: the bedtime and wake CLOCK times it was actually
/// logged with (the schedule card only ever averages them), what it recorded, its hypnogram
/// and its note — plus edit and delete, the actions the row used to carry.
/// TWIN: the archive viewer's `NightDetail` (viewer/src/sections/Sleep.tsx).
private struct SleepNightDetail: View {
    let night: SleepEntryOut
    let editable: Bool
    /// This night's own overnight resting heart rate (bpm) — nil when this isn't the
    /// currently-scored wearable night, or the read hasn't landed 10+ samples.
    var restingHr: Double? = nil
    /// This night's own average overnight respiratory rate (breaths/min) — nil when no
    /// respiratory_rate metric was recorded for the window.
    var breathsPerMin: Double? = nil
    var sensorNote: String? = nil
    let onEdit: () -> Void
    let onDelete: () -> Void
    let onDismiss: () -> Void

    /// What this night recorded, a line each. Zero awakenings / zero nocturia is the
    /// unremarkable case; listing it read as a finding (same rule as the row's summary).
    @ViewBuilder private var facts: some View {
        VStack(alignment: .leading, spacing: 4) {
            if let sensorNote { MutedText(sensorNote) }
            if sleepDurationLabel(night) == nil { MutedText("Time asleep isn't known from bed and wake times alone.") }
            if timedEfficiency(night) == nil { MutedText("Sleep efficiency unavailable — awake time wasn't measured.") }
            if let v=night.duration_min, let span=inBedMinutes(night), v > span, sleepDurationLabel(night) != nil {
                MutedText("Recorded asleep time exceeds time in bed — excluded from calculations.")
            }
            if let text=sleepLegacyDurationText(night.legacy_duration_min ?? (sleepDurationLabel(night) == nil ? night.duration_min : nil)) { MutedText(text) }
            if let q = night.quality { MutedText("Quality \(q)/5") }
            // This night's own times, not the window average — a duration-only night has
            // none, and saying so beats implying one it never had.
            if let bed = clockField(night.sleep_start), let wake = clockField(night.sleep_end) {
                MutedText("In bed \(fmtTime(bed))–\(fmtTime(wake))")
            } else {
                MutedText("Logged as a duration — no bedtime or wake time recorded.")
            }
            if let l = night.latency_min { MutedText("\(trim(l)) min to fall asleep") }
            if let a = night.awakenings { MutedText("\(a) awakening\(a == 1 ? "" : "s")") }
            if let n = night.nocturia { MutedText("Up \(n) time\(n == 1 ? "" : "s") to pee") }
            if let eff = timedEfficiency(night) { MutedText("\(trim(mathRound(eff * 10) / 10))% sleep efficiency") }
            // The Overnight row (Android `SleepNightDestination`): resting heart
            // rate + breaths per minute FROM THIS NIGHT's own sensors, once they scored one —
            // iOS keeps the paragraph-of-facts idiom (no dedicated tile grid) rather than a
            // structural rewrite, so the same two figures land as two more lines here.
            if let restingHr {
                MutedText("Resting heart rate \(Int(mathRound(restingHr))) bpm overnight")
                if let breathsPerMin {
                    MutedText("\(String(format: "%.1f", breathsPerMin)) breaths per minute overnight")
                }
            }
            if let label = sleepSourceLabel(night.source, night.source_app) { MutedText(label) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Edit and delete — the actions the row used to carry. Delete still goes through the
    /// screen's own confirm dialog, so there's one delete path, not two.
    @ViewBuilder private var actions: some View {
        HStack(spacing: 8) {
            Button("Edit night", action: onEdit)
            Button(action: onDelete) {
                Text("Delete").foregroundStyle(Color.brandDestructive)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.top, 4)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(sleepDurationText(night))
                            .font(.system(.title2, design: .serif))
                            .fontWeight(.semibold)
                        facts
                        if let stages = night.stages, !stages.isEmpty {
                            Hypnogram(stages: stages)
                        }
                        if let journal = night.journal, !journal.isEmpty {
                            Text(journal).font(.body)
                        }
                        if editable { actions }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(fmtDate(night.night_of))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close", action: onDismiss)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

/// Summary stat tiles over the page's window: avg duration, avg quality, avg latency, avg
/// awakenings, avg nocturia, and nights-logged. Blanks gracefully where a metric has no data.
/// The averages all come from the shared compute helpers.
private struct SleepSummaryCard: View {
    let entries: [SleepEntryOut]
    let sel: TimeRangeSel

    var body: some View {
        SectionCard("Summary") { SleepSummaryTiles(window: sleepWindow(entries, sel)) }
    }
}

/// The summary tiles without their card — the hub sleep tile frames them itself.
/// TWIN: android SleepScreen.kt `SleepSummaryTiles`.
struct SleepSummaryTiles: View {
    let window: [SleepEntryOut]

    var body: some View {
        let summary = summarise(window)
        let avgDuration = summary.eligibleNights > 0 ? summary.duration : summary.inBedDuration
        let avgQuality = avgSleepMetric(window, SLEEP_METRICS.first { $0.key == "quality" }!)
        let avgLatency = avgSleepMetric(window, SLEEP_METRICS.first { $0.key == "latency" }!)
        let avgAwakenings = avgSleepMetric(window, SLEEP_METRICS.first { $0.key == "awakenings" }!)
        let avgNocturia = avgSleepMetric(window, SLEEP_METRICS.first { $0.key == "nocturia" }!)

        // Distinct nights, not rows: a night logged twice (a double-tap, or a wearable
        // syncing a night already typed in) counted as two and double-weighted every average.
        let nights = distinctNights(window)
        let tiles: [(String, String)] = [
            (summary.eligibleNights > 0 ? "Avg asleep time" : "Time in bed — asleep time not recorded", fmtDuration(avgDuration)),
            ("Eligible asleep nights", "\(summary.eligibleNights)"),
            ("Timed nights", "\(summary.inBedNights)"),
            ("Avg quality", avgQuality.map { String(format: "%.1f/5", $0) } ?? "—"),
            ("Time to fall asleep", avgLatency.map { String(format: "%.0f min", $0) } ?? "—"),
            ("Avg awakenings", avgAwakenings.map { String(format: "%.1f", $0) } ?? "—"),
            ("Avg times up to pee", avgNocturia.map { String(format: "%.1f", $0) } ?? "—"),
            ("Nights logged", "\(nights)"),
        ]

        // Two-column grid of stat tiles.
        LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], alignment: .leading, spacing: 12) {
            ForEach(Array(tiles.enumerated()), id: \.offset) { _, tile in
                SleepStatTile(label: tile.0, value: tile.1)
            }
        }
        .padding(.top, 8)
    }
}

/// A single labelled summary statistic, reused across the sleep summary tiles.
private struct SleepStatTile: View {
    let label: String
    let value: String

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(value)
                .font(.headline)
                .fontWeight(.semibold)
            MutedText(label)
        }
        .padding(.vertical, 4)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Compact last-14-nights summary of one member's sleep, plus their most recent
/// nights — the person-screen Sleep section. Reuses the shared sleep compute so
/// its numbers match the Sleep screen. [onOpenSleep] navigates to the full screen.
struct PersonSleepCard: View {
    let entries: [SleepEntryOut]
    let onOpenSleep: () -> Void

    var body: some View {
        SectionCard("Sleep") {
            let sorted = entries.sorted { $0.night_of > $1.night_of }
            let window = sleepWindow(sorted, 14)
            if window.isEmpty {
                MutedText("No sleep logged in the last 14 nights.")
            } else {
                let summary=summarise(window)
                let avgDuration=summary.eligibleNights > 0 ? summary.duration : summary.inBedDuration
                let avgQuality = avgSleepMetric(window, SLEEP_METRICS.first { $0.key == "quality" }!)
                MutedText("Last 14 nights · \(summary.eligibleNights) eligible asleep nights · \(summary.inBedNights) timed nights")
                HStack(alignment: .top, spacing: 12) {
                    SleepStatTile(label: summary.eligibleNights > 0 ? "Avg asleep time" : "Time in bed — asleep time not recorded", value: fmtDuration(avgDuration))
                    SleepStatTile(label: "Avg quality", value: avgQuality.map { String(format: "%.1f/5", $0) } ?? "—")
                    SleepStatTile(label: "Nights", value: "\(distinctNights(window))")
                }
                ForEach(sorted.prefix(3)) { entry in
                    RowItem(title: fmtDate(entry.night_of), subtitle: sleepSubtitle(entry))
                }
            }
            Button {
                onOpenSleep()
            } label: {
                Text("Open Sleep")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
        }
    }
}

// ---------------------------------------------------------------------------
// "Remind me to log sleep" — a recurring calendar event (event_type "sleep")
// that nudges the user nightly (or on chosen weekdays, for shift workers) to log
// their sleep. We keep it to a SINGLE reminder time + a day selection; full
// rotating-shift scheduling (multiple times, rotating patterns) is out of scope —
// weekday selection / a single time approximate it.
// ---------------------------------------------------------------------------

/// Weekday chips for the reminder, server convention Mon=0..Sun=6.
private let SLEEP_WEEKDAYS: [(Int, String)] = [
    (0, "Mon"), (1, "Tue"), (2, "Wed"), (3, "Thu"), (4, "Fri"), (5, "Sat"), (6, "Sun"),
]

/// The next date (today onward) whose weekday is in [weekdays] (Mon=0..Sun=6);
/// today when [weekdays] is empty (every-day schedule).
private func nextMatchingDate(_ weekdays: Set<Int>) -> String {
    let today = LocalDate.now()
    if weekdays.isEmpty { return today.description }
    // dayOfWeek is Mon=1..Sun=7 → shift to Mon=0..Sun=6.
    var d = today
    for _ in 0..<7 {
        if weekdays.contains(d.dayOfWeek - 1) { return d.description }
        d = d.plusDays(1)
    }
    return today.description
}

/// Human-readable schedule line for an existing sleep reminder.
private func sleepReminderLine(_ e: EventOut) -> String {
    let time = eventTimeLabel(e)
    let days = (e.recurrence_weekdays ?? "")
        .split(separator: ",")
        .compactMap { Int($0.trimmingCharacters(in: .whitespaces)) }
        .sorted()
        .compactMap { idx in SLEEP_WEEKDAYS.first { $0.0 == idx }?.1 }
    return (days.isEmpty ? "Every day" : days.joined(separator: ", ")) + (time.map { " at \($0)" } ?? "")
}

struct SleepReminderCard: View {
    let existing: [EventOut]
    // This person's create in flight or failed (nil when there is neither).
    let write: CreateSubmit?
    var onRetry: (() -> Void)? = nil
    var onStartNewAfterReview: (() -> Void)? = nil
    // True once the create landed: only then does the form reset for the next reminder.
    let onCreate: @MainActor (EventCreate) -> Void
    let onClear: (EventOut) -> Void
    let onTurnOn: (EventOut) -> Void
    let memberId: String

    // An evening default: the nudge is "log the night you're about to have", and 08:00 fired
    // mid-morning, long after the night it was asking about. Twin: web SleepReminderCard.
    @State private var time = "22:00"
    // false = every day; true = only the selected weekdays.
    @State private var specificDays = false
    @State private var selectedDays: Set<Int> = []

    var body: some View {
        SectionCard("Remind me to log sleep") {
            ForEach(existing) { e in
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(e.title.isEmpty ? "Log your sleep" : e.title)
                            .font(.body)
                        MutedText(sleepReminderLine(e) + (e.remind ? "" : " · Off"))
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    TurnOnReminder(event: e, onTurnOn: onTurnOn)
                        .disabled(write?.editsLocked == true)
                    Button("Clear reminder") { onClear(e) }
                        .disabled(write?.editsLocked == true)
                        .font(.subheadline)
                }
                .padding(.vertical, 6)
            }

            MutedText("A daily nudge to record how you slept.")
                .padding(.top, existing.isEmpty ? 0 : 8)
            Group {
            TimeField("Reminder time", value: time) { time = $0 }
                .padding(.top, 8)

            ChipRow(
                options: [("daily", "Every day"), ("weekdays", "Specific days")],
                selected: specificDays ? "weekdays" : "daily",
                onSelect: { specificDays = $0 == "weekdays" }
            )
            .padding(.top, 8)
            if specificDays {
                // Multi-select weekday chips (for shift work).
                MultiChipRow(
                    options: SLEEP_WEEKDAYS.map { (String($0.0), $0.1) },
                    selected: Set(selectedDays.map(String.init)),
                    onToggle: { v in
                        guard let idx = Int(v) else { return }
                        if selectedDays.contains(idx) {
                            selectedDays.remove(idx)
                        } else {
                            selectedDays.insert(idx)
                        }
                    }
                )
                .padding(.top, 8)
            }

            }.disabled(write?.editsLocked == true)

            let canCreate = !time.trimmingCharacters(in: .whitespaces).isEmpty
                && (!specificDays || !selectedDays.isEmpty)
            let saving = write?.saving ?? false
            Button {
                let days = specificDays ? selectedDays : []
                let create = EventCreate(
                    member_id: memberId,
                    event_type: "sleep",
                    scheduled_for: nextMatchingDate(days),
                    scheduled_time: time.trimmingCharacters(in: .whitespaces),
                    timezone: eventTimezone(time),
                    title: "Log your sleep",
                    recurrence_interval: 1,
                    // Every day → daily recurrence; specific days → weekly + CSV weekdays.
                    recurrence_unit: specificDays ? "week" : "day",
                    recurrence_weekdays: specificDays
                        ? days.sorted().map(String.init).joined(separator: ",")
                        : nil,
                    reminder_days_before: 0
                )
                onCreate(create)
            } label: {
                Text(saving ? "Saving…" : "Set reminder")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .disabled(!canCreate || saving || write?.editsLocked == true)
            .padding(.top, 12)
            FormActionMessage(error: write?.error,
                onRetry: write?.canRetry == true ? onRetry : nil,
                retryEnabled: !saving, failureRevision: write?.failureRevision ?? 0,
                    onStartNewAfterReview: write?.phase == .PARKED ? onStartNewAfterReview : nil)
        }
    }
}

// TWIN: Android sleepClockZone/sleepClockIso; web AddSleepDialog uses the account zone.
// An old night still carries its endpoint offset when no account zone is available.
private func sleepClockZone(_ stored: String?) -> TimeZone {
    if let zone = DateFormatPrefs.timeZone.flatMap({ TimeZone(identifier: $0) }) { return zone }
    if let stored {
        if stored.hasSuffix("Z") { return TimeZone(secondsFromGMT: 0)! }
        let offset = String(stored.suffix(6))
        let parts = offset.dropFirst().split(separator: ":")
        if (offset.first == "+" || offset.first == "-"), parts.count == 2,
           let hours = Int(parts[0]), let minutes = Int(parts[1]),
           let zone = TimeZone(secondsFromGMT: (offset.first == "-" ? -1 : 1) * (hours * 60 + minutes) * 60) {
            return zone
        }
    }
    return displayZone()
}

func sleepClockIso(_ date: String, _ time: String, stored: String?) -> String? {
    guard LocalDate.parse(date) != nil else { return nil }
    let parts = time.split(separator: ":")
    guard parts.count >= 2, let h = Int(parts[0]), let m = Int(parts[1]),
          (0...23).contains(h), (0...59).contains(m)
    else { return nil }
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.calendar = Calendar(identifier: .gregorian)
    formatter.timeZone = sleepClockZone(stored)
    formatter.dateFormat = "yyyy-MM-dd'T'HH:mm"
    guard let instant = formatter.date(from: String(format: "%@T%02d:%02d", date, h, m)) else { return nil }
    let iso = ISO8601DateFormatter()
    iso.timeZone = sleepClockZone(stored)
    return iso.string(from: instant)
}

/// "HH:MM" wall-clock of a stored ISO timestamp — the logger's prefill when editing a night.
private func clockField(_ iso: String?) -> String? {
    guard let iso, let ms = isoMillis(iso) else { return nil }
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = sleepClockZone(iso)
    let parts = calendar.dateComponents([.hour, .minute], from: Date(timeIntervalSince1970: Double(ms) / 1000))
    guard let hour = parts.hour, let minute = parts.minute else { return nil }
    return String(format: "%02d:%02d", hour, minute)
}

/// The logger — and, with [existing] set, the editor for a night already logged (fixing a
/// mistyped wake time used to mean delete-and-retype, which threw away that night's journal).
// TWIN: Android sleepEditPatch / web AddSleepDialog. Opening a form never rewrites stored precision.
func sleepEditPatch(_ draft: SleepEntryUpdate, changed: Set<String>) -> SleepEntryUpdate {
    var patch = draft
    patch.clear = draft.clear.intersection(changed)
    if !changed.contains("night_of") { patch.night_of = nil }
    else if patch.night_of == nil { patch.clear.insert("night_of") }
    if !changed.contains("sleep_start") { patch.sleep_start = nil }
    else if patch.sleep_start == nil { patch.clear.insert("sleep_start") }
    if !changed.contains("sleep_end") { patch.sleep_end = nil }
    else if patch.sleep_end == nil { patch.clear.insert("sleep_end") }
    if !changed.contains("duration_min") { patch.duration_min = nil }
    else if patch.duration_min == nil { patch.clear.insert("duration_min") }
    if !changed.contains("duration_basis") { patch.duration_basis = nil }
    else if patch.duration_basis == nil { patch.clear.insert("duration_basis") }
    if !changed.contains("quality") { patch.quality = nil }
    else if patch.quality == nil { patch.clear.insert("quality") }
    if !changed.contains("awakenings") { patch.awakenings = nil }
    else if patch.awakenings == nil { patch.clear.insert("awakenings") }
    if !changed.contains("nocturia") { patch.nocturia = nil }
    else if patch.nocturia == nil { patch.clear.insert("nocturia") }
    if !changed.contains("latency_min") { patch.latency_min = nil }
    else if patch.latency_min == nil { patch.clear.insert("latency_min") }
    if !changed.contains("journal") { patch.journal = nil }
    else if patch.journal == nil { patch.clear.insert("journal") }
    if !changed.contains("tz_offset_min") { patch.tz_offset_min = nil }
    else if patch.tz_offset_min == nil { patch.clear.insert("tz_offset_min") }
    if !changed.contains("stages") { patch.stages = nil }
    else if patch.stages == nil { patch.clear.insert("stages") }
    if !changed.contains("source") { patch.source = nil }
    else if patch.source == nil { patch.clear.insert("source") }
    return patch
}

private struct AddSleepDialog: View {
    let onDismiss: () -> Void
    let onSave: (SleepEntryCreate) -> Void
    let onUpdate: (String, SleepEntryUpdate) -> Void
    let memberId: String
    let members: [MemberDto]
    let onMemberChange: (String) -> Void
    var existing: SleepEntryOut? = nil
    let isPresented: Binding<Bool>?
    let write: CreateSubmit?
    let onRetry: (() -> Void)?
    let onStartNewAfterReview: (() -> Void)?
    @State private var leaving = false
    /// The person just left had sent this night.
    @State private var leavingSent = false
    private func close() {
        guard write?.saving != true else { return }
        if write?.unconfirmed == true { leaving = true } else { onDismiss() }
    }

    @State private var nightOf: String
    @State private var bedtime: String
    @State private var wakeTime: String
    /// "times" = bed & wake clock times; "duration" = a bare total. The API always accepted a
    /// night with no clock times, but no client could send one — so "I slept about seven hours"
    /// meant inventing times nobody remembers, which then corrupted the schedule and
    /// consistency stats. TWIN: web `AddSleepDialog` (Mode).
    @State private var changed: Set<String> = []
    @State private var modeChanged = false
    @State private var mode: String
    @State private var durH: String
    @State private var durM: String
    @State private var quality: Int?
    @State private var latency: String
    @State private var awakenings: String
    @State private var nocturia: String
    @State private var journal: String

    init(
        onDismiss: @escaping () -> Void,
        onSave: @escaping (SleepEntryCreate) -> Void,
        onUpdate: @escaping (String, SleepEntryUpdate) -> Void,
        memberId: String,
        members: [MemberDto] = [],
        onMemberChange: @escaping (String) -> Void = { _ in },
        existing: SleepEntryOut? = nil,
        isPresented: Binding<Bool>? = nil, write: CreateSubmit? = nil,
        onRetry: (() -> Void)? = nil, onStartNewAfterReview: (() -> Void)? = nil
    ) {
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.onUpdate = onUpdate
        self.memberId = memberId
        self.members = members
        self.onMemberChange = onMemberChange
        self.existing = existing
        self.isPresented = isPresented; self.write = write; self.onRetry = onRetry; self.onStartNewAfterReview = onStartNewAfterReview
        let e = existing
        // A retained attempt (incl. one restored when its person is shown again)
        // reopens on exactly what was sent. TWIN: Android SleepScreen add-sleep memory.
        let d: SleepEntryCreate? = existing == nil ? write?.snapshot.flatMap { try? $0.decoded(SleepEntryCreate.self) } : nil
        _nightOf = State(initialValue: e?.night_of ?? d?.night_of ?? today())
        _bedtime = State(initialValue: clockField(e?.sleep_start ?? d?.sleep_start) ?? "23:00")
        _wakeTime = State(initialValue: clockField(e?.sleep_end ?? d?.sleep_end) ?? "07:00")
        // A night already logged without a bedtime is a duration-only night — edit it as one.
        let durationOnly = (e != nil && e?.sleep_start == nil) || (d != nil && d?.sleep_start == nil)
        _mode = State(initialValue: durationOnly ? "duration" : "times")
        let roundedDuration = (e?.duration_min ?? d?.duration_min).map { mathRound($0) }
        _durH = State(initialValue: roundedDuration.map { formatDecimalInput(floor($0 / 60)) } ?? "7")
        _durM = State(
            initialValue: roundedDuration.map { formatDecimalInput($0.truncatingRemainder(dividingBy: 60)) } ?? "30"
        )
        _quality = State(initialValue: e?.quality ?? d?.quality)
        _latency = State(initialValue: (e?.latency_min ?? d?.latency_min).map { formatDecimalInput($0) } ?? "")
        _awakenings = State(initialValue: (e?.awakenings ?? d?.awakenings).map { String($0) } ?? "0")
        _nocturia = State(initialValue: (e?.nocturia ?? d?.nocturia).map { String($0) } ?? "0")
        _journal = State(initialValue: e?.journal ?? d?.journal ?? "")
    }

    /// The person changed under an open form: a draft goes along, but a night already sent stays
    /// with its person. Someone's own unconfirmed night shows exactly what was sent.
    private func showNight(leavingSent: Bool) {
        let sent = write?.snapshot.flatMap { try? $0.decoded(SleepEntryCreate.self) }
        guard existing == nil, sent != nil || leavingSent else { return }
        nightOf = sent?.night_of ?? today()
        mode = sent != nil && sent?.sleep_start == nil ? "duration" : "times"
        bedtime = clockField(sent?.sleep_start) ?? "23:00"
        wakeTime = clockField(sent?.sleep_end) ?? "07:00"
        let total = sent?.duration_min.map { mathRound($0) } ?? 450
        durH = formatDecimalInput(floor(total / 60))
        durM = formatDecimalInput(total.truncatingRemainder(dividingBy: 60))
        quality = sent?.quality
        latency = sent?.latency_min.map { formatDecimalInput($0) } ?? ""
        awakenings = sent?.awakenings.map { String($0) } ?? "0"
        nocturia = sent?.nocturia.map { String($0) } ?? "0"
        journal = sent?.journal ?? ""
    }

    // TWIN: web AddSleepDialog.tsx / Android SleepScreen.kt SleepEntryDialog.
    // Bound each component before summing: a negative minute must not subtract from valid hours.
    private var hoursValue: Double? { durH.isBlank ? 0 : parseNumber(durH) }
    private var minutesValue: Double? { durM.isBlank ? 0 : parseNumber(durM) }
    private var latencyValue: Double? { parseNumber(latency) }

    /// The "Just how long" total; malformed text cannot become an omitted component.
    private var durationTotal: Double? {
        guard let h = hoursValue, (0...24).contains(h), let m = minutesValue, (0...59).contains(m) else { return nil }
        // Rounded display prefills must not shorten an unchanged stored night (or its latency).
        let roundedDuration = existing?.duration_min.map { mathRound($0) }
        let unchanged = roundedDuration.map { durH == formatDecimalInput(floor($0 / 60)) && durM == formatDecimalInput($0.truncatingRemainder(dividingBy: 60)) } == true
        let total = unchanged ? existing!.duration_min! : h * 60 + m
        return total > 0 && total <= 1440 ? total : nil
    }

    /// Bedtime belongs to the previous calendar day when bedtime >= wake (string compare).
    private var bedDate: String {
        bedtime >= wakeTime ? (LocalDate.parse(nightOf)?.minusDays(1).description ?? nightOf) : nightOf
    }

    /// The night is wake − bed in times mode and the entered total in duration mode.
    /// TWIN: web AddSleepDialog.tsx `durationMin` / Android SleepScreen.kt `nightMin`; server resolve_duration.
    private var nightMinutes: Double? {
        guard mode == "times" else { return durationTotal }
        let iso = ISO8601DateFormatter()
        guard let start = sleepClockIso(bedDate, bedtime, stored: existing?.sleep_start).flatMap(iso.date(from:)),
              let end = sleepClockIso(nightOf, wakeTime, stored: existing?.sleep_end).flatMap(iso.date(from:))
        else { return nil }
        return end.timeIntervalSince(start) / 60
    }

    private var latencyProblem: String? {
        if latency.isBlank { return nil }
        guard let value = latencyValue, (0...1440).contains(value) else { return "Enter a number from 0 to 1440." }
        if let night = nightMinutes, value > night { return "Time to fall asleep can't be longer than the night itself." }
        return nil
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    // Outside the locked fields: one person's unconfirmed night never blocks another's.
                    VStack(alignment: .leading, spacing: 8) {
                        if let person = members.first(where: { $0.id == memberId }) {
                            MutedText("For \(person.display_name).")
                            if existing == nil {
                                if members.count > 1 {
                                    MutedText("Person")
                                    ChipRow(options: personOptions(members), selected: memberId) {
                                        guard $0 != memberId else { return }
                                        leavingSent = write?.snapshot != nil
                                        onMemberChange($0)
                                    }
                                    .disabled(write?.saving == true)
                                }
                                DeceasedNotice(person: person)
                            }
                        }
                    }
                    .padding([.horizontal, .top], 16)
                    VStack(alignment: .leading, spacing: 8) {
                        DateField("Night of (morning you woke)", value: nightOf) { nightOf = $0; changed.formUnion(["night_of", "sleep_start", "sleep_end"]) }
                        ChipRow(
                            options: [("times", "Bed & wake time"), ("duration", "Just how long")],
                            selected: mode,
                            onSelect: { modeChanged = true; mode = $0; changed.formUnion(["sleep_start", "sleep_end", "tz_offset_min", "duration_min", "duration_basis"]) }
                        )
                        if mode == "times" {
                            TimeField("Bedtime", value: bedtime) { bedtime = $0; changed.insert("sleep_start") }
                            TimeField("Wake time", value: wakeTime) {
                                if (bedtime >= wakeTime) != (bedtime >= $0) { changed.insert("sleep_start") }
                                wakeTime = $0; changed.insert("sleep_end")
                            }
                        } else {
                            DecimalField("Hours", text: $durH, error: hoursValue.map { (0...24).contains($0) } != true ? "Enter a number from 0 to 24." : nil) { _, _ in
                                changed.insert("duration_min"); changed.insert("duration_basis")
                            }
                            DecimalField("Minutes", text: $durM, error: minutesValue.map { (0...59).contains($0) } != true ? "Enter a number from 0 to 59." : nil) { _, _ in
                                changed.insert("duration_min"); changed.insert("duration_basis")
                            }
                            if durationTotal == nil {
                                Text("Enter a duration greater than zero and no longer than 24 hours.")
                                    .font(.caption).foregroundStyle(Color.brandDestructive)
                            }
                        }

                        Text("Quality")
                            .font(.subheadline)
                            .padding(.top, 4)
                        ChipRow(
                            options: (1...5).map { (String($0), String($0)) },
                            selected: quality.map(String.init) ?? "",
                            onSelect: { v in
                                let q = Int(v)
                                quality = quality == q ? nil : q; changed.insert("quality")
                            }
                        )

                        DecimalField("Time to fall asleep (min)", text: $latency, error: latencyProblem) { _, _ in changed.insert("latency_min") }
                        .padding(.top, 8)
                        Field(
                            "Awakenings",
                            text: Binding(get: { awakenings }, set: { awakenings = $0.filter(\.isNumber); changed.insert("awakenings") }),
                            keyboard: .numberPad
                        )
                        Field(
                            "Times up to pee",
                            text: Binding(get: { nocturia }, set: { nocturia = $0.filter(\.isNumber); changed.insert("nocturia") }),
                            keyboard: .numberPad
                        )
                        Field("Journal", text: Binding(get: { journal }, set: { journal = $0; changed.insert("journal") }))
                    }
                    .padding(16)
                    .disabled(write?.editsLocked == true || write?.saving == true)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(existing == nil ? "Log sleep" : "Edit night")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: close).disabled(write?.saving == true)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(write?.saving == true ? "Saving…" : "Save") {
                        guard latencyProblem == nil, mode == "times" || durationTotal != nil else { return }
                        let timed = mode == "times"
                        // "Just how long": the bare total, no invented clock times. The server
                        // keeps asleep time unknown from clocks alone; a note edit preserves it.
                        let sleepStart = timed ? sleepClockIso(bedDate, bedtime, stored: existing?.sleep_start) : nil
                        let sleepEnd = timed ? sleepClockIso(nightOf, wakeTime, stored: existing?.sleep_end) : nil
                        let preserveTotal = existing != nil && !modeChanged && !changed.contains("duration_min")
                        let duration: Double? = timed || preserveTotal ? nil : durationTotal
                        let basis: String? = preserveTotal ? nil : timed ? "unknown" : "reported"
                        if let existing {
                            // `stages` and `source` are left out of the patch, so editing a
                            // night a wearable synced keeps its hypnogram and its provenance.
                            // A nil field is OMITTED from the PATCH body — which the endpoint
                            // reads as "leave this alone" — so switching an already-timed
                            // night to "Just how long" names the two keys in `clear`, and they
                            // go out as explicit JSON nulls instead.
                            onUpdate(
                                existing.id,
                                sleepEditPatch(SleepEntryUpdate(
                                    night_of: nightOf,
                                    sleep_start: sleepStart,
                                    sleep_end: sleepEnd,
                                    duration_min: duration,
                                    quality: quality,
                                    awakenings: Int(awakenings),
                                    nocturia: Int(nocturia),
                                    latency_min: latencyValue,
                                    journal: journal.isEmpty ? nil : journal,
                                    clear: timed ? (preserveTotal ? [] : ["duration_min"]) : ["sleep_start", "sleep_end", "tz_offset_min"],
                                    duration_basis: basis
                                ), changed: changed)
                            )
                        } else {
                            onSave(
                                SleepEntryCreate(
                                    member_id: memberId,
                                    night_of: nightOf,
                                    sleep_start: sleepStart,
                                    sleep_end: sleepEnd,
                                    duration_min: duration,
                                    quality: quality,
                                    awakenings: Int(awakenings),
                                    nocturia: Int(nocturia),
                                    latency_min: latencyValue,
                                    journal: journal.isEmpty ? nil : journal,
                                    duration_basis: basis
                                )
                            )
                        }
                    }
                    .fontWeight(.semibold)
                    // A duration-only night needs a duration — the server rejects a
                    // zero-minute one, so don't let it be sent.
                    .disabled(write?.editsLocked == true || write?.saving == true || latencyProblem != nil || (mode == "duration" && durationTotal == nil))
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
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .onChange(of: memberId) { _, _ in showNight(leavingSent: leavingSent) }
        .interactiveDismissDisabled(write?.unconfirmed == true)
        .formPresentation(isPresented)
        .presentationDetents([.medium, .large])
    }
}

/// Fetched sensor boundary. A retained all-excluded response cannot become a fresh stages-only score.
/// TWIN: Android SleepScreen.kt / web SleepPage + NightDetailDialog.
func holisticSleepQualityFromReadings(_ entry: SleepEntryOut, _ hrRows:[MeasurementOut], _ spo2Rows:[MeasurementOut]) -> HolisticSleepQuality? {
    guard let win=nightWindow(entry) else { return nil }
    let hr=samplesInWindow(hrRows,win),spo2=samplesInWindow(spo2Rows,win)
    if (hrRows+spo2Rows).contains(where: { (win.start...win.end).contains(measuredMillis($0.measured_at)) }) && hr.isEmpty && spo2.isEmpty { return nil }
    return holisticSleepQuality(entry,hr,spo2)
}
