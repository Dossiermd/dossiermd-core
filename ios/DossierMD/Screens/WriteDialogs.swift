import SwiftUI

// Port of android ui/WriteDialogs.kt — the canonical Add/Edit event + medical-record form
// dialogs, PLUS AddRelationshipDialog (from ui/PeopleDialogs.kt, homed here per the port
// plan). The small shared helpers the Kotlin file also defines (today/ChipRow/MultiChipRow/
// field→Field/ToggleRow/DeleteRow) already live in UI/Common.swift (see its header) — they
// are NOT redefined here.
//
// Presentation: Compose `AlertDialog` forms → `.sheet` content views (PORTING.md); each
// dialog carries its own Cancel / Save chrome so callers just present it.

private func label(_ value: String) -> String {
    let s = value.replacingOccurrences(of: "_", with: " ")
    guard let first = s.first else { return s }
    return String(first).uppercased() + String(s.dropFirst())
}

fileprivate extension String {
    /// Kotlin `.trim().ifBlank { null }`.
    var blankToNil: String? {
        let t = trimmed
        return t.isEmpty ? nil : t
    }
}

/// ONE create form's `Idempotency-Key` and submit state.
///
/// Held with the form's fields above sheet presentation, so hiding or navigating away retains
/// the same attempt. Owner/session teardown or an explicit reviewed reset retires it. A retry after a lost response
/// replays the first create instead of filing a second person, record or edge. Editing a field
/// does NOT rotate it; a one-tap create keys on its tap target and drops its `CreateSubmit` once
/// the create has landed. A UUID is inside the backend's `^[A-Za-z0-9_-]{8,64}$`.
///
/// Twin of Android `rememberCreateKey` (ui/WriteDialogs.kt) plus the busy guard and error of
/// `FormWriteState` — bounded through `runFormWrite` (UI/WriteSubmit.swift), FORM_WRITE like Android.
struct CreateSubmit {
    private(set) var key = UUID().uuidString
    private(set) var saving = false
    private(set) var error: String?
    // TWIN: Android FormWriteState (saved with the draft on recreation); SwiftUI retains this
    // value with the fields in @State across rotation. Legacy begin/end stay source-compatible.
    private(set) var snapshot: WriteSnapshot?
    private(set) var phase = WritePhase.EDITING
    private(set) var failureRevision = 0
    /// The failure that ended the last keyed send (nil after a landed one). A host that must act on
    /// the CAUSE of a spent or unknown outcome reads it — the stock dialog's server sentence, since a
    /// spent key shows the fixed `KEYED_WRITE_SPENT`. TWIN: Android FormWriteState `lastFailure`.
    private(set) var lastFailure: Error?
    /// Which send is the live one: moves at every begin, hide and clear, so a hidden or superseded
    /// send's late answer can never settle a restored attempt or its Retry ([settle]).
    /// TWIN: Android FormWriteState `version` / web useFormWrite scope `version`.
    private(set) var attempt = 0
    /// A key-only send (`sendEdit`) may be stored, in whole or part: no answer came, or only
    /// part was refused. Its fields stay as sent and leaving the sheet reads again.
    private(set) var maybeStored = false
    private var uncertain = false
    private var correctable = false
    private var lastWall: Int64?
    private var startedMono: Int64 = 0
    private var initialAge: Int64 = 0
    var editsLocked: Bool { snapshot != nil && (saving || uncertain || !correctable) }
    /// The attempt is kept and can be sent again, whether or not its fields are locked. For a write
    /// with nothing to correct (a one-tap entry, a chosen file), whose Retry stays after every refusal.
    var canReplay: Bool { !saving && snapshot != nil && (phase == .FAILED || phase == .UNKNOWN) }
    /// Whether a form offers Retry, which resends the attempt as it was sent: only while the fields
    /// are locked to it. After a refusal that unlocked them, the form's own button sends what they show
    /// now, under the same key. TWIN: web FormWriteError / Android FormWriteState.canRetry.
    var canRetry: Bool { canReplay && editsLocked }

    mutating func begin(snapshot proposed: WriteSnapshot, clock: RetryClock = .system) -> WriteSnapshot? {
        guard !saving, phase != .PARKED else { return nil }
        if let previous = snapshot {
            guard previous.owner == proposed.owner else { clear(); return nil }
            if correctable && !uncertain {
                snapshot = WriteSnapshot(owner: previous.owner, bodyJson: proposed.bodyJson, key: previous.key, capturedAtEpochMs: previous.capturedAtEpochMs, upload: proposed.upload)
            }
        } else {
            snapshot = proposed; key = proposed.key
            startedMono = clock.monotonicMs()
            initialAge = max(0, clock.wallMs() - proposed.capturedAtEpochMs)
        }
        let now = clock.wallMs(), elapsed = clock.monotonicMs() - startedMono
        if OfflinePolicy.retryBlockReason(snapshot?.capturedAtEpochMs, lastWall, now,
            elapsed < 0 ? -1 : initialAge + elapsed, maxAgeMs: OfflinePolicy.FORM_RETRY_MAX_AGE_MS) != nil {
            phase = .PARKED; error = KEYED_WRITE_EXPIRED; failureRevision += 1
            return nil
        }
        lastWall = now; saving = true; error = nil; lastFailure = nil; phase = .SUBMITTING; attempt += 1
        return snapshot
    }

    /// The shared late-answer guard: applies [result] only when it answers THIS attempt's live send
    /// ([frozen] and the [attempt] read right after `begin`) and returns whether it did. A host runs
    /// its after-answer side effects (close, refresh, receipt) only on true.
    @discardableResult
    mutating func settle(frozen: WriteSnapshot, attempt sent: Int, result: FormWriteResult) -> Bool {
        guard saving, snapshot == frozen, attempt == sent else { return false }
        end(outcome: result.outcome, error: result.error, fallback: result.fallback, failureMessage: result.failureMessage)
        return true
    }

    mutating func end(outcome: QuickLogOutcome?, error failure: Error?, fallback: String? = nil,
        failureMessage: ((Error, String) -> String)? = nil) {
        guard saving, snapshot != nil else { return }
        saving = false
        lastFailure = failure
        if let outcome, failure == nil {
            phase = outcome == .SYNCED ? .CONFIRMED : .QUEUED
            snapshot = nil; key = UUID().uuidString; error = nil
            uncertain = false; correctable = false; lastWall = nil
            return
        }
        guard let failure else { return }
        let api = failure as? ApiError
        let local = failure is CaptureStorageError
        let knownOffline = failure is KnownOfflineError
        let refused = failure as? LocalWriteRefusal
        // Part of the attempt is stored: definite, but locked with Retry (never correctable).
        let partial = failure as? PartialWriteRefusal
        // Only DossierMD's own JSON 404/409 spends the key; a gateway's page with that status says
        // nothing about the write, so its outcome is unknown (Retry). TWIN: Android FormWriteState.
        // An exact quota refusal stored nothing (the server rolled the key's reservation
        // back): never spent, the values stay editable under the same key.
        // TWIN: web useFormWrite ↔ Android FormWriteState.
        let quota = quotaRefusalOf(failure) != nil
        // A possible duplicate medication: the server reads its receipt for this key first, so
        // reaching the review proves that no attempt under the key stored anything, a lost one
        // included. TWIN: web useFormWrite ↔ Android FormWriteState.
        let duplicate = isDuplicateRefusal(failure)
        if duplicate { uncertain = false }
        let spent = !quota && !duplicate && OfflinePolicy.isApiRejection(failure, statusCodes: [404, 409])
        let gatewayAnswer = api.map { [404, 409].contains($0.status) } == true && !spent && !quota && !duplicate
        let unknown = !local && !knownOffline && refused == nil && partial == nil
            && (api == nil || gatewayAnswer || OfflinePolicy.isUnreachable(failure))
        uncertain = uncertain || unknown
        correctable = !uncertain && (local || knownOffline || refused != nil || quota || duplicate || api?.status == 422)
        if spent {
            phase = .PARKED; error = savedRegimenEntry(failure) == nil ? KEYED_WRITE_SPENT : REGIMEN_INTENT_CHANGED
        } else if uncertain {
            phase = .UNKNOWN; error = KEYED_WRITE_UNKNOWN
        } else {
            phase = .FAILED
            error = local ? "Could not save on this device. Your details are still here."
                : refused?.message ?? partial?.message
                ?? (failureMessage ?? friendlyWriteError)(failure, fallback ?? "Couldn't save the reading.")
        }
        failureRevision += 1
    }

    // TWIN: web useFormWrite / Android FormWriteState. Review never sends a replacement.
    mutating func startNewAfterReview() {
        guard !saving, phase == .PARKED else { return }
        clear()
    }

    /// Back to editing after a correctable refusal: the key is kept, the refusal is answered.
    mutating func reopen() {
        guard !saving, snapshot != nil, correctable else { return }
        phase = .EDITING; error = nil; lastFailure = nil
    }

    mutating func clear() {
        key = UUID().uuidString; saving = false; error = nil; lastFailure = nil; snapshot = nil; phase = .EDITING
        uncertain = false; correctable = false; lastWall = nil; attempt += 1
    }

