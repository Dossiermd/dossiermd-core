import SwiftUI
import UIKit

// 1:1 SwiftUI port of android ui/ReportsScreen.kt — the Reports builder (Data → Reports):
// pick a person + sections + a diary window, preview the physician-ready report live, save it
// as a template, or schedule a password-protected copy by email. Twin of web ReportsPage +
// ReportView. Android mints share links elsewhere (PersonScreen → ReportLinkDialog); this is the
// builder/templates/schedules surface, so — matching the Kotlin — no share-link minting lives here.

// Sections come from the ONE canonical REPORT_SECTIONS in UI/ReportSections.swift.

private let WINDOW_OPTIONS: [(String, String)] = [
    ("", "All"), ("14", "14d"), ("30", "30d"), ("90", "90d"), ("180", "180d"), ("365", "1y"),
]

private let CADENCES: [(String, String)] = [
    ("weekly", "Weekly"), ("fortnightly", "Fortnightly"), ("monthly", "Monthly"),
]

// TWIN: Android ui/ReportsScreen.kt. Owned by MainViewModel; never persisted.
struct SchedulePassword {
    let password: String
    let recipient: String
    let recoveredRecipient: Bool
}

// TWIN: Android ui/ReportsScreen.kt reportSchedulePaused; omitted flags on older servers
// are unknown, so only an explicit false adds the password-related pause state.
func reportSchedulePaused(_ active: Bool, _ password_set: Bool?) -> Bool {
    !active || password_set == false
}

/// A schedule row's line: recipient · cadence · paused, or the server's next_run_at as a day in the
/// ACCOUNT zone (the server value itself is never rewritten). TWIN: Android ReportScheduleRow.
func reportScheduleSubtitle(_ s: ReportScheduleOut, context: FormatContext = DateFormatPrefs.context) -> String {
    "\(s.recipient_email) · \(s.cadence)"
        + (reportSchedulePaused(s.active, s.password_set) ? " · paused"
            : " · next \((isoMillis(s.next_run_at).map { fmtDay($0, context: context) } ?? s.next_run_at))")
}

@MainActor
final class ReportScheduleWrites: ObservableObject {
    @Published var submit = CreateSubmit()
    @Published private(set) var template: ReportTemplateOut?
    /// The typed recipient; any edit clears the inline recipient error.
    @Published var email = "" { didSet { if email != oldValue { recipientError = nil } } }
    @Published var cadence = "monthly"
    /// The inline recipient error (REPORT_RECIPIENT_ERROR) — a new attempt's preflight or a
    /// recognised server 422 at ["body","recipient_email"]. Never the server's own text.
    @Published private(set) var recipientError: String?
    /// Bumped whenever the dialog should move focus to the recipient field (its inline error).
    @Published private(set) var recipientFocus = 0
    /// The NEW-attempt preflight. A test may swap it to stand in for a body an older build already
    /// sent; an unknown attempt never consults it (its frozen request replays verbatim).
    var recipientPreflight: (String) -> String? = { reportRecipientError($0, required: true) }
    @Published private(set) var password: SchedulePassword?
    @Published private(set) var errorScheduleId: String?
    @Published private(set) var refresh = 0
    @Published private(set) var createOutcomeUnknown = false
    /// Sealed schedules created here whose key never got bound to their id: they cannot send
    /// until a new password is set (RESEAL_REQUIRED on the row).
    @Published private(set) var needsNewPassword: Set<String> = []
    @Published private(set) var passwordOutcomeUnknown = false
    /// (TWIN: Android ReportScheduleWrites.passwordAdmission / web passwordAdmission): a
    /// busy security-check lane is a per-schedule wait and a definite refusal; only an explicit
    /// tap retries.
    let passwordAdmission = AuthRetryState()
    /// A definite refusal of the create, shown once its fresh canonical state is editable again.
    @Published private(set) var refusal: String?
    // TWIN: Android ReportScheduleWrites / web ReportsPage. A sheet close does not prove
    // the create failed: keep each template's key and recovery state until resolved.
    private struct CreateDraft {
        let submit: CreateSubmit
        let key: String
        let capturedAt: Int64?
        let email: String
        let cadence: String
        let unknown: Bool
        let request: ReportScheduleCreate?
    }
    private var drafts: [String: CreateDraft] = [:]
    private var firstRequest: ReportScheduleCreate?
    // The draft's create key and first capture time, kept across a definite refusal
    // (a fresh canonical state) so a corrected create still replays under the same key.
    private var createKey = UUID().uuidString
    /// The key the next create sends under: a retained attempt's, else the draft's (kept across a
    /// definite refusal). TWIN: Android ReportScheduleWrites CreateAttempt.key.
    var createAttemptKey: String { submit.snapshot?.key ?? createKey }
    /// What the create form shows: the canonical attempt's copy, else a definite refusal's.
    var createError: String? { submit.error ?? refusal }
    private var createCapturedAt: Int64?
    private var created: ReportScheduleCreated?
    private var createAttemptDropped = false
    private var epoch = 0
    private var retired = false
    private(set) var writeTask: Task<Void, Never>?
    var passwordBusy: Bool { submit.saving || password != nil }
    var createFieldsReadOnly: Bool { submit.saving || submit.editsLocked || createOutcomeUnknown }

    func open(_ template: ReportTemplateOut) {
        guard !retired, !passwordBusy else { return }
        retainCreate()
        self.template = template
        let draft = drafts[template.id]
        email = draft?.email ?? ""
        cadence = draft?.cadence ?? "monthly"
        submit = draft?.submit ?? CreateSubmit()
        createKey = draft?.key ?? submit.key
        createCapturedAt = draft?.capturedAt
        createOutcomeUnknown = draft?.unknown ?? false
        firstRequest = draft?.request
        createAttemptDropped = false
        passwordOutcomeUnknown = false
        errorScheduleId = nil
        refusal = nil
        recipientError = nil
        writeTask = nil
    }
    private func retainCreate() {
        guard let template, !createAttemptDropped else { return }
        let frozen = createOutcomeUnknown ? firstRequest : nil
        drafts[template.id] = CreateDraft(submit: submit, key: createKey, capturedAt: createCapturedAt,
            email: frozen?.recipient_email ?? email,
            cadence: frozen?.cadence ?? cadence, unknown: createOutcomeUnknown, request: firstRequest)
    }
    func dismissCreate() {
        guard !submit.saving else { return }
        retainCreate()
        if createOutcomeUnknown { refresh += 1 }
        template = nil
        submit = CreateSubmit()
        createKey = submit.key
        createCapturedAt = nil
        createOutcomeUnknown = false
        firstRequest = nil
        refusal = nil
        recipientError = nil
    }
    func done() { password = nil }
    func clear() {
        epoch += 1
        retired = true
        template = nil
        password = nil
        passwordAdmission.clearAll()
        drafts.removeAll()
        firstRequest = nil
        needsNewPassword = []
        createAttemptDropped = false
        submit = CreateSubmit()
        createKey = submit.key
        createCapturedAt = nil
        created = nil
        email = ""
        cadence = "monthly"
        createOutcomeUnknown = false
        passwordOutcomeUnknown = false
        errorScheduleId = nil
        refusal = nil
        recipientError = nil
        writeTask = nil
    }

