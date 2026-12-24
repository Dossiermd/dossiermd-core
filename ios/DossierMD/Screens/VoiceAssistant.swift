import AVFoundation
import Speech
import SwiftUI

// Port of android ui/VoiceAssistant.kt — speak-or-type a health log. Speech is transcribed
// ON-DEVICE (SFSpeechRecognizer with requiresOnDeviceRecognition = true → the audio NEVER
// leaves the phone; the /voice/transcribe endpoint is deliberately NOT used on native); only
// the resulting TEXT (+ the recogniser's other hypotheses) is sent to the server's parser, which
// needs a connection. NOTHING is saved until the user confirms the card: one row
// per spoken action, each editable, saved together through apply-batch. A type-instead field
// feeds the SAME parse path. Pure logic: UI/VoiceCard.swift + UI/VoiceCapture.swift. Kotlin
// names verbatim.

struct VoiceAssistant: View {
    var isPresented: Binding<Bool>? = nil
    @State private var hasOpened = false
    @State private var leaving = false
    let repo: DossierMDRepository
    let session: Session
    var autoStart: Bool = false
    @Environment(\.dismiss) private var dismiss

    @StateObject private var speech = SpeechCapture()
    @ObservedObject private var connection = OfflineState.shared
    @State private var members: [MemberDto] = []
    @State private var regimenNames: [String] = []

    @State private var autoStarted = false
    @State private var parsing = false
    @State private var typed = ""
    @State private var error: String? = nil
    @State private var speechError: String? = nil
    @State private var speechCanRetry = true
    @State private var toast: String? = nil

    // The card.
    @State private var parsed = false
    @State private var heard = ""
    @State private var rows: [VoiceDraft] = []
    // Edits reset the soft-confirm acknowledgement. The key lasts until a fresh parse,
    // so a retry after an unconfirmed write cannot create a second entry.
    @State private var acknowledged = false
    @State private var submit = CreateSubmit()
    // TWIN: Android VoiceAssistant / web VoiceAssistantDialog. Dismissal uses request busy;
    // unresolved/parked attempts keep edits locked but still offer leave confirmation.
    private var applying: Bool { submit.saving || sealing }
    // A dictated private-journal note's day is being read and sealed before the batch is sent.
    @State private var sealing = false
    @State private var saved: VoiceApplyBatchOut? = nil
    @State private var undoing = false
    // Each measurement row's series' own newest reading ("member|metric" → reading), for the
    // big-jump soft confirm. A failed fetch means no check — it never blocks saving.
    @State private var previous: [String: MeasurementOut?] = [:]

    private var fid: String { session.activeFamilyId }
    // The person to parse/log against defaults to the top-bar selection, then self.
    private var defaultMember: String? { ActivePerson.shared.memberId ?? session.selfMemberId }
    // Dates and "yesterday" mean the ACCOUNT zone (else the device's) — on parse AND apply.
    private var zone: TimeZone { displayZone() }
    private var imperial: Bool { UnitSystemPrefs.system == "imperial" }
    private var nowMs: Int64 { Int64(Date().timeIntervalSince1970 * 1000) }
    private var today: String { isoDate(Date(), in: zone) }

    var body: some View {
        // Defence-in-depth: the top-bar mic only appears when these hold, so this render is
        // normally unreachable when false — dismiss rather than showing an empty sheet.
        if !canEdit(session) || session.me.is_demo || !session.flag("voice") {
            Color.clear.frame(width: 0, height: 0).onAppear { dismiss() }
        } else {
            Group {
                if isPresented == nil || isPresented?.wrappedValue == true || hasOpened { content }
            }
            .onChange(of: isPresented?.wrappedValue, initial: true) { _, open in
                if open == true { hasOpened = true }
                else { speech.cancel() }
            }
        }
    }

    private var toSave: [VoiceDraft] { rows.filter { $0.checked && $0.kind != "unknown" } }

    private func prevKey(_ r: VoiceDraft) -> String { "\(r.memberId)|\(r.metricType)" }

    private func prompt(_ r: VoiceDraft) -> String? {
        r.softPrompt(previous[prevKey(r)] ?? nil, zone, nowMs)
    }

    private var anyPrompt: Bool { toSave.contains { prompt($0) != nil } }

    private var canConfirm: Bool {
        let now = nowMs
        return !toSave.isEmpty && toSave.allSatisfy { $0.valid() && $0.whenError(zone, now) == nil }
            && !submit.editsLocked && !applying && saved == nil
    }