    /// This submit's key, or nil while the previous submit is still in flight: a second tap on
    /// Save must not race the first.
    mutating func begin() -> String? {
        guard !saving else { return nil }
        saving = true
        error = nil
        attempt += 1
        return key
    }

    /// The submit settled: nil on success, otherwise what to show. The key stays for the retry.
    mutating func end(_ error: String?) {
        saving = false
        self.error = error
    }

    /// The late-answer guard for the key-only [begin()] (an edit or delete, no snapshot): applies
    /// [failure] only when it answers THIS attempt's live send ([attempt] read right after `begin`)
    /// and returns whether it did. A host runs its after-answer side effects only on true; a send
    /// hidden by a person switch (its entry dropped or superseded) is ignored — the canonical rule.
    @discardableResult
    mutating func settle(attempt sent: Int, error failure: String?, maybeStored stored: Bool = false) -> Bool {
        guard saving, snapshot == nil, attempt == sent else { return false }
        end(failure)
        // A later definite refusal says nothing about an earlier send that had no answer.
        maybeStored = failure != nil && (maybeStored || stored)
        return true
    }

    /// A definitive refusal spent the key. Keep the fields and busy state until the write settles.
    mutating func dropKey() { key = UUID().uuidString }

    /// Hides this attempt (a person switch, or its form leaving the screen). Canonical rule on all
    /// three clients: a send still on the wire cannot report to a hidden owner, so it becomes
    /// UNKNOWN and its late answer is ignored ([attempt] moves); Retry resends the same key and
    /// bytes and the server's replay settles it. TWIN: web useFormWrite parking / Android
    /// FormWriteState.hide.
    mutating func parkForPersonSwitch() {
        guard saving, snapshot != nil else { return }
        saving = false; uncertain = true; correctable = false; attempt += 1
        phase = .UNKNOWN; error = KEYED_WRITE_UNKNOWN; failureRevision += 1
    }
}

// The form dialogs' sheet chrome is the shared `DialogSheet` (UI/DialogSheet.swift),
// one copy with the nutrition dialogs'.

// --- Add / edit event ------------------------------------------------------

private let EVENT_TYPES: [(String, String)] = [
    "appointment", "test", "screening", "vaccination", "treatment",
    "review", "medication", "measurement", "class", "other",
].map { ($0, label($0)) }
private let RECUR_UNITS: [(String, String)] = ["day", "week", "month", "year"].map { ($0, label($0)) }

// Mon=0 … Sun=6 (Python/back-end weekday convention) — matches the web AddEventDialog.
private let WEEKDAYS: [(Int, String)] = [
    (0, "Mon"), (1, "Tue"), (2, "Wed"), (3, "Thu"), (4, "Fri"), (5, "Sat"), (6, "Sun"),
]

private func parseWeekdays(_ csv: String?) -> Set<Int> {
    Set(
        (csv ?? "").split(separator: ",")
            .compactMap { Int($0.trimmingCharacters(in: .whitespaces)) }
            .filter { (0...6).contains($0) }
    )
}

/// The create key of each person a several-people booking is for: the one [held] from an earlier
/// submit, else a fresh one. Only [members] are returned, so a deselected person is not booked;
/// the dialog keeps its held keys, so reselecting them re-sends theirs. Twin of Android
/// ClassBookingDialog's `keys.getOrPut(member_id) { newCreateKey() }`.
func memberCreateKeys(_ held: [String: String], for members: [String]) -> [String: String] {
    Dictionary(uniqueKeysWithValues: members.map { ($0, held[$0] ?? UUID().uuidString) })
}

struct AddEventDialog: View {
    let tokens: TokenStore
    var writeOwner: WriteOwner? = nil
    @ObservedObject private var offlineState = OfflineState.shared
    var isPresented: Binding<Bool>?
    var onAcknowledged: (() -> Void)?
    let members: [MemberDto]
    let defaultMemberId: String?
    let onDismiss: () -> Void
    /// Saves under this form's create key and closes the sheet itself on success. A throw keeps
    /// the sheet open as typed, with the reason, and the retry re-sends the same key. An edit is a
    /// PATCH and ignores the key.
    let onSave: @MainActor (EventCreate, _ createKey: String) async throws -> Void
    var existing: EventOut? = nil
    var onDelete: (() -> Void)? = nil
    var defaultType: String = "appointment"
    // A fresh reminder the person words themselves. Ignored in edit, which reads the event.
    var customReminder: Bool = false
    // Book a fresh event for several people at once — the base event is created once per
    // selected member (each gets its own reminder + resolves separately). Ignored in edit.
    var allowMultipleMembers: Bool = false
    /// Several people: each selected member's id → its own create key, kept across retries. A
    /// throw keeps the sheet open; the caller re-sends only the bookings it has no answer for.
    var onSaveMembers: (@MainActor ([String: String], EventCreate) async throws -> Void)? = nil

    // Inbox draft collection: only Title/Date/Time/Location, returned locally by onSave.
    // Existing edits win. Twins: web AddEventDialog + Android ui/WriteDialogs.kt draft mode.
    var draft: EventCreate? = nil
    var draftTimeZoneNote: String? = nil
    private var draftMode: Bool { existing == nil && draft != nil }

    @State private var memberId: String
    @State private var selectedMembers: Set<String>
    @State private var type: String
    // A custom reminder: its type is fixed, and it needs a title.
    // TWIN: web AddEventDialog.tsx ↔ Android ui/WriteDialogs.kt AddEventDialog.
    @State private var custom: Bool
    @State private var metric: String
    @State private var customMetric: String
    @State private var date: String
    @State private var time: String
    @State private var adoptZone = false
    @State private var title: String
    @State private var notes: String
    @State private var location: String
    @State private var reminder: String
    @State private var repeatEvery: String
    @State private var repeatUnit: String
    @State private var weekdays: Set<Int>
    // Ends: "never" | "on" (a date) | "after" (N occurrences). Seeded from the event.
    @State private var endMode: String
    @State private var endDate: String
    @State private var endCount: String
    // The create key, busy guard and last error. A keyed single-person create lives in the
    // session's CreateSubmitStore (a person switch hides it, returning
    // restores it with the same key and reseeds the fields). A multi-person booking (its children's
    // keys live below) and a local draft keep theirs in @State, cleared on a switch as before.
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    @State private var localSubmit = CreateSubmit()
    private var storeOwner: WriteOwner? { allowMultipleMembers || draftMode ? nil : writeOwner }
    private var submitRow: String { existing?.id ?? "" }
    private var submit: CreateSubmit {
        get { storeOwner.map { submitStore[$0, row: submitRow] } ?? localSubmit }
        nonmutating set {
            if let owner = storeOwner { submitStore[owner, row: submitRow] = newValue } else { localSubmit = newValue }
        }
    }
    /// The shared late-answer guard for whichever home holds the attempt.
    private func settle(_ frozen: WriteSnapshot, _ attempt: Int, _ result: FormWriteResult) -> Bool {
        if storeOwner != nil { return submitStore.settle(frozen, row: submitRow, attempt: attempt, result) }
        return localSubmit.settle(frozen: frozen, attempt: attempt, result: result)
    }
    // Several people: one create key per person, minted at their first submit (`memberCreateKeys`).
    @State private var memberKeys: [String: String] = [:]
    @State private var memberSubmits: [String: CreateSubmit] = [:]
    @State private var childAttempts: [String: WriteSnapshot] = [:]
    @State private var frozenMembers: [String] = []
    @State private var completedMembers: Set<String> = []

    init(
        members: [MemberDto],
        defaultMemberId: String?,
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (EventCreate, _ createKey: String) async throws -> Void,
        existing: EventOut? = nil,
        onDelete: (() -> Void)? = nil,
        defaultType: String = "appointment",
        customReminder: Bool = false,
        allowMultipleMembers: Bool = false,
        onSaveMembers: (@MainActor ([String: String], EventCreate) async throws -> Void)? = nil,
        draft: EventCreate? = nil,
        draftTimeZoneNote: String? = nil,
        writeOwner: WriteOwner? = nil,
        isPresented: Binding<Bool>? = nil,
        onAcknowledged: (() -> Void)? = nil,
        tokens: TokenStore
    ) {
        self.tokens = tokens
        self.onAcknowledged = onAcknowledged
        self.isPresented = isPresented
        self.writeOwner = writeOwner
        self.members = members
        self.defaultMemberId = defaultMemberId
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.existing = existing
        self.onDelete = onDelete
        self.defaultType = defaultType
        self.customReminder = customReminder
        self.allowMultipleMembers = allowMultipleMembers
        self.onSaveMembers = onSaveMembers
        self.draft = draft
        self.draftTimeZoneNote = draftTimeZoneNote

        let seedDraft = existing == nil ? draft : nil
        let draftMember = (seedDraft?.member_id).flatMap { $0.isEmpty ? nil : $0 }
        let mid = existing?.member_id ?? draftMember ?? defaultMemberId ?? members.first?.id ?? ""
        _memberId = State(initialValue: mid)
        _selectedMembers = State(initialValue: mid.isEmpty ? [] : [mid])
        let custom = existing.map { $0.event_type == "other" && $0.is_reminder } ?? (customReminder && draft == nil)
        // A fresh reminder starts today, every day.
        let daily = existing == nil && draft == nil && (custom || defaultType == "measurement")
        _custom = State(initialValue: custom)
        _type = State(initialValue: existing?.event_type ?? seedDraft?.event_type ?? (custom ? "other" : defaultType))
        _metric = State(initialValue: existing?.metric_type ?? "weight")
        _customMetric = State(initialValue: existing?.custom_metric ?? "")
        _date = State(initialValue: existing?.scheduled_for ?? seedDraft?.scheduled_for ?? today())
        _time = State(initialValue: existing?.scheduled_time ?? seedDraft?.scheduled_time ?? "")
        _title = State(initialValue: existing?.title ?? seedDraft?.title ?? "")
        _notes = State(initialValue: existing?.notes ?? seedDraft?.notes ?? "")
        _location = State(initialValue: existing?.location ?? seedDraft?.location ?? "")
        _reminder = State(initialValue: String(existing?.reminder_days_before ?? seedDraft?.reminder_days_before ?? 7))
        _repeatEvery = State(initialValue: (existing?.recurrence_interval).map(String.init) ?? (daily ? "1" : ""))
        _repeatUnit = State(initialValue: existing?.recurrence_unit ?? (daily ? "day" : "week"))
        _weekdays = State(initialValue: parseWeekdays(existing?.recurrence_weekdays))
        let mode: String
        if existing?.recurrence_until != nil {
            mode = "on"
        } else if existing?.recurrence_count != nil {
            mode = "after"
        } else {
            mode = "never"
        }
        _endMode = State(initialValue: mode)
        _endDate = State(initialValue: existing?.recurrence_until ?? "")
        _endCount = State(initialValue: (existing?.recurrence_count).map(String.init) ?? "10")
    }