    /// The create's canonical presenter: its Retry resends the frozen request and
    /// key. TWIN: Android ReportScheduleWrites.CreateRecovery.
    func createRecovery(onRetry: @escaping () -> Void) -> some View {
        FormActionMessage(error: createError,
            onRetry: submit.canRetry ? onRetry : nil, retryEnabled: !submit.saving,
            failureRevision: submit.failureRevision,
            onStartNewAfterReview: submit.phase == .PARKED ? { [weak self] in self?.submit.startNewAfterReview() } : nil)
    }

    /// The create is one canonical keyed attempt (`runFormWrite(snapshot:)`) over the
    /// frozen request and the draft's key — a lost answer shows the unknown outcome with Retry of the
    /// same bytes and key, and a reopened dialog replays the same request. The replay policy is
    /// unchanged: a definite 400/422 refusal of a recovered request reopens editing under the same
    /// key; a 404/409 drops the key. TWIN: Android ReportScheduleWrites.create / web ScheduleDialog.
    /// The toolbar button and the keyboard's return both call this. A NEW attempt runs the
    /// recipient preflight first — a malformed address shows/focuses the inline error and keeps the
    /// draft, before `begin`, busy state, request or key. An UNKNOWN attempt skips it and replays its
    /// frozen request and key verbatim.
    func create(_ repo: DossierMDRepository, _ fid: String, sharing: RecentAuthState? = nil) {
        guard !retired, let template, !passwordBusy else { return }
        let recovering = createOutcomeUnknown
        if !recovering, let invalid = recipientPreflight(email) {
            recipientError = invalid
            recipientFocus += 1
            return
        }
        let request = (recovering ? firstRequest : nil) ?? ReportScheduleCreate(template_id: template.id,
            recipient_email: trimRecipient(email),
            cadence: cadence, shows_password: true)
        guard let body = try? JSONEncoder().encode(request) else { return }
        let proposal = WriteSnapshot(owner: WriteOwner(epoch: nil, userId: "", familyId: fid, subjectId: template.id, endpoint: "report-schedules"),
            bodyJson: String(decoding: body, as: UTF8.self), key: submit.snapshot?.key ?? createKey,
            capturedAtEpochMs: submit.snapshot?.capturedAtEpochMs ?? createCapturedAt ?? RetryClock.system.wallMs())
        guard let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        createKey = frozen.key
        createCapturedAt = frozen.capturedAtEpochMs
        firstRequest = request
        createAttemptDropped = false
        refusal = nil
        recipientError = nil
        created = nil
        let generation = epoch
        errorScheduleId = nil
        writeTask = Task { @MainActor in
            guard epoch == generation, !retired else { return }
            let result = await runFormWrite(snapshot: frozen, deadline: SHARING_WRITE_DEADLINE) { [repo] sending in
                let send: @Sendable (String?) async throws -> ReportScheduleCreated = { stepUp in
                    try await repo.api.createReportSchedule(sending.owner.familyId, idempotencyKey: sending.key, bodyJson: sending.bodyJson, stepUpToken: stepUp)
                }
                let answer: ReportScheduleCreated
                if let sharing { answer = try await sharing.runSharing(repo, send: send) } else { answer = try await send(nil) }
                await MainActor.run { if self.submit.attempt == attempt && self.submit.snapshot == frozen { self.created = answer } }
                return .SYNCED
            }
            guard epoch == generation, submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil, result.error == nil, let created {
                // A device-held family's schedule is created with no keys (password-required, it
                // sends nothing). Its password is made here and its keys, wrapped for the new id,
                // go on the update; the password is shown only once the server accepted them. A
                // failed or unanswered update leaves it password-required: the row says so and
                // offers "New password" (new password, new salt, new keys).
                var sealedPassword: String? = nil
                var bound = true
                if OutwardShares.sealsOnDevice(fid) {
                    let scheduleId = created.schedule.id
                    do {
                        sealedPassword = try await boundedFormWrite { [repo] in
                            try await OutwardShares.resealSchedule(repo.api, familyId: fid, scheduleId: scheduleId)
                        }
                    } catch {
                        bound = false
                    }
                    guard epoch == generation else { return }
                    if !bound { needsNewPassword.insert(scheduleId) }
                }
                if bound, let password = sealedPassword ?? created.password, !password.isEmpty {
                    self.password = SchedulePassword(password: password, recipient: created.schedule.recipient_email,
                        recoveredRecipient: recovering &&
                            comparableRecipient(created.schedule.recipient_email) != comparableRecipient(request.recipient_email))
                }
                self.template = nil
                self.created = nil
                drafts.removeValue(forKey: template.id)
                firstRequest = nil
                createKey = submit.key
                createCapturedAt = nil
                createOutcomeUnknown = false
                refresh += 1
                return
            }
            guard let error = result.error else { return }
            // TWIN: web ReportsPage.ScheduleDialog / Android ReportScheduleWrites.create.
            // Body-only validation before key lookup cannot newly refuse a frozen replay; new 400/422 checks must follow reserve.
            if recovering, OfflinePolicy.isApiRejection(error, statusCodes: [400, 422]) {
                createOutcomeUnknown = false
                email = request.recipient_email
                cadence = request.cadence
            } else {
                createOutcomeUnknown = recovering || passwordWriteOutcomeUnknown(error)
            }
            if OfflinePolicy.isApiRejection(error, statusCodes: [404, 409]) {
                drafts.removeValue(forKey: template.id)
                createCapturedAt = nil
                createOutcomeUnknown = false
                firstRequest = nil
                createAttemptDropped = true
            }
            if createOutcomeUnknown {
                email = request.recipient_email; cadence = request.cadence
            } else {
                // A definite refusal stored nothing: the draft edits again (a fresh canonical state
                // carrying the refusal's copy) under the draft's key — a new one after a 404/409.
                // DossierMD's own recipient 422 becomes the field's inline error instead.
                if let recipient = recipientValidationError(error) {
                    refusal = nil
                    recipientError = recipient
                    recipientFocus += 1
                } else {
                    refusal = passwordWriteFailure(error, SCHEDULE_CREATE_FAILED)
                }
                submit = CreateSubmit()
                if createAttemptDropped { createKey = submit.key }
            }
            retainCreate()
            if createOutcomeUnknown { refresh += 1 }
        }
    }

    func replace(_ repo: DossierMDRepository, _ fid: String, _ schedule: ReportScheduleOut) {
        guard !retired, !passwordBusy, passwordAdmission.canRetry(schedulePasswordAction(schedule.id)),
              submit.begin() != nil else { return }
        errorScheduleId = schedule.id
        passwordOutcomeUnknown = false
        let generation = epoch
        writeTask = Task { @MainActor in
            guard epoch == generation, !retired else { return }
            do {
                let newPassword: String
                if OutwardShares.sealsOnDevice(fid) {
                    // A device-held family sets the new password here (PATCH sealed_keys),
                    // shown only once the server accepted the keys.
                    let scheduleId = schedule.id
                    newPassword = try await boundedFormWrite { [repo] in
                        try await OutwardShares.resealSchedule(repo.api, familyId: fid, scheduleId: scheduleId)
                    }
                } else {
                    newPassword = try await boundedFormWrite {
                        try await repo.api.replaceReportSchedulePassword(fid, schedule.id)
                    }.password
                }
                guard epoch == generation else { return }
                needsNewPassword.remove(schedule.id)
                passwordAdmission.clear(schedulePasswordAction(schedule.id))
                password = SchedulePassword(password: newPassword, recipient: schedule.recipient_email,
                    recoveredRecipient: false)
                submit.end(nil)
                refresh += 1
            } catch {
                guard epoch == generation else { return }
                // Refused before any work: the wait is shown on the row, not an unknown outcome.
                if passwordAdmission.record(schedulePasswordAction(schedule.id), error) {
                    submit.end(nil)
                    return
                }
                passwordOutcomeUnknown = passwordWriteOutcomeUnknown(error)
                submit.end(passwordWriteFailure(error, SCHEDULE_PASSWORD_REPLACE_FAILED))
                if passwordOutcomeUnknown { refresh += 1 }
            }
        }
    }
}