    private var prevKeys: [String] {
        Array(Set(rows.filter { $0.kind == "measurement" && hasJumpRule($0.metricType) }.map(prevKey))).sorted()
    }

    private var content: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("Voice log").font(.headline)
                    Spacer(minLength: 0)
                    if saved == nil {
                        Button("Cancel") {
                            if submit.snapshot != nil { leaving = true } else { close() }
                        }
                        .disabled(parsing || applying)
                    }
                }
                if let done = saved {
                    savedCard(done)
                } else if parsed {
                    confirmCard.disabled(submit.editsLocked)
                } else {
                    captureCard
                }
                if let error {
                    Text(error)
                        .font(.footnote)
                        .foregroundStyle(Color.brandDestructive)
                }
                FormActionMessage(error: submit.error,
                    onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                    retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                    onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                primaryAction
            }
            .padding(16)
        }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(applying || undoing || submit.snapshot != nil)
        .toast(message: $toast)
        .task(id: fid) {
            members = (try? await repo.api.members(fid)) ?? []
            // The person's regimen names bias the recogniser toward words it would mishear.
            regimenNames = ((try? await repo.api.supplements(fid, memberId: defaultMember)) ?? []).map(\.name)
        }
        .onAppear {
            if (isPresented == nil || isPresented?.wrappedValue == true) && autoStart && !autoStarted && !parsed {
                autoStarted = true
                onMicTap()
            }
        }
        .task(id: prevKeys) {
            for k in prevKeys where !previous.keys.contains(k) {
                let parts = k.split(separator: "|", maxSplits: 1).map(String.init)
                guard parts.count == 2 else { continue }
                let rows = try? await repo.api.measurements(fid, memberId: parts[0], metricType: parts[1], limit: 1)
                previous.updateValue(rows.flatMap { previousReading($0, parts[1]) }, forKey: k)
            }
        }
        .onChange(of: rows) { _, _ in
            acknowledged = false
        }
        .leaveFormPrompt($leaving, onLeave: close)
        .formPresentation(isPresented)
        .onChange(of: isPresented?.wrappedValue) { _, open in
            if open == true && autoStart && !autoStarted && !parsed && submit.snapshot == nil {
                autoStarted = true; onMicTap()
            }
        }
        .onDisappear { clearDraft() }
        .onChange(of: fid) { _, _ in clearDraft(); isPresented?.wrappedValue = false }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            clearDraft(); hasOpened = false; isPresented?.wrappedValue = false
        }
        // The microphone never runs behind the app lock.
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            speech.cancel()
        }
    }

    private func clearDraft(keepRoster: Bool = false) {
        speech.cancel(); submit.clear(); rows = []; parsed = false; saved = nil
        typed = ""; heard = ""; previous.removeAll(); error = nil; speechError = nil
        if !keepRoster { members = []; regimenNames = [] }
        acknowledged = false; autoStarted = false
    }
    private func close() {
        speech.cancel()
        if submit.snapshot == nil { clearDraft(keepRoster: true) }
        if let isPresented { isPresented.wrappedValue = false } else { dismiss() }
    }

    // MARK: capture (speak or type)

    private var captureCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            if connection.offline {
                Text(VoiceLabels.OFFLINE).font(.subheadline)
            } else if !speech.onDeviceSupported {
                MutedText(VoiceLabels.NO_ON_DEVICE)
            } else if speech.listening {
                // The status line is the accessible signal; it updates as words arrive.
                Text(speech.partial.isEmpty ? "Listening…" : "“\(speech.partial)”")
                    .font(.subheadline)
                    .accessibilityAddTraits(.updatesFrequently)
                HStack(spacing: 12) {
                    Button("Stop") { speech.stop() }
                        .buttonStyle(.brandProminent)
                    Button("Cancel") { speech.cancel() }
                }
            } else {
                HStack(spacing: 12) {
                    Button { onMicTap() } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "mic").accessibilityHidden(true)
                            Text("Speak")
                        }
                    }
                    .buttonStyle(.brandProminent)
                    .disabled(parsing)
                    .accessibilityLabel("Start speaking")
                    if parsing {
                        ProgressView().controlSize(.small)
                        MutedText("Understanding…")
                    }
                }
            }
            if let speechError {
                Text(speechError)
                    .font(.footnote)
                    .foregroundStyle(Color.brandDestructive)
                if speechCanRetry {
                    Button("Try again") { onMicTap() }
                        .buttonStyle(.bordered)
                }
            }
            MutedText(VoiceLabels.EXAMPLES)
            Field("Or type what to log", text: $typed)
        }
    }

    // MARK: confirm card

    private var confirmCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            MutedText(VoiceLabels.PRIVATE_CREATION)
            HStack(alignment: .bottom, spacing: 8) {
                Field("Heard", text: $heard)
                Button(parsing ? "Reading…" : "Re-read") { parse(heard, []) }
                    .disabled(heard.trimmingCharacters(in: .whitespaces).isEmpty || parsing)
            }
            ForEach($rows, id: \.key) { $row in
                Divider()
                VoiceRowEditor(
                    row: $row,
                    repo: repo,
                    familyId: fid,
                    zone: zone,
                    members: members,
                    imperial: imperial,
                    country: session.me.country,
                    today: today,
                    whenError: row.whenError(zone, nowMs),
                    softPrompt: row.checked ? prompt(row) : nil
                )
            }
            Button("Start over") {
                rows = []
                parsed = false
                error = nil
            }
            .font(.subheadline)
        }
        .disabled(applying)
    }

    // MARK: saved (+ Undo)

    @ViewBuilder private func savedCard(_ done: VoiceApplyBatchOut) -> some View {
        let targets = voiceUndoTargets(done.results)
        VStack(alignment: .leading, spacing: 10) {
            Text(VoiceLabels.savedMessage(done.results, done.idempotent_replay))
                .font(.subheadline)
                .fontWeight(.semibold)
            if !targets.isEmpty {
                if done.results.contains(where: { $0.kind == "journal" }) {
                    MutedText("Undo removes the rest; the journal note stays — edit it in your journal.")
                }
                Button(undoing ? "Undoing…" : "Undo") { undo(done) }
                    .buttonStyle(.bordered)
                    .disabled(undoing)
            }
        }
    }

    // MARK: primary action (Parse / Confirm & log / Done)

    @ViewBuilder private var primaryAction: some View {
        if saved != nil {
            Button { close() } label: { Text("Done").frame(maxWidth: .infinity) }
                .buttonStyle(.brandProminent)
        } else if !parsed {
            Button { parse(typed, []) } label: {
                Text("Parse").frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .disabled(typed.trimmingCharacters(in: .whitespaces).isEmpty || parsing || speech.listening)
        } else if rows.contains(where: { $0.kind != "unknown" }) {
            Button { confirm() } label: {
                Text(applying ? "Saving…" : VoiceLabels.confirmLabel(anyPrompt, acknowledged))
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .disabled(!canConfirm)
        }
    }

    // MARK: speech

    private func onMicTap() {
        guard !connection.offline else { error = VoiceLabels.OFFLINE; return }
        guard speech.onDeviceSupported else { speechError = VoiceLabels.NO_ON_DEVICE; return }
        if speech.listening {
            speech.stop()
            return
        }
        error = nil
        speechError = nil
        SFSpeechRecognizer.requestAuthorization { status in
            Task { @MainActor in
                guard status == .authorized else {
                    speechError = "Speech recognition access denied — type your log instead."
                    speechCanRetry = false
                    return
                }
                AVAudioApplication.requestRecordPermission { granted in
                    Task { @MainActor in
                        if granted {
                            startListening()
                        } else {
                            speechError = "Microphone access denied — type your log instead."
                            speechCanRetry = false
                        }
                    }
                }
            }
        }
    }

    private func startListening() {
        guard !HiddenShell.hidden, isPresented?.wrappedValue != false, !parsed, submit.snapshot == nil else { return }
        error = nil
        speechError = nil
        speech.start(
            contextualStrings: biasingStrings(regimenNames),
            onFinal: { text, alternatives in
                guard isPresented?.wrappedValue != false, submit.snapshot == nil else { return }
                typed = text
                parse(text, alternatives)
            },
            onError: { message in
                speechError = message
                speechCanRetry = true
            }
        )
    }

    // MARK: parse / apply / undo

    private func parse(_ text: String, _ alternatives: [String]) {
        let t = text.trimmingCharacters(in: .whitespaces)
        if t.isEmpty || parsing || applying { return }
        guard !connection.offline else { error = VoiceLabels.OFFLINE; return }
        parsing = true
        error = nil
        Task { @MainActor in
            do {
                let out = try await repo.api.voiceIntent(
                    fid,
                    VoiceIntentRequest(text: t, member_id: defaultMember, alternatives: alternatives, tz: zone.identifier)
                )
                heard = out.transcript
                rows = voiceDrafts(out, zone: zone, today: today, imperial: imperial)
                saved = nil
                parsed = true
                submit.clear()
            } catch {
                self.error = isVoiceOffline(error)
                    ? VoiceLabels.OFFLINE : friendlyWriteError(error, "Couldn't understand that — try again.")
            }
            parsing = false
        }
    }

    private func confirm() {
        guard canConfirm else { return }
        if anyPrompt && !acknowledged {
            acknowledged = true // the first tap only acknowledges the prompt on screen
            return
        }
        // A dictated note for the author's private journal leaves sealed, or not at all, and
        // carries the day's WHOLE prose: the server replaces sealed prose, it cannot append.
        // TWIN: Android ui/VoiceAssistant.kt confirm ↔ web lib/api.ts sealVoiceJournalAction.
        let now = nowMs
        let family = fid
        let noteZone = zone
        let captured = toSave
        let requests = captured.map { $0.toApplyRequest(noteZone, noteZone.identifier, now, imperial) }
        let sealAuthors = captured.map {
            voiceJournalSealAuthor($0, members: members, userId: session.me.id, selfMemberId: session.selfMemberId)
        }
        error = nil
        // Nothing to seal: the batch goes exactly as before, with no read in front of it.
        guard requests.indices.contains(where: { requests[$0].needsJournalSeal(sealAuthors[$0]) }) else {
            send(requests)
            return
        }
        let entryDays = captured.map { $0.journalDayIso(noteZone, now) }
        let rawApi = repo.rawApi
        sealing = true
        Task { @MainActor in
            let sealed: [VoiceApplyRequest]?
            do {
                sealed = try await sealDictatedNotes(
                    requests, sealAuthors: sealAuthors, entryDays: entryDays,
                    familyId: family, occurredAtIso: voiceInstantIso(now)
                ) { memberId, day in
                    // `rawApi`: a day served from the offline snapshot could be stale, and the
                    // sealed request replaces the day's prose. Bounded like every screen read.
                    let outcome = await boundedRead(OfflinePolicy.readDeadline, { [rawApi] in
                        try await rawApi.journalEntries(family, memberId: memberId, start: day, end: day)
                    })
                    switch outcome {
                    case .loaded(let entries): return entries.first(where: { $0.entry_date == day })
                    case .failed(let failure): throw failure
                    case .cancelled: throw CancellationError()
                    }
                }
            } catch is JournalKeyLocked {
                self.error = JOURNAL_KEY_LOCKED
                sealed = nil
            } catch let unreadable as LocalWriteRefusal {
                self.error = unreadable.message
                sealed = nil
            } catch is CancellationError {
                sealed = nil // the caller left: nothing was sent and there is nothing to say
            } catch {
                // The day could not be read or opened: sending the note alone would replace it.
                self.error = VOICE_JOURNAL_DAY_UNREAD
                sealed = nil
            }
            sealing = false
            // Only for the card that was confirmed: a cleared or replaced card sends nothing.
            guard let sealed, fid == family, toSave == captured else { return }
            send(sealed)
        }
    }
    private func send(_ actions: [VoiceApplyRequest]) {
        let body = VoiceApplyBatch(actions: actions)
        do { dispatch(try formWriteSnapshot(body, owner: formWriteOwner(repo, fid, defaultMember ?? "voice", "voice-intent/apply-batch", userId: session.me.id), submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare the voice log.")) }
    }
    private func dispatch(_ proposal: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let out: VoiceApplyBatchOut
                do {
                    out = try await repo.api.voiceIntentApplyBatch(snapshot.owner.familyId, snapshot.key, bodyJson: snapshot.bodyJson)
                } catch where isJournalConflict(error) {
                    // The whole batch was refused and no receipt was spent. Confirming again reads the day
                    // and seals the note onto what is saved now.
                    throw LocalWriteRefusal(message: journalRefusalCode(error) == JOURNAL_UNREADABLE_CODE ? JournalUnreadableCopy.REFUSED : VOICE_JOURNAL_DAY_CHANGED)
                }
                guard formWriteCurrent(snapshot, repo: repo) else { throw CancellationError() }
                await MainActor.run {
                    guard submit.snapshot == snapshot, fid == snapshot.owner.familyId else { return }
                    saved = out
                }
                return .SYNCED
            }
            guard submit.snapshot == frozen, fid == frozen.owner.familyId, formWriteCurrent(frozen, repo: repo) else { return }
            submit.end(outcome: result.outcome, error: result.error)
        }
    }

    private func undo(_ done: VoiceApplyBatchOut) {
        undoing = true
        error = nil
        Task { @MainActor in
            var failed = 0
            for (resource, id) in voiceUndoTargets(done.results) {
                do {
                    try await deleteVoiceRow(resource, id)
                } catch {
                    failed += 1
                }
            }
            undoing = false
            if failed == 0 {
                toast = "Undone"
                try? await Task.sleep(nanoseconds: 800_000_000)
                close()
            } else {
                error = "Couldn't undo everything — remove the rest where it was logged."
            }
        }
    }

    /// Undo one created row through its resource's own DELETE.
    private func deleteVoiceRow(_ resource: String, _ id: String) async throws {
        switch resource {
        case "measurements": try await repo.api.deleteMeasurement(fid, id)
        case "supplements": try await repo.api.deleteSupplementIntake(fid, id)
        case "sleep": try await repo.api.deleteSleep(fid, id)
        case "doses": try await repo.api.deleteDose(fid, id)
        case "episodes": try await repo.api.deleteEpisode(fid, id)
        case "nutrition": try await repo.api.deleteFood(fid, id)
        case "workouts": try await repo.api.deleteWorkout(fid, id)
        default: break
        }
    }
}

// MARK: - One confirm-card row

private let VOICE_MEALS: [(String, String)] = [
    ("breakfast", "Breakfast"), ("lunch", "Lunch"), ("dinner", "Dinner"), ("snack", "Snack"),
]

/// One confirm-card row: include checkbox + headline, Type picker, person, kind fields, when.
private struct VoiceRowEditor: View {
    @Binding var row: VoiceDraft
    let repo: DossierMDRepository
    let familyId: String
    let zone: TimeZone
    let members: [MemberDto]
    let imperial: Bool
    let country: String?
    let today: String
    let whenError: String?
    let softPrompt: String?

    private var loggable: Bool { row.kind != "unknown" }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Toggle(isOn: $row.checked) {
                Text(loggable ? VoiceLabels.headline(row.toAction(imperial), imperial) : VoiceLabels.kindLabel(row.kind))
                    .font(.subheadline)
                    .fontWeight(.semibold)
            }
            .toggleStyle(CheckboxToggleStyle())
            .disabled(!loggable)

            if !loggable {
                Text(VoiceLabels.unknownText(row.summary)).font(.subheadline)
            }
            if VoiceLabels.lowConfidence(row.kind, row.confidence) {
                Text(VoiceLabels.LOW_CONFIDENCE).font(.footnote).foregroundStyle(Color.brandMutedFg)
            }
            MutedText("Type")
            ChipRow(
                options: VoiceLabels.LOGGABLE_KINDS.map { ($0, VoiceLabels.kindLabel($0)) },
                selected: row.kind
            ) { k in if k != row.kind { row = row.withKind(k, today: today) } }

            if loggable {
                MutedText("Person")
                if row.personLocked {
                    Text(row.memberName).font(.subheadline)
                } else {
                    ChipRow(options: members.map { ($0.id, $0.display_name) }, selected: row.memberId) { id in
                        row.memberId = id
                        row.memberName = members.first { $0.id == id }?.display_name ?? row.memberName
                    }
                }
                kindFields
                if let softPrompt {
                    Text(softPrompt).font(.footnote).foregroundStyle(Color.brandMutedFg)
                }
                if row.kind != "sleep" {
                    HStack(alignment: .top, spacing: 8) {
                        DateField("Date", value: row.date, max: today) { row.date = $0 }
                        TimeField("Time", value: row.time) { row.time = $0 }
                    }
                    if row.date.isEmpty && row.time.isEmpty {
                        MutedText("Leave the date and time blank for now.")
                    }
                }
                if let whenError {
                    Text(whenError).font(.footnote).foregroundStyle(Color.brandDestructive)
                }
            }
        }
    }

    @ViewBuilder private var kindFields: some View {
        switch row.kind {
        case "supplement":
            if !row.candidates.isEmpty {
                MutedText("Which one?")
                ChipRow(
                    options: row.candidates.map { ($0.supplement_id, $0.name) },
                    selected: row.supplementId ?? ""
                ) { row = row.selectSupplement($0) }
            } else if row.supplementId == nil {
                // Not in the regimen yet → an editable name; the server adds it on confirm.
                MutedText("New — will be added to your supplements.")
                Field("Name", text: $row.supplementName)
            } else {
                MutedText(row.supplementName.isEmpty ? "Supplement" : row.supplementName)
            }
            Field("Dose", text: Binding(get: { row.dose }, set: { row.dose = clampDose($0) }), placeholder: "Usual dose")
                .accessibilityLabel("Dose")
            if let note = spokenCountNote(row.spokenCount) { MutedText(note) }
        case "measurement":
            measurementFields
        case "water":
            DecimalField("Amount (ml)", text: $row.value, error: row.value.trimmed.isEmpty || parseNumber(row.value) != nil ? nil : DECIMAL_HINT) { _, _ in }
        case "sleep":
            DateField("Night of", value: row.nightOf, max: today) { row.nightOf = $0 }
            HStack(alignment: .top, spacing: 8) {
                DecimalField("Hours", text: $row.hours, error: !row.hours.isBlank && parseNumber(row.hours) == nil ? "Enter a number." : nil) { _, _ in }
                DecimalField("Minutes", text: $row.minutes, error: !row.minutes.isBlank && parseNumber(row.minutes) == nil ? "Enter a number." : nil) { _, _ in }
            }
        case "dose":
            Field("Name", text: $row.doseName)
            HStack(alignment: .top, spacing: 8) {
                DecimalField("Amount", text: $row.doseAmount, error: row.doseAmountProblem()) { _, _ in }
                Field("Unit", text: $row.doseUnit)
            }
        case "journal":
            MutedText("Mood")
            ChipRow(
                options: MOODS.map { (String($0.value), "\($0.emoji) \($0.label)") },
                selected: row.mood.map(String.init) ?? ""
            ) { row.mood = Int($0) }
            MutedText("Tags")
            MultiChipRow(
                options: uniq(FACTOR_SUGGESTIONS + row.tags).map { ($0, $0) },
                selected: Set(row.tags)
            ) { t in
                if row.tags.contains(t) { row.tags.removeAll { $0 == t } } else { row.tags.append(t) }
            }
            MultilineField("Note", text: $row.journalText, minLines: 2)
        case "symptom":
            symptomFields
        case "food":
            foodFields
        case "exercise":
            MutedText("Activity")
            ChipRow(options: ACTIVITY_OPTIONS, selected: row.activityType) { row.activityType = $0 }
            HStack(alignment: .top, spacing: 8) {
                Field("Minutes", text: $row.exerciseMinutes, keyboard: .numberPad)
                DecimalField(imperial ? "Distance (mi)" : "Distance (km)", text: $row.distance, error: row.distance.trimmed.isEmpty || parseNumber(row.distance) != nil ? nil : DECIMAL_HINT) { _, _ in }
            }
        default:
            EmptyView()
        }
    }

    @ViewBuilder private var measurementFields: some View {
        MutedText("Measurement")
        ChipRow(
            options: METRIC_OPTIONS.map { ($0.0, metricLabel($0.0)) } + [("other", "Custom…")],
            selected: row.metricType
        ) { m in
            if m != row.metricType {
                row.metricType = m
                row.unit = m == "other" ? "" : rememberedUnit(m, country)
                if m != "blood_pressure" { row.value2 = "" }
            }
        }
        if row.metricType == "other" {
            Field("Measurement name", text: $row.customMetric)
        }
        HStack(alignment: .top, spacing: 8) {
            DecimalField(row.isBp ? "Systolic" : "Value", text: $row.value, error: row.value.trimmed.isEmpty || parseNumber(row.value) != nil ? nil : DECIMAL_HINT) { _, _ in }
            if row.isBp {
                DecimalField("Diastolic", text: $row.value2, error: row.value2.trimmed.isEmpty || parseNumber(row.value2) != nil ? nil : DECIMAL_HINT) { _, _ in }
            }
        }
        if !row.metricType.isEmpty {
            MeasurementUnitField(metric: row.metricType, unit: $row.unit)
        }
        if let problem = row.measurementProblem() {
            Text(problem).font(.footnote).foregroundStyle(Color.brandDestructive)
        }
        // The spoken values against the delivered policy of this row's person, series and
        // time (CaptureRangeContext). Informational only — Confirm never waits for it.
        CaptureRangeContext(repo: repo, familyId: familyId, draft: captureDraft)
    }

    private var captureDraft: CaptureDraft? {
        let name = row.customMetric.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !row.metricType.isEmpty, let value = parseNumber(row.value), value.isFinite,
              !(row.metricType == "other" && name.isEmpty) else { return nil }
        let nowMs = Int64(Date().timeIntervalSince1970 * 1000)
        let unit = row.unit.trimmingCharacters(in: .whitespacesAndNewlines)
        return CaptureDraft(memberId: row.memberId, metric: row.metricType,
                            customMetric: row.metricType == "other" ? name : nil, unit: unit.isEmpty ? nil : unit,
                            measuredAt: row.occurredAtIso(zone, nowMs) ?? ISO8601DateFormatter().string(from: Date()),
                            value: value, value2: row.isBp ? parseNumber(row.value2) : nil)
    }

    @ViewBuilder private var symptomFields: some View {
        MutedText("Symptom")
        let known = EPISODE_KINDS.contains { $0.0 == row.symptomKind }
        let kinds = (!row.symptomKind.isEmpty && !known)
            ? [(row.symptomKind, episodeKindLabel(row.symptomKind))] + EPISODE_KINDS : EPISODE_KINDS
        ChipRow(options: kinds, selected: row.symptomKind) { row.symptomKind = $0 }
        MutedText("Severity (0–10)")
        ChipRow(
            options: [("", "Not set")] + (0 ... 10).map { (String($0), String($0)) },
            selected: row.severity.map(String.init) ?? ""
        ) { row.severity = Int($0) }
        Toggle("Still going", isOn: $row.ongoing)
    }

    @ViewBuilder private var foodFields: some View {
        MutedText("Meal")
        ChipRow(options: VOICE_MEALS, selected: row.meal) { row.meal = $0 }
        ForEach(Array(row.foodItems.enumerated()), id: \.offset) { i, item in
            VStack(alignment: .leading, spacing: 6) {
                if item.nutrients == nil {
                    Text(item.name).font(.subheadline).fontWeight(.semibold)
                    Text(VoiceLabels.FOOD_NOT_FOUND).font(.footnote).foregroundStyle(Color.brandDestructive)
                } else {
                    Field("Food", text: foodField(i, \.name))
                    HStack(alignment: .top, spacing: 8) {
                        DecimalField("Qty", text: foodField(i, \.quantity), error: row.foodItems[i].quantity.trimmed.isEmpty || parseNumber(row.foodItems[i].quantity) != nil ? nil : DECIMAL_HINT) { _, _ in }
                        Field("Unit", text: foodField(i, \.unit))
                        DecimalField("kcal", text: foodField(i, \.kcal), error: row.foodItems[i].kcal.trimmed.isEmpty || parseNumber(row.foodItems[i].kcal) != nil ? nil : DECIMAL_HINT) { _, _ in }
                    }
                }
                Button("Remove \(item.name)") {
                    if i < row.foodItems.count { row.foodItems.remove(at: i) }
                }
                .font(.subheadline)
            }
            .padding(.leading, 8)
        }
        if row.foodItems.isEmpty {
            MutedText("No food left on this row — untick it, or start over.")
        }
    }

    /// A bounds-checked binding to one food line's text field (a removed line can't crash a
    /// field still being torn down).
    private func foodField(_ i: Int, _ kp: WritableKeyPath<VoiceFoodDraft, String>) -> Binding<String> {
        Binding(
            get: { i < row.foodItems.count ? row.foodItems[i][keyPath: kp] : "" },
            set: { raw in
                guard i < row.foodItems.count else { return }
                if kp == \VoiceFoodDraft.quantity {
                    row.foodItems[i] = rescaleFoodItem(row.foodItems[i], raw)
                } else {
                    row.foodItems[i][keyPath: kp] = raw
                }
            }
        )
    }
}

