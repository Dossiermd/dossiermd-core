import SwiftUI

// The day sheet ("Enter several readings") inside the canonical measurement editor.
// Each row is ONE ordinary keyed create (`submitMeasurement` → repository capture/replay) with its
// own CreateSubmit, held in the session's CreateSubmitStore (row "day:<id>") so a hide/reopen
// keeps every frozen attempt. This sheet only validates every row first and walks one cursor in
// order. A durably captured row is queued, not confirmed, and stays the queue's to recover.
// TWIN: Android ui/MeasurementDaySheet.kt ↔ web components/MeasurementDaySheet.tsx. Copy and
// progress vocabulary: UI/MeasurementBackEntry.swift.

struct DayRowDraft: Equatable, Identifiable {
    let id: String
    var time = ""
    var value = ""
    var value2 = ""
    var notes = ""
    var offsetAt: Int64? = nil
    var softAck = false
    /// Set at the row's first send and never changed: the queue's capture is found by it.
    var key: String? = nil
    /// How the row was handed off (SYNCED, or a durable capture). Kept here because the store
    /// drops an entry without a snapshot when its owner is hidden — a handed-off row must never
    /// look unsent after a reopen. TWIN: Android DayRowDraft.key + FormWriteState phase.
    var outcome: QuickLogOutcome? = nil
}

/// The day sheet's drafts and the editor's kept-open disposition, held beside their
/// CreateSubmitStore entries (same owner scope) so a hidden-and-reopened sheet finds its rows and
/// a restored attempt keeps its disposition. In-memory only and erased at the session boundary,
/// like the store. TWIN: Android `rememberSaveable` rows / disposition in the editor.
@MainActor final class MeasurementEntryMemory: ObservableObject {
    static let shared = MeasurementEntryMemory()
    @Published var dayRows: [String: [DayRowDraft]] = [:]
    @Published var dayDates: [String: String] = [:]
    var dispositions: [String: MeasurementSaveDisposition] = [:]
    private var boundary: NSObjectProtocol?

    init() {
        boundary = NotificationCenter.default.addObserver(forName: TokenStore.sessionBoundaryChanged, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.clearAll() }
        }
    }

    func clearAll() { dayRows = [:]; dayDates = [:]; dispositions = [:] }
}

/// A row's preflight refusal in its visual order: time, then the value(s). Nil = sendable.
/// TWIN: Android `dayRowError`.
func dayRowError(_ row: DayRowDraft, date: String, metric: String, unit: String, paired: Bool,
                 zone: TimeZone, nowMs: Int64) -> String? {
    if row.time.isEmpty { return "Enter a time for this reading." }
    let options = measurementTimeOptions(date: date, time: row.time, zone: zone)
    if options.isEmpty { return MEASUREMENT_TIME_GAP }
    guard let chosen = options.count == 1 ? options[0] : options.first(where: { $0.instantMs == row.offsetAt }) else {
        return MEASUREMENT_OFFSET_REQUIRED
    }
    if chosen.instantMs > nowMs { return MEASUREMENT_FUTURE_TIME }
    if let error = measurementDraftError(metric, row.value, paired ? row.value2 : nil, unit) { return error.message }
    if paired && row.value2.isEmpty { return "Enter the diastolic value." }
    return nil
}

func dayRowInstant(_ row: DayRowDraft, date: String, zone: TimeZone) -> Int64? {
    let options = measurementTimeOptions(date: date, time: row.time, zone: zone)
    return options.count == 1 ? options[0].instantMs : options.first(where: { $0.instantMs == row.offsetAt })?.instantMs
}

struct MeasurementDaySheet: View {
    let repo: DossierMDRepository
    let familyId: String
    let owner: WriteOwner
    let clock: RetryClock
    let memberId: String
    let metric: String
    let customMetric: String?
    let unit: String
    let initialDate: String
    let prev: MeasurementOut?
    let importRoute: String?
    let onImport: (String) -> Void
    let onDismiss: () -> Void
    let onDone: () -> Void
    let onReadingSaved: () -> Void
    let onSingle: () -> Void