    // The base event is created once per selected member in multi mode.
    private var multiMember: Bool { allowMultipleMembers && existing == nil && !draftMode }
    private var isMeasurement: Bool { type == "measurement" && !draftMode }
    private var isReminder: Bool { isMeasurement || custom }
    // Opened from the Reminders screen: the type is fixed.
    private var reminderMode: Bool { existing == nil && defaultType == "measurement" && isMeasurement }
    // A measurement reminder can fall back to an auto title ("Measure Weight").
    private var hasMember: Bool { multiMember ? !selectedMembers.isEmpty : !memberId.isEmpty }
    private var valid: Bool {
        (draftMode || hasMember) && !date.trimmed.isEmpty && (!title.trimmed.isEmpty || isMeasurement)
            // An oversized field is refused locally (inline error below it), nothing is sent.
            && ![title, notes, location].contains { clinicalTextTooLarge($0) }
    }

    private var dialogTitle: String {
        if draftMode { return "Edit event" }
        switch (existing == nil, isReminder) {
        case (true, true): return "Add a reminder"
        case (true, false): return "Add event"
        case (false, true): return "Edit reminder"
        case (false, false): return "Edit event"
        }
    }

    private func save() {
        guard valid, networkFormBlockReason(offline: offlineState.offline, localOnly: draftMode) == nil else { return }
        guard !submit.editsLocked else { return }
        let every = Int(repeatEvery.trimmed)
        let repeats = every != nil
        var finalTitle = title.trimmed
        if finalTitle.isEmpty && isMeasurement {
            let what = metric == "other"
                ? (customMetric.trimmed.isEmpty ? "reading" : customMetric.trimmed)
                : prettyMetric(metric, nil)
            finalTitle = "Measure \(what)"
        }
        let base = EventCreate(
            member_id: multiMember ? (selectedMembers.first ?? "") : memberId,
            event_type: type,
            is_reminder: custom ? true : nil,
            scheduled_for: date.trimmed,
            scheduled_time: time.blankToNil,
            timezone: eventTimezone(time, existing: existing, adopt: adoptZone),
            title: finalTitle,
            notes: notes.blankToNil,
            location: location.blankToNil,
            recurrence_interval: every,
            recurrence_unit: repeats ? repeatUnit : nil,
            // Weekday CSV is weekly-only; empty set = use the start day.
            recurrence_weekdays: (repeats && repeatUnit == "week" && !weekdays.isEmpty)
                ? weekdays.sorted().map(String.init).joined(separator: ",")
                : nil,
            recurrence_until: (repeats && endMode == "on") ? endDate.blankToNil : nil,
            recurrence_count: (repeats && endMode == "after") ? Int(endCount.trimmed) : nil,
            // A reminder fires on the day itself, so no days before.
            reminder_days_before: isReminder ? 0 : (Int(reminder.trimmed) ?? 7),
            metric_type: isMeasurement ? metric : nil,
            custom_metric: (isMeasurement && metric == "other") ? customMetric.blankToNil : nil
        )
        guard let writeOwner, existing == nil, !draftMode else {
            guard let key = submit.begin() else { return }
            let owner = storeOwner, attempt = submit.attempt
            Task { @MainActor in
                let message = await runFormWrite(key: key, failure: "Could not save this event. Try again.") { key in try await onSave(base, key) }
                // A send hidden by a person switch is ignored (canonical rule).
                if let owner { submitStore.settle(owner, row: submitRow, attempt: attempt, error: message) }
                else { localSubmit.settle(attempt: attempt, error: message) }
            }
            return
        }
        do {
            // TWIN: Android ClassBookingDialog / web AddEventDialog. Correct only unfinished
            // children after a definite refusal; keep their original targets, keys and ages.
            if multiMember {
                if frozenMembers.isEmpty { frozenMembers = selectedMembers.sorted() }
                let capturedAt = RetryClock.system.wallMs()
                for id in frozenMembers where !completedMembers.contains(id) {
                    let previous = childAttempts[id]
                    var childBody = base; childBody.member_id = id
                    let childOwner = WriteOwner(epoch: writeOwner.epoch, userId: writeOwner.userId,
                        familyId: writeOwner.familyId, subjectId: id, endpoint: writeOwner.endpoint)
                    childAttempts[id] = WriteSnapshot(owner: previous?.owner ?? childOwner,
                        bodyJson: String(decoding: try JSONEncoder().encode(childBody), as: UTF8.self),
                        key: previous?.key ?? UUID().uuidString, capturedAtEpochMs: previous?.capturedAtEpochMs ?? capturedAt)
                }
            }
            let proposed = try formWriteSnapshot(base, owner: writeOwner, submit: submit)
            dispatch(proposed)
        } catch { submit.end(formWriteFailureMessage(error, "Could not prepare this event.")) }
    }