/// Order-keeping de-duplication (the tag chips: suggestions, then any spoken tag).
private func uniq(_ xs: [String]) -> [String] {
    var seen = Set<String>()
    return xs.filter { seen.insert($0).inserted }
}

/// On-device speech capture — the iOS substitution for Android's `SpeechRecognizer`
/// (ios/PORTING.md). Uses `SFSpeechRecognizer` with `requiresOnDeviceRecognition = true` fed by
/// an `AVAudioEngine` mic tap; the audio never leaves the device. On-device support is REQUIRED
/// — if a device can't recognise locally we refuse rather than fall back to server recognition
/// (which would ship audio off-device), and the type-instead field is the only path.
@MainActor
final class SpeechCapture: ObservableObject {
    @Published var listening = false
    /// The live transcript while listening.
    @Published var partial = ""

    // One per locale, kept for the life of the app. Releasing a recogniser waits on the main thread
    // for the system's speech service, so a closing app shell froze while that was slow to start.
    private static var recognizers: [String: SFSpeechRecognizer] = [:]
    private static func recognizer(for locale: Locale) -> SFSpeechRecognizer? {
        if let kept = recognizers[locale.identifier] { return kept }
        let made = SFSpeechRecognizer(locale: locale)
        recognizers[locale.identifier] = made
        return made
    }