// TWIN: Android ui/ReportsScreen.kt passwordWriteFailure / passwordWriteOutcomeUnknown
// ↔ web/src/lib/writeOutcome.ts. A known offline refusal happened before dispatch.
func passwordWriteOutcomeUnknown(_ error: Error) -> Bool {
    formWriteOutcomeUnknown(error)
}

func passwordWriteFailure(_ error: Error, _ fallback: String) -> String {
    if let refusal = error as? LocalWriteRefusal { return refusal.message }
    if passwordWriteOutcomeUnknown(error) { return UNCONFIRMED_WRITE_MESSAGE }
    if error is KnownOfflineError { return OFFLINE_WRITE_MESSAGE }
    if let denied = policyDeniedMessage((error as? ApiError)?.detail) { return denied }
    return fallback
}

/// Reports builder (Data → Reports). Twin of web ReportsPage + ReportView / Android ReportsScreen.
@MainActor
struct ReportsScreen: View {
    @StateObject private var scheduleSharing = RecentAuthState(purpose: "sharing")
    let vm: MainViewModel
    let session: Session

    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var preview: LoadState<ReportOut?> = .loading
    // A refused preview never leaves an earlier report on screen.
    @State private var previewRefusal: ReportRefusal? = nil
    @State private var previewRetryReady = true
    @State private var previewRefresh = 0
    @State private var templates: LoadState<[ReportTemplateOut]> = .loading
    @State private var schedules: LoadState<[ReportScheduleOut]> = .loading

    @State private var memberId = ""
    // A fresh builder opens with the safe defaults this unit's flags allow; sensitive
    // sections are opt-in, and an unavailable one is never offered or sent (the server 404s it).
    @State private var selected: Set<String>
    @State private var windowDays = ""
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var saveOpen = false
    // "Save template" is one canonical keyed attempt. TWIN: Android templateWrite.
    @State private var templateSubmit = CreateSubmit()
    @ObservedObject private var scheduleWrites: ReportScheduleWrites
    // The builder's review. Print, reviewed template save and schedule resume
    // need a finished review, which the native renderer hold withholds until row 3.
    @StateObject private var review = ReportReviewModel()
    // The one "Share with a doctor" journey, started from this screen's current person.
    @State private var doctorOpen = false

    init(vm: MainViewModel, session: Session) {
        self.vm = vm
        self.session = session
        self.scheduleWrites = vm.reportScheduleWrites(session)
        self._selected = State(initialValue: Set(initialReportSections(availableReportSections(session.operatorFlag))))
    }

    private var repo: DossierMDRepository { vm.repo }
    private var available: [String] { availableReportSections(session.operatorFlag) }
    private var sendable: [String] { sendableReportSections(selected, available) }
    private var fid: String { session.activeFamilyId }
    private var editable: Bool { canEdit(session) }
    /// What the builder's review receipt is bound to; nil while nothing is reviewable.
    private var reviewScope: ReviewScope? {
        guard !memberId.isEmpty, !sendable.isEmpty else { return nil }
        return ReviewScope(owner: reviewOwner(repo), familyId: fid, memberId: memberId, sections: sendable,
            windowDays: windowDays.isEmpty ? nil : Int(windowDays), conditionIds: [], hubRef: nil,
            expiresInDays: 14, format: reviewFormat())
    }