    private func dispatch(_ proposed: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposed) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            guard submit.snapshot == frozen, writeOwner == frozen.owner else { return }
            let result: FormWriteResult
            if multiMember, let onSaveMembers {
                var failure: Error?
                for id in frozenMembers where !completedMembers.contains(id) {
                    do {
                        guard let proposal = childAttempts[id] else { throw CancellationError() }
                        var child = memberSubmits[id] ?? CreateSubmit()
                        guard let attempt = child.begin(snapshot: proposal) else { failure = CancellationError(); break }
                        memberSubmits[id] = child
                        let childResult = await runFormWrite(snapshot: attempt) { snapshot in
                            let body = try JSONDecoder().decode(EventCreate.self, from: Data(snapshot.bodyJson.utf8))
                            try await onSaveMembers([id: snapshot.key], body)
                            return .SYNCED
                        }
                        guard submit.snapshot == frozen, writeOwner == frozen.owner else { return }
                        memberSubmits[id]?.end(outcome: childResult.outcome, error: childResult.error)
                        if let error = childResult.error { failure = error; break }
                        completedMembers.insert(id)
                    } catch { failure = error; break }
                }
                result = FormWriteResult(outcome: failure == nil ? .SYNCED : nil, error: failure)
            } else {
                result = await runFormWrite(snapshot: frozen) { snapshot in
                    let body = try JSONDecoder().decode(EventCreate.self, from: Data(snapshot.bodyJson.utf8))
                    try await onSave(body, snapshot.key)
                    return .SYNCED
                }
            }
            // A send hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard writeOwner == frozen.owner, settle(frozen, attempt, result) else { return }
            if result.outcome != nil && result.error == nil {
                onAcknowledged?()
                if multiMember { onDismiss() }
            }
        }
    }

    /// A restored single-person create shows exactly what it sent.
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard storeOwner != nil, let sent = try? snapshot.decoded(EventCreate.self) else { return false }
        memberId = sent.member_id; selectedMembers = sent.member_id.isEmpty ? [] : [sent.member_id]
        type = sent.event_type; custom = sent.is_reminder == true; metric = sent.metric_type ?? "weight"; customMetric = sent.custom_metric ?? ""
        date = sent.scheduled_for; time = sent.scheduled_time ?? ""; title = sent.title
        notes = sent.notes ?? ""; location = sent.location ?? ""; reminder = String(sent.reminder_days_before)
        repeatEvery = sent.recurrence_interval.map(String.init) ?? ""; repeatUnit = sent.recurrence_unit ?? "week"
        weekdays = parseWeekdays(sent.recurrence_weekdays)
        endMode = sent.recurrence_until != nil ? "on" : (sent.recurrence_count != nil ? "after" : "never")
        endDate = sent.recurrence_until ?? ""; endCount = sent.recurrence_count.map(String.init) ?? "10"
        return true
    }

    private func clearRetainedDraft() {
        submit.clear(); memberSubmits.removeAll(); childAttempts.removeAll(); frozenMembers = []; completedMembers = []; memberKeys.removeAll()
        memberId = defaultMemberId ?? members.first?.id ?? ""; selectedMembers = []
        let daily = customReminder || defaultType == "measurement"
        custom = customReminder; type = customReminder ? "other" : defaultType; metric = "weight"; customMetric = ""; date = isoDate(); time = ""; title = ""; notes = ""; location = ""
        reminder = "7"; repeatEvery = daily ? "1" : ""; repeatUnit = daily ? "day" : "week"; weekdays = []; endMode = "never"; endDate = ""; endCount = ""
        isPresented?.wrappedValue = false
    }

    var body: some View {
        DialogSheet(
            title: dialogTitle,
            valid: valid,
            busy: submit.saving,
            error: submit.error,
            blockedReason: networkFormBlockReason(offline: offlineState.offline, localOnly: draftMode),
            editsLocked: submit.editsLocked,
            unresolved: submit.snapshot != nil,
            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
            failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? {
                submit.startNewAfterReview()
                for id in frozenMembers where !completedMembers.contains(id) {
                    memberSubmits.removeValue(forKey: id); childAttempts.removeValue(forKey: id)
                }
            } : nil,
            onDismiss: onDismiss,
            onSave: save
        ) {
            if let onDelete { DeleteRow(noun: "event", onDelete: onDelete).disabled(submit.saving || offlineState.offline) }
            if !members.isEmpty && existing == nil && !draftMode {
                if multiMember {
                    MutedText("People")
                    MultiChipRow(
                        options: members.map { ($0.id, $0.display_name) },
                        selected: selectedMembers
                    ) { id in
                        if selectedMembers.contains(id) {
                            selectedMembers.remove(id)
                        } else {
                            selectedMembers.insert(id)
                        }
                    }
                    .disabled(!frozenMembers.isEmpty)
                    MutedText("Each person gets their own class booking and reminder.")
                    if !frozenMembers.isEmpty {
                        Text("Booked for \(completedMembers.count) of \(frozenMembers.count)")
                        ForEach(frozenMembers, id: \.self) { id in
                            Text("\(members.first { $0.id == id }?.display_name ?? "Person"): \(completedMembers.contains(id) ? "Booked" : "Not confirmed")")
                        }
                    }
                } else {
                    MutedText("Person")
                    ChipRow(
                        options: members.map { ($0.id, $0.display_name) },
                        selected: memberId
                    ) { memberId = $0 }
                }
            }
            if !reminderMode && !draftMode && !custom {
                MutedText("Type")
                // A medication's reminders come from its own schedule.
                ChipRow(options: EVENT_TYPES.filter { $0.0 != "medication" || existing?.event_type == "medication" }, selected: type) { type = $0 }
            }
            if isMeasurement {
                MutedText("What to record each time")
                ChipRow(
                    options: METRIC_OPTIONS.map { ($0.0, prettyMetric($0.0, nil)) } + [("other", "Other")],
                    selected: metric
                ) { m in
                    metric = m
                    if m != "other" { customMetric = "" }
                }
                if metric == "other" {
                    // Name the exact series (e.g. hydration) so logging it clears
                    // this reminder — and only this reminder.
                    Field("Custom metric name (e.g. hydration)", text: $customMetric)
                }
            }
            Field(isMeasurement ? "Title (optional)" : "Title", text: $title)
            ClinicalTextError(value: title)
            DateField(isReminder ? "Start date" : "Date", value: date) { date = $0 }
            TimeField("Time (optional)", value: time) { time = $0 }
            if isReminder { MutedText("Without a time, it shows all day.") }
            if let zoneNote = existing != nil
                ? proposalZoneNote(existing?.timezone, displayZone().identifier) : draftTimeZoneNote {
                MutedText(zoneNote)
            }
            if let existing, time.trimmed == existing.scheduled_time, reminderZoneMissing(existing) {
                Toggle(adoptZoneLabel(displayZone().identifier), isOn: $adoptZone)
            }
            Field("Location (optional)", text: $location)
            ClinicalTextError(value: location)
            if !draftMode { Field("Notes (optional)", text: $notes); ClinicalTextError(value: notes) }
            if !isReminder && !draftMode { Field("Remind days before", text: $reminder) }
            if !draftMode {
                MutedText("Repeat (optional)")
                Field("Every N (blank = no repeat)", text: $repeatEvery)
                ChipRow(options: RECUR_UNITS, selected: repeatUnit) { repeatUnit = $0 }
                let repeats = Int(repeatEvery.trimmed) != nil
                // Specific weekdays — weekly recurrence only (matches the web form).
                if repeats && repeatUnit == "week" {
                    MutedText("On days (leave empty to use the start day)")
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(WEEKDAYS, id: \.0) { value, short in
                                Chip(label: short, selected: weekdays.contains(value)) {
                                    if weekdays.contains(value) {
                                        weekdays.remove(value)
                                    } else {
                                        weekdays.insert(value)
                                    }
                                }
                            }
                        }
                    }
                }
                // End condition — never / on a date / after N occurrences.
                if repeats {
                    MutedText("Ends")
                    ChipRow(
                        options: [("never", "Never"), ("on", "On date"), ("after", "After N")],
                        selected: endMode
                    ) { endMode = $0 }
                    if endMode == "on" {
                        DateField("End date", value: endDate) { endDate = $0 }
                    } else if endMode == "after" {
                        Field("Occurrences", text: $endCount)
                    }
                }
            }
        }
        .formPresentation(isPresented)
        // A person switch hides a keyed single-person create (CreateSubmitStore) and reseeds the
        // form from the shown person's own; otherwise the form starts afresh as before.
        .retainsCreateSubmit(owner: writeOwner ?? WriteOwner(epoch: nil, userId: "", familyId: "", subjectId: "", endpoint: "events/unkeyed"),
                             row: submitRow, onShow: { restored in
            if let restored, reseed(from: restored) { return }
            clearRetainedDraft()
        }, onAppearRestored: { _ = reseed(from: $0) })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: tokens).receive(on: DispatchQueue.main)) { _ in clearRetainedDraft() }
    }
}

// --- Add / edit medical record ---------------------------------------------

private let RECORD_TYPES: [(String, String)] = [
    "condition", "medication", "allergy", "intolerance", "procedure",
    "visit", "incident", "immunization", "lab_result", "note",
].map { ($0, label($0)) }

// The generic "Add record" picker only offers types with no richer dedicated tool —
// allergies/intolerances live on the Allergies screen, medications on the Medications
// screen, labs in Labs (one concept = one home). Twin: web AddRecordDialog GENERIC_RECORD_TYPES.
let GENERIC_RECORD_TYPES = ["condition", "procedure", "visit", "incident", "immunization", "note"]
private let INHERITANCE: [(String, String)] = [
    "autosomal_dominant", "autosomal_recessive", "x_linked",
    "mitochondrial", "multifactorial", "unknown",
].map { ($0, label($0)) }

// Procedure/surgery outcome options (mirror web AddRecordDialog).
private let PROCEDURE_OUTCOMES: [(String, String)] = [
    ("successful", "Successful"),
    ("partial", "Partial"),
    ("complications", "Complications"),
    ("ongoing", "Ongoing"),
]

// Twins: Android ui/WriteDialogs.kt and web AddRecordDialog selection state.
// A read never supplies a choice, including a late answer after scope changes.
struct ConditionCatalogSelection {
    private(set) var concept: ConditionConceptOut?
    private var scope: String?
    init() {}
    private func normalise(_ value: String) -> String {
        value.split(whereSeparator: { $0.isWhitespace || $0 == "\u{FEFF}" }).joined(separator: " ").lowercased()
    }
    mutating func choose(_ concept: ConditionConceptOut, scope: String) { self.concept = concept; self.scope = scope }
    mutating func retain(title: String, scope: String) {
        if self.scope != scope || concept.map({ normalise($0.label) }) != normalise(title) { clear() }
    }
    mutating func clear() { concept = nil; scope = nil }
    func codeFor(_ taxonomy: String) -> String? {
        codeFor(concept, taxonomy: taxonomy)
    }
    func codeFor(_ candidate: ConditionConceptOut?, taxonomy: String) -> String? {
        let code: String?
        switch taxonomy {
        case "icd10": code = candidate?.icd10
        case "snomed": code = candidate?.snomed
        case "loinc": code = candidate?.loinc
        default: code = nil
        }
        guard let code, !code.trimmed.isEmpty else { return nil }
        return code
    }
    // Twins: Android ConditionCatalogSelection.alternatives and web AddRecordDialog conceptItems.
    func alternatives(_ catalog: [ConditionConceptOut], taxonomy: String, retained: RecordOut? = nil) -> [ConditionConceptOut] {
        let currentCode = retained != nil ? retained?.code : codeFor(taxonomy)
        let currentSystem = retained != nil ? retained?.code_system : taxonomy
        return Array(catalog.filter { candidate in
            if candidate.label == concept?.label { return false }
            guard let currentCode, !currentCode.trimmed.isEmpty, currentSystem == taxonomy else { return true }
            return codeFor(candidate, taxonomy: taxonomy) != currentCode
        }.prefix(8))
    }
}