    private let recognizer = SpeechCapture.recognizer(for: .current)
    private let engine = AVAudioEngine()
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var silence: DispatchWorkItem?
    private var latest = ""
    /// The n-best list of the latest result, best first.
    private var hypotheses: [String] = []
    private var finished = false
    private var onFinal: ((String, [String]) -> Void)?
    private var onError: ((String) -> Void)?

    /// Whether this phone can recognise speech privately at all (else: type instead).
    var onDeviceSupported: Bool { recognizer?.supportsOnDeviceRecognition ?? false }

    func start(
        contextualStrings: [String],
        onFinal: @escaping (String, [String]) -> Void,
        onError: @escaping (String) -> Void
    ) {
        self.onFinal = onFinal
        self.onError = onError
        guard let recognizer, recognizer.supportsOnDeviceRecognition, recognizer.isAvailable else {
            onError(VoiceLabels.NO_ON_DEVICE)
            return
        }
        latest = ""
        hypotheses = []
        partial = ""
        finished = false
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        req.requiresOnDeviceRecognition = true // the spoken audio never leaves the phone
        // Bias toward the person's regimen names + the words the parser understands.
        req.contextualStrings = contextualStrings
        request = req

        let audio = AVAudioSession.sharedInstance()
        do {
            try audio.setCategory(.record, mode: .measurement, options: .duckOthers)
            try audio.setActive(true, options: .notifyOthersOnDeactivation)
        } catch {
            fail("Couldn't start listening — type instead.")
            return
        }

        let node = engine.inputNode
        let format = node.outputFormat(forBus: 0)
        // Capture the request directly (not through self) so the audio-thread tap never
        // touches main-actor state.
        node.installTap(onBus: 0, bufferSize: 1024, format: format) { [req] buffer, _ in
            req.append(buffer)
        }
        engine.prepare()
        do {
            try engine.start()
        } catch {
            fail("Couldn't start listening — type instead.")
            return
        }

        listening = true
        task = recognizer.recognitionTask(with: req) { [weak self] result, error in
            // Read the result off the callback before hopping to the main actor.
            let best = result?.bestTranscription.formattedString
            let all = result.map { r in [r.bestTranscription.formattedString] + r.transcriptions.map(\.formattedString) }
            let isFinal = result?.isFinal ?? false
            let failed = error != nil
            Task { @MainActor in
                guard let self, self.listening else { return }
                if let best {
                    self.latest = best
                    self.partial = best
                    self.hypotheses = all ?? [best]
                    self.armSilence()
                    if isFinal { self.complete() }
                } else if failed {
                    // A terminal error after we already captured words just means "finalised".
                    if self.latest.isEmpty {
                        self.fail("Couldn't hear that — try again or type your log instead.")
                    } else {
                        self.complete()
                    }
                }
            }
        }
        armSilence()
    }