    @ObservedObject private var store = CreateSubmitStore.shared
    @ObservedObject private var memory = MeasurementEntryMemory.shared
    @StateObject private var captures = PendingCaptures()
    /// Per person (owner) AND series: a sheet reopened for another metric or custom name never
    /// shows these rows under it. TWIN: Android rememberSaveable(owner, metric, customMetric).
    private var memoryKey: String { CreateSubmitStore.slot(owner, row: "day-sheet\u{0}\(metric)\u{0}\(customMetric ?? "")") }
    private var rows: [DayRowDraft] {
        get { memory.dayRows[memoryKey] ?? [] }
        nonmutating set { memory.dayRows[memoryKey] = newValue }
    }
    private var date: String {
        get { memory.dayDates[memoryKey] ?? initialDate }
        nonmutating set { memory.dayDates[memoryKey] = newValue }
    }
    @State private var errors: [String: String] = [:]
    @State private var running = false
    @State private var leaving: String? = nil
    @State private var prevRows: LoadState<[MeasurementOut]> = .loading

    private var paired: Bool { metric == "blood_pressure" }
    private func slot(_ id: String) -> String { "day:\(id)" }
    private func submit(_ id: String) -> CreateSubmit { store[owner, row: slot(id)] }
    private func draft(_ id: String) -> DayRowDraft? { rows.first { $0.id == id } }
    private func handedOff(_ id: String) -> Bool { draft(id)?.outcome != nil || [.CONFIRMED, .QUEUED].contains(submit(id).phase) }
    private func capture(_ id: String) -> OfflineQueue.PendingWrite? {
        guard let key = draft(id)?.key else { return nil }
        return captures.writes.first { $0.idempotencyKey == key && $0.kind == "measurement" }
    }
    // Counts follow the queue (TWIN: Android isConfirmed/isQueued/needsReview): a durable capture
    // is queued until its server ACK (confirmedId), and a refused capture needs review.
    private func isConfirmed(_ id: String) -> Bool {
        draft(id)?.outcome == .SYNCED || submit(id).phase == .CONFIRMED || capture(id)?.confirmedId != nil
    }
    private func isQueued(_ id: String) -> Bool { handedOff(id) && !isConfirmed(id) && capture(id)?.failureStatus == nil }
    private func needsReview(_ id: String) -> Bool {
        !isConfirmed(id) && (submit(id).phase == .PARKED || (handedOff(id) && capture(id)?.failureStatus != nil))
    }
    private var started: Bool { running || rows.contains { $0.key != nil } }
    private var unresolved: Bool { running || rows.contains { submit($0.id).snapshot != nil } }
    private var baseline: MeasurementOut? { prev ?? previousReading(prevRows.value ?? [], metric) }

    private func prompt(_ row: DayRowDraft) -> String? {
        let at = dayRowInstant(row, date: date, zone: displayZone()) ?? clock.wallMs()
        return measurementSoftPrompt(metric, parseNumber(row.value), paired ? parseNumber(row.value2) : nil, unit, baseline, at, row.value)
    }

    private func bodyJson(for row: DayRowDraft) throws -> String {
        let trimmed = unit.trimmingCharacters(in: .whitespacesAndNewlines)
        let instant = dayRowInstant(row, date: date, zone: displayZone())!
        let body = MeasurementCreate(
            member_id: memberId, metric_type: metric, value: parseNumber(row.value)!, value2: paired ? parseNumber(row.value2) : nil,
            unit: trimmed.isEmpty ? nil : trimmed,
            measured_at: ISO8601DateFormatter().string(from: Date(timeIntervalSince1970: Double(instant) / 1000)), source: "manual",
            custom_metric: metric == "other" ? customMetric?.trimmingCharacters(in: .whitespacesAndNewlines) : nil,
            notes: row.notes.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : row.notes)
        return String(decoding: try JSONEncoder().encode(body), as: UTF8.self)
    }