struct AddRecordDialog: View {
    @ObservedObject private var offlineState = OfflineState.shared
    var isPresented: Binding<Bool>?
    let memberId: String
    let repo: DossierMDRepository
    let familyId: String
    @Environment(\.conditionCatalogDelay) private var conditionCatalogDelay
    let session: Session
    let currentSession: () -> Session?
    let onDismiss: () -> Void
    /// Saves under this form's create key and closes the sheet itself on success. A throw keeps
    /// the sheet open as typed, with the reason, and the retry re-sends the same key. An edit is a
    /// PATCH and ignores the key.
    let onSave: @MainActor (RecordCreate, _ createKey: String) async throws -> Void
    var preferredTaxonomy: String = "none"
    var existing: RecordOut? = nil
    var onDelete: (() -> Void)? = nil
    var onRepairCatalogCode: (@MainActor () async throws -> Void)? = nil
    var defaultType: String = "condition"
    // Seed the title on a fresh add — e.g. enabling a condition hub pre-fills the matching
    // condition so it's genuinely one tap. Still fully editable. TWIN: web `defaultTitle`.
    var defaultTitle: String = ""
    var allowedTypes: [String] = GENERIC_RECORD_TYPES
    /// For the "already has this condition" notice. Twin: Android AddRecordDialog `memberName`.
    var memberName: String? = nil
    /// Only the family-history capture seeds a new record as relevant to blood relatives.
    var defaultHereditary: Bool = false
    /// A caller's status line above the fields (the capture's "Relative saved. …").
    var notice: String? = nil

    @State private var type: String
    @State private var title: String
    // Kotlin state name is `body` — renamed: `body` collides with SwiftUI `View.body`.
    @State private var bodyText: String
    // Date precision model (UI/Records.swift): switching precision keeps every typed value.
    @State private var dates: RecordFormState
    // The edit's explicit coding decision (preserve | replace | clear | choice_required).
    @State private var coding: RecordCoding = .preserve
    @FocusState private var titleFocused: Bool
    @State private var ongoing: Bool
    @State private var endedOn: String
    @State private var hereditary: Bool
    @State private var inheritance: String
    // Typed age at onset (UI/RecordOnset.swift); an old record without it reads unknown.
    @State private var onset: OnsetFormState
    // "Keep private": on edit, the record's own flag; on a new record, seeded from the unit's
    // default_private below (mirrors the web AddRecordDialog).
    @State private var keepPrivate: Bool?
    // Twin: Android AddRecordDialog.privacyTouched — the default never overwrites a draft choice.
    @State private var privacyTouched = false
    @State private var dose: String
    @State private var frequency: String
    @State private var route: String
    @State private var intakeTiming: String
    @State private var reaction: String
    @State private var severity: String
    @State private var pattern: String
    // Procedure / surgery structured fields.
    @State private var surgeon: String
    @State private var facility: String
    @State private var bodySite: String
    @State private var outcome: String
    @State private var followUp: String
    // Incident (fall/injury) structured fields.
    @State private var injury: String
    @State private var erVisit: Bool