    var body: some View {
        let members = membersState.value ?? []
        let memberIds = members.map(\.id)
        let sectionsCsv = sendable.joined(separator: ",")

        ScreenColumn("Reports") {
            Button { doctorOpen = true } label: {
                Text(DoctorSharingCopy.ENTRY).frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .accessibilityIdentifier("doctor.entry")
            MutedText(ACCESS_KINDS.first { $0.key == "reports" }?.copy ?? "")
            MutedText(
                "Build a physician-ready report — pick a person and sections, preview it, save a "
                    + "template, or schedule a password-protected copy by email."
            )

            if members.count > 1 {
                SectionCard("Person") {
                    ChipRow(
                        options: members.map { ($0.id, $0.display_name) },
                        selected: memberId
                    ) { memberId = $0 }
                }
            }

            SectionCard("Sections") {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(REPORT_SECTIONS.filter { available.contains($0.0) || selected.contains($0.0) }, id: \.0) { key, label in
                        // A loaded template may hold a section that is now off: shown, never sent.
                        let off = !available.contains(key)
                        ToggleRow(label: off ? "\(label) (not available)" : label, checked: selected.contains(key) && !off) { on in
                            if on { selected.insert(key) } else { selected.remove(key) }
                        }
                        .disabled(off)
                    }
                }
            }

            SectionCard("Diary window") {
                ChipRow(options: WINDOW_OPTIONS, selected: windowDays) { windowDays = $0 }
            }

            if editable {
                Button { saveOpen = true } label: {
                    Text("Save as template").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(memberId.isEmpty || sendable.isEmpty)
            }

            SectionCard("Saved templates") {
                ReadFactSection(templates, subject: "your saved reports", onRetry: { refresh += 1 }) { list in
                    if list.isEmpty { EmptyState(icon: "tray", title: "No saved templates yet.") } else {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(list) { t in
                                // Only a reviewed (doctor-v1) definition may start a schedule.
                                let schedulable = t.selection_policy_version == "doctor-v1"
                                RowItem(
                                    title: t.name,
                                    subtitle: "\(t.sections.count) sections"
                                        + (t.window_days.map { " · \($0)d window" } ?? ""),
                                    onClick: { applyTemplate(t) },
                                    trailing: {
                                        if editable {
                                            HStack(spacing: 4) {
                                                if schedulable {
                                                    Button("Schedule") { scheduleWrites.open(t) }.reportTextButton().disabled(scheduleWrites.passwordBusy)
                                                }
                                                Button("Delete") { deleteTemplate(t.id) }.reportTextButton()
                                            }
                                        }
                                    }
                                )
                                if editable && !schedulable { MutedText(ReportReviewCopy.NATIVE_RENDERER_HOLD) }
                            }
                        }
                    }
                }
            }

            SectionCard("Email schedules") {
                ReadFactSection(schedules, subject: "your email schedules", onRetry: { refresh += 1 }) { list in
                    if list.isEmpty { EmptyState(icon: "tray", title: "No schedules — send yourself a report on a cadence.") } else {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(list) { s in
                                ReportScheduleRow(s: s, editable: editable, repo: repo, fid: fid, scheduleWrites: scheduleWrites) {
                                    refresh += 1
                                }
                            }
                        }
                    }
                }
            }

            SectionCard("Preview") { previewBody() }
        }
        .actionWriteErrors(actions)
        .onChange(of: memberIds, initial: true) {
            // Mirrors Kotlin `remember(members) { session.selfMemberId ?: members.first?.id ?: "" }`:
            // default the picked person once members arrive; keep a valid user choice.
            if memberId.isEmpty || !memberIds.contains(memberId) {
                memberId = session.selfMemberId ?? members.first?.id ?? ""
            }
        }
        .loadTask(id: fid, into: $membersState) { try await repo.api.members(fid) }
        // The review panel leaves the tree while the live preview reloads; the screen still
        // drops a review whose scope changed meanwhile.
        .onChange(of: reviewScope) { _, next in
            if let next { review.changeScope(next) } else if review.active { review.edit() }
        }
        // Preview key mirrors the Kotlin `load(listOf(fid, memberId, sectionsCsv))` — deliberately
        // The measurement window and zone are part of the preview identity on every client.
        .loadTask(id: "\(fid)|\(memberId)|\(sectionsCsv)|\(windowDays)|\(displayZone().identifier)|\(previewRefresh)", into: $preview) {
            await MainActor.run { previewRefusal = nil }
            if memberId.isEmpty || sendable.isEmpty { return nil }
            do {
                return try await repo.api.getMemberReport(
                    fid, memberId,
                    sections: sectionsCsv,
                    windowDays: windowDays.isEmpty ? nil : Int(windowDays), tz: displayZone().identifier
                )
            } catch {
                let refused = reportRefusal(error)
                await MainActor.run { previewRefusal = refused }
                throw error
            }
        }
        .loadTask(id: "\(fid)|\(refresh)|\(scheduleWrites.refresh)", into: $templates) {
            try await repo.api.listReportTemplates(fid)
        }
        .loadTask(id: "\(fid)|\(refresh)|\(scheduleWrites.refresh)", into: $schedules) {
            try await repo.api.listReportSchedules(fid)
        }
        .sheet(isPresented: $doctorOpen) {
            DoctorSharingFlow(repo: repo, session: session,
                preset: DoctorSharingPreset(memberId: memberId.isEmpty ? nil : memberId, sections: nil,
                    windowDays: nil, hubRef: nil),
                onDismiss: { doctorOpen = false })
        }
        .sheet(isPresented: $saveOpen) {
            SaveTemplateDialog(write: $templateSubmit, onDismiss: {
                // A send still on the wire becomes UNKNOWN (the canonical in-flight rule).
                templateSubmit.parkForPersonSwitch()
                saveOpen = false
            }, onSave: { saveTemplate($0) })
        }
        .sheet(isPresented: Binding(
            get: { scheduleWrites.template != nil || scheduleWrites.password != nil },
            set: { if !$0 && scheduleWrites.password == nil { scheduleWrites.dismissCreate() } }
        )) {
            Group {
                if let password = scheduleWrites.password {
                    SchedulePasswordDialog(result: password, onDismiss: scheduleWrites.done)
                } else if let tpl = scheduleWrites.template {
                    ScheduleDialog(template: tpl, writes: scheduleWrites, repo: repo, fid: fid, onDismiss: scheduleWrites.dismissCreate,
                        onCreate: { scheduleWrites.create(repo, fid, sharing: scheduleSharing) })
                        .sharingAuthHost(scheduleSharing, repo: repo, familyId: fid)
                }
            }
            .interactiveDismissDisabled(scheduleWrites.submit.saving || scheduleWrites.password != nil)
        }
    }

    @ViewBuilder
    private func previewBody() -> some View {
        if memberId.isEmpty || sendable.isEmpty {
            MutedText("Pick a person and at least one section.")
        } else {
            switch preview {
            case .loading:
                MutedText("Loading…")
            case .failed:
                if let refused = previewRefusal {
                    ReportRefusalNotice(refusal: refused, ready: $previewRetryReady) { previewRefresh += 1 }
                } else {
                    MutedText("Couldn't build the preview.")
                }
            case .loaded(let opt):
                if let report = opt {
                    VStack(alignment: .leading, spacing: 12) {
                        // Print/PDF substitution for Android's chrome-free print route (see the
                        // renderReportPDF doc). Withheld while the native report body is
                        // partial (NATIVE_RENDERER_COMPLETE) — it cannot print what it doesn't show.
                        Button { printReport(report) } label: {
                            Label("Print / Save as PDF", systemImage: "printer")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .disabled(!NATIVE_RENDERER_COMPLETE)
                        if !NATIVE_RENDERER_COMPLETE && !review.active { MutedText(ReportReviewCopy.NATIVE_RENDERER_HOLD) }
                        if editable {
                            ReportReview(review: review, repo: repo, scope: reviewScope, available: available)
                        }
                        // While reviewing, the review shows the reviewed body; never two copies.
                        if !review.active { ReportView(r: report) }
                    }
                }
            }
        }
    }

    private func applyTemplate(_ t: ReportTemplateOut) {
        memberId = t.member_id
        selected = Set(t.sections) // a saved definition loads exactly as stored
        windowDays = t.window_days.map(String.init) ?? ""
    }

    private func deleteTemplate(_ id: String) {
        actions.run("template|\(id)", "Could not delete the template. Try again.", deleting: true) {
            try await repo.api.deleteReportTemplate(fid, id)
        } onDone: { refresh += 1 }
    }

    /// One keyed template create; a retained attempt keeps its own frozen body ([CreateSubmit.begin]).
    private func saveTemplate(_ name: String) {
        let body = ReportTemplateCreate(
            member_id: memberId,
            name: name,
            sections: sendable,
            window_days: windowDays.isEmpty ? nil : Int(windowDays)
        )
        guard let proposal = try? formWriteSnapshot(body, owner: formWriteOwner(repo, fid, memberId, "report-templates"), submit: templateSubmit),
              let frozen = templateSubmit.begin(snapshot: proposal) else { return }
        let attempt = templateSubmit.attempt
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { [repo] sending in
                _ = try await repo.api.createReportTemplate(sending.owner.familyId, idempotencyKey: sending.key, bodyJson: sending.bodyJson)
                return .SYNCED
            }
            guard templateSubmit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil {
                refresh += 1
                saveOpen = false
            }
        }
    }


}

// ── Rows & dialogs ─────────────────────────────────────────────────────────────────────────

/// A schedule row's "New password", observing its admission wait so expiry re-enables it
/// (never submits). Twin: Android `ReportScheduleRow`'s gated button.
private struct SchedulePasswordButton: View {
    @ObservedObject var admission: AuthRetryState
    let action: String
    let busy: Bool
    let onTap: () -> Void

    var body: some View {
        Button("New password", action: onTap).reportTextButton()
            .disabled(busy || !admission.canRetry(action))
    }
}