    /// Validates every unsent row, then sends rows one at a time in order; stops at the first one
    /// that is not confirmed or durably queued. TWIN: Android `runDay`.
    private func runDay() {
        guard !running else { return }
        if metric == "other" && (customMetric ?? "").trimmingCharacters(in: .whitespaces).isEmpty {
            errors = ["": "Enter a measurement name."]; return
        }
        let now = clock.wallMs()
        var found: [String: String] = [:], acked: Set<String> = []
        for row in rows where !handedOff(row.id) && !submit(row.id).editsLocked {
            if let error = dayRowError(row, date: date, metric: metric, unit: unit, paired: paired, zone: displayZone(), nowMs: now) {
                found[row.id] = error; continue
            }
            if prompt(row) != nil && !row.softAck { acked.insert(row.id) }
        }
        errors = found
        guard found.isEmpty else { return }
        if !acked.isEmpty {
            rows = rows.map { var r = $0; if acked.contains(r.id) { r.softAck = true }; return r }
            return
        }
        running = true
        let order = rows
        Task { @MainActor in
            defer { running = false }
            for row in order {
                if handedOff(row.id) { continue }
                // A row awaiting history review is skipped, never resent and never a wall for
                // the rows after it. TWIN: Android/web day sheets.
                if submit(row.id).phase == .PARKED { continue }
                guard formWriteCurrentOwner() else { break }
                var entry = submit(row.id)
                let proposed: WriteSnapshot
                do {
                    if let held = entry.snapshot, entry.editsLocked { proposed = held }
                    else {
                        let json = try bodyJson(for: row)
                        proposed = WriteSnapshot(owner: owner, bodyJson: json, key: entry.snapshot?.key ?? entry.key,
                            capturedAtEpochMs: entry.snapshot?.capturedAtEpochMs ?? clock.wallMs())
                    }
                } catch { break }
                guard let frozen = entry.begin(snapshot: proposed, clock: clock) else {
                    store[owner, row: slot(row.id)] = entry
                    if entry.phase == .PARKED { continue }
                    break
                }
                store[owner, row: slot(row.id)] = entry
                if let i = rows.firstIndex(where: { $0.id == row.id }), rows[i].key == nil { rows[i].key = frozen.key }
                let attempt = entry.attempt
                let result = await runFormWrite(snapshot: frozen) { sending in
                    try await submitMeasurement(repo, sending, idempotencyKey: sending.key)
                }
                guard !Task.isCancelled, formWriteCurrent(frozen, repo: repo) else { store.clear(frozen.owner, row: slot(row.id)); break }
                guard store.settle(frozen, row: slot(row.id), attempt: attempt, result) else { break }
                guard let outcome = result.outcome, result.error == nil else {
                    if submit(row.id).phase == .PARKED { continue }
                    break
                }
                if let i = rows.firstIndex(where: { $0.id == row.id }) { rows[i].outcome = outcome }
                onReadingSaved()
            }
        }
    }

    /// A finished or abandoned (nothing unresolved) sheet starts afresh next time.
    private func forget() {
        for row in rows { store.clear(owner, row: slot(row.id)) }
        memory.dayRows[memoryKey] = nil
        memory.dayDates[memoryKey] = nil
    }

    private func formWriteCurrentOwner() -> Bool {
        repo.tokens.refreshOwner()?.generation == owner.epoch && (repo.sessionUserId.map { $0 == owner.userId } ?? true)
    }