    // Server-side search as you type (debounced ~280ms, q length >= 2) — see body tasks.
    @State private var debouncedTitle = ""
    @State private var catalog: [ConditionConcept] = []
    @State private var selection = ConditionCatalogSelection()
    @State private var catalogScope = ""
    @State private var catalogQuery = ""
    @State private var catalogFailed = false
    @State private var catalogRetry = 0
    // One condition, once, per person: what they already hold, so a repeat is marked "Already added"
    // (the server refuses it with 409 `condition_exists`). Twins: Android AddRecordDialog, web `held`.
    @State private var heldConditions: [RecordOut] = []
    // The create key, busy guard and last error — in the session's CreateSubmitStore
    // (a person switch hides an unresolved record, returning restores it with the same
    // key and reseeds the fields). An edit keeps its own row (the record id).
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    private var submitRow: String { existing?.id ?? "" }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner, row: submitRow] }
        nonmutating set { submitStore[writeOwner, row: submitRow] = newValue }
    }
    @State private var repairRequested = false
    @State private var repairError: String?
    @State private var repairNeedsReview = false
    @State private var repairTask: Task<Void, Never>?
    @FocusState private var repairFocused: Bool

    init(
        memberId: String,
        repo: DossierMDRepository,
        familyId: String,
        session: Session,
        currentSession: @escaping () -> Session?,
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (RecordCreate, _ createKey: String) async throws -> Void,
        preferredTaxonomy: String = "none",
        existing: RecordOut? = nil,
        onDelete: (() -> Void)? = nil,
        onRepairCatalogCode: (@MainActor () async throws -> Void)? = nil,
        defaultType: String = "condition",
        defaultTitle: String = "",
        allowedTypes: [String] = GENERIC_RECORD_TYPES,
        memberName: String? = nil,
        isPresented: Binding<Bool>? = nil,
        defaultHereditary: Bool = false,
        notice: String? = nil
    ) {
        self.isPresented = isPresented
        self.defaultHereditary = defaultHereditary
        self.notice = notice
        self.memberId = memberId
        self.repo = repo
        self.familyId = familyId
        self.session = session
        self.currentSession = currentSession
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.preferredTaxonomy = preferredTaxonomy
        self.existing = existing
        self.onDelete = onDelete
        self.onRepairCatalogCode = onRepairCatalogCode
        self.defaultType = defaultType
        self.defaultTitle = defaultTitle
        self.allowedTypes = allowedTypes
        self.memberName = memberName

        let d = existing?.details ?? [:]
        _type = State(initialValue: existing?.record_type ?? defaultType)
        _title = State(initialValue: existing?.title ?? defaultTitle)
        _bodyText = State(initialValue: existing?.body ?? "")
        // A new record starts at "I don't know" — never today.
        _dates = State(initialValue: recordFormState(existing))
        _ongoing = State(initialValue: existing == nil || existing?.ended_on == nil)
        _endedOn = State(initialValue: existing?.ended_on ?? "")
        _hereditary = State(initialValue: existing?.is_hereditary ?? defaultHereditary)
        _onset = State(initialValue: onsetFormState(existing))
        _inheritance = State(initialValue: existing?.inheritance_pattern ?? "unknown")
        _keepPrivate = State(initialValue: existing?.exclude_from_processing)
        _dose = State(initialValue: d["dose"] ?? "")
        _frequency = State(initialValue: d["frequency"] ?? "")
        _route = State(initialValue: d["route"] ?? "")
        _intakeTiming = State(initialValue: d["intake_timing"] ?? "")
        _reaction = State(initialValue: d["reaction"] ?? "")
        _severity = State(initialValue: d["severity"] ?? "")
        _pattern = State(initialValue: d["pattern"] ?? "")
        _surgeon = State(initialValue: d["surgeon"] ?? "")
        _facility = State(initialValue: d["facility"] ?? "")
        _bodySite = State(initialValue: d["body_site"] ?? "")
        _outcome = State(initialValue: d["outcome"] ?? "")
        _followUp = State(initialValue: d["follow_up"] ?? "")
        _injury = State(initialValue: d["injury"] ?? "")
        _erVisit = State(initialValue: d["er_visit"] == "true")
    }

    // Per-type field logic: only medications have a course/end date; only conditions &
    // family history carry an inheritance pattern; coding applies to conditions/allergies.
    private var isMed: Bool { type == "medication" }
    private var isAllergy: Bool { type == "allergy" || type == "intolerance" }
    private var isProcedure: Bool { type == "procedure" }
    private var isIncident: Bool { type == "incident" }
    private var canHereditary: Bool { type == "condition" || type == "family_history" }
    private var showOnset: Bool { showsOnsetField(type, existing) }
    private var canCode: Bool { isCodeableRecordType(type) }
    // Title, notes and every detail value are clinical text — an oversized one is refused
    // locally (inline error), the draft stays and nothing is sent.
    private var detailTexts: [String] { [dose, frequency, route, reaction, surgeon, facility, bodySite, followUp, injury] }
    private var hasCode: Bool { existing?.code?.isEmpty == false }
    private var endForSave: String {
        if isMed || type == "condition" { return recordEditorEndDate(type: type, ongoing: ongoing, endedOn: endedOn) ?? "" }
        return existing?.ended_on ?? ""
    }
    private var dateState: RecordFormState { var full = dates; full.endedOn = endForSave; return full }
    private var valid: Bool {
        !title.trimmed.isEmpty && recordDateError(dateState) == nil && !codingChoiceRequired && (!showOnset || onsetError(onset) == nil)
            && !([title, bodyText] + detailTexts).contains { clinicalTextTooLarge($0) }
    }

    // Server-side search as you type: the full ICD-10/SNOMED set lives behind the
    // endpoint, so we query it (debounced ~280ms, q length >= 2) rather than fetching
    // everything and filtering locally. `category` scopes Condition vs Allergy.
    private var category: String { isAllergy ? "Allergy" : "Condition" }
    private var query: String { (canCode && debouncedTitle.count >= 2) ? debouncedTitle : "" }

    // A replace whose picked concept was dropped is re-decided from the saved name. An edit never
    // changes the type, and a coded record of a type the picker can't code (e.g. an intake
    // family_history) keeps its code until a rename asks for free text.
    // Twin: Android AddRecordDialog effectiveCoding.
    private var effectiveCoding: RecordCoding {
        guard let existing else { return .replace }
        return effectiveRecordCoding(coding, conceptSelected: currentSelection.concept != nil, hasCode: hasCode, original: existing.title, edited: title)
    }
    private var codingChoiceRequired: Bool { existing != nil && effectiveCoding == .choiceRequired }
    private var retainCode: Bool { existing != nil && effectiveCoding == .preserve }

    private var selectionScope: String { "\(familyId)|\(memberId)|\(type)|\(preferredTaxonomy)" }
    private var currentSelection: ConditionCatalogSelection {
        var current = selection
        current.retain(title: title, scope: selectionScope)
        return current
    }
    private var matched: ConditionConcept? { canCode ? currentSelection.concept : nil }
    private var matchedCode: String? { canCode ? currentSelection.codeFor(preferredTaxonomy) : nil }
    private var codingStatus: String {
        if retainCode, let code = existing?.code {
            return "Coded as \(existing?.code_system?.uppercased() ?? "") \(code)"
        }
        return matchedCode.map { "Coded as \(preferredTaxonomy.uppercased()) \($0)" } ?? "Saved as free text"
    }
    private var holdsConditions: Bool { existing == nil && type == "condition" }
    private var heldMatch: RecordOut? {
        guard holdsConditions else { return nil }
        return activeConditionMatch(heldConditions, title: title, codeSystem: matchedCode == nil ? nil : preferredTaxonomy, code: matchedCode,
                                    newEndedOn: ongoing || endedOn.trimmed.isEmpty ? nil : endedOn.trimmed)
    }
    private func alreadyHeld(_ concept: ConditionConcept) -> Bool {
        guard holdsConditions else { return false }
        let code = currentSelection.codeFor(concept, taxonomy: preferredTaxonomy)
        return activeConditionMatch(heldConditions, title: concept.label, codeSystem: code == nil ? nil : preferredTaxonomy, code: code,
                                    newEndedOn: ongoing || endedOn.trimmed.isEmpty ? nil : endedOn.trimmed) != nil
    }
    private var suggestions: [ConditionConcept] {
        guard canCode, title.trimmed.count >= 2, debouncedTitle == title.trimmed,
              catalogScope == selectionScope, catalogQuery == query else { return [] }
        return currentSelection.alternatives(catalog, taxonomy: preferredTaxonomy, retained: retainCode ? existing : nil)
    }

    // Twin: Android AddRecordDialog.repairDirty — every editable field, not just the title.
    private var repairDirty: Bool {
        guard let existing else { return false }
        let d = existing.details ?? [:]
        // Typed locals: as one expression this did not type-check in reasonable time.
        let fields: [String] = [type, title, bodyText, endedOn, inheritance, dose, frequency, route, intakeTiming,
                                reaction, severity, pattern, surgeon, facility, bodySite, outcome, followUp, injury]
        let saved: [String] = [existing.record_type, existing.title, existing.body ?? "", existing.ended_on ?? "",
                               existing.inheritance_pattern ?? "unknown", d["dose"] ?? "", d["frequency"] ?? "", d["route"] ?? "",
                               d["intake_timing"] ?? "", d["reaction"] ?? "", d["severity"] ?? "", d["pattern"] ?? "",
                               d["surgeon"] ?? "", d["facility"] ?? "", d["body_site"] ?? "", d["outcome"] ?? "", d["follow_up"] ?? "", d["injury"] ?? ""]
        let flags: [Bool?] = [ongoing, hereditary, keepPrivate == true, erVisit]
        let savedFlags: [Bool?] = [existing.ended_on == nil, existing.is_hereditary, existing.exclude_from_processing, d["er_visit"] == "true"]
        if selection.concept != nil { return true }
        if dates != recordFormState(existing) || onset != onsetFormState(existing) { return true }
        return fields != saved || flags != savedFlags
    }

    private func repair() {
        guard let onRepairCatalogCode, !repairDirty, !offlineState.offline, let key = submit.begin() else { return }
        let owner = writeOwner, row = submitRow, attempt = submit.attempt
        repairRequested = true
        repairError = nil
        repairTask = Task { @MainActor in
            let message = await runFormWrite(key: key, failure: "Couldn't correct the code. Try again.",
                failureMessage: { error, fallback in (error as? ApiError)?.status == 409 ? "This code may need review" : fallback }
            ) { _ in try await onRepairCatalogCode() }
            // A repair hidden by a person switch is ignored (canonical rule).
            guard !Task.isCancelled, submitStore.settle(owner, row: row, attempt: attempt, error: nil) else { return }
            repairNeedsReview = message == "This code may need review"
            repairError = repairNeedsReview ? nil : message
            if message != nil { repairFocused = true }
        }
    }

    private func save() {
        guard session.activeFamilyId == familyId, session.permitsCurrentRead(currentSession: currentSession), valid, !offlineState.offline, !repairRequested, heldMatch == nil else { return }
        guard !submit.editsLocked else { return }
        var details: [String: String] = existing?.record_type == type ? (existing?.details ?? [:]) : [:]
        for key in ["dose", "frequency", "route", "intake_timing", "reaction", "severity", "pattern", "surgeon", "facility", "body_site", "outcome", "follow_up", "injury", "er_visit"] {
            details.removeValue(forKey: key)
        }
        if isMed {
            if !dose.trimmed.isEmpty { details["dose"] = dose.trimmed }
            if !frequency.trimmed.isEmpty { details["frequency"] = frequency.trimmed }
            if !route.trimmed.isEmpty { details["route"] = route.trimmed }
            if !intakeTiming.isEmpty { details["intake_timing"] = intakeTiming }
        }
        if isAllergy {
            if !reaction.trimmed.isEmpty { details["reaction"] = reaction.trimmed }
            if !severity.isEmpty { details["severity"] = severity }
            if !pattern.isEmpty { details["pattern"] = pattern }
        }
        if isProcedure {
            if !surgeon.trimmed.isEmpty { details["surgeon"] = surgeon.trimmed }
            if !facility.trimmed.isEmpty { details["facility"] = facility.trimmed }
            if !bodySite.trimmed.isEmpty { details["body_site"] = bodySite.trimmed }
            if !outcome.isEmpty { details["outcome"] = outcome }
            if !followUp.trimmed.isEmpty { details["follow_up"] = followUp.trimmed }
        }
        if isIncident {
            if !injury.trimmed.isEmpty { details["injury"] = injury.trimmed }
            if erVisit { details["er_visit"] = "true" }
        }
        var record = RecordCreate(
            member_id: memberId,
            record_type: type,
            title: title.trimmed,
            body: bodyText.blankToNil,
            is_hereditary: hereditary && canHereditary,
            inheritance_pattern: (hereditary && canHereditary) ? inheritance : nil,
            code_system: retainCode ? existing?.code_system : (matchedCode != nil ? preferredTaxonomy : nil),
            code: retainCode ? existing?.code : matchedCode,
            code_display: retainCode ? existing?.code_display : (matchedCode != nil ? matched?.label : nil),
            // The typed onset pair, never the reserved keys echoed back in details.
            details: withoutOnsetKeys(details),
            exclude_from_processing: keepPrivate
        ).withDates(recordDates(dateState))
        if let pair = onsetWirePair(onset, initial: existing.map { onsetFormState($0) }, shown: showOnset) {
            record.onset_age_years = pair.years
            record.onset_age_precision = pair.precision
        }
        if existing != nil { record.coding = effectiveCoding }
        if existing != nil {
            guard let key = submit.begin() else { return }
            let owner = writeOwner, row = submitRow, attempt = submit.attempt
            Task { @MainActor in
                let message = await runFormWrite(key: key, failure: "Couldn't save the record.") { key in try await onSave(record, key) }
                // An edit hidden by a person switch is ignored (canonical rule).
                submitStore.settle(owner, row: row, attempt: attempt, error: message)
            }
            return
        }
        do { dispatch(try formWriteSnapshot(record, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare the record.")) }
    }

    private var writeOwner: WriteOwner { formWriteOwner(repo, familyId, memberId, "records") }
    private func dispatch(_ proposed: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposed) else { return }
        let attempt = submit.attempt
        Task { @MainActor in
            guard submit.snapshot == frozen, writeOwner == frozen.owner, formWriteCurrent(frozen, repo: repo) else { return }
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let body = try JSONDecoder().decode(RecordCreate.self, from: Data(snapshot.bodyJson.utf8))
                try await onSave(body, snapshot.key)
                return .SYNCED
            }
            // A send hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard writeOwner == frozen.owner, formWriteCurrent(frozen, repo: repo),
                  submitStore.settle(frozen, row: submitRow, attempt: attempt, result) else { return }
        }
    }

    /// A restored create shows exactly what it sent (its coding rides in the frozen body).
    private func reseed(from snapshot: WriteSnapshot) -> Bool {
        guard let sent = try? snapshot.decoded(RecordCreate.self) else { return false }
        let d = sent.details ?? [:]
        type = sent.record_type; title = sent.title; bodyText = sent.body ?? ""
        dates = RecordFormState(precision: recordPrecision(sent.date_precision, day: sent.occurred_on), occurredOn: sent.occurred_on ?? "",
                                occurredYear: sent.occurred_year.map(String.init) ?? "", approximate: sent.occurred_on_approximate)
        ongoing = false; endedOn = sent.ended_on ?? ""
        hereditary = sent.is_hereditary; inheritance = sent.inheritance_pattern ?? ""; keepPrivate = sent.exclude_from_processing
        onset = sent.onset_age_precision.map { OnsetFormState(precision: $0, age: sent.onset_age_years.map(String.init) ?? "") } ?? OnsetFormState()
        dose = d["dose"] ?? ""; frequency = d["frequency"] ?? ""; route = d["route"] ?? ""; intakeTiming = d["intake_timing"] ?? ""
        reaction = d["reaction"] ?? ""; severity = d["severity"] ?? ""; pattern = d["pattern"] ?? ""
        surgeon = d["surgeon"] ?? ""; facility = d["facility"] ?? ""; bodySite = d["body_site"] ?? ""
        outcome = d["outcome"] ?? ""; followUp = d["follow_up"] ?? ""; injury = d["injury"] ?? ""; erVisit = d["er_visit"] == "true"
        privacyTouched = true
        return true
    }

    private func clearRetainedDraft() {
        repairTask?.cancel(); submit.clear(); selection.clear()
        title = ""; bodyText = ""; dates = RecordFormState(); coding = .preserve; endedOn = ""; inheritance = ""; dose = ""; frequency = ""; route = ""; intakeTiming = ""
        reaction = ""; severity = ""; pattern = ""; surgeon = ""; facility = ""; bodySite = ""; outcome = ""; followUp = ""; injury = ""
        ongoing = false; hereditary = defaultHereditary; onset = OnsetFormState(); keepPrivate = nil; privacyTouched = false; erVisit = false
        debouncedTitle = ""; catalogQuery = ""; repairError = nil
        isPresented?.wrappedValue = false
    }

    var body: some View {
        DialogSheet(
            title: existing == nil ? "Add record" : "Edit record",
            valid: valid && !repairRequested && heldMatch == nil,
            busy: submit.saving,
            error: submit.error,
            blockedReason: networkFormBlockReason(offline: offlineState.offline),
            editsLocked: submit.editsLocked,
            unresolved: submit.snapshot != nil,
            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
            failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil,
            onDismiss: onDismiss,
            onSave: save
        ) {
            Group {
            if let notice { Text(notice).font(.subheadline).accessibilityAddTraits(.updatesFrequently) }
            if let onDelete { DeleteRow(noun: "record", onDelete: onDelete).disabled(submit.saving || offlineState.offline) }
            // The type is chosen on create only; an edit keeps the record's type (twin: web RecordForm).
            if existing == nil && allowedTypes.count > 1 {
                MutedText("Type")
                ChipRow(options: allowedTypes.map { ($0, label($0)) }, selected: type) { type = $0 }
            }
            Field(isMed ? "Medication" : "Title", text: Binding(get: { title }, set: {
                selection.retain(title: $0, scope: selectionScope)
                if let existing { coding = codingAfterTitleEdit(coding, hasCode: hasCode, original: existing.title, edited: $0) }
                title = $0
                catalog = []; catalogFailed = false
            }))
            .focused($titleFocused)
            ClinicalTextError(value: title)
            if codingChoiceRequired {
                RecordCodingChoice(enabled: !submit.editsLocked,
                                   // No picker for an uncodable type: only "Save as free text" is offered.
                                   onChooseCode: canCode ? { titleFocused = true; retryRead { catalogRetry += 1 } } : nil,
                                   onSaveFreeText: { selection.clear(); coding = .clear })
            }
            // While a coding choice is due nothing is decided yet: no "Saved as free text" claim.
            if canCode && !codingChoiceRequired {
                MutedText(codingStatus)
                    .accessibilityLabel("Coding status")
                    .accessibilityValue(codingStatus)
                    .onChange(of: codingStatus) { _, new in AccessibilityNotification.Announcement(new).post() }
                if catalogScope == selectionScope && catalogFailed {
                    WriteErrorText(message: RecordCopy.codingError)
                    Button("Try again") { retryRead { catalogRetry += 1 } }
                }
                if existing == nil {
                    Button("Save as free text") { selection.clear() }
                }
            }
            if heldMatch != nil {
                Text(conditionExistsCopy(memberName ?? "This person"))
                    .accessibilityAddTraits(.updatesFrequently)
            }
            if existing?.catalog_repair_status == "needs_review" || repairNeedsReview {
                Text("This code may need review")
            }
            if existing?.catalog_repair_status == "available", onRepairCatalogCode != nil {
                Button("Correct catalogue code") { repair() }
                    .disabled(submit.saving || offlineState.offline || repairDirty)
                    .focused($repairFocused)
                if repairDirty { MutedText("Save or discard your changes before correcting the code.") }
                if repairRequested && submit.saving {
                    Text("Correcting catalogue code…")
                        .onAppear { AccessibilityNotification.Announcement("Correcting catalogue code…").post() }
                }
                if let repairError { WriteErrorText(message: repairError) }
            }
            ForEach(suggestions, id: \.label) { concept in
                Button(alreadyHeld(concept) ? "\(concept.label) · \(ALREADY_ADDED_LABEL)" : concept.label) {
                    guard session.activeFamilyId == familyId, session.permitsCurrentRead(currentSession: currentSession),
                          title.trimmed == catalogQuery, catalog.contains(concept) else { return }
                    selection.choose(concept, scope: selectionScope)
                    title = concept.label
                    coding = .replace
                }
            }
            Field("Notes (optional)", text: $bodyText)
            ClinicalTextError(value: bodyText)
            ClinicalTextError(value: detailTexts.first { clinicalTextTooLarge($0) })
            RecordDateFields(state: dateState, dateLabel: recordVocabulary(type).dateLabel, enabled: !submit.editsLocked) { next in
                dates.precision = next.precision; dates.occurredOn = next.occurredOn
                dates.occurredYear = next.occurredYear; dates.approximate = next.approximate
            }
            if type == "condition" {
                DateField("Resolved (optional)", value: endedOn) { endedOn = $0; ongoing = $0.isEmpty }
                MutedText("Leave resolution blank while ongoing.")
            }
            if isMed {
                ToggleRow(label: "Ongoing (no end date)", checked: ongoing) { ongoing = $0 }
                if !ongoing { DateField("End date", value: endedOn) { endedOn = $0 } }
                Field("Dose (optional)", text: $dose)
                Field("Frequency (optional)", text: $frequency)
                Field("Route (optional)", text: $route)
                MutedText("How to take it")
                ChipRow(options: INTAKE_TIMING, selected: intakeTiming) { intakeTiming = $0 }
            }
            if isAllergy {
                Field("Reaction (optional)", text: $reaction)
                MutedText("Severity (optional)")
                ChipRow(options: ALLERGY_SEVERITY_OPTIONS, selected: severity) {
                    severity = (severity == $0) ? "" : $0
                }
                MutedText("Pattern (optional)")
                ChipRow(options: ALLERGY_PATTERN_OPTIONS, selected: pattern) {
                    pattern = (pattern == $0) ? "" : $0
                }
            }
            if isProcedure {
                Field("Surgeon / clinician (optional)", text: $surgeon)
                Field("Facility (optional)", text: $facility)
                Field("Body site (optional)", text: $bodySite)
                MutedText("Outcome")
                ChipRow(options: PROCEDURE_OUTCOMES, selected: outcome) {
                    outcome = (outcome == $0) ? "" : $0
                }
                Field("Follow-up (optional)", text: $followUp)
            }
            if isIncident {
                Field("Injury (optional)", text: $injury)
                ToggleRow(label: "Seen in A&E / ER for this", checked: erVisit) { erVisit = $0 }
            }
            if showOnset { RecordOnsetFields(state: onset, enabled: !submit.editsLocked) { onset = $0 } }
            if canHereditary {
                ToggleRow(label: OnsetCopy.hereditary, checked: hereditary) { hereditary = $0 }
                MutedText(OnsetCopy.hereditaryExplanation)
                if hereditary {
                    MutedText("Inheritance pattern")
                    ChipRow(options: INHERITANCE, selected: inheritance) { inheritance = $0 }
                }
            }
            ToggleRow(label: "Keep private", checked: keepPrivate == true) { keepPrivate = $0; privacyTouched = true }
            if keepPrivate == nil { MutedText("Uses the family privacy default.") }
            MutedText("Excluded from reports, the caregiver digest, and the assistant.")
            }.disabled(submit.saving && repairRequested)
        }
        // New record: seed "Keep private" from the unit's default (LaunchedEffect(familyId) twin).
        // A late answer never overwrites a choice or frozen attempt; unset privacy inherits.
        // Twin: Android WriteDialogs.kt and web AddRecordDialog.
        .task(id: familyId) {
            guard existing == nil else { return }
            if let usage = try? await repo.api.usage(familyId), !privacyTouched, submit.snapshot == nil {
                keepPrivate = usage.default_private
            }
        }
        // Debounce the title into the search query (Kotlin LaunchedEffect(title, canCode)).
        .task(id: "\(session.featureReadKey)|\(canCode)|\(title)") {
            guard session.activeFamilyId == familyId, session.permitsCurrentRead(currentSession: currentSession), canCode else {
                debouncedTitle = ""
                return
            }
            do { try await conditionCatalogDelay(280_000_000) } catch { return }
            guard session.permitsCurrentRead(currentSession: currentSession) else { return }
            debouncedTitle = title.trimmed
        }
        .formPresentation(isPresented)
        .onDisappear {
            if repairRequested { repairTask?.cancel(); submit.clear() }
        }
        // A person switch hides the attempt (CreateSubmitStore) and reseeds the form from the shown
        // person's own; otherwise the form starts afresh.
        .retainsCreateSubmit(owner: writeOwner, row: submitRow, onShow: { restored in
            if let restored, reseed(from: restored) { return }
            clearRetainedDraft()
        }, onAppearRestored: { _ = reseed(from: $0) })
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in clearRetainedDraft() }
        .onChange(of: selectionScope) { _, _ in selection.clear() }
        .task(id: "\(session.featureReadKey)|\(familyId)|\(memberId)|\(holdsConditions)") {
            guard holdsConditions, session.activeFamilyId == familyId,
                  session.permitsCurrentRead(currentSession: currentSession) else { heldConditions = []; return }
            if let rows = try? await repo.api.records(familyId, memberId: memberId),
               session.permitsCurrentRead(currentSession: currentSession) {
                heldConditions = rows.filter { $0.record_type == "condition" }
            }
        }
        // Keyed search ignores cancelled/old-scope results; retry retains the draft and error.
        .task(id: "\(session.featureReadKey)|\(selectionScope)|\(query)|\(category)|\(catalogRetry)") {
            let readScope = selectionScope
            let readQuery = query
            if catalogScope != readScope || catalogQuery != readQuery { catalogFailed = false }
            catalogScope = readScope
            catalogQuery = readQuery
            catalog = []
            guard session.activeFamilyId == familyId, session.permitsCurrentRead(currentSession: currentSession), !query.isEmpty else { return }
            do {
                let result = try await repo.api.conditionCatalog(familyId, q: query, category: category)
                guard session.permitsCurrentRead(currentSession: currentSession), readScope == selectionScope, readQuery == query, title.trimmed == readQuery else { return }
                catalog = result.concepts
                catalogFailed = false
            } catch {
                guard session.permitsCurrentRead(currentSession: currentSession), readScope == selectionScope, readQuery == query, title.trimmed == readQuery else { return }
                catalogFailed = true
            }
        }
    }
}