private struct ReportScheduleRow: View {
    let s: ReportScheduleOut
    let editable: Bool
    let repo: DossierMDRepository
    let fid: String
    @ObservedObject var scheduleWrites: ReportScheduleWrites
    let onChanged: () -> Void
    @StateObject private var actions = ActionWrites()
    @State private var confirmReplacement = false
    @State private var actionError: String?
    @State private var busy = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            RowItem(
                title: s.template_name,
                subtitle: reportScheduleSubtitle(s),
                trailing: {
                    if editable {
                        HStack(spacing: 4) {
                            // A schedule paused for section review offers no Resume (the server 409s it).
                            if s.active || s.last_status != REVIEW_REQUIRED_STATUS {
                                Button(s.active ? "Pause" : "Resume") { toggleActive() }.reportTextButton().disabled(busy)
                            }
                            SchedulePasswordButton(admission: scheduleWrites.passwordAdmission,
                                action: schedulePasswordAction(s.id), busy: scheduleWrites.passwordBusy) {
                                confirmReplacement = true
                            }
                            Button("Delete") { delete() }.reportTextButton()
                        }
                    }
                }
            )
            if scheduleWrites.needsNewPassword.contains(s.id) {
                MutedText(OutwardSharingCopy.RESEAL_REQUIRED)
            } else if let status = s.last_status, !status.isEmpty {
                MutedText(OutwardSharingCopy.scheduleStatusLine(lastStatus: status, recipient: s.recipient_email)
                    ?? policyDeniedMessage(status) ?? status)
            }
            if let actionError { WriteErrorText(message: actionError) }
            ActionWriteErrors(writes: actions)
            AuthRetryNotice(state: scheduleWrites.passwordAdmission, action: schedulePasswordAction(s.id))
            if scheduleWrites.errorScheduleId == s.id, let error = scheduleWrites.submit.error {
                WriteErrorText(message: error)
                if scheduleWrites.passwordOutcomeUnknown { MutedText(SCHEDULE_PASSWORD_RETRY_NOTE) }
            }
        }
        .confirmDialog(SCHEDULE_PASSWORD_REPLACE_TITLE, isPresented: $confirmReplacement,
            message: SCHEDULE_PASSWORD_REPLACE_NOTE, confirmLabel: SCHEDULE_PASSWORD_REPLACE_LABEL,
            isDestructive: false, onConfirm: { scheduleWrites.replace(repo, fid, s) })
    }

    private func toggleActive() {
        guard !busy else { return }
        busy = true
        actionError = nil
        Task { @MainActor in
            defer { busy = false }
            do {
                _ = try await repo.api.updateReportSchedule(fid, s.id, ReportScheduleUpdate(active: !s.active))
                onChanged()
            } catch {
                actionError = friendlyWriteError(error, "Could not update the schedule. Try again.")
            }
        }
    }

    private func delete() {
        actions.run("schedule|\(s.id)", "Could not delete the schedule. Try again.", deleting: true) {
            try await repo.api.deleteReportSchedule(fid, s.id)
        } onDone: { onChanged() }
    }
}

/// One canonical keyed attempt held by the screen ([write]). Save freezes the
/// template; a lost answer keeps the name locked with Retry of the same key (Retry re-runs Save,
/// which resends the frozen attempt); only a verified answer closes. TWIN: Android
/// SaveTemplateDialog(write) / web ReportsPage SaveTemplateDialog.
private struct SaveTemplateDialog: View {
    @Binding var write: CreateSubmit
    let onDismiss: () -> Void
    let onSave: (String) -> Void
    @State private var name = ""

    private var trimmed: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        Field("Template name (e.g. GP visit pack)", text: $name)
                            .disabled(write.editsLocked)
                        FormActionMessage(error: write.error,
                            onRetry: write.canRetry ? { onSave(trimmed) } : nil,
                            retryEnabled: !write.saving, failureRevision: write.failureRevision,
                            onStartNewAfterReview: write.phase == .PARKED ? { write.startNewAfterReview() } : nil)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Save report template")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: onDismiss) }
                ToolbarItem(placement: .confirmationAction) {
                    Button(write.saving ? "Saving…" : "Save") { onSave(trimmed) }
                        .fontWeight(.semibold)
                        .disabled(trimmed.isEmpty || write.editsLocked)
                }
            }
        }
        .presentationDetents([.medium])
    }
}

private struct ScheduleDialog: View {
    let template: ReportTemplateOut
    @ObservedObject var writes: ReportScheduleWrites
    let repo: DossierMDRepository
    let fid: String
    let onDismiss: () -> Void
    /// The ONE submit — the toolbar button and the keyboard's return both run it; the
    /// recipient check lives in ReportScheduleWrites.create so a direct call gets it too.
    let onCreate: () -> Void
    private var busy: Bool { writes.submit.saving }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 10) {
                        MutedText(SCHEDULE_CREATE_NOTE)
                        writes.createRecovery(onRetry: onCreate)
                        if writes.createOutcomeUnknown { MutedText(SCHEDULE_CREATE_RETRY_NOTE) }
                        RecipientEmailField(repo: repo, familyId: fid, value: writes.email,
                            label: "Recipient email", error: writes.recipientError,
                            focusRequest: writes.recipientFocus,
                            onSubmit: { if !busy { onCreate() } }) {
                            if !writes.createFieldsReadOnly { writes.email = $0 }
                        }
                        .disabled(writes.createFieldsReadOnly)
                        ChipRow(options: CADENCES, selected: writes.cadence) {
                            if !writes.createFieldsReadOnly { writes.cadence = $0 }
                        }.disabled(writes.createFieldsReadOnly)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Schedule \"\(template.name)\"")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: onDismiss).disabled(busy) }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Schedule") {
                        if !busy { onCreate() }
                    }
                    .fontWeight(.semibold)
                    .disabled(busy)
                }
            }
        }
        .presentationDetents([.medium])
    }
}

private extension View {
    /// The Compose `TextButton` look — a plain, accent-tinted text action.
    func reportTextButton() -> some View {
        buttonStyle(.plain).font(.subheadline).foregroundStyle(Color.brandPrimary)
    }
}

// ── The renderer (twin of web ReportView.tsx / Android ReportView; a pragmatic subset — text
// rows, not per-metric charts). Each section is gated on report.sections. ───────────────────