    /// Manual stop → use whatever has been captured so far.
    func stop() { complete() }

    /// Tear down without firing callbacks (Cancel, or the view dismissed mid-listen).
    func cancel() {
        guard listening, !finished else { return }
        finished = true
        teardown()
    }

    // SILENCE_STOP_SECONDS with no new words → treat the utterance as done (Android parity).
    private func armSilence() {
        silence?.cancel()
        let work = DispatchWorkItem { [weak self] in
            Task { @MainActor in self?.complete() }
        }
        silence = work
        DispatchQueue.main.asyncAfter(deadline: .now() + SILENCE_STOP_SECONDS, execute: work)
    }

    private func complete() {
        guard listening, !finished else { return }
        finished = true
        let split = splitHypotheses(hypotheses) ?? splitHypotheses([latest])
        teardown()
        if let split {
            onFinal?(split.0, split.1)
        } else {
            onError?("Didn't catch that — try again or type it.")
        }
    }

    private func fail(_ message: String) {
        guard !finished else { return }
        finished = true
        teardown()
        onError?(message)
    }

    private func teardown() {
        silence?.cancel()
        silence = nil
        if engine.isRunning { engine.stop() }
        engine.inputNode.removeTap(onBus: 0)
        request?.endAudio()
        task?.cancel()
        request = nil
        task = nil
        listening = false
        partial = ""
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }
}