// --- Add relationship (from ui/PeopleDialogs.kt) ----------------------------

// From this person's viewpoint → the stored edge.
private struct RelChoice {
    let label: String
    let type: String
    let meIsFrom: Bool
    var sibling: Bool = false
}

private let REL_CHOICES: [RelChoice] = [
    RelChoice(label: "Parent", type: "parent", meIsFrom: false),
    RelChoice(label: "Child", type: "parent", meIsFrom: true),
    RelChoice(label: "Sibling", type: "sibling", meIsFrom: true, sibling: true),
    RelChoice(label: "Partner", type: "partner", meIsFrom: true),
]

/// Link this person to another existing member.
struct AddRelationshipDialog: View {
    let tokens: TokenStore
    var isPresented: Binding<Bool>?
    let writeOwner: WriteOwner
    let meId: String
    let members: [MemberDto]
    let onDismiss: () -> Void
    /// Saves under this form's create key and closes the sheet itself on success; a throw keeps
    /// the sheet open with the reason, and the retry re-sends the key (no second edge).
    let onSave: @MainActor (RelationshipCreate, _ createKey: String) async throws -> Void
    // TWIN: Android PeopleDialogs.kt; keep the relationship draft while submission is blocked.
    @ObservedObject private var offline = OfflineState.shared