struct ReportView: View {
    let r: ReportOut

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(r.member_name).font(.title3).fontWeight(.semibold)
                MutedText(reportDemographicLine(r))
            }

            recordSections
            trackingSections

            MutedText(
                "This report was generated by DossierMD from self-recorded data. It is not a "
                    + "medical record and may be incomplete."
            )
        }
    }

    @ViewBuilder private var recordSections: some View {
        if r.sections.contains("records") {
            let allergies = r.records.filter {
                $0.record_type == "allergy" || $0.record_type == "intolerance"
            }
            let active = r.records.filter { $0.record_type == "condition" && $0.ended_on == nil }
            let past = r.records.filter { $0.record_type == "condition" && $0.ended_on != nil }
            let medsFromRecords = r.records.filter { $0.record_type == "medication" }
            let medsFromSupps = r.supplements.filter { $0.kind == "medication" }
            let other = r.records.filter {
                !["allergy", "intolerance", "condition", "medication"].contains($0.record_type)
            }
            ReportRecordGroup("Allergies & intolerances", allergies)
            ReportRecordGroup("Active conditions", active)
            ReportRecordGroup("Past / resolved conditions", past)
            if !medsFromRecords.isEmpty || !medsFromSupps.isEmpty {
                ReportSection("Current medications") {
                    ForEach(medsFromRecords, id: \.self) { RecordLine($0) }
                    ForEach(medsFromSupps, id: \.self) { SupplementLine($0) }
                }
            }
            ReportRecordGroup("Other records", other)
        }

        if r.sections.contains("measurements") && (!r.measurements.isEmpty || r.measurement_excluded_unconvertible > 0 || r.measurement_window != nil) {
            let orderedNames = orderedMetricNames(r.measurements)
            ReportSection("Measurements & vitals\(windowSuffix(r.window_days))") {
                if let window = r.measurement_window { MutedText(measurementReportPeriod(window)) }
                MutedText(REPORT_MEASUREMENT_SUMMARY_UNAVAILABLE)
                let excluded=r.measurement_excluded_unconvertible
                if excluded > 0 { MutedText("\(excluded) excluded from calculations — Unit needs review.") }
                ForEach(Array(r.measurements.enumerated()),id:\.offset) { _,m in
                    if reportMeasurementForDisplay(m) == nil {
                        Text("\(prettyMetric(m.metric_type,m.custom_metric)): \([m.value,m.value2].compactMap { $0 }.map { trimNum($0) }.joined(separator:"/")) \(m.original_unit ?? m.unit ?? "") · \(fmtDate(m.measured_at)) · Unit needs review — excluded from calculations")
                    }
                }
                ForEach(orderedNames, id: \.self) { name in
                    if let original = latestMeasurement(r.measurements,name), let latest=reportMeasurementForDisplay(original) {
                        let v = [latest.value, latest.value2].compactMap { $0 }
                            .map { trimNum($0) }.joined(separator: "/")
                        Text("\(name): \(v) \(latest.unit ?? "") · "
                            + fmtDate(latest.measured_at))
                        if original.value != latest.value || original.value2 != latest.value2 || original.unit != latest.unit {
                            MutedText("Entered: \([original.value,original.value2].compactMap { $0 }.map { trimNum($0) }.joined(separator:"/")) \(original.original_unit ?? original.unit ?? "")")
                        }
                    }
                }
            }
        }

        if r.sections.contains("labs") && !r.labs.isEmpty {
            ReportSection("Lab / test results") {
                ForEach(r.labs, id: \.self) { LabPanel($0) }
            }
        }

        if r.sections.contains("records") && !r.immunizations.isEmpty {
            ReportSection("Immunisations") {
                ForEach(r.immunizations, id: \.self) { im in
                    Text(im.vaccine_code
                        + (im.dose_number.map { " · dose \($0)" } ?? "")
                        + (im.given_on.map { " · \(fmtDate($0))" } ?? ""))
                }
            }
        }

        if r.sections.contains("supplements") {
            let supps = r.supplements.filter { $0.kind != "medication" }
            if !supps.isEmpty {
                ReportSection("Supplements") {
                    // The regimen is listed as planned, never as consumed nutrients.
                    MutedText(NUTRIENT_COPY.plannedRegimen)
                    ForEach(supps, id: \.self) { SupplementLine($0) }
                }
            }
        }

        if r.sections.contains("lifestyle"), let l = r.lifestyle {
            let lines = lifestyleLines(l)
            if !lines.isEmpty {
                ReportSection("Lifestyle / social history") {
                    ForEach(lines, id: \.self) { Text($0) }
                }
            }
        }
    }

    @ViewBuilder private var trackingSections: some View {
        if r.sections.contains("assessments") && !r.assessments.isEmpty {
            ReportSection("Assessment scores") {
                ForEach(r.assessments, id: \.self) { a in
                    let summary: String = "\(a.label): \(a.score)/\(a.max_score)"
                        + (a.severity.map { " · \($0)" } ?? "")
                        + " · \(fmtDate(a.taken_on))"
                    Text(summary)
                }
            }
        }

        if r.sections.contains("nutrition") && !r.nutrition.isEmpty {
            ReportSection("Food diary\(windowSuffix(r.window_days))") {
                FoodNutrientReference(identity: "report:\(r.generated_at)", meta: reportFoodInterpretation(r.nutrition),
                                      birthYear: r.profile?.birth_year)
                ForEach(r.nutrition, id: \.self) { NutritionDay($0) }
            }
        }

        if r.sections.contains("exercise") && !r.exercise.isEmpty {
            ReportSection("Exercise\(windowSuffix(r.window_days))") {
                ForEach(r.exercise, id: \.self) { Workout($0) }
            }
        }

        if r.sections.contains("sleep"), let s = r.sleep, s.nights_logged > 0 {
            ReportSection("Sleep\(windowSuffix(r.window_days))") {
                Text("\(s.nights_logged) nights logged")
                Text("\(reportSleepLabel(s)) · \(fmtDuration(reportSleepMinutes(s)))")
                MutedText(reportSleepCounts(s))
                if let quality = s.avg_quality { Text("Avg quality \(trimNum(quality))/5") }
                ForEach(s.nights, id: \.self) { n in
                    Text(fmtDate(n.night_of)).fontWeight(.medium)
                    ForEach(reportSleepNightLines(n), id: \.self) { Text($0) }
                    if let quality = n.quality { Text("Quality \(quality)/5") }
                    if let awakenings = n.awakenings { Text("\(awakenings) awakenings") }
                }
            }
        }

        if r.sections.contains("hereditary") && !r.hereditary.isEmpty {
            ReportSection("Hereditary risk") {
                ForEach(r.hereditary, id: \.self) { h in ReportHereditaryRow(item: h) }
            }
        }

        if r.sections.contains("cycle"), let c = r.cycle, c.logged_days > 0 {
            ReportSection("Menstrual cycle") {
                let summary: String = "\(c.logged_days) days logged"
                    + (c.avg_cycle_length.map { " · avg cycle \($0)d" } ?? "")
                    + (c.avg_period_length.map { " · avg period \($0)d" } ?? "")
                    + (c.regularity.map { " · \($0)" } ?? "")
                Text(summary)
                if let lps = c.last_period_start {
                    Text("Last period started \(fmtDate(lps))")
                }
            }
        }

        if r.sections.contains("triggers") && !r.triggers.isEmpty {
            ReportSection("Trigger patterns") {
                ForEach(r.triggers, id: \.self) { p in
                    Text(p.label).fontWeight(.medium)
                    if p.status == "locked" {
                        MutedText("Not enough data yet (\(p.attacks_logged)/\(p.attacks_needed)).")
                    } else {
                        ForEach(p.findings, id: \.self) { f in
                            let summary: String = "• \(f.label) — \(f.tier)"
                                + (f.odds_ratio.map { " (OR \(trimNum($0)))" } ?? "")
                            Text(summary)
                        }
                    }
                }
            }
        }

        if r.sections.contains("documents") && !r.documents.isEmpty {
            ReportSection("Documents") {
                ForEach(r.documents, id: \.self) { d in
                    Text((d.display_name ?? d.filename) + (d.document_date.map { " · \(fmtDate($0))" } ?? ""))
                }
            }
        }
    }
}

private func reportDemographicLine(_ r: ReportOut) -> String {
    guard let p = r.profile else {
        return "Report generated \(fmtDate(r.generated_at))"
    }
    var bits: [String] = []
    if let sex = p.sex, !sex.isEmpty { bits.append(sex.prefix(1).uppercased() + sex.dropFirst()) }
    if let by = p.birth_year { bits.append("b. \(by)") }
    if let bt = p.blood_type { bits.append("blood \(bt)") }
    let joined = bits.joined(separator: " · ")
    return joined.isEmpty ? "Report" : joined
}