    var body: some View {
        let confirmed = rows.filter { isConfirmed($0.id) }.count
        let queued = rows.filter { isQueued($0.id) }.count
        let review = rows.filter { needsReview($0.id) }.count
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        Text(prettyMetric(metric, customMetric) + (unit.isEmpty ? "" : " · \(unit)"))
                            .font(.headline).accessibilityAddTraits(.isHeader)
                        DateField("Date", value: date, max: isoDate(Date(), in: displayZone())) { date = $0 }
                            .disabled(started)
                        if let message = errors[""] { WriteErrorText(message: message) }
                        Text(DECIMAL_HINT).font(.caption).foregroundStyle(Color.brandMutedFg)
                        ForEach(Array(rows.enumerated()), id: \.element.id) { index, row in
                            rowView(index, row, onRetry: runDay)
                        }
                        if started {
                            Text(measurementDaySummary(total: rows.count, confirmed: confirmed, queued: queued, needsReview: review))
                                .accessibilityAddTraits(.updatesFrequently)
                        }
                        Button("Add row") { rows.append(DayRowDraft(id: UUID().uuidString)) }
                            .frame(minHeight: 44).disabled(started || rows.count >= MAX_DAY_READINGS)
                        if rows.allSatisfy({ handedOff($0.id) }) {
                            Button("Done") { forget(); onDone() }.buttonStyle(.borderedProminent).frame(minHeight: 44)
                        } else {
                            Button(rows.contains { $0.softAck && !handedOff($0.id) } ? "Save readings anyway" : "Save readings", action: runDay)
                                .buttonStyle(.borderedProminent).frame(minHeight: 44).disabled(running)
                                .accessibilityIdentifier("measurement-day-save")
                        }
                        Button("Enter one reading", action: onSingle).frame(minHeight: 44).disabled(started)
                        // The importer is reachable offline too; uploading itself needs a connection.
                        if let importRoute {
                            Button("Import readings from a file") { if unresolved { leaving = importRoute } else { onImport(importRoute) } }
                                .frame(minHeight: 44)
                        } else {
                            MutedText(IMPORT_UNAVAILABLE)
                        }
                    }.padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Enter several readings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { if unresolved { leaving = "" } else { forget(); onDismiss() } }
                }
            }
        }
        .confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: Binding(get: { leaving != nil }, set: { if !$0 { leaving = nil } }), titleVisibility: .visible) {
            Button("Leave form", role: .destructive) {
                let to = leaving; leaving = nil
                if to == "" { onDismiss() } else if let to { onImport(to) }
            }
            Button("Keep editing", role: .cancel) { leaving = nil }
        } message: { Text("Check your saved history before starting a new entry.") }
        .interactiveDismissDisabled(unresolved)
        .onAppear {
            if rows.isEmpty { rows = [DayRowDraft(id: UUID().uuidString)] }
            if memory.dayDates[memoryKey] == nil { date = initialDate }
        }
        .observeCaptures(repo, captures, memoryKey)
        .loadTask(id: "\(memberId)|\(metric)|day-prev|\(displayZone().identifier)", into: $prevRows) {
            guard prev == nil, hasJumpRule(metric) else { return [] }
            return try await repo.api.measurements(familyId, memberId: memberId, metricType: metric, limit: 1)
        }
    }

    /// One row's controls. Retry resumes the sheet's one cursor ([onRetry] is `runDay`).
    @ViewBuilder private func rowView(_ index: Int, _ row: DayRowDraft, onRetry: @escaping () -> Void) -> some View {
        let entry = submit(row.id)
        let locked = running || handedOff(row.id) || entry.editsLocked
        let options = measurementTimeOptions(date: date, time: row.time, zone: displayZone())
        let update: (@escaping (inout DayRowDraft) -> Void) -> Void = { change in
            if let i = rows.firstIndex(where: { $0.id == row.id }) { change(&rows[i]) }
            errors[row.id] = nil
        }
        VStack(alignment: .leading, spacing: 8) {
            Text("Reading \(index + 1)").font(.subheadline.weight(.semibold)).accessibilityAddTraits(.isHeader)
            if isConfirmed(row.id) { Text("Saved") }
            else if needsReview(row.id) { Text("Needs review") }
            else if isQueued(row.id) { Text(READING_SAVED_ON_DEVICE) }
            Group {
                TimeField("Time", value: row.time) { t in update { $0.time = t; $0.offsetAt = nil; $0.softAck = false } }
                if options.count == 2 {
                    ChipRow(options: options.map { (String($0.instantMs), "\(fmtTime($0.time)) \(utcOffsetLabel($0.offsetMinutes))") },
                            selected: row.offsetAt.map(String.init) ?? "") { sel in update { $0.offsetAt = Int64(sel) } }
                        .accessibilityLabel("Time offset")
                }
                DecimalField(paired ? "Systolic" : "Value", text: Binding(get: { row.value }, set: { raw in
                    if measurementValueAllowed(metric, raw) { update { $0.value = raw; $0.softAck = false } }
                }), placeholder: "Tap to enter", enabled: !locked, showHint: false) { _, _ in }
                if paired {
                    DecimalField("Diastolic", text: Binding(get: { row.value2 }, set: { raw in
                        if measurementValueAllowed(metric, raw) { update { $0.value2 = raw; $0.softAck = false } }
                    }), placeholder: "Tap to enter", enabled: !locked, showHint: false) { _, _ in }
                }
                MultilineField("Notes", text: Binding(get: { row.notes }, set: { n in update { $0.notes = n } }), minLines: 1)
            }.disabled(locked)
            if let message = errors[row.id] { WriteErrorText(message: message) }
            if row.softAck && !handedOff(row.id), let note = prompt(row) {
                Text(note).font(.footnote).foregroundStyle(toneColor(Tone.OCHRE))
            }
            // A row the queue now owns is excluded from form Retry (Retry sync lives in the shell).
            if !handedOff(row.id) {
                FormActionMessage(error: entry.error, onRetry: entry.canRetry ? onRetry : nil,
                                  retryEnabled: !running, failureRevision: entry.failureRevision)
            }
            if entry.snapshot == nil && entry.attempt == 0 && rows.count > 1 && !started {
                Button("Remove reading \(index + 1)") { rows.removeAll { $0.id == row.id }; store.clear(owner, row: slot(row.id)) }
                    .frame(minHeight: 44)
            }
        }
        .padding(12)
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.brandBorder))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Reading \(index + 1)")
        .accessibilityIdentifier("measurement-day-row-\(index + 1)")
    }
}