    @State private var choice = "Parent"
    @State private var otherId: String
    @State private var fullSibling = true
    @State private var biological = true
    @State private var submit = CreateSubmit()

    init(
        meId: String,
        members: [MemberDto],
        onDismiss: @escaping () -> Void,
        onSave: @escaping @MainActor (RelationshipCreate, _ createKey: String) async throws -> Void,
        writeOwner: WriteOwner,
        isPresented: Binding<Bool>? = nil,
        tokens: TokenStore
    ) {
        self.tokens = tokens
        self.isPresented = isPresented
        self.writeOwner = writeOwner
        self.meId = meId
        self.members = members
        self.onDismiss = onDismiss
        self.onSave = onSave
        _otherId = State(initialValue: members.first { $0.id != meId }?.id ?? "")
    }

    private var others: [MemberDto] { members.filter { $0.id != meId } }
    private var rc: RelChoice { REL_CHOICES.first { $0.label == choice }! }
    private var valid: Bool { !otherId.isEmpty }

    private func save() {
        guard !offline.offline, valid, !submit.editsLocked else { return }
        let from = rc.meIsFrom ? meId : otherId
        let to = rc.meIsFrom ? otherId : meId
        let edge = RelationshipCreate(
            from_member_id: from,
            to_member_id: to,
            relation_type: rc.type,
            link_shared_parents: rc.sibling ? fullSibling : true,
            half: rc.sibling && !fullSibling,
            biological: rc.type == "partner" ? true : biological
        )
        do { dispatch(try formWriteSnapshot(edge, owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not prepare the relationship.")) }
    }
    private func dispatch(_ proposed: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposed) else { return }
        Task { @MainActor in
            guard submit.snapshot == frozen, writeOwner == frozen.owner else { return }
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                let body = try JSONDecoder().decode(RelationshipCreate.self, from: Data(snapshot.bodyJson.utf8))
                try await onSave(body, snapshot.key)
                return .SYNCED
            }
            guard submit.snapshot == frozen, writeOwner == frozen.owner else { return }
            submit.end(outcome: result.outcome, error: result.error)
        }
    }

    private func clearRetainedDraft() {
        submit.clear(); choice = "Parent"; otherId = ""; fullSibling = true; biological = true
        isPresented?.wrappedValue = false
    }

    var body: some View {
        DialogSheet(
            title: "Add relationship",
            valid: valid && !offline.offline,
            busy: submit.saving,
            error: submit.error,
            blockedReason: offline.offline ? "Connect to save this relationship. Your draft is kept." : nil,
            editsLocked: submit.editsLocked,
            unresolved: submit.snapshot != nil,
            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
            failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil,
            onDismiss: onDismiss,
            onSave: save
        ) {
            MutedText("This person is the…")
            ChipRow(options: REL_CHOICES.map { ($0.label, $0.label) }, selected: choice) { choice = $0 }
            MutedText("…of")
            if others.isEmpty {
                MutedText("No other people to link to yet.")
            } else {
                ChipRow(options: others.map { ($0.id, $0.display_name) }, selected: otherId) { otherId = $0 }
            }
            if rc.sibling {
                ToggleRow(label: "Full sibling (share parents)", checked: fullSibling) { fullSibling = $0 }
            }
            if rc.type == "parent" || rc.sibling {
                ToggleRow(label: "Biological relative", checked: biological) { biological = $0 }
            }
        }
        .formPresentation(isPresented)
        .onChange(of: writeOwner) { _, _ in clearRetainedDraft() }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged, object: tokens).receive(on: DispatchQueue.main)) { _ in clearRetainedDraft() }
    }
}

/// Conditions and medication courses share the existing optional end-date contract.
func recordEditorEndDate(type: String, ongoing: Bool, endedOn: String) -> String? {
    guard (type == "condition" || type == "medication"), !ongoing else { return nil }
    let date = endedOn.trimmingCharacters(in: .whitespacesAndNewlines)
    return date.isEmpty ? nil : date
}

// The canonical catalogue debounce is driven by a controllable clock in hosted route tests.
private struct ConditionCatalogDelayKey: EnvironmentKey {
    static let defaultValue: (UInt64) async throws -> Void = { try await Task.sleep(nanoseconds: $0) }
}
extension EnvironmentValues {
    var conditionCatalogDelay: (UInt64) async throws -> Void {
        get { self[ConditionCatalogDelayKey.self] }
        set { self[ConditionCatalogDelayKey.self] = newValue }
    }
}

// TWIN: Android canonical editors keep remember state above their open check.
// Call from a launcher background so dismissing the sheet removes only its presentation.
extension View {
    @ViewBuilder func formPresentation(_ isPresented: Binding<Bool>?) -> some View {
        if let isPresented {
            FormPresentationHost(isPresented: isPresented, content: self)
        } else {
            self
        }
    }
}

/// The self-presenting sheet. Its `onDismiss` is the presenter's `formSheetOnDismiss` (a focus flow's
/// final close), read here and cleared for the content so a nested dialog cannot run it twice.
private struct FormPresentationHost<Presented: View>: View {
    let isPresented: Binding<Bool>
    let content: Presented
    @Environment(\.formSheetOnDismiss) private var onDismiss
    @Environment(\.focusPresentation) private var presentation

    var body: some View {
        Color.clear.frame(width: 0, height: 0).sheet(isPresented: isPresented, onDismiss: { onDismiss?() }) {
            content
                .environment(\.formSheetOnDismiss, nil)
                // The sheet is on screen: its focus flow is presented (an open that never shows
                // is released, `FOCUS_PRESENT_DEADLINE`).
                .onAppear { if onDismiss != nil { presentation?.markShown() } }
        }
    }
}