private func windowSuffix(_ days: Int?) -> String { days.map { " · last \($0)d" } ?? "" }

private func trimNum(_ v: Double) -> String {
    v.truncatingRemainder(dividingBy: 1) == 0 ? String(Int(v)) : String(v)
}

/// Stringify a `details` JSON value the way the Kotlin `it.toString()` does (nulls dropped).
private func jvDisplay(_ v: JSONValue?) -> String? {
    guard let v else { return nil }
    switch v {
    case .string(let s): return s
    case .number(let n): return String(n)
    case .bool(let b): return b ? "true" : "false"
    case .array, .object, .null: return nil
    }
}

private func lifestyleLines(_ l: ReportLifestyle) -> [String] {
    var out: [String] = []
    if let smoking = l.smoking_status {
        out.append("Smoking: \(smoking)" + (l.smoke_free_days.map { " (\($0) days smoke-free)" } ?? ""))
    }
    if let alcohol = l.alcohol_units_per_week {
        out.append("Alcohol: \(trimNum(alcohol)) units/week")
    }
    return out
}

/// Distinct metric display-names in first-encounter order (Kotlin `groupBy` LinkedHashMap parity).
private func orderedMetricNames(_ ms: [ReportMeasurementItem]) -> [String] {
    var seen = Set<String>()
    var out: [String] = []
    for m in ms {
        let name = prettyMetric(m.metric_type,m.custom_metric) + (m.metric_type == "other" ? " (\(m.unit ?? ""))" : "")
        if seen.insert(name).inserted { out.append(name) }
    }
    return out
}

private func latestMeasurement(_ ms: [ReportMeasurementItem], _ name: String) -> ReportMeasurementItem? {
    ms.filter { prettyMetric($0.metric_type,$0.custom_metric) + ($0.metric_type == "other" ? " (\($0.unit ?? ""))" : "") == name }
        .max { $0.measured_at < $1.measured_at }
}

@ViewBuilder
private func ReportSection<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
    VStack(alignment: .leading, spacing: 3) {
        Text(title).fontWeight(.semibold)
        content()
    }
}

@ViewBuilder
private func ReportRecordGroup(_ title: String, _ records: [ReportRecordItem]) -> some View {
    if !records.isEmpty {
        ReportSection(title) { ForEach(records, id: \.self) { RecordLine($0) } }
    }
}

private func RecordLine(_ rec: ReportRecordItem) -> Text {
    // The canonical record date (UI/Records.swift): a year stays a year; unknown shows nothing.
    let start = recordDateGroup(precision: rec.date_precision, year: rec.occurred_year, day: rec.occurred_on) == .unknown ? ""
        : recordDateLabel(precision: rec.date_precision, year: rec.occurred_year, day: rec.occurred_on, approximate: rec.occurred_on_approximate)
    let date = start + (rec.ended_on.map { " – \(fmtDate($0))" } ?? "")
    let detailParts = ["reaction", "severity", "dose", "frequency"]
        .compactMap { jvDisplay(rec.details?[$0]) }
    let detail = detailParts.isEmpty ? nil : detailParts.joined(separator: " · ")
    return Text(rec.title
        + (rec.is_hereditary ? " (hereditary)" : "")
        + (detail.map { " — \($0)" } ?? "")
        + (date.isEmpty ? "" : "  ·  \(date)"))
}

private func SupplementLine(_ s: ReportSupplementItem) -> Text {
    let dosePart = s.dose.map { "\($0) \(s.dose_unit ?? "")".trimmingCharacters(in: .whitespaces) }
    let bits = [dosePart, s.frequency, s.route].compactMap { $0 }
    return Text(s.name + (bits.isEmpty ? "" : " — \(bits.joined(separator: " · "))"))
}

/// The report line's range, " (3.5–5.1)", with " (suggested)" after a suggested one; "" without a
/// bound. TWIN: Android ReportsScreen.kt reportLabRange ↔ web ReportView (referenceText + refSourceSuffix).
func reportLabRange(_ res: ReportLabResultItem, locale: String? = nil) -> String {
    if res.ref_low == nil && res.ref_high == nil { return "" }
    let format: (Double) -> String = { formatLabValue(res.analyte, $0, res.unit, locale: locale) }
    return " (\(res.ref_low.map(format) ?? "")–\(res.ref_high.map(format) ?? ""))" + refSourceSuffix(res.ref_source)
}

@ViewBuilder
private func LabPanel(_ p: ReportLabPanelItem) -> some View {
    Text("\(p.panel_name) · \(fmtDate(p.collected_on))" + (p.fasting ? " · fasting" : ""))
        .fontWeight(.medium)
    ForEach(p.results, id: \.self) { res in
        let v = res.value.map { formatLabValue(res.analyte, $0, res.unit) } ?? res.value_text ?? "—"
        let range = reportLabRange(res)
        HStack(spacing: 0) {
            Text("  \(res.analyte): \(v) \(res.unit ?? "")\(range)")
            if let flag = res.flag, flag != "normal" {
                Spacer().frame(width: 6)
                Text(flag.uppercased()).foregroundStyle(Color.brandDestructive)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private func NutritionDay(_ d: ReportNutritionDay) -> Text {
    Text("\(fmtDate(d.day)) — \(d.total_calories.map { trimNum($0) } ?? "?") kcal"
        + (d.total_protein_g.map { " · P \(trimNum($0))g" } ?? "")
        + (d.total_carbs_g.map { " · C \(trimNum($0))g" } ?? "")
        + (d.total_fat_g.map { " · F \(trimNum($0))g" } ?? ""))
}

private func Workout(_ w: ReportWorkoutItem) -> Text {
    Text(reportWorkoutLine(w))
}

func reportWorkoutLine(_ w: ReportWorkoutItem) -> String {
    // TWIN: Android ReportsScreen.kt / web ReportView.tsx — legacy minutes supply duration only.
    let seconds = w.duration_seconds ?? w.duration_minutes.map { Double($0) * 60 }
    let distance = w.distance_km.map { $0 * 1000 }
    let pace: String
    if let seconds = w.duration_seconds, seconds > 0, let distance, distance > 0 {
        pace = " · \(formatPaceW(distance, seconds))"
    } else {
        pace = ""
    }
    return "\(fmtDate(w.performed_on)) · \(w.activity_type)"
        + (w.title.map { " · \($0)" } ?? "")
        + (seconds.map { " · \($0 == 0 ? "0s" : formatDurationW($0))" } ?? "")
        + (distance.map { " · \(formatDistanceW($0))" } ?? "")
        + pace
}

// ── Print / Save-as-PDF (iOS substitution for Android's chrome-free print route) ─────────────

/// A white, light-appearance page wrapping the [ReportView] renderer, rendered off-screen to PDF.
/// Forces light so brand colours resolve to dark-on-white regardless of the app's theme.
private struct ReportPrintPage: View {
    let report: ReportOut

    var body: some View {
        ReportView(r: report)
            .padding(24)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.white)
            .environment(\.colorScheme, .light)
    }
}

/// PRINT/PDF SUBSTITUTION: Android printed via a chrome-free web route + the browser's
/// print-to-PDF. iOS has no equivalent, so we render the shared [ReportView] off-screen with
/// SwiftUI's `ImageRenderer`, paginate the bitmap into US-Letter pages with `UIGraphicsPDFRenderer`,
/// and hand the PDF to the system share sheet (which offers both **Print** and **Save to Files /
/// Save PDF**). Fully on-device — no external service, App-Store safe.
@MainActor
private func renderReportPDF(_ report: ReportOut) -> URL? {
    let generation = LocalPHI.generation
    let pageWidth: CGFloat = 612 // US Letter, 8.5in × 72
    let pageHeight: CGFloat = 792 // 11in × 72
    let margin: CGFloat = 36
    let contentWidth = pageWidth - margin * 2

    let renderer = ImageRenderer(content: ReportPrintPage(report: report).frame(width: contentWidth))
    renderer.proposedSize = ProposedViewSize(width: contentWidth, height: nil)
    renderer.scale = 2
    guard let image = renderer.uiImage else { return nil }

    let displayHeight = image.size.height // points (UIImage.size is logical, scale is baked in)
    let usableHeight = pageHeight - margin * 2
    let pageCount = max(1, Int(ceil(displayHeight / usableHeight)))

    // A generated report has no id of its own (ReportOut carries none): mint one per render.
    guard let name = try? safeFileName(fileId: UUID().uuidString, safety: generatedFileSafety(.pdf)) else { return nil }
    let url = LocalPHI.reports.appendingPathComponent(name)
    let pdf = UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: pageWidth, height: pageHeight))
    do {
        let bytes = pdf.pdfData { ctx in
            for page in 0..<pageCount {
                ctx.beginPage()
                let cg = ctx.cgContext
                cg.saveGState()
                cg.clip(to: CGRect(x: margin, y: margin, width: contentWidth, height: usableHeight))
                image.draw(in: CGRect(
                    x: margin,
                    y: margin - CGFloat(page) * usableHeight,
                    width: contentWidth,
                    height: displayHeight
                ))
                cg.restoreGState()
            }
        }
        try LocalPHI.write(bytes, to: url, generation: generation)
        return url
    } catch {
        return nil
    }
}

@MainActor
private func printReport(_ report: ReportOut) {
    guard let url = renderReportPDF(report) else { return }
    presentReportShareSheet(url: url)
}

/// Present the system share sheet for the generated PDF (iPad-safe centred popover), mirroring
/// the export share flow in DataExportScreen.
@MainActor
private func presentReportShareSheet(url: URL) {
    guard
        let scene = UIApplication.shared.connectedScenes
            .compactMap({ $0 as? UIWindowScene })
            .first(where: { $0.activationState == .foregroundActive }),
        let root = scene.keyWindow?.rootViewController
    else { try? FileManager.default.removeItem(at: url); return }
    let controller = UIActivityViewController(activityItems: [url], applicationActivities: nil)
    controller.completionWithItemsHandler = { _, _, _, _ in
        try? FileManager.default.removeItem(at: url)
    }
    if let popover = controller.popoverPresentationController {
        popover.sourceView = root.view
        popover.sourceRect = CGRect(x: root.view.bounds.midX, y: root.view.bounds.midY, width: 0, height: 0)
        popover.permittedArrowDirections = []
    }
    var top = root
    while let presented = top.presentedViewController { top = presented }
    top.present(controller, animated: true)
}


private struct SchedulePasswordDialog: View {
    let result: SchedulePassword
    let onDismiss: () -> Void
    @State private var copied = false
    private var password: String { result.password }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    MutedText(schedulePasswordRecipient(result.recipient))
                    if result.recoveredRecipient { WriteErrorText(message: scheduleRecoveredRecipient(result.recipient)) }
                    MutedText(SCHEDULE_PASSWORD_NOTE)
                    RowItem(title: password, subtitle: "Copy password", onClick: {
                        copyShareText(password, sensitive: true)
                        copied = true
                    })
                    if copied { MutedText("Password copied") }
                }
                .padding(16)
            }
            .navigationTitle(SCHEDULE_PASSWORD_TITLE)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done", action: onDismiss) } }
        }
        .interactiveDismissDisabled()
        .onChange(of: password) { _, _ in copied = false }
    }
}

/// Actual measurement period; TWIN: Android ReportsScreen.measurementReportPeriod.
private func measurementReportPeriod(_ w: MeasurementWindowOut) -> String {
    let zone = TimeZone(identifier: w.tz) ?? TimeZone(secondsFromGMT: 0)!
    let start = w.start.flatMap(measurementInstant).map { isoDate($0, in: zone) }
    let last = w.end_exclusive.flatMap(measurementInstant).map { isoDate($0.addingTimeInterval(-0.000001), in: zone) }
    let dates = start != nil && last != nil ? "\(fmtDate(start!)) – \(fmtDate(last!))" : "All measurement history"
    return "\(dates) · \(w.tz)" + (w.assumed_utc ? " (assumed)" : "")
}

// TWIN: Android ui/ReportsScreen.kt ↔ web components/ReportView.tsx SleepBlock.
func reportSleepLabel(_ s: ReportSleepSummary) -> String {
    if (s.eligible_nights ?? 0) > 0 { return "Avg time asleep" }
    if (s.in_bed_nights ?? 0) > 0 { return "Time in bed — asleep time not recorded" }
    return "Asleep time not recorded"
}

func reportSleepMinutes(_ s: ReportSleepSummary) -> Double? {
    if (s.eligible_nights ?? 0) > 0 { return s.avg_duration_min }
    if (s.in_bed_nights ?? 0) > 0 { return s.avg_in_bed_min }
    return nil
}

func reportSleepCounts(_ s: ReportSleepSummary) -> String {
    "\(s.eligible_nights ?? 0) eligible asleep nights · \(s.in_bed_nights ?? 0) timed nights"
}

func reportSleepNightLines(_ n: ReportSleepNight) -> [String] {
    let known = n.duration_basis == "device" || n.duration_basis == "reported"
    let label = n.duration_basis == "device" ? "Recorded asleep" : "Reported asleep"
    var lines = [known && n.duration_min != nil ? "\(label) \(fmtDuration(n.duration_min))" : "Asleep time not recorded"]
    if let span = n.in_bed_min { lines.append("Time in bed \(fmtDuration(span))") }
    if let legacy = sleepLegacyDurationText(n.legacy_duration_min) { lines.append(legacy) }
    if known, let duration = n.duration_min, let span = n.in_bed_min, duration > span {
        lines.append("Recorded asleep time exceeds time in bed — excluded from calculations.")
    }
    return lines
}

/// A schedule's password-replacement action key (web `password:<id>`). Twin: Android
/// `schedulePasswordAction`.
func schedulePasswordAction(_ scheduleId: String) -> String { "password:\(scheduleId)" }

/// One hereditary row of the report preview: title — relation · pattern · onset (the age at
/// onset is independent of any date). Twins: web `ReportView` hereditary row, Android `ReportHereditaryRow`.
struct ReportHereditaryRow: View {
    let item: HereditaryRiskItem

    var body: some View {
        let extra = [item.relation, item.inheritance_pattern, onsetAgeLabel(item.onset_age_years, item.onset_age_precision)]
            .compactMap { $0 }.joined(separator: " · ")
        Text(item.title + " — " + extra)
    }
}
